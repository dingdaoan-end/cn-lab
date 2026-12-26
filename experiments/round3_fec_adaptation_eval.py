"""Real block XOR-FEC, JPEG calibration and budgeted source/channel adaptation.

Run: python experiments/round3_fec_adaptation_eval.py
All channel/budget erasures are simulated; production applications are untouched.
"""
from __future__ import annotations

import argparse
import hashlib
from itertools import combinations, product
import json
import math
from pathlib import Path
import random
import struct
import sys

import cv2
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import round1_baseline_eval as r1

L, FPS, BUDGET = 1380, 20, 37
GROUPS = [0, 8, 6, 4]
QUALITIES = [30, 40, 50, 55, 60, 70, 80, 85, 90]
LOSSES_A = r1.LOSS_RATES
LOSSES_B = sorted(set(LOSSES_A + [i/100 for i in range(11)]))
# XF, frame_id, N, first_source, actual_g, L, original_frame_bytes, configured_G.
# Exactly 20 bytes: parity also fits a 1400 B UDP payload, 1428 B IPv4 packet.
PARITY = struct.Struct("!2sIHHHHIH")
assert PARITY.size == r1.protocol.HEADER_SIZE == 20


def xor_chunks(chunks):
    """Python built-in integer XOR. Little endian implicitly pads RIGHT zeros."""
    value = 0
    for chunk in chunks:
        if len(chunk) > L:
            raise ValueError("oversize XOR input")
        value ^= int.from_bytes(chunk, "little")
    return value.to_bytes(L, "little")


def encode_frame(jpeg, group_size=0, frame_id=1):
    data = list(r1.protocol.fragment(frame_id, jpeg, 0, max_datagram=1400))
    if not group_size:
        return data
    if group_size not in [4, 6, 8]:
        raise ValueError("unsupported group size")
    payloads = [r1.protocol.defragment(d)[5] for d in data]
    parity = []
    for first in range(0, len(data), group_size):
        group = payloads[first:first+group_size]
        header = PARITY.pack(b"XF", frame_id, len(data), first, len(group), L,
                             len(jpeg), group_size)
        parity.append(header+xor_chunks(group))
    return data+parity


def decode_frame(received):
    """Recover from received VR/XF bytes ONLY, no sender-side length manifest.

    Return (complete JPEG or None, reconstructed source shard count).
    Final-shard cropping works even when that source packet was erased.
    """
    shards, groups = {}, {}
    frame_id = total = frame_bytes = None
    for packet in received:
        if packet[:2] == b"VR":
            parsed = r1.protocol.defragment(packet)
            if parsed is None:
                raise ValueError("invalid source header")
            fid, n, seq, length, _, payload = parsed
            if len(packet) != 20+length or not 0 < length <= L:
                raise ValueError("invalid source length")
            if seq < n-1 and length != L:
                raise ValueError("short nonfinal source")
            if seq in shards and shards[seq] != payload:
                raise ValueError("conflicting source duplicate")
            shards[seq] = payload
            if seq == n-1:
                inferred = (n-1)*L+length
                if frame_bytes is not None and frame_bytes != inferred:
                    raise ValueError("frame length mismatch")
                frame_bytes = inferred
        elif packet[:2] == b"XF":
            if len(packet) != 20+L:
                raise ValueError("invalid parity length")
            _, fid, n, first, gm, block_l, d, g = PARITY.unpack(packet[:20])
            if (g not in [4, 6, 8] or block_l != L or not n
                    or n != math.ceil(d/L) or first % g
                    or not 0 <= first < n or gm != min(g, n-first)):
                raise ValueError("invalid parity metadata")
            if frame_bytes is not None and frame_bytes != d:
                raise ValueError("frame length mismatch")
            frame_bytes = d
            key = (first, gm)
            if key in groups and groups[key] != packet[20:]:
                raise ValueError("conflicting parity duplicate")
            groups[key] = packet[20:]
        else:
            raise ValueError("unknown packet magic")
        if frame_id is None:
            frame_id, total = fid, n
        if fid != frame_id or n != total:
            raise ValueError("mixed frame identifiers")
    if total is None:
        return None, 0
    recovered = 0
    for (first, gm), parity in groups.items():
        missing = [i for i in range(first, first+gm) if i not in shards]
        if len(missing) == 1:
            raw = xor_chunks([parity]+[shards[i] for i in range(first, first+gm) if i in shards])
            seq = missing[0]
            length = L if seq < total-1 else frame_bytes-(total-1)*L
            shards[seq] = raw[:length]
            recovered += 1
    if len(shards) != total:
        return None, recovered
    raw = b"".join(shards[i] for i in range(total))
    if frame_bytes is not None and len(raw) != frame_bytes:
        raise ValueError("reconstruction length mismatch")
    return raw, recovered


