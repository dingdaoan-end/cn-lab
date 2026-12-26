"""
relay_server.py — 跨互联网 UDP 中继服务器（房间制 + 双队列 QoS + 反向反馈转发）

部署在任意公网 VPS（Ubuntu/Windows 均可）或五节点虚拟拓扑中的 S1 节点。
通信两端可以都在 NAT/家庭路由器后面：客户端主动向服务器注册（打开 NAT 映射），
服务器按"房间"转发数据：
  - sender -> 同房间所有 viewer：转发视频分片（VR/XF）、高优遥测（GT）、加密包（SE）、AI 字幕
  - viewer -> 同房间所有 sender：转发 20 B 反向丢包反馈包（FB，成员 5 自适应闭环）

成员 3 扩展：支持 `--prio-queue` 开启应用层非抢占严格优先级双队列调度器（GT/FB 优先于 VR/XF）。
成员 6 扩展：支持可配置 `--client-ttl`、NAT 掉线/重连计数、多路并发拉流出口字节与带宽统计。

协议（应用数据与信令复用同一 UDP 端口，用前缀区分）:
  REG|{"room":"r1","role":"sender|viewer","name":".."}   注册/加入房间
  HBT|                                                    心跳（默认每 8 秒）
  ACK|{...}                                               服务器应答
  FB...                                                   viewer -> sender 反向丢包反馈（成员 5）
  其他任何字节（VR/XF/GT/SE/JSON）                          sender -> viewers 房间转发

用法: python3 relay_server.py [--port 9600] [--prio-queue] [--rate-mbps 10] [--queue-limit 30]
"""

from __future__ import annotations

import argparse
import json
import socket
import threading
import time

import qos

CLIENT_TTL = 30.0  # 超过该秒数无心跳视为掉线


class Relay:
    def __init__(self, client_ttl: float = CLIENT_TTL):
        self.client_ttl = float(client_ttl)
        self.lock = threading.Lock()
        self.clients = {}  # addr -> {"room","role","name","last","reg_time"}
        self.reaped_count = 0
        self.reregister_count = 0
        self.egress_pkts = 0
        self.egress_bytes = 0
        self.feedback_forwarded = 0

    def register(self, addr, info):
        now = time.time()
        with self.lock:
            is_rereg = addr in self.clients
            if is_rereg:
                self.reregister_count += 1
            self.clients[addr] = {
                "room": info.get("room", "default"),
                "role": info.get("role", "viewer"),
                "name": info.get("name", "anon"),
                "last": now,
                "reg_time": now,
            }
            room = self.clients[addr]["room"]
            ns = sum(1 for c in self.clients.values()
                     if c["room"] == room and c["role"] == "sender")
            nv = sum(1 for c in self.clients.values()
                     if c["room"] == room and c["role"] == "viewer")
        return "ACK|" + json.dumps({"ok": True, "room": room,
                                    "senders": ns, "viewers": nv},
                                   ensure_ascii=False)

    def heartbeat(self, addr):
        with self.lock:
            if addr in self.clients:
                self.clients[addr]["last"] = time.time()
                return True
            return False

    def viewers_of(self, room, except_addr):
        with self.lock:
            return [a for a, c in self.clients.items()
                    if c["room"] == room and c["role"] == "viewer"
                    and a != except_addr]

    def senders_of(self, room, except_addr):
        with self.lock:
            return [a for a, c in self.clients.items()
                    if c["room"] == room and c["role"] == "sender"
                    and a != except_addr]

    def role_room(self, addr):
        with self.lock:
            c = self.clients.get(addr)
            return (c["room"], c["role"]) if c else (None, None)

    def record_egress(self, nbytes: int, is_feedback: bool = False):
        with self.lock:
            self.egress_pkts += 1
            self.egress_bytes += nbytes
            if is_feedback:
                self.feedback_forwarded += 1

    def reap(self):
        reaped = []
        with self.lock:
            now = time.time()
            for a in [a for a, c in self.clients.items()
                      if now - c["last"] > self.client_ttl]:
                reaped.append((a, dict(self.clients[a])))
                del self.clients[a]
                self.reaped_count += 1
        return reaped

    def stats(self):
        with self.lock:
            rooms = {}
            for c in self.clients.values():
                r = rooms.setdefault(c["room"], {"senders": 0, "viewers": 0})
                r[c["role"] + "s"] += 1
            return rooms

    def snapshot(self):
        with self.lock:
            return {
                "rooms": self.stats_unlocked(),
                "active_clients": len(self.clients),
                "reaped_count": self.reaped_count,
                "reregister_count": self.reregister_count,
                "egress_pkts": self.egress_pkts,
                "egress_bytes": self.egress_bytes,
                "feedback_forwarded": self.feedback_forwarded,
            }

    def stats_unlocked(self):
        rooms = {}
        for c in self.clients.values():
            r = rooms.setdefault(c["room"], {"senders": 0, "viewers": 0})
            r[c["role"] + "s"] += 1
        return rooms


