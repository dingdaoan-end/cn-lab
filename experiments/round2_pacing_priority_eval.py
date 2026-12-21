"""Round 2: nonpreemptive shared-FIFO/strict-priority DES with frame pacing.

python experiments/round2_pacing_priority_eval.py

Uses the Round 1 codec, JPEG, seed and identical 2,000 control arrival times.
No production networking changes. All time is virtual; no sleep or physical NIC.
"""
from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import random
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import round1_baseline_eval as r1

C = 10_000_000
BYTE_RATE = C / 8
FPS = 20
T = 1 / FPS
PROPAGATION = .005
ALPHAS = [.5, .6, .7, .8, .85, .9, .92, .95]


@dataclass(frozen=True)
class Packet:
    arrival: float
    kind: int  # video=0, high-priority control=1
    index: int
    size: int  # IPv4 bytes, including UDP+application headers


def control_times(seed, count=2000):
    """Exactly Round 1B: 1 kHz within each frame period, random phase per period."""
    rng = random.Random(seed)
    result = []
    epoch = 0
    while len(result) < count:
        offset = rng.uniform(0, .001)
        while offset < T and len(result) < count:
            result.append(epoch*T + offset)
            offset += .001
        epoch += 1
    return result


def arrivals(video_sizes, times, alpha):
    n = len(video_sizes)
    result = []
    for frame in range(math.ceil(times[-1]*FPS)+1):
        for j, size in enumerate(video_sizes):
            result.append(Packet(frame*T + j*alpha*T/n, 0, frame*n+j, size))
    result.extend(Packet(t, 1, i, 64+8+20) for i, t in enumerate(times))
    return sorted(result, key=lambda p: (p.arrival, p.kind, p.index))