def theory_success(n, g, p):
    if not g:
        return (1-p)**n
    # P_m = (1-p)^(gm+1)+(gm+1)*p*(1-p)^gm = (1-p)^gm*(1+gm*p).
    return math.prod((1-p)**min(g, n-i)*(1+min(g, n-i)*p) for i in range(0, n, g))


def verify_codec():
    """Every single erasure; every within-group double erasure; edge cases."""
    raw = (bytes(range(256))*196)[:50000]
    assert len(raw) == 50000
    checks = 0
    for g in [4, 6, 8]:
        encoded = encode_frame(raw, g)
        n = 37
        assert len(encoded) == n+math.ceil(n/g)
        for dropped in range(len(encoded)):
            got, recovered = decode_frame(encoded[:dropped]+encoded[dropped+1:])
            assert got == raw and recovered == int(dropped < n)
            checks += 1
        for first in range(0, n, g):
            indices = list(range(first, min(first+g, n)))+[n+first//g]
            for a, b in combinations(indices, 2):
                got, _ = decode_frame([p for i, p in enumerate(encoded) if i not in [a, b]])
                assert got is None
                checks += 1
        kept = [p for i, p in enumerate(encoded) if i not in [0, g, 36]]
        random.Random(17).shuffle(kept)
        got, recovered = decode_frame(kept)
        assert got == raw and recovered == 3
        assert decode_frame(encoded[:n])[0] == raw
        checks += 2
    for size in [1, L, L+1, 4*L+7, 8*L, 50000]:
        raw = (b"\x00\x00abc\x00"*(size//6+1))[:size]
        encoded = encode_frame(raw, 4)
        n = math.ceil(size/L)
        assert decode_frame([p for i, p in enumerate(encoded) if i != n-1])[0] == raw
        checks += 1
    for gm in range(1, 9):
        p, enumerated = .073, 0.
        for mask in product([0, 1], repeat=gm+1):
            missing = sum(mask[:gm])
            if missing == 0 or (missing == 1 and mask[-1] == 0):
                enumerated += p**sum(mask)*(1-p)**(gm+1-sum(mask))
        assert math.isclose(enumerated, theory_success(gm, gm, p), abs_tol=1e-12)
        checks += 1
    a, b = encode_frame(b"abc", 4, 1), encode_frame(b"def", 4, 2)
    try:
        decode_frame([a[0], b[-1]])
    except ValueError:
        checks += 1
    else:
        raise AssertionError("mixed frames accepted")
    return checks


def restore_original(seed, expected_jpeg):
    """Recreate Round 1's original pixels, NOT its already-lossy decoded JPEG."""
    rng = np.random.default_rng(seed)
    h, w = 384, 512
    y, x = np.mgrid[:h, :w]
    base = np.stack([40+150*x/w, 40+150*y/h, 60+100*(x+y)/(w+h)], axis=-1)
    noise = rng.standard_normal((h, w, 3))
    low, high = 0., 128.
    original = best = None
    for _ in range(28):
        amplitude = (low+high)/2
        image = np.clip(base+amplitude*noise, 0, 255).astype(np.uint8)
        ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 55])
        assert ok
        if len(encoded) <= 49996:
            low = amplitude
            original, best = image, encoded.tobytes()
        else:
            high = amplitude
    padding = 50000-len(best)
    ref = best[:2]+b"\xff\xfe"+struct.pack("!H", padding-2)+b"R"*(padding-4)+best[2:]
    assert ref == expected_jpeg, "Round 1 fixture reconstruction differs"
    return original


def calibration(original, anchor):
    rows, jpegs = [], {}
    for q in QUALITIES:
        ok, buf = cv2.imencode(".jpg", original, [cv2.IMWRITE_JPEG_QUALITY, q])
        assert ok
        jpeg = anchor if q == 55 else buf.tobytes()
        decoded = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        assert decoded is not None
        mse = float(np.mean((original.astype(np.float64)-decoded.astype(np.float64))**2))
        psnr = 10*math.log10(255**2/mse)
        n = math.ceil(len(jpeg)/L)
        wire = sum(len(p)+28 for p in encode_frame(jpeg))
        assert wire == len(jpeg)+48*n
        rows.append({"quality": q, "jpeg_bytes": len(jpeg), "N": n,
                     "source_wire_bytes": wire, "jpeg_only_mbps": len(jpeg)*8*FPS/1e6,
                     "source_wire_mbps": wire*8*FPS/1e6, "psnr_db": psnr, "mse": mse,
                     "anchor_comment_bytes": 16 if q == 55 else 0,
                     "sha256": hashlib.sha256(jpeg).hexdigest()})
        jpegs[q] = jpeg
    return rows, jpegs


def candidate_table(calibrated, jpegs):
    rows = []
    for src in calibrated:
        for g in [0, 4, 6, 8]:
            n = src["N"]
            k = math.ceil(n/g) if g else 0
            wire = src["source_wire_bytes"]+k*1428
            assert wire == sum(len(p)+28 for p in encode_frame(jpegs[src["quality"]], g))
            rows.append({"quality": src["quality"], "G": g, "N": n, "K": k,
                         "total_packets": n+k, "wire_bytes": wire,
                         "offered_wire_mbps": wire*8*FPS/1e6, "psnr_db": src["psnr_db"],
                         "budget_feasible": n+k <= BUDGET})
    return rows


def select_joint(candidates, estimated_p):
    eligible = [r for r in candidates if r["budget_feasible"]]
    return max(eligible, key=lambda r: (r["psnr_db"]*theory_success(r["N"], r["G"], estimated_p),
                                       r["psnr_db"], -r["total_packets"], -r["G"]))


def trial_suite(jpeg, g, wireless_p, congestion_p, frames, seed):
    """Actual decoder and JPEG decode on every success; independent receiver state.

    Immutable encoded packets are reused for the same still frame; recovery and
    decode are NOT cached. Separate random draws for wireless/budget erasure.
    """
    packets = encode_frame(jpeg, g)
    wireless_rng, congestion_rng = random.Random(seed), random.Random(seed+1_000_000)
    records = []
    for trial in range(frames):
        received = []
        wireless_lost = congestion_lost = received_bytes = 0
        for packet in packets:
            a = wireless_rng.random() < wireless_p
            b = congestion_rng.random() < congestion_p
            wireless_lost += a
            congestion_lost += not a and b
            if not a and not b:
                received.append(packet)
                received_bytes += len(packet)+28
        raw, recovered = decode_frame(received)
        decoded = False
        if raw is not None:
            assert raw == jpeg, "XOR recovery is not byte exact"
            decoded = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR) is not None
            assert decoded
        records.append({"trial": trial, "offered_packets": len(packets),
                        "received_packets": len(received), "wireless_lost": wireless_lost,
                        "congestion_lost": congestion_lost, "source_shards_recovered": recovered,
                        "jpeg_decoded": int(decoded), "received_wire_bytes": received_bytes})
    good = sum(r["jpeg_decoded"] for r in records)
    low, high = r1.wilson(frames-good, frames)
    stats = {"frames": frames, "good_frames": good, "bad_frames": frames-good,
             "wireless_lost_packets": sum(r["wireless_lost"] for r in records),
             "congestion_lost_packets": sum(r["congestion_lost"] for r in records),
             "decoded_frames_with_recovery": sum(r["jpeg_decoded"] and r["source_shards_recovered"]>0 for r in records),
             "reconstructed_source_shards": sum(r["source_shards_recovered"] for r in records),
             "measured_flr": 1-good/frames, "effective_fps": FPS*good/frames,
             "ci95_low": low, "ci95_high": high,
             "average_received_wire_mbps": sum(r["received_wire_bytes"] for r in records)/frames*FPS*8/1e6}
    return stats, records