class RelayServer:
    """Embeddable / CLI UDP room relay server with optional dual-priority queue."""

    def __init__(
        self,
        host: str = "0.0.0.0",
        port: int = 9600,
        client_ttl: float = CLIENT_TTL,
        prio_queue: bool = False,
        queue_mode: str = "strict_priority",
        rate_bps: float = 10_000_000.0,
        queue_limit: int = 30,
        quiet: bool = False,
    ):
        self.host = host
        self.port = int(port)
        self.quiet = quiet
        self.relay = Relay(client_ttl=client_ttl)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 8 * 1024 * 1024)
        try:
            self.sock.setsockopt(socket.IPPROTO_IP, getattr(socket, "IP_RECVTOS", 13), 1)
        except OSError:
            pass
        self.sock.bind((self.host, self.port))
        self.actual_port = self.sock.getsockname()[1]
        self.sock.settimeout(0.1)

        self.prio_queue = bool(prio_queue)
        self.scheduler: qos.LinkQueueScheduler | None = None
        if self.prio_queue:
            self.scheduler = qos.LinkQueueScheduler(
                rate_bps=rate_bps,
                limit=queue_limit,
                mode=queue_mode,
                send_fn=self._direct_send,
            )

        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._reaper_thread: threading.Thread | None = None

    def _direct_send(self, data: bytes, dest: tuple[str, int], pkt=None) -> None:
        self.sock.sendto(data, dest)
        self.relay.record_egress(len(data), is_feedback=data.startswith(b"FB"))

    def _emit(self, data: bytes, dest: tuple[str, int], tos: int | None = None) -> None:
        if self.scheduler is not None:
            self.scheduler.enqueue(data, dest, tos=tos)
        else:
            self._direct_send(data, dest)

    def start_background(self) -> None:
        if self.scheduler is not None:
            self.scheduler.start()
        self._reaper_thread = threading.Thread(target=self._reaper_loop, daemon=True)
        self._reaper_thread.start()
        self._thread = threading.Thread(target=self._serve_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
        if self.scheduler is not None:
            self.scheduler.stop()
        try:
            self.sock.close()
        except OSError:
            pass

    def _reaper_loop(self) -> None:
        interval = min(1.0, max(0.2, self.relay.client_ttl / 5.0))
        while not self._stop.is_set():
            self._stop.wait(interval)
            reaped = self.relay.reap()
            if not self.quiet:
                for addr, _ in reaped:
                    print("[掉线]", addr)

    def _recv_packet(self):
        if hasattr(self.sock, "recvmsg"):
            data, ancdata, _, addr = self.sock.recvmsg(65535, 256)
            tos = None
            for lvl, typ, cdata in ancdata:
                if lvl == socket.IPPROTO_IP and typ in (socket.IP_TOS, getattr(socket, "IP_RECVTOS", 13)) and cdata:
                    tos = cdata[0]
                    break
            return data, addr, tos
        data, addr = self.sock.recvfrom(65535)
        return data, addr, None

    def _serve_loop(self) -> None:
        pkts = 0
        last_report = time.time()
        while not self._stop.is_set():
            try:
                data, addr, tos = self._recv_packet()
            except socket.timeout:
                continue
            except OSError:
                break
            pkts += 1
            now = time.time()
            if not self.quiet and now - last_report >= 10:
                print("[状态] 收包 %d | 房间 %s" % (pkts, self.relay.stats() or "{}"))
                pkts = 0
                last_report = now

            if data.startswith(b"REG|"):
                try:
                    info = json.loads(data[4:].decode("utf-8"))
                except Exception:
                    continue
                ack = self.relay.register(addr, info).encode("utf-8")
                self.sock.sendto(ack, addr)
                if not self.quiet:
                    print("[注册]", addr, info)
            elif data.startswith(b"HBT|"):
                alive = self.relay.heartbeat(addr)
                if not alive:
                    # Notify client whose mapping expired / reaped so it can immediately re-register
                    self.sock.sendto(b"NACK|EXPIRED", addr)
            elif data.startswith(b"FB"):
                # 成员 5：反向反馈从 viewer 转发给同房间 sender
                room, role = self.relay.role_room(addr)
                if room is None:
                    continue
                if role == "viewer":
                    for s in self.relay.senders_of(room, addr):
                        self._emit(data, s, tos=tos)
            else:
                room, role = self.relay.role_room(addr)
                if room is None or role != "sender":
                    continue  # 未注册或非发送端，忽略
                for v in self.relay.viewers_of(room, addr):
                    self._emit(data, v, tos=tos)

    def run_forever(self) -> None:
        if not self.quiet:
            q_info = (
                f" | 队列={self.scheduler.mode} {self.scheduler.rate_bps/1e6:.1f}Mbps limit={self.scheduler.limit}"
                if self.scheduler
                else ""
            )
            print("中继服务器已启动, UDP 端口 %d（放行防火墙/安全组 UDP %d）%s"
                  % (self.actual_port, self.actual_port, q_info))
        if self.scheduler is not None:
            self.scheduler.start()
        self._reaper_thread = threading.Thread(target=self._reaper_loop, daemon=True)
        self._reaper_thread.start()
        try:
            self._serve_loop()
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()


def main(port, prio_queue=False, queue_mode="strict_priority", rate_mbps=10.0,
         queue_limit=30, client_ttl=CLIENT_TTL):
    srv = RelayServer(
        port=port,
        client_ttl=client_ttl,
        prio_queue=prio_queue,
        queue_mode=queue_mode,
        rate_bps=rate_mbps * 1_000_000.0,
        queue_limit=queue_limit,
    )
    srv.run_forever()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="AI 眼镜 跨互联网中继服务器")
    ap.add_argument("--port", type=int, default=9600)
    ap.add_argument("--prio-queue", action="store_true",
                    help="启用应用层非抢占双队列 QoS 调度器（成员 3）")
    ap.add_argument("--queue-mode", choices=["strict_priority", "fifo"],
                    default="strict_priority")
    ap.add_argument("--rate-mbps", type=float, default=10.0)
    ap.add_argument("--queue-limit", type=int, default=30)
    ap.add_argument("--client-ttl", type=float, default=CLIENT_TTL)
    args = ap.parse_args()
    main(
        args.port,
        prio_queue=args.prio_queue,
        queue_mode=args.queue_mode,
        rate_mbps=args.rate_mbps,
        queue_limit=args.queue_limit,
        client_ttl=args.client_ttl,
    )