def run_des(packets, priority=False):
    """Explicit packet-completion events and two FIFO deques; never preempt.

    Same-time completions happen first, then all arrivals, then dispatch. No
    finite-buffer overflow is assumed. Workload includes residual bytes in service.
    """
    high, low = deque(), deque()
    fifo = deque()
    i = 0
    active = None
    active_finish = math.inf
    queue_bytes = 0
    peak = peak_waiting = 0.
    rows, events = [], []
    arrival_state = {}
    while i < len(packets) or active is not None or fifo or high or low:
        next_arrival = packets[i].arrival if i < len(packets) else math.inf
        now = min(next_arrival, active_finish)
        if active is not None and active_finish <= now:
            active = None
            active_finish = math.inf
        while i < len(packets) and packets[i].arrival <= now:
            p = packets[i]
            if p.kind:
                residual_ms = max(0., active_finish-now)*1000 if active is not None else 0.
                ahead_bytes = sum(q.size for q in high) if priority else sum(q.size for q in fifo)
                arrival_state[p.index] = {
                    "active_kind_at_arrival": ("hr" if active.kind else "video") if active else "idle",
                    "residual_active_ms_at_arrival": residual_ms,
                    "high_ahead_packets_at_arrival": len(high) if priority else 0,
                    "ahead_service_ms_at_arrival": ahead_bytes/BYTE_RATE*1000}
            (high if p.kind else low).append(p) if priority else fifo.append(p)
            queue_bytes += p.size
            i += 1
        if active is None:
            selected = high if priority and high else low if priority else fifo
            if selected:
                active = selected.popleft()
                queue_bytes -= active.size
                active_finish = now + active.size/BYTE_RATE
                rows.append({"kind": "hr" if active.kind else "video", "index": active.index,
                             "arrival_s": active.arrival, "start_s": now,
                             "finish_s": active_finish, "ipv4_bytes": active.size,
                             "queue_ms": (now-active.arrival)*1000,
                             "e2e_ms": (active_finish-active.arrival+PROPAGATION)*1000})
                if active.kind:
                    rows[-1].update(arrival_state[active.index])
                    expected_wait = rows[-1]["residual_active_ms_at_arrival"] + rows[-1]["ahead_service_ms_at_arrival"]
                    assert math.isclose(rows[-1]["queue_ms"], expected_wait, abs_tol=1e-8)
        residual = (active_finish-now)*BYTE_RATE if active is not None else 0.
        workload = queue_bytes+residual
        peak = max(peak, workload)
        peak_waiting = max(peak_waiting, queue_bytes)
        events.append({"time_s": now, "workload_bytes": workload,
                       "waiting_bytes": queue_bytes,
                       "high_waiting_packets": len(high), "low_waiting_packets": len(low)})
    assert len(rows) == len(packets)
    rows.sort(key=lambda row: row["start_s"])
    assert all(b["start_s"] >= a["finish_s"]-1e-12 for a, b in zip(rows, rows[1:]))
    controls = sorted((r for r in rows if r["kind"] == "hr"), key=lambda row: row["index"])
    d = np.array([r["queue_ms"] for r in controls])
    stats = {"hr_packets": len(controls), "peak_buffer_kB": peak/1000,
             "peak_waiting_queue_kB_excluding_service": peak_waiting/1000,
             "mean_ms": float(d.mean()) if len(d) else None,
             "p50_ms": float(np.percentile(d, 50)) if len(d) else None,
             "p95_ms": float(np.percentile(d, 95)) if len(d) else None,
             "p99_ms": float(np.percentile(d, 99)) if len(d) else None,
             "max_ms": float(d.max()) if len(d) else None,
             "jitter_sd_ms": float(d.std()) if len(d) else None,
             "jitter_mean_abs_successive_ms": float(np.abs(np.diff(d)).mean()) if len(d)>1 else None,
             "all_video_delivered": sum(r["kind"] == "video" for r in rows),
             "video_max_queue_ms": max((r["queue_ms"] for r in rows if r["kind"] == "video"), default=0),
             "video_max_frame_last_completion_ms": None}
    if controls:
        stats["worst_hr_packet"] = max(controls, key=lambda row: row["queue_ms"])
    n = 37
    video = [r for r in rows if r["kind"] == "video"]
    if video:
        stats["video_max_frame_last_completion_ms"] = max(
            r["finish_s"]-(r["index"]//n)*T for r in video)*1000
    return stats, controls, rows, events


def sample_trace(events):
    """Exact residual workload at 0.1 ms intervals, plus raw event CSV elsewhere."""
    result = []
    i = 0
    for t in np.linspace(0, .2, 2001):
        while i+1 < len(events) and events[i+1]["time_s"] <= t:
            i += 1
        event = events[i]
        work = max(0., event["workload_bytes"] - (t-event["time_s"])*BYTE_RATE) if event["time_s"] <= t else 0.
        result.append({"time_ms": float(t*1000), "workload_kB": work/1000})
    return result


def workload_at(events, times):
    event_times = np.array([r["time_s"] for r in events])
    work = np.array([r["workload_bytes"] for r in events])
    indices = np.searchsorted(event_times, times, side="right")-1
    valid = indices >= 0
    result = np.zeros(len(times))
    result[valid] = np.maximum(0, work[indices[valid]]-(times[valid]-event_times[indices[valid]])*BYTE_RATE)
    return result


def pacing_theory(sizes, alpha):
    """Exact video-only Lindley recurrence; compare supplied last-arrival shortcut.

    Q_i = L_i + max(0, Q_(i-1) - (C/8)*delta).
    The final packet is shorter, so maximum need not occur at its arrival.
    """
    dt = alpha*T/len(sizes)
    work = 0.
    peak = 0.
    for size in sizes:
        work = size+max(0., work-BYTE_RATE*dt)
        peak = max(peak, work)
    shortcut = max(max(sizes), sum(sizes)-BYTE_RATE*alpha*T*(len(sizes)-1)/len(sizes))
    return {"alpha": alpha, "delta_ms": dt*1000,
            "video_only_exact_peak_kB": peak/1000,
            "supplied_shortcut_peak_kB": shortcut/1000}


def verify_engine():
    """Hand-worked counterexample: high packet overtakes waiting low, not active low."""
    packets = [Packet(0, 0, 0, 1250), Packet(0, 0, 1, 1250), Packet(.0001, 1, 0, 92)]
    f, _, _, _ = run_des(packets, False)
    p, ctrl, rows, _ = run_des(packets, True)
    assert math.isclose(f["max_ms"], 1.9, abs_tol=1e-10)
    assert math.isclose(p["max_ms"], .9, abs_tol=1e-10)
    assert [r["kind"] for r in rows] == ["video", "hr", "video"]
    assert math.isclose(rows[2]["start_s"], .0010736, abs_tol=1e-12)
    assert math.isclose(ctrl[0]["e2e_ms"], .9+.0736+5, abs_tol=1e-10)
    assert math.isclose(f["peak_buffer_kB"], p["peak_buffer_kB"], abs_tol=1e-10)
    # Multiple high arrivals preserve FIFO within the high class.
    _, _, rows, _ = run_des(packets+[Packet(.0002, 1, 1, 92)], True)
    assert [(r["kind"], r["index"]) for r in rows] == [("video", 0), ("hr", 0), ("hr", 1), ("video", 1)]


def theoretical_control_probes(sizes):
    """Independent low-load probe packets, no self-load: integrate full period.

    Video-only service interval residuals are integrated analytically and also
    sampled at 200,000 uniformly spaced phases (not Poisson M/G/1 assumptions).
    """
    service = np.array(sizes)/BYTE_RATE
    tb = float(service.sum())
    phases = (np.arange(200_000)+.5)*T/200_000
    fifo = np.maximum(0, tb-phases)*1000
    ends = np.cumsum(service)
    slot = np.searchsorted(ends, phases, side="right")
    priority = np.zeros_like(phases)
    busy = slot < len(ends)
    priority[busy] = (ends[slot[busy]]-phases[busy])*1000
    theo_mean = tb**2/(2*T)*1000
    result = {"probe_samples": len(phases), "burst_ms": tb*1000,
              "fifo_theory_mean_ms": theo_mean, "fifo_probe_mean_ms": float(fifo.mean()),
              "priority_low_load_theory_mean_ms": float(np.sum(service**2)/(2*T)*1000),
              "priority_probe_mean_ms": float(priority.mean()),
              "priority_single_fragment_bound_ms": float(max(service)*1000)}
    assert abs(result["fifo_probe_mean_ms"]-theo_mean)<1e-5
    assert abs(result["priority_probe_mean_ms"]-result["priority_low_load_theory_mean_ms"])<1e-5
    for q in [.5, .95, .99]:
        name = f"p{int(q*100)}"
        theory = max(0, tb-(1-q)*T)*1000
        measured = float(np.percentile(fifo, q*100))
        result[f"fifo_theory_{name}_ms"] = theory
        result[f"fifo_probe_{name}_ms"] = measured
        assert abs(theory-measured)<.0003
    return result


def plot_figure(out, metrics, traces, controls):
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10,
                         "axes.spines.top": False, "axes.spines.right": False,
                         "axes.grid": True, "grid.alpha": .18})
    fig, axes = plt.subplots(1, 3, figsize=(14, 5.4), layout="constrained",
                             gridspec_kw={"width_ratios": [1, 1, 1.05]})
    colors = {"S1_burst_fifo": "#B95335", "S2_pacing_0.6_fifo": "#A182B7",
              "S2_pacing_0.8_fifo": "#64768D", "S3_burst_priority": "#DE9C28",
              "S4_pacing_0.85_priority": "#157DAC", "extra_pacing_0.95_priority": "#198A75"}
    for name, label in [("S1_burst_fifo", "Baseline burst + FIFO"),
                        ("S2_pacing_0.6_fifo", "Pacing 0.60 + FIFO"),
                        ("S4_pacing_0.85_priority", "Proposed 0.85 + priority"),
                        ("extra_pacing_0.95_priority", "Extended 0.95 + priority")]:
        trace = traces[name]
        axes[0].plot([v["time_ms"] for v in trace], [v["workload_kB"] for v in trace],
                     color=colors[name], lw=1.2, label=label)
    axes[0].set(xlabel="Virtual time (ms)", ylabel="Backlog incl. residual service (kB)",
                title="(a) Micro-burst suppression", xlim=(0, 200), ylim=(0, 56))
    axes[0].legend(fontsize=7.2, loc="upper right")
    baseline = metrics["S1_burst_fifo"]; proposed = metrics["S4_pacing_0.85_priority"]
    extended = metrics["extra_pacing_0.95_priority"]
    extended_gain = (1-extended["peak_buffer_kB"]/baseline["peak_buffer_kB"])*100
    axes[0].text(.03, .70, f'Peak: {baseline["peak_buffer_kB"]:.2f} -> {proposed["peak_buffer_kB"]:.2f} kB\nAlpha 0.95: {extended["peak_buffer_kB"]:.2f} kB (-{extended_gain:.2f}%)\nControl load retained: 0.736 Mbps',
                 transform=axes[0].transAxes, fontsize=8.7,
                 bbox={"facecolor": "white", "alpha": .9, "edgecolor": "none"})
    labels = [("S1_burst_fifo", "S1 Burst + FIFO"), ("S2_pacing_0.8_fifo", "S2 Pacing 0.80 + FIFO"),
              ("S3_burst_priority", "S3 Burst + priority"), ("S4_pacing_0.85_priority", "S4 Pacing 0.85 + priority")]
    for name, label in labels:
        values = np.sort([v["queue_ms"] for v in controls[name]])
        axes[1].step(values, np.arange(1, len(values)+1)/len(values), where="post",
                     color=colors[name], lw=2.5 if name == "S3_burst_priority" else 1.4,
                     ls="--" if name == "S4_pacing_0.85_priority" else "-", label=label)
    axes[1].set_xscale("symlog", linthresh=.1)
    axes[1].set(xlabel="High-priority queue delay (ms; symlog)", ylabel="Empirical CDF",
                title="(b) Priority removes frame-scale wait", ylim=(0, 1.04), xlim=(0, 45))
    axes[1].set_xticks([0, .1, 1, 10, 40], ["0", "0.1", "1", "10", "40"])
    axes[1].legend(fontsize=7.2, loc="lower right")
    gain = (1-proposed["p99_ms"]/baseline["p99_ms"])*100
    axes[1].text(.04, .68, f'P99: {baseline["p99_ms"]:.2f} -> {proposed["p99_ms"]:.2f} ms\nReduction: {gain:.2f}%\nS3 / S4 ECDFs overlap in this run',
                 transform=axes[1].transAxes, fontsize=9,
                 bbox={"facecolor": "white", "alpha": .9, "edgecolor": "none"})
    alpha = ALPHAS
    exact = [metrics[f"S2_pacing_{a:g}_fifo"]["video_only_exact_peak_kB"] for a in alpha]
    full = [metrics[f"S2_pacing_{a:g}_fifo"]["peak_buffer_kB"] for a in alpha]
    axes[2].plot(alpha, full, "o-", color="#157DAC", label="Video + 1 kHz control (DES)")
    axes[2].plot(alpha, exact, "s--", color="#198A75", label="Video only (exact theory)")
    axes[2].axhline(2, color="gray", ls=":", label="2 kB reference (not buffer model)")
    axes[2].axvline(.845376, color="#198A75", ls=":", alpha=.7)
    axes[2].axvline(.912539, color="#157DAC", ls=":", alpha=.7)
    axes[2].set(xlabel="Pacing duty factor alpha", ylabel="Peak backlog (kB)",
                title="(c) Alpha threshold shifts with load", xlim=(.48, .97))
    axes[2].legend(fontsize=7.2, loc="upper right")
    axes[2].text(.04, .30, '0.8454: video-only interval bound\n0.9125: mean-rate bound with control\nFinite buffer drops are not simulated',
                 transform=axes[2].transAxes, fontsize=8.2,
                 bbox={"facecolor": "white", "alpha": .9, "edgecolor": "none"})
    fig.suptitle("Round 2 | 37 IPv4 packets/frame | 20 fps | 10 Mbps | same 2,000 control arrivals", fontsize=12.5)
    fig.savefig(out/"fig3_round2_pacing_priority.png", dpi=300)
    plt.close(fig)