def experiment_a(anchor, args):
    summary, raw = [], []
    for gi, g in enumerate(GROUPS):
        for pi, p in enumerate(LOSSES_A):
            print(f'3A: N=37 G={g or "none"}, p={p:.3f}, {args.frames} frames', flush=True)
            stats, records = trial_suite(anchor, g, p, 0, args.frames, args.seed+gi*10000+pi)
            k = math.ceil(37/g) if g else 0
            theory = 1-theory_success(37, g, p)
            summary.append({"G": g, "N": 37, "K": k, "p": p, "theory_flr": theory,
                            **stats, "absolute_error_pp": abs(stats["measured_flr"]-theory)*100})
            raw.extend({"G": g, "p": p, **r} for r in records)
    return summary, raw


def experiment_b(candidates, jpegs, args):
    summary, raw = [], []
    baseline = next(r for r in candidates if r["quality"] == 55 and r["G"] == 0)
    naive = next(r for r in candidates if r["quality"] == 55 and r["G"] == 4)
    for pi, p in enumerate(LOSSES_B):
        choices = [("baseline", baseline), ("naive_static_fec", naive),
                   ("joint_adaptation", select_joint(candidates, p))]
        for si, (name, c) in enumerate(choices):
            q, g, n, k, m = (c[key] for key in ["quality", "G", "N", "K", "total_packets"])
            pc = max(0., 1-BUDGET/m)
            pt = 1-(1-p)*(1-pc)
            stats, records = trial_suite(jpegs[q], g, p, pc, args.frames,
                                         args.seed+100000+pi*100+si*10000)
            success = theory_success(n, g, pt)
            pure = theory_success(n, g, p)
            summary.append({"strategy": name, "wireless_p": p, "estimated_p": p, **c,
                            "p_congestion": pc, "p_total": pt,
                            "packet_budget_excess_pct": max(0., m/BUDGET-1)*100,
                            "wire_slot_budget_excess_pct": max(0., c["wire_bytes"]/(BUDGET*1428)-1)*100,
                            "wire_excess_vs_50000B_baseline_pct": max(0., c["wire_bytes"]/51776-1)*100,
                            "theory_flr_with_penalty": 1-success,
                            "theory_fps_with_penalty": FPS*success,
                            "theory_fps_without_congestion_penalty": FPS*pure,
                            "theory_reward_db_times_delivery": c["psnr_db"]*success,
                            "theory_reward_without_penalty": c["psnr_db"]*pure,
                            **stats, "measured_reward_db_times_delivery": c["psnr_db"]*stats["good_frames"]/args.frames})
            raw.extend({"strategy": name, "wireless_p": p, "quality": q, "G": g, **r} for r in records)
            if name == "joint_adaptation":
                assert m <= BUDGET and pc == 0
                print(f'3B p={p:.3f}: joint Q={q}, G={g or "none"}, N+K={n}+{k}, FPS={stats["effective_fps"]:.2f}', flush=True)
    return summary, raw


