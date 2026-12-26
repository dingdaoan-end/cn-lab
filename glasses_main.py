"""
glasses_main.py — 眼镜端主程序（端边云协同全功能集成版）

保留原始直连/中继/摄像头/屏幕/AI 问答兼容入口，并正式集成六人协作模块：
  - 成员 2：帧内步进发包器（--pacer-alpha，基于 time.perf_counter()）
  - 成员 3：IP DSCP/TOS 标记与高优 GTP 遥测复用流（--dscp, --telemetry-hz）
  - 成员 4：20 B XF 分组 XOR-FEC 与帧内交织（--fec-g, --interleave）
  - 成员 5：接收端 EWMA 反向反馈（FB）驱动的源—信道联合自适应闭环（--adaptive）
  - 成员 6：传输层 ChaCha20-Poly1305 / XOR-CTR 流加密（--encrypt, --psk）与云端熔断退避

直连模式（同一局域网/本机）:
    python3 glasses_main.py
远程全功能模式（经公网中继）:
    python3 glasses_main.py --relay 10.10.2.2:9600 --room demo --fps 20 \\
        --pacer-alpha 0.92 --dscp --adaptive --encrypt chacha20
"""

from __future__ import annotations

import argparse
import json
import math
import socket
import threading
import time

import cv2
import numpy as np

import adaptive
import brain_api
import config
import pacer
import protocol
import qos
import security

CAM_INDEX = 0
CAMERA_FALLBACK = False  # 摄像头不可用而切换屏幕捕获时置 True

# 图传线程持续更新的最新一帧；按键抓拍直接取它，避免二次打开摄像头
_latest = {"frame": None}
_latest_lock = threading.Lock()


def _store_latest(frame):
    with _latest_lock:
        _latest["frame"] = frame.copy()


def get_latest_frame():
    with _latest_lock:
        f = _latest["frame"]
        return f.copy() if f is not None else None


def make_synthetic_frame(frame_id: int, width: int = 512, height: int = 384) -> np.ndarray:
    """Deterministic textured test frame for headless/server runs without a camera."""
    rng = np.random.default_rng(20261111 + (frame_id % 16))
    img = rng.integers(30, 225, size=(height, width, 3), dtype=np.uint8)
    x = int((frame_id * 17) % max(1, width - 120))
    cv2.rectangle(img, (x, 40), (x + 110, 140), (40, 220, 90), -1)
    cv2.putText(
        img,
        f"AIGlass F#{frame_id:04d}",
        (16, height - 24),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.7,
        (255, 255, 255),
        2,
    )
    return img


def open_camera(index=CAM_INDEX):
    """多个索引 x 多种后端逐一尝试，必须读到首帧才算成功。"""
    candidates = []
    for idx in [index, 0, 1, 2]:
        if idx not in [c[0] for c in candidates]:
            candidates.append((idx, "DSHOW", cv2.CAP_DSHOW))
            candidates.append((idx, "MSMF", cv2.CAP_MSMF))
            candidates.append((idx, "AUTO", None))
    for idx, name, backend in candidates:
        cap = (cv2.VideoCapture(idx) if backend is None
               else cv2.VideoCapture(idx, backend))
        if not cap.isOpened():
            cap.release()
            continue
        for _ in range(5):
            ok, frame = cap.read()
            if ok and frame is not None:
                print("[摄像头] 已通过 %s 后端打开 (index=%d)" % (name, idx))
                return cap
            time.sleep(0.1)
        cap.release()
    return None