def make_report(summary):
    m = summary["schemes"]
    theory = summary["theory"]
    base = m["S1_burst_fifo"]; prop = m["S4_pacing_0.85_priority"]
    lines = ["# Round 2：帧内步进与双队列优先级调度", "",
             "本报告为离散事件仿真实验。没有修改正式发送端、内核队列或中继程序。", "",
             "## 基准与调度定义", "",
             "- 复用 Round 1 的 50,000 B 可解码 JPEG；36×1,428 B + 1×368 B = 51,776 B/帧（含 IPv4/UDP/应用头）。",
             "- 视频20 fps，周期50 ms；链路10 Mbps；传播5 ms。单帧视频序列化41.4208 ms。",
             "- 同一份2,000个控制包到达时刻：64 B载荷+28 B UDP/IPv4=92 B，周期内1 kHz，每帧周期随机相位；seed=20261111。",
             "- 控制流占0.736 Mbps，总平均利用率90.2016%。传播延迟单独计算，不混入排队时延。",
             "- Pacer在 t=kT+j*alpha*T/N 入队，j=0..36；第37包在36*alpha*T/37到达，不是alpha*T时刻。",
             "- 单服务器、非抢占、无限队列、持续工作。S1/S2按先到先服务；S3/S4用高低两个FIFO，高优先且不打断当前服务。",
             "- Peak Buffer为待发送字节+当前服务剩余字节，采用十进制kB，与Round 1一致；另存排除当前服务的纯等待队列峰值。",
             "- 最后一个控制到达前的最后视频帧仍完整入队；服务器排空后结束，不截断或丢弃视频。", "",
             "## 全部方案结果", "",
             "| 方案 | Peak kB | Mean ms | P50 ms | P95 ms | P99 ms | Max ms | Jitter SD ms |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for name, row in m.items():
        lines.append(f'| {name} | '+" | ".join(f'{row[k]:.4f}' for k in ["peak_buffer_kB", "mean_ms", "p50_ms", "p95_ms", "p99_ms", "max_ms", "jitter_sd_ms"])+" |")
    lines += ["", "## 理论与严格核对", "",
              "### 1. Burst+FIFO，忽略控制包自身负载", "",
              "随机相位 U~Uniform(0,T)，W(U)=max(0,T_b-U)。对一个周期积分：", "",
              r"$$E[W]=T_b^2/(2T),\quad W_q=\max(0,T_b-(1-q)T).$$", "",
              f'理论均值 {theory["fifo_theory_mean_ms"]:.6f} ms，P50 {theory["fifo_theory_p50_ms"]:.6f} ms，P95 {theory["fifo_theory_p95_ms"]:.6f} ms，P99 {theory["fifo_theory_p99_ms"]:.6f} ms。',
              f'200,000个等间距相位的独立低负载探针得到均值 {theory["fifo_probe_mean_ms"]:.6f} ms；分位数误差小于0.0003 ms。',
              f'保留1 kHz控制负载的基线均值为 {base["mean_ms"]:.6f} ms。与17.16 ms不同来自控制流自负载及有限相位样本，不能把低负载理论当作满负载精确公式。', "",
              "### 2. 非抢占优先级：剩余服务时间", "",
              "单个完整视频分片服务时间：", "",
              r"$$S_{max}=1428/(10^7/8)=1.1424\;ms.$$',", "",
              "对于没有先行高优包的控制到达，W<=S_max；其等待是当前视频包剩余服务时间，不包含队列中其他视频包。",
              "若有先行高优包，严格式为 W = R_active + sum(S_high,ahead)，不再无条件受S_max约束。",
              "本实验每周期随机相位重置，跨周期控制包可能背靠背；JSON/CSV记录最大等待包当时的先行高优数量与剩余服务量，逐包核验调度选择与非抢占性。",
              "低负载优先级均值可由每包服务区间积分：E[W_prio]=sum(S_i^2)/(2T)。",
              f'其理论均值 {theory["priority_low_load_theory_mean_ms"]:.6f} ms，独立相位探针 {theory["priority_probe_mean_ms"]:.6f} ms。', "",
              "### 3. Pacing：单位与短尾包修正", "",
              "C以bit/s给出，积压用B，公式必须用C_B=C/8=1,250,000 B/s：", "",
              r"$$\Delta=\alpha T/N,\quad Q_i=L_i+\max(0,Q_{i-1}-C_B\Delta),\quad Q_{peak}=\max_i Q_i.$$',", "",
              "常用快捷式 max(L_max, B_frame-C_B*alpha*T*(N-1)/N)近似的是末包到达后的积压；尾包短时，最大值可能提前出现在第36包。",
              "| alpha | 间隔 ms | 快捷式 kB | 精确视频理论 kB | 视频DES kB | 含控制流DES kB |",
              "|---:|---:|---:|---:|---:|---:|"]
    for a in ALPHAS:
        r = m[f"S2_pacing_{a:g}_fifo"]
        lines.append(f'| {a:g} | {r["delta_ms"]:.6f} | {r["supplied_shortcut_peak_kB"]:.6f} | {r["video_only_exact_peak_kB"]:.6f} | {r["video_only_des_peak_kB"]:.6f} | {r["peak_buffer_kB"]:.6f} |')
    lines += ["", f'视频单独运行时，alpha>=N*L_max/(C_B*T)={theory["video_only_interval_threshold_alpha"]:.6f}，相邻包服务完再入队；只剩在服包，不等于网卡占用为零。',
              f'加入控制流后，平滑流体近似的阈值变为 {theory["with_control_mean_rate_threshold_alpha"]:.6f}；这是平均速率边界，离散包相位仍需验证。',
              "### 4. 同输入下，优先级不改变总工作量", "",
              "对持续工作的链路，总工作量过程由累计入队字节和C_B决定，与选哪个包先发送无关。S1与S3峰值相同；相同alpha的FIFO与priority峰值/工作量轨迹也应相同。脚本逐事件验证该不变量。", "",
              "## 提案结果与适用边界", "",
              f'指定alpha=0.85提案：P99 {base["p99_ms"]:.6f} -> {prop["p99_ms"]:.6f} ms，降低 {(1-prop["p99_ms"]/base["p99_ms"])*100:.4f}%；峰值 {base["peak_buffer_kB"]:.6f} -> {prop["peak_buffer_kB"]:.6f} kB，降低 {(1-prop["peak_buffer_kB"]/base["peak_buffer_kB"])*100:.4f}%。',
              "alpha=0.85在视频单独运行时达到约1.428 kB；保留原基线高频控制负载后，不应预设其峰值仍小于2 kB。扩展alpha=0.92/0.95均测得1.519800 kB，峰值降低97.0683%。",
              "增大alpha的代价是视频帧完成时间推后；本次alpha=0.95优先级方案的最大帧完成时间为46.5705 ms，仍在50 ms帧周期内，完整服务所有视频分片。",
              "无限缓冲实验没有测量Tail-Drop，不能据此声称彻底消除任意浅缓冲丢包；有限容量、MAC开销、重试、链路容量波动需后续专门实验。",
              "所有改善均为仿真策略结果，尚未接入glasses_main.py/relay_server.py。", "",
              "## 复现", "", "```powershell", "python experiments/round2_pacing_priority_eval.py", "```", "",
              "文件：round2_summary.json、round2_scheme_metrics.csv、round2_control_packets.csv、round2_queue_trace.csv、round2_queue_events.csv、round2_service_log.csv、fig3_round2_pacing_priority.png。", "",
              "自检：基线逐包对齐Round 1、手算FIFO/priority测试、无抢占和高优先调度、同输入工作量不变量、精确视频积压递推、20万相位探针对标。"]
    return "\n".join(lines).replace("$$',", "$$")+"\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output", type=Path, default=HERE)
    args = ap.parse_args()
    out = args.output.resolve(); out.mkdir(parents=True, exist_ok=True)
    previous = json.loads((HERE/"round1_summary.json").read_text(encoding="utf-8"))
    seed = previous["seed"]
    jpeg = (HERE/"round1_sample_50000B.jpg").read_bytes()
    assert len(jpeg) == 50000 and hashlib.sha256(jpeg).hexdigest() == previous["fixture"]["sha256"]
    datagrams = list(r1.protocol.fragment(0, jpeg, 0, max_datagram=1400))
    sizes = [len(d)+28 for d in datagrams]
    assert len(sizes) == 37 and sum(sizes) == 51776 and sizes == [1428]*36+[368]
    verify_engine()
    times = control_times(seed)
    old_stats, old_controls, _ = r1.simulate_fifo(sizes, 20, 2000, 1000, 64, C, PROPAGATION, seed)
    assert times == [r["arrival_s"] for r in old_controls]
    metrics, controls, traces, service_logs, event_logs = {}, {}, {}, [], []
    specs = [("S1_burst_fifo", 0., False)]
    specs += [(f"S2_pacing_{a:g}_fifo", a, False) for a in ALPHAS]
    specs += [("S3_burst_priority", 0., True), ("S4_pacing_0.85_priority", .85, True),
              ("extra_pacing_0.92_priority", .92, True), ("extra_pacing_0.95_priority", .95, True)]
    event_by_input = {}
    for name, alpha, priority in specs:
        packets = arrivals(sizes, times, alpha)
        stats, rows, services, events = run_des(packets, priority)
        stats.update({"alpha": alpha, "priority": priority, **pacing_theory(sizes, alpha)})
        # Independent exact video-only recurrence compared with DES.
        video_stats, _, _, _ = run_des([p for p in packets if p.kind == 0], False)
        stats["video_only_des_peak_kB"] = video_stats["peak_buffer_kB"]
        assert math.isclose(stats["video_only_exact_peak_kB"], video_stats["peak_buffer_kB"], abs_tol=1e-8)
        assert stats["hr_packets"] == 2000
        assert stats["all_video_delivered"] == 37*41
        # Priority cannot change workload, event times include service completions
        # that differ, so compare sampled traces and exact maximum instead.
        trace = sample_trace(events)
        if alpha in event_by_input:
            other_stats, other_trace, other_events = event_by_input[alpha]
            assert math.isclose(stats["peak_buffer_kB"], other_stats["peak_buffer_kB"], abs_tol=1e-8)
            assert np.allclose([r["workload_kB"] for r in trace], [r["workload_kB"] for r in other_trace], atol=1e-8)
            union_times = np.unique([e["time_s"] for e in events+other_events])
            assert np.allclose(workload_at(events, union_times), workload_at(other_events, union_times), atol=1e-7)
        else:
            event_by_input[alpha] = stats, trace, events
        if name == "S1_burst_fifo":
            assert all(math.isclose(a["queue_ms"], b["queue_delay_ms"], abs_tol=1e-8) for a, b in zip(rows, old_controls))
            for k in ["mean_ms", "p50_ms", "p95_ms", "p99_ms", "max_ms", "peak_buffer_kB"]:
                assert math.isclose(stats[k], old_stats[k], abs_tol=1e-8)
        metrics[name], controls[name], traces[name] = stats, rows, trace
        service_logs.extend({"scheme": name, **r} for r in services)
        event_logs.extend({"scheme": name, **r} for r in events)
        print(f'{name}: peak={stats["peak_buffer_kB"]:.4f} kB, P99={stats["p99_ms"]:.4f} ms, max={stats["max_ms"]:.4f} ms')
    theory = theoretical_control_probes(sizes)
    theory.update({"video_only_interval_threshold_alpha": max(sizes)/BYTE_RATE*37/T,
                   "with_control_mean_rate_threshold_alpha": max(sizes)*37/(T*(BYTE_RATE-92*1000)),
                   "video_only_Q_recurrence": "Q_i=L_i+max(0,Q_(i-1)-(C/8)*delta); peak=max_i Q_i",
                   "fifo_low_load_mean": "T_b^2/(2*T)",
                   "fifo_low_load_quantile": "max(0,T_b-(1-q)*T)",
                   "priority_general_wait": "residual_active_service + service_of_high_packets_ahead"})
    summary = {"evidence": "nonpreemptive discrete-event software simulation", "seed": seed,
               "baseline_reproduced_per_packet": True,
               "parameters": {"jpeg_bytes": 50000, "video_ipv4_sizes": sizes,
                              "frame_ipv4_bytes": sum(sizes), "fps": FPS, "link_bps": C,
                              "propagation_ms": 5, "hr_payload_bytes": 64, "hr_ipv4_bytes": 92,
                              "hr_rate_hz": 1000, "hr_packets_per_scheme": len(times),
                              "hr_arrivals_sha256": hashlib.sha256(json.dumps(times).encode()).hexdigest(),
                              "control_load_fraction": 92*1000/BYTE_RATE,
                              "total_load_fraction": (sum(sizes)*FPS+92*1000)/BYTE_RATE,
                              "backlog_definition": "waiting bytes plus residual bytes in service; kB=1000 B",
                              "buffer_capacity": "infinite; tail-drop not simulated"},
               "theory": theory, "schemes": metrics,
               "source_sha256": {f: hashlib.sha256((HERE.parent/f).read_bytes()).hexdigest()
                                 for f in previous["source_sha256"]},
               "checks": ["hand-calculated FIFO and strict nonpreemptive priority", "baseline 2000 per-packet waits match Round 1",
                          "same-input workload invariance", "exact video-only Lindley peaks", "200000 low-load phase probes"]}
    (out/"round2_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    r1.write_csv(out/"round2_scheme_metrics.csv", [{"scheme": name, **row} for name, row in metrics.items()])
    r1.write_csv(out/"round2_control_packets.csv", [{"scheme": name, **row} for name, group in controls.items() for row in group])
    r1.write_csv(out/"round2_queue_trace.csv", [{"scheme": name, **row} for name, group in traces.items() for row in group])
    r1.write_csv(out/"round2_queue_events.csv", event_logs)
    service_fields = list(dict.fromkeys(k for row in service_logs for k in row))
    r1.write_csv(out/"round2_service_log.csv", [{k: row.get(k, "") for k in service_fields} for row in service_logs])
    plot_figure(out, metrics, traces, controls)
    report = make_report(summary)
    (out/"round2_results.md").write_text(report, encoding="utf-8")
    print("\n"+report)
    print("JSON SUMMARY\n"+json.dumps({"parameters": summary["parameters"], "theory": theory,
                                        "schemes": metrics}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