def plot_figure(out, a, b):
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9,
                         "axes.spines.top": False, "axes.spines.right": False,
                         "axes.grid": True, "grid.alpha": .18})
    fig, axes = plt.subplots(1, 3, figsize=(14, 5.4), layout="constrained")
    palette = {0: "#596D80", 8: "#8B65AC", 6: "#D48423", 4: "#168C7C"}
    curve_p = np.linspace(0, .1, 300)
    for g in GROUPS:
        rows = [r for r in a if r["G"] == g]
        axes[0].plot(curve_p*100, [100*(1-theory_success(37, g, float(p))) for p in curve_p],
                     color=palette[g], label="No FEC" if not g else f'XOR G={g}, K={math.ceil(37/g)}')
        axes[0].errorbar([r["p"]*100 for r in rows], [r["measured_flr"]*100 for r in rows],
                         yerr=np.maximum(0, np.array([[r["measured_flr"]-r["ci95_low"] for r in rows],
                                                     [r["ci95_high"]-r["measured_flr"] for r in rows]])*100),
                         fmt="o", ms=3, capsize=2, color=palette[g])
    axes[0].set(xlabel="Independent wireless erasure (%)", ylabel="Frame loss rate (%)",
                title="(a) Real byte-exact XOR recovery", ylim=(-2, 102))
    axes[0].legend(loc="upper left", fontsize=8)
    axes[0].text(.04, .38, 'p=2%, theoretical FLR\nNo FEC: 52.65%\nG=4: '+f'{100*(1-theory_success(37,4,.02)):.2f}%'+
                 '\nG=6: '+f'{100*(1-theory_success(37,6,.02)):.2f}%',
                 transform=axes[0].transAxes, fontsize=9,
                 bbox={"facecolor": "white", "alpha": .9, "edgecolor": "none"})
    colors = {"baseline": "#596D80", "naive_static_fec": "#BD5439", "joint_adaptation": "#168C7C"}
    for name, label in [("baseline", "Fixed Q55, no FEC"), ("naive_static_fec", "Fixed Q55 + G4 (over budget)"),
                        ("joint_adaptation", "Joint Q + G (within budget)")]:
        rows = [r for r in b if r["strategy"] == name]
        axes[1].plot([r["wireless_p"]*100 for r in rows], [r["theory_fps_with_penalty"] for r in rows],
                     color=colors[name], label=label)
        axes[1].scatter([r["wireless_p"]*100 for r in rows], [r["effective_fps"] for r in rows],
                        color=colors[name], s=13)
    naive = [r for r in b if r["strategy"] == "naive_static_fec"]
    axes[1].plot([r["wireless_p"]*100 for r in naive], [r["theory_fps_without_congestion_penalty"] for r in naive],
                 "--", color=colors["naive_static_fec"], alpha=.55, label="G4 without budget penalty")
    axes[1].set(xlabel="Wireless erasure before budget penalty (%)", ylabel="Effective decodable FPS",
                title="(b) Joint source / channel allocation", ylim=(-.5, 21))
    axes[1].legend(fontsize=7.2, loc="center right")
    axes[1].text(.04, .06, 'Lines: theory; dots: decoded JPEG trials\nCongestion = IID budget thinning model',
                 transform=axes[1].transAxes, fontsize=8,
                 bbox={"facecolor": "white", "alpha": .9, "edgecolor": "none"})
    joint = [r for r in b if r["strategy"] == "joint_adaptation" and r["wireless_p"] in LOSSES_A]
    x = np.arange(len(joint))
    axes[2].bar(x, [r["N"] for r in joint], color="#168C7C", label="Source N(Q)")
    axes[2].bar(x, [r["K"] for r in joint], bottom=[r["N"] for r in joint], color="#D48423", label="Parity K")
    axes[2].axhline(BUDGET, color="#BD5439", ls="--", lw=1, label="37-packet/frame budget")
    for i, row in enumerate(joint):
        axes[2].text(i, row["total_packets"]+.7, f'Q{row["quality"]}', ha="center", fontsize=7)
    axes[2].set_xticks(x, [f'{r["wireless_p"]*100:g}' for r in joint])
    axes[2].set(xlabel="Estimated wireless erasure (%)", ylabel="Packets per frame",
                title="(c) Adaptive source / parity ledger", ylim=(0, 46))
    axes[2].legend(fontsize=7.5, loc="lower right")
    fig.suptitle("Round 3 | 50 kB anchor | grouped XOR-FEC + real JPEG re-encoding | 20 fps", fontsize=13)
    fig.savefig(out/"fig4_round3_fec_adaptation.png", dpi=300)
    plt.close(fig)


