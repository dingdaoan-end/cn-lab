"""
display_main.py — 接收端（模拟眼镜显示屏 + 全模块协同接收端）

直连模式: UDP 图传窗口实时显示第一视角；AI 结果字幕叠加在画面上。按 q 退出。
中继模式: 注册到公网中继服务器加入房间，远程观看任意网络下眼镜端的第一视角。

已集成能力：
  - 成员 3：接收并解析同链路的 64 B 高优 GT 遥测控制包（含心率与时延监控）
  - 成员 4：同时接收旧 VR 头与 XF 校验包，按组 XOR 恢复单片擦除，按 frame_bytes 裁剪与超时回收
  - 成员 5：滑动窗口 + EWMA 在线丢包估计器，周期回传 20 B FB 反馈包驱动发送端联合自适应
  - 成员 6：传输层 ChaCha20-Poly1305 / XOR-CTR 自动解密 + HUD 敏感信息隐私脱敏开关
"""

from __future__ import annotations

import argparse
import json
import socket
import threading
import time

import cv2
import numpy as np

import adaptive
import config
import protocol
import qos
import security

FRAME_TIMEOUT = protocol.DEFAULT_FRAME_TIMEOUT

latest_result = ["AI 待命：在眼镜端按 v 或输入问题"]
result_lock = threading.Lock()

DIRECT_STREAM_PORT = config.STREAM_PORT
DIRECT_RESULT_PORT = config.RESULT_PORT


def push_result(text):
    with result_lock:
        latest_result.insert(0, "[AI] " + text)
        del latest_result[3:]