def make_link(relay_addr, room, name, stop_event, heartbeat_interval=8.0,
              dscp_tos=None, local_port=0):
    """建立网络链路。

    直连模式: 返回 (sock, stream目的地址, result目的地址)
    中继模式: 单一 socket 先注册 sender 角色, 再周期心跳（支持掉线自动重注册）;
              图传、遥测、字幕与反向反馈共用同一端口映射。
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * 1024 * 1024)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
    if dscp_tos is not None:
        qos.set_socket_dscp(sock, dscp_tos)
    sock.bind(("0.0.0.0", local_port))
    if relay_addr is None:
        return sock, (config.PC_IP, config.STREAM_PORT), \
               (config.PC_IP, config.RESULT_PORT)

    reg = json.dumps({"room": room, "role": "sender", "name": name},
                     ensure_ascii=False).encode("utf-8")
    for i in range(3):
        try:
            sock.sendto(b"REG|" + reg, relay_addr)
            sock.settimeout(2)
            data, _ = sock.recvfrom(65535)
            if data.startswith(b"ACK|"):
                ack = json.loads(data[4:].decode("utf-8"))
                print("[中继] 注册成功 房间=%s 发送端=%d 观看端=%d"
                      % (ack.get("room"), ack.get("senders"),
                         ack.get("viewers")))
                break
        except socket.timeout:
            print("[中继] 第 %d 次注册无响应 ..." % (i + 1))
    else:
        raise SystemExit("无法连接中继服务器 %s（检查IP端口/防火墙/安全组）"
                         % (relay_addr,))
    sock.settimeout(None)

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
    return sock, relay_addr, relay_addr


def _feedback_listener(sock, controller, relay_addr, room, name, stop_event):
    """Listen for reverse FB loss-estimation packets and relay NACK re-registration."""
    sock.settimeout(0.1)
    reg_pkt = b"REG|" + json.dumps(
        {"room": room, "role": "sender", "name": name}, ensure_ascii=False
    ).encode("utf-8")
    while not stop_event.is_set():
        try:
            data, _ = sock.recvfrom(4096)
        except socket.timeout:
            continue
        except OSError:
            break
        if data.startswith(b"NACK|EXPIRED") and relay_addr is not None:
            try:
                sock.sendto(reg_pkt, relay_addr)
            except OSError:
                pass
            continue
        fb = adaptive.unpack_feedback(data)
        if fb is not None and controller is not None:
            controller.on_feedback(fb["ewma_loss"])


def _telemetry_thread(stream_dest, stop_event, hz, cipher, enable_dscp,
                      relay_addr=None, room="glasses-demo", name="glasses-gt",
                      heartbeat_interval=8.0):
    """Multiplex high-priority 64 B GT telemetry packets onto the same uplink bottleneck."""
    if hz <= 0:
        return
    tsock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if enable_dscp:
        qos.set_socket_dscp(tsock, qos.DSCP_EF)
    tsock.bind(("0.0.0.0", 0))
    if relay_addr is not None:
        reg = b"REG|" + json.dumps(
            {"room": room, "role": "sender", "name": f"{name}-gt"},
            ensure_ascii=False,
        ).encode("utf-8")
        tsock.settimeout(1.0)
        for _ in range(3):
            try:
                tsock.sendto(reg, relay_addr)
                d, _ = tsock.recvfrom(4096)
                if d.startswith(b"ACK|"):
                    break
            except socket.timeout:
                continue
        tsock.settimeout(None)

    seq = 0
    period = 1.0 / hz
    t_next = time.perf_counter()
    last_hbt = t_next
    while not stop_event.is_set():
        now = time.perf_counter()
        if relay_addr is not None and (now - last_hbt) >= heartbeat_interval:
            try:
                tsock.sendto(b"HBT|", relay_addr)
            except OSError:
                break
            last_hbt = now
        bpm = int(78 + 25 * math.sin(seq * 0.05))
        pkt = protocol.make_gt_packet(seq=seq, bpm=bpm, flags=0x2 if bpm > 100 else 0)
        if cipher is not None and cipher.enabled:
            pkt = cipher.encrypt(pkt)
        try:
            tsock.sendto(pkt, stream_dest)
        except OSError:
            break
        seq += 1
        t_next += period
        rem = t_next - time.perf_counter()
        if rem > 0:
            time.sleep(rem)
    tsock.close()


def capture_thread(
    source,
    stop_event,
    sock,
    stream_dest,
    fec_g=0,
    interleave=False,
    fps=None,
    max_datagram=None,
    pacer_alpha=0.0,
    controller: adaptive.JointSourceChannelController | None = None,
    cipher: security.PacketCipher | None = None,
    max_frames: int = 0,
):
    """后台图传线程：捕获 -> 压缩 -> 编码/加密 -> 步进/突发 UDP 发送。"""
    global CAMERA_FALLBACK
    cap = None
    grab_screen = source == "screen"
    use_synthetic = source == "synthetic"
    if not grab_screen and not use_synthetic:
        cap = open_camera()
        if cap is None:
            print("[警告] 摄像头不可用（被占用或未授权），自动切换为合成画面")
            use_synthetic = True
            CAMERA_FALLBACK = True

    eff_fps = float(fps if fps is not None else config.FPS)
    period = 1.0 / eff_fps
    pkt_pacer = pacer.PacketPacer(alpha=pacer_alpha, fps=eff_fps) if pacer_alpha > 0.0 else None
    frame_id = 0
    fail_count = 0

    have_mss = False
    sct = mon = None
    if grab_screen:
        try:
            import mss
            sct = mss.mss()
            mon = sct.monitors[1]
            have_mss = True
        except ImportError:
            have_mss = False

    while not stop_event.is_set():
        if max_frames > 0 and frame_id >= max_frames:
            stop_event.set()
            break
        t0 = time.perf_counter()
        if use_synthetic:
            frame = make_synthetic_frame(frame_id)
        elif grab_screen:
            if have_mss:
                shot = sct.grab(mon)
                frame = cv2.cvtColor(np.asarray(shot), cv2.COLOR_BGRA2BGR)
            else:
                from PIL import ImageGrab
                frame = cv2.cvtColor(np.asarray(
                    ImageGrab.grab()), cv2.COLOR_RGB2BGR)
        else:
            ok, frame = cap.read()
            if not ok:
                fail_count += 1
                if fail_count >= 100:
                    cap.release()
                    use_synthetic = True
                    CAMERA_FALLBACK = True
                else:
                    time.sleep(0.05)
                    continue
            else:
                fail_count = 0

        if not use_synthetic and config.CAPTURE_SCALE != 1.0:
            frame = cv2.resize(frame, None, fx=config.CAPTURE_SCALE,
                               fy=config.CAPTURE_SCALE,
                               interpolation=cv2.INTER_AREA)

        if controller is not None:
            op = controller.current
            quality = op.quality
            cur_g = op.group_size
            cur_interleave = op.interleave
        else:
            quality = config.JPEG_QUALITY
            cur_g = fec_g
            cur_interleave = interleave

        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
        if ok:
            jpeg_bytes = buf.tobytes()
            if controller is not None:
                controller.update_live_frame_size(quality, len(jpeg_bytes))
            _store_latest(frame)

            eff_max_dgram = max_datagram
            if cipher is not None and cipher.enabled:
                outer = eff_max_dgram or protocol.FEC_MAX_DATAGRAM
                eff_max_dgram = cipher.inner_max_datagram(outer)
            elif controller is not None and eff_max_dgram is None:
                eff_max_dgram = protocol.FEC_MAX_DATAGRAM

            datagrams = protocol.encode_frame(
                frame_id,
                jpeg_bytes,
                int(time.time() * 1000),
                group_size=cur_g,
                interleave=cur_interleave,
                max_datagram=eff_max_dgram,
            )
            if cipher is not None and cipher.enabled:
                datagrams = [cipher.encrypt(d) for d in datagrams]

            if pkt_pacer is not None:
                pkt_pacer.send_frame(sock, datagrams, stream_dest, frame_start=t0)
            else:
                for d in datagrams:
                    sock.sendto(d, stream_dest)
            frame_id += 1

        dt = time.perf_counter() - t0
        if dt < period:
            time.sleep(period - dt)
    if cap is not None:
        cap.release()


def send_result_text(sock, result_dest, text):
    """把 AI 结果以 JSON 数据报发给显示端（或经中继转发），用作画面字幕。"""
    sock.sendto(json.dumps({"type": "ai_result", "text": text},
                           ensure_ascii=False).encode("utf-8"), result_dest)


def capture_one_frame(source):
    """抓拍一帧（BGR）：摄像头模式直接取图传线程缓存的最新帧。"""
    from_stream_cache = source != "screen" and not CAMERA_FALLBACK
    if from_stream_cache or source == "synthetic":
        frame = get_latest_frame()
        if frame is not None:
            return frame
        if source == "synthetic":
            return make_synthetic_frame(0)
        return None
    from PIL import ImageGrab
    frame = cv2.cvtColor(np.asarray(ImageGrab.grab()), cv2.COLOR_RGB2BGR)
    if config.CAPTURE_SCALE != 1.0:
        frame = cv2.resize(frame, None, fx=config.CAPTURE_SCALE,
                           fy=config.CAPTURE_SCALE)
    return frame


def main():
    ap = argparse.ArgumentParser(description="AI 眼镜端（端边云弱网协同全功能版）")
    ap.add_argument("--source", choices=["camera", "screen", "synthetic"],
                    default="camera", help="画面来源")
    ap.add_argument("--relay", default="",
                    help="中继服务器 IP:端口（跨互联网模式，留空=本机直连）")
    ap.add_argument("--room", default="glasses-demo", help="房间号")
    ap.add_argument("--name", default="glasses", help="本端名称")
    ap.add_argument("--cam-index", type=int, default=0,
                    help="摄像头编号（不确定先跑 check_camera.py）")
    ap.add_argument("--fps", type=float, default=config.FPS, help="目标发送帧率")
    ap.add_argument("--max-datagram", type=int, default=0,
                    help="显式 UDP 数据报上限（0=遵循默认策略）")
    ap.add_argument("--pacer-alpha", type=float, default=0.0,
                    help="成员 2：帧内步进占空比 alpha（0=关闭/突发，推荐 0.85~0.92）")
    ap.add_argument("--dscp", action="store_true",
                    help="成员 3：开启 IP DSCP/TOS 优先级标记")
    ap.add_argument("--telemetry-hz", type=float, default=0.0,
                    help="成员 3：复用链路的高优 GTP 遥测注入频率（Hz，0=关闭）")
    ap.add_argument("--fec-g", type=int, default=0, choices=[0, 4, 6, 8],
                    help="成员 4：分组 XOR 的 G（每组最多数据片数）；0=关闭")
    ap.add_argument("--interleave", action="store_true",
                    help="成员 4：开启帧内按组 round-robin 交织发送")
    ap.add_argument("--adaptive", action="store_true",
                    help="成员 5：开启基于反向 EWMA 反馈的源—信道联合自适应")
    ap.add_argument("--encrypt", choices=["none", "chacha20", "xor"], default="none",
                    help="成员 6：开启传输层流加密")
    ap.add_argument("--psk", default="aiglass-demo-psk", help="传输加密预共享密钥")
    ap.add_argument("--heartbeat", type=float, default=8.0, help="中继心跳周期（秒）")
    ap.add_argument("--max-frames", type=int, default=0, help="最多发送帧数（0=不限）")
    ap.add_argument("--headless", action="store_true", help="无交互输入运行直到退出")
    args = ap.parse_args()
    if args.interleave and not args.fec_g and not args.adaptive:
        raise SystemExit("--interleave 需要同时指定 --fec-g 4/6/8 或 --adaptive")

    global CAM_INDEX
    CAM_INDEX = args.cam_index

    relay_addr = None
    if args.relay:
        host, _, port = args.relay.rpartition(":")
        relay_addr = (host, int(port or 9600))

    stop_event = threading.Event()
    sock, stream_dest, result_dest = make_link(
        relay_addr,
        args.room,
        args.name,
        stop_event,
        heartbeat_interval=args.heartbeat,
        dscp_tos=qos.DSCP_BE if args.dscp else None,
    )
    cipher = security.PacketCipher(mode=args.encrypt, psk=args.psk)
    eff_outer = args.max_datagram or protocol.FEC_MAX_DATAGRAM
    inner_payload_len = (
        cipher.inner_max_datagram(eff_outer) if cipher.enabled else eff_outer
    ) - protocol.HEADER_SIZE
    controller = (
        adaptive.JointSourceChannelController(payload_len=inner_payload_len)
        if args.adaptive
        else None
    )

    if args.adaptive or relay_addr is not None:
        threading.Thread(
            target=_feedback_listener,
            args=(sock, controller, relay_addr, args.room, args.name, stop_event),
            daemon=True,
        ).start()

    if args.telemetry_hz > 0:
        threading.Thread(
            target=_telemetry_thread,
            args=(
                stream_dest,
                stop_event,
                args.telemetry_hz,
                cipher,
                args.dscp,
                relay_addr,
                args.room,
                args.name,
                args.heartbeat,
            ),
            daemon=True,
        ).start()

    mode = "中继(%s)" % (args.relay,) if relay_addr else "直连(%s:%d)" % (
        config.PC_IP, config.STREAM_PORT)

    cap_t = threading.Thread(
        target=capture_thread,
        args=(
            args.source,
            stop_event,
            sock,
            stream_dest,
            args.fec_g,
            args.interleave,
            args.fps,
            args.max_datagram or None,
            args.pacer_alpha,
            controller,
            cipher,
            args.max_frames,
        ),
        daemon=True,
    )
    cap_t.start()

    print("=" * 56)
    print("AI 眼镜端已启动 模式=%s 房间=%s FPS=%.1f" % (mode, args.room, args.fps))
    print("  Pacer=%.2f | DSCP=%s | FEC-G=%d | Interleave=%s | Adaptive=%s | Enc=%s"
          % (args.pacer_alpha, "开" if args.dscp else "关", args.fec_g,
             "开" if args.interleave else "关", "开" if args.adaptive else "关", args.encrypt))
    print("=" * 56)

    if args.headless:
        try:
            while not stop_event.is_set():
                cap_t.join(timeout=0.2)
                if not cap_t.is_alive():
                    break
        except KeyboardInterrupt:
            pass
    else:
        while not stop_event.is_set():
            try:
                cmd = input("眼镜> ").strip()
            except EOFError:
                try:
                    while not stop_event.is_set():
                        time.sleep(0.5)
                except KeyboardInterrupt:
                    pass
                break
            if cmd.lower() in ("q", "quit", "exit"):
                stop_event.set()
                break
            if cmd == "v":
                question = "用一句简短中文说明画面里有什么"
            elif cmd:
                question = "结合画面回答，用简短中文：%s" % cmd
            else:
                continue
            frame = capture_one_frame(args.source)
            if frame is None:
                print("[错误] 抓帧失败")
                continue
            print("[AI] 正在识别 ...")
            try:
                answer = brain_api.ask_vision(frame, question)
            except Exception as e:
                answer = "API 调用失败: %s" % e
                print(answer)
                continue
            print("[AI 回答]", answer)
            brain_api.speak(answer)
            send_result_text(sock, result_dest, answer)

    stop_event.set()
    cap_t.join(timeout=1.0)
    print("眼镜端已退出")


if __name__ == "__main__":
    main()