def make_report(s):
    lines = ["# Round 3：分组XOR-FEC与源—信道联合分配", "",
             "证据类型：字节级恢复及JPEG解码的随机擦除仿真。预算惩罚采用指定的IID稀释模型，不是实网或有限缓冲队列测量。", "",
             "## 真实源码率—失真标定", "",
             "复建Round 1相同seed、相同28次纹理强度搜索，保留512×384原始未压缩像素。生成Q55基准JPEG逐字节匹配Round 1的50,000 B文件。PSNR相对原始像素计算，不使用已压缩JPEG作为参考。",
             "Q55为额外基准档，保留16 B合法COM段；其他指定档位不填充字节数。这是丰富噪声纹理，PSNR较低，不代表自然摄影的主观画质。", "",
             "| Q | JPEG B | N | 无FEC线上B/帧 | 线上Mbps@20fps | PSNR dB |",
             "|---:|---:|---:|---:|---:|---:|"]
    for r in s["source_calibration"]:
        lines.append(f'| {r["quality"]} | {r["jpeg_bytes"]} | {r["N"]} | {r["source_wire_bytes"]} | {r["source_wire_mbps"]:.5f} | {r["psnr_db"]:.5f} |')
    lines += ["", "## 可从报文本身恢复的XOR-FEC", "",
              "源包复用protocol.fragment(...,max_datagram=1400)，20 B应用头、最多1,380 B源数据。校验包用XF magic和独立20 B实验头：magic(2)、frame_id(4)、N(2)、组首序号(2)、实际组长(2)、L(2)、原帧长度(4)、G(2)。",
              "校验载荷恒为1,380 B，短源片右补零；含UDP/IPv4后为1,428 B。接收器仅凭收到的VR/XF字节恢复；缺失尾片按元数据长度截断。生产接收器未修改，XF是实验协议扩展。",
              "XOR用Python内置整数转换、按位异或与定长bytes实现，无外部FEC扩展。同一静态图像的编码包可复用，但每帧重置接收器；实际执行异或恢复、JPEG逐字节核验和成功帧OpenCV解码，未缓存恢复/解码结果。",
              "此方案修复擦除，不修复任意比特翻转；未模拟链路重排时限或接收超时。", "",
              r"$$P_m=(1-p)^{g_m+1}+(g_m+1)p(1-p)^{g_m}=(1-p)^{g_m}(1+g_mp),$$",
              r"$$P_{FLR}=1-\prod_m P_m.$$",
              "成功事件包括源片全到（校验可丢），或恰好一片源数据丢失且校验到达。同组两片及以上总擦除无法恢复；不同组各丢一片可恢复。", "",
              "## 3A：固定N=37的理论与真实恢复实验", "",
              f'每配置/梯度{s["frames_per_point"]}帧。表内理论FLR / 实测FLR；图含95% Wilson置信区间。', "",
              "| p | 无FEC | G=8,K=5 | G=6,K=7 | G=4,K=10 |",
              "|---:|---:|---:|---:|---:|"]
    for p in LOSSES_A:
        selected = [next(r for r in s["experiment_3a"] if r["p"] == p and r["G"] == g) for g in GROUPS]
        lines.append(f'| {p:.1%} | '+" | ".join(f'{r["theory_flr"]:.2%} / {r["measured_flr"]:.2%}' for r in selected)+" |")
    lines += ["", "## 3B：预算、自适应目标和带宽账本", "",
              "37个满长包槽对应37×1,428×8×20=8.45376 Mbps；原50,000 B帧因短尾片实际为8.28416 Mbps。不可把两种口径当成同一码率。",
              "所有线上码率包括源/校验20 B头及UDP/IPv4：无FEC为(D+48N)*8F；加校验为(D+48N+1428K)*8F。包数预算是一种保守准入规则，不是精确逐帧字节整形器。", "",
              r"$$p_c=\max(0,1-37/(N+K)),\quad p_t=1-(1-p_w)(1-p_c).$$",
              "独立抽取无线擦除和预算擦除，仅两者均保留时交付。该模型只在期望上把47包稀释到37包，不保证每帧最多37包，不等同于真实Tail-Drop或相关突发丢包。",
              "静态FEC的47包相对包数预算超额27.027%；实际线上10.56896 Mbps，加控制0.736 Mbps后为11.30496 Mbps。CSV分别列出包槽、实际字节和原帧基线三种超额口径。",
              "自适应遍历标定Q和G∈{无FEC,4,6,8}，仅允许N+K≤37，最大化PSNR(Q)×理论成功率。使用理想p_hat=p，未实现反馈估计器或误估鲁棒性。",
              "坏帧计零的PSNR×交付率是指定的效用评分（dB加权得分），不等于对视频整体MSE计算的标准PSNR；未模拟冻结上一帧的时域失真。",
              "另列去掉拥塞惩罚的理论FPS/评分，区分FEC恢复收益与预算模型代价。", "",
              "| 无线p | 策略 | Q | G | N+K | 线上Mbps | 无惩罚理论FPS | 含惩罚实测FPS | 有效画质评分 |",
              "|---:|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in s["experiment_3b"]:
        if r["wireless_p"] in [0, .01, .02, .05, .1]:
            lines.append(f'| {r["wireless_p"]:.0%} | {r["strategy"]} | {r["quality"]} | {r["G"] or "无"} | {r["N"]}+{r["K"]} | {r["offered_wire_mbps"]:.5f} | {r["theory_fps_without_congestion_penalty"]:.3f} | {r["effective_fps"]:.3f} | {r["measured_reward_db_times_delivery"]:.4f} |')
    lines += ["", "## 自适应轨迹", "",
              "| p | Q* | G* | N | K | N+K | 理论效用 | 实测FPS |",
              "|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in s["experiment_3b"]:
        if r["strategy"] == "joint_adaptation":
            lines.append(f'| {r["wireless_p"]:.1%} | {r["quality"]} | {r["G"] or "无"} | {r["N"]} | {r["K"]} | {r["total_packets"]} | {r["theory_reward_db_times_delivery"]:.4f} | {r["effective_fps"]:.3f} |')
    lines += ["", "## 验证与适用范围", "",
              f'编解码穷举/边界检查{s["codec_selfchecks"]}项通过：每个源/校验包单擦除、同组两擦除失败、跨组多擦除、短尾片、乱序、全校验丢失、零字节、混帧拒绝。组概率独立枚举所有擦除模式对标。',
              "标定限于一张合成原图；最优性限于离散Q/G候选集、理想丢包估计及独立擦除模型。粗档位可能留下包槽，未伪造“正好用满37包”的最优解。",
              "有限样本不会与理论完美重合。未测编码CPU延迟、恢复等待或Pacing联合时延；Effective FPS定义为20×成功率。", "",
              "## 复现", "", "~~~powershell", "python experiments/round3_fec_adaptation_eval.py", "~~~", "",
              "产物：round3_summary.json、round3_results.md、round3_source_calibration.csv、round3_candidates.csv、round3_3a_summary.csv、round3_3a_per_frame.csv、round3_3b_summary.csv、round3_3b_per_frame.csv、round3_source_original.png、round3_jpeg_samples/、fig4_round3_fec_adaptation.png。"]
    return "\n".join(lines)+"\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output", type=Path, default=HERE)
    ap.add_argument("--frames", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=20261111)
    args = ap.parse_args()
    if args.frames <= 0:
        ap.error("frames must be positive")
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    previous = json.loads((HERE/"round1_summary.json").read_text(encoding="utf-8"))
    anchor = (HERE/"round1_sample_50000B.jpg").read_bytes()
    assert hashlib.sha256(anchor).hexdigest() == previous["fixture"]["sha256"]
    checks = verify_codec()
    original = restore_original(previous["seed"], anchor)
    assert cv2.imwrite(str(out/"round3_source_original.png"), original)
    calibrated, jpegs = calibration(original, anchor)
    samples = out/"round3_jpeg_samples"
    samples.mkdir(exist_ok=True)
    for q, jpeg in jpegs.items():
        (samples/f"quality_{q}.jpg").write_bytes(jpeg)
    candidates = candidate_table(calibrated, jpegs)
    print("SOURCE CALIBRATION\n"+json.dumps(calibrated, indent=2), flush=True)
    print(f"Codec exhaustive/boundary checks: {checks} PASS", flush=True)
    a, raw_a = experiment_a(anchor, args)
    b, raw_b = experiment_b(candidates, jpegs, args)
    summary = {"seed": args.seed, "frames_per_point": args.frames,
               "evidence": "byte-exact XOR-FEC and JPEG decode under simulated independent erasures",
               "codec_selfchecks": checks,
               "parameters": {"source_shape": list(original.shape), "payload_L": L, "fps": FPS,
                              "packet_budget": BUDGET, "parity_header_format": PARITY.format,
                              "parity_header_bytes": PARITY.size, "parity_ipv4_bytes": 1428,
                              "reference_jpeg_bytes": 50000, "reference_N": 37,
                              "full_slot_budget_mbps": BUDGET*1428*FPS*8/1e6,
                              "reference_source_wire_mbps": 51776*FPS*8/1e6,
                              "congestion_model": "independent erasure stages; pc=max(0,1-37/M)",
                              "quality_objective": "PSNR_dB * decoded fraction; bad frame scores zero",
                              "loss_estimator": "ideal p_hat = true wireless p"},
               "source_pixels_sha256": hashlib.sha256(original.tobytes()).hexdigest(),
               "round1_fixture_sha256": hashlib.sha256(anchor).hexdigest(),
               "source_sha256": {f: hashlib.sha256((HERE.parent/f).read_bytes()).hexdigest()
                                 for f in previous["source_sha256"]},
               "runtime": {"python": sys.version.split()[0], "opencv": cv2.__version__, "numpy": np.__version__},
               "source_calibration": calibrated, "candidates": candidates,
               "experiment_3a": a, "experiment_3b": b}
    for filename, rows in [("round3_source_calibration.csv", calibrated), ("round3_candidates.csv", candidates),
                           ("round3_3a_summary.csv", a), ("round3_3a_per_frame.csv", raw_a),
                           ("round3_3b_summary.csv", b), ("round3_3b_per_frame.csv", raw_b)]:
        r1.write_csv(out/filename, rows)
    (out/"round3_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False)+"\n", encoding="utf-8")
    plot_figure(out, a, b)
    report = make_report(summary)
    (out/"round3_results.md").write_text(report, encoding="utf-8")
    print("\n"+report)
    print("JSON SUMMARY\n"+json.dumps({"parameters": summary["parameters"], "codec_selfchecks": checks,
                                        "3a_p2": [r for r in a if r["p"] == .02],
                                        "3b_p2": [r for r in b if r["wireless_p"] == .02]}, indent=2))


if __name__ == "__main__":
    main()