def overlay(img, hud, hr_text="", privacy_mask: security.HudPrivacyMask | None = None):
    if privacy_mask is not None and privacy_mask.enabled:
        img = privacy_mask.mask_frame(img)
    with result_lock:
        lines = list(latest_result)
    y = img.shape[0] - 12 - 26 * (len(lines) - 1)
    for i, line in enumerate(lines):
        y_i = y + i * 26
        cv2.putText(img, line[:60], (10, y_i),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 3)
        cv2.putText(img, line[:60], (10, y_i),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (90, 255, 90), 1)
    cv2.putText(img, hud, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                (0, 0, 0), 3)
    cv2.putText(img, hud, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                (255, 255, 255), 1)
    if hr_text:
        cv2.putText(img, hr_text, (10, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                    (0, 0, 0), 3)
        cv2.putText(img, hr_text, (10, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                    (80, 220, 255), 1)
    return img


class Stats:
    def __init__(self):
        self.n = 0
        self.t0 = time.time()
        self.delay = 0.0
        self.gt_pkts = 0
        self.latest_bpm = None
        self.feedback_sent = 0

    def add(self, latency_ms):
        self.n += 1
        self.delay += latency_ms

    def hud(self):
        el = time.time() - self.t0
        fps = self.n / el if el else 0
        return "fps %.1f | latency %d ms" % (fps, self.delay / max(self.n, 1))


def handle_frame_bytes(data, ts_ms, stats, privacy_mask=None):
    """解码一帧 JPEG 并叠加字幕/HUD，返回图像或 None。"""
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return None
    stats.add(int(time.time() * 1000) - ts_ms)
    hr_text = (
        privacy_mask.format_hr(stats.latest_bpm)
        if privacy_mask is not None
        else (f"HR: {stats.latest_bpm} bpm" if stats.latest_bpm is not None else "")
    )
    return overlay(img, stats.hud(), hr_text=hr_text, privacy_mask=privacy_mask)


def ingest_video_datagram(
    assembler,
    datagram,
    stats,
    window_name,
    *,
    cipher: security.PacketCipher | None = None,
    estimator: adaptive.SlidingEwmaLossEstimator | None = None,
    privacy_mask: security.HudPrivacyMask | None = None,
    headless: bool = False,
):
    """Decrypt if needed, route GT telemetry or VR/XF video shards, and decode frame."""
    if cipher is not None and cipher.enabled:
        plain = cipher.decrypt(datagram)
        if plain is None:
            return None
        datagram = plain

    kind = protocol.header_kind(datagram)
    if kind == "gt":
        gt = protocol.parse_gt_packet(datagram)
        if gt is not None:
            stats.gt_pkts += 1
            stats.latest_bpm = gt["bpm"]
        return None

    if estimator is not None:
        if kind == "vr":
            parsed = protocol.parse_header(datagram)
            if parsed is not None:
                fid, total, seq, _, _ = parsed
                estimator.observe_packet(fid, "vr", seq, total)
        elif kind == "xf":
            parsed = protocol.parse_xf_header(datagram)
            if parsed is not None:
                estimator.observe_packet(
                    parsed["frame_id"],
                    "xf",
                    parsed["group_first"],
                    parsed["total"],
                    group_size=parsed["group_size"],
                )

    finished = assembler.push(datagram)
    assembler.expire()
    if finished is None:
        return None
    _, data, ts_ms = finished
    img = handle_frame_bytes(data, ts_ms, stats, privacy_mask=privacy_mask)
    if img is not None and not headless:
        cv2.imshow(window_name, img)
    return img


def run_direct(
    stop_event,
    *,
    cipher: security.PacketCipher | None = None,
    enable_feedback: bool = False,
    privacy_mask: security.HudPrivacyMask | None = None,
    headless: bool = False,
    duration_s: float = 0.0,
):
    """直连模式：两个端口分别收图传与字幕。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("", DIRECT_STREAM_PORT))
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
    sock.settimeout(0.05)

    rsock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rsock.bind(("", DIRECT_RESULT_PORT))
    rsock.settimeout(0.2)

    def result_listener():
        while not stop_event.is_set():
            try:
                data, _ = rsock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                msg = json.loads(data.decode("utf-8"))
            except Exception:
                continue
            if msg.get("type") == "ai_result":
                push_result(msg.get("text", ""))

    threading.Thread(target=result_listener, daemon=True).start()

    assembler = protocol.FrameAssembler(timeout=FRAME_TIMEOUT)
    estimator = adaptive.SlidingEwmaLossEstimator() if enable_feedback else None
    stats = Stats()
    last_sender = None
    window = "AI Glasses Display (q to quit)"
    t_end = (time.perf_counter() + duration_s) if duration_s > 0 else 0.0
    print("接收端[直连] 已启动（图传 %d / 字幕 %d）"
          % (DIRECT_STREAM_PORT, DIRECT_RESULT_PORT))

    while not stop_event.is_set():
        if t_end and time.perf_counter() >= t_end:
            stop_event.set()
            break
        try:
            datagram, addr = sock.recvfrom(protocol.MAX_DATAGRAM)
        except socket.timeout:
            assembler.expire()
            if not headless and (cv2.waitKey(1) & 0xFF == ord("q")):
                stop_event.set()
            continue
        prev_gt = stats.gt_pkts
        ingest_video_datagram(
            assembler,
            datagram,
            stats,
            window,
            cipher=cipher,
            estimator=estimator,
            privacy_mask=privacy_mask,
            headless=headless,
        )
        # Only track video sender address for reverse FB so separate GT socket doesn't hijack feedback
        if stats.gt_pkts == prev_gt:
            last_sender = addr
        if estimator is not None and last_sender is not None:
            fb_pkt = estimator.compute_update()
            if fb_pkt is not None:
                qos.set_socket_dscp(sock, qos.DSCP_EF)
                sock.sendto(fb_pkt, last_sender)
                stats.feedback_sent += 1
        if not headless and (cv2.waitKey(1) & 0xFF == ord("q")):
            stop_event.set()
    sock.close()
    rsock.close()
    return stats


def run_relay(
    relay_addr,
    room,
    name,
    stop_event,
    *,
    cipher: security.PacketCipher | None = None,
    enable_feedback: bool = False,
    privacy_mask: security.HudPrivacyMask | None = None,
    headless: bool = False,
    heartbeat_interval: float = 8.0,
    duration_s: float = 0.0,
):
    """中继模式：注册 viewer，单 socket 接收帧/遥测/字幕并回传 FB 反馈。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
    sock.bind(("0.0.0.0", 0))
    reg = json.dumps({"room": room, "role": "viewer", "name": name},
                     ensure_ascii=False).encode("utf-8")
    for i in range(3):
        sock.sendto(b"REG|" + reg, relay_addr)
        sock.settimeout(2)
        try:
            data, _ = sock.recvfrom(65535)
        except socket.timeout:
            print("[中继] 第 %d 次注册无响应 ..." % (i + 1))
            continue
        if data.startswith(b"ACK|"):
            ack = json.loads(data[4:].decode("utf-8"))
            print("[中继] 注册成功 房间=%s 发送端=%d 观看端=%d"
                  % (ack.get("room"), ack.get("senders"), ack.get("viewers")))
            break
    else:
        raise SystemExit("无法连接中继服务器 %s" % (relay_addr,))
    sock.settimeout(0.05)

    def heartbeat():
        while not stop_event.is_set():
            stop_event.wait(heartbeat_interval)
            if stop_event.is_set():
                break
            try:
                sock.sendto(b"HBT|", relay_addr)
            except OSError:
                break

    threading.Thread(target=heartbeat, daemon=True).start()

    assembler = protocol.FrameAssembler(timeout=FRAME_TIMEOUT)
    estimator = adaptive.SlidingEwmaLossEstimator() if enable_feedback else None
    stats = Stats()
    window = "AI Glasses Display - room %s (q to quit)" % room
    t_end = (time.perf_counter() + duration_s) if duration_s > 0 else 0.0
    print("接收端[中继] 已加入房间 %s" % room)

    while not stop_event.is_set():
        if t_end and time.perf_counter() >= t_end:
            stop_event.set()
            break
        try:
            data, _ = sock.recvfrom(protocol.MAX_DATAGRAM)
        except socket.timeout:
            assembler.expire()
            if not headless and (cv2.waitKey(1) & 0xFF == ord("q")):
                stop_event.set()
            continue
        if data.startswith(b"NACK|EXPIRED"):
            sock.sendto(b"REG|" + reg, relay_addr)
            continue
        if data.startswith((b"REG|", b"HBT|", b"ACK|")):
            continue
        try:
            msg = json.loads(data.decode("utf-8"))
            if isinstance(msg, dict) and msg.get("type") == "ai_result":
                push_result(msg.get("text", ""))
                continue
        except Exception:
            pass
        ingest_video_datagram(
            assembler,
            data,
            stats,
            window,
            cipher=cipher,
            estimator=estimator,
            privacy_mask=privacy_mask,
            headless=headless,
        )
        if estimator is not None:
            fb_pkt = estimator.compute_update()
            if fb_pkt is not None:
                qos.set_socket_dscp(sock, qos.DSCP_EF)
                sock.sendto(fb_pkt, relay_addr)
                stats.feedback_sent += 1
        if not headless and (cv2.waitKey(1) & 0xFF == ord("q")):
            stop_event.set()
    sock.close()
    return stats


def main():
    ap = argparse.ArgumentParser(description="AI 眼镜接收端（端边云全功能版）")
    ap.add_argument("--relay", default="",
                    help="中继服务器 IP:端口（跨互联网模式，留空=本机直连）")
    ap.add_argument("--room", default="glasses-demo", help="房间号")
    ap.add_argument("--name", default="viewer", help="本端名称")
    ap.add_argument("--adaptive-feedback", action="store_true",
                    help="成员 5：启用 EWMA 丢包估计与反向 FB 反馈")
    ap.add_argument("--encrypt", choices=["none", "chacha20", "xor"], default="none",
                    help="成员 6：启用传输层流加密解密")
    ap.add_argument("--psk", default="aiglass-demo-psk", help="预共享密钥")
    ap.add_argument("--privacy-mask", action="store_true",
                    help="成员 6：启用 HUD 心率脱敏与画面隐私模糊开关")
    ap.add_argument("--heartbeat", type=float, default=8.0)
    ap.add_argument("--headless", action="store_true", help="无 GUI 窗口模式")
    ap.add_argument("--duration", type=float, default=0.0, help="运行时长（秒，0=不限）")
    args = ap.parse_args()

    cipher = security.PacketCipher(mode=args.encrypt, psk=args.psk)
    privacy_mask = security.HudPrivacyMask(enabled=args.privacy_mask)
    stop_event = threading.Event()
    if args.relay:
        host, _, port = args.relay.rpartition(":")
        relay_addr = (host, int(port or 9600))
        run_relay(
            relay_addr,
            args.room,
            args.name,
            stop_event,
            cipher=cipher,
            enable_feedback=args.adaptive_feedback,
            privacy_mask=privacy_mask,
            headless=args.headless,
            heartbeat_interval=args.heartbeat,
            duration_s=args.duration,
        )
    else:
        run_direct(
            stop_event,
            cipher=cipher,
            enable_feedback=args.adaptive_feedback,
            privacy_mask=privacy_mask,
            headless=args.headless,
            duration_s=args.duration,
        )
    if not args.headless:
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
