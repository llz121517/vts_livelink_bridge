"""Live Link Face UDP 接收线程。

职责边界：只负责收包、解析（委托给 livelink_frame）、维护"最新一帧"槽、
以及连接诊断。主线程按目标 fps 轮询 ``get_latest()`` 取帧，收发频率解耦。

内置诊断：
- 前 ``DIAG_DATAGRAMS`` 个包（或前 ``DIAG_WINDOW_S`` 秒）逐个打印
  大小 + 头字节 hex + 解析结果，快速区分"包没到"还是"包到了但解析不了"。
- 之后每 ``STATS_INTERVAL_S`` 秒打印一次统计，0 包时给防火墙/IP 排查提示。
"""

from __future__ import annotations

import logging
import socket
import threading
import time
from typing import Optional

from livelink_frame import decode_frame_diag

log = logging.getLogger("livelink")

_DIAG_DATAGRAMS = 20
_DIAG_WINDOW_S = 10.0
_STATS_INTERVAL_S = 10.0
_RECV_BUF = 65535


class LiveLinkFaceListener:
    def __init__(self, udp_port: int = 11111, bind_ip: str = "0.0.0.0"):
        self.udp_port = udp_port
        self.bind_ip = bind_ip
        self._sock: Optional[socket.socket] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._lock = threading.Lock()
        self._latest_frame: Optional[dict] = None
        self._latest_time: float = 0.0

        # 诊断/统计
        self.total_packets = 0
        self.total_bytes = 0
        self.total_decoded = 0
        self.total_rejected = 0
        self._diag_seen = 0
        self._start_time = time.time()
        self._last_stats_time = time.time()

    # ---- 生命周期 ----

    def start(self) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((self.bind_ip, self.udp_port))
        self._sock.settimeout(0.5)
        self._thread = threading.Thread(target=self._recv_loop, daemon=True)
        self._thread.start()
        log.info("Live Link Face UDP 监听中: %s:%d", self.bind_ip, self.udp_port)
        log.info(
            "诊断窗口已开启：收到前 %d 个包会逐个打印。若一直显示 0 个包，"
            "先查防火墙是否放行 UDP %d 入站，并确认 iPhone 上 Live Link Face 的 "
            "目标 IP/端口填对了。",
            _DIAG_DATAGRAMS, self.udp_port,
        )

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass

    # ---- 主线程读取接口 ----

    def get_latest(self) -> Optional[dict]:
        with self._lock:
            return self._latest_frame

    def last_update_time(self) -> float:
        with self._lock:
            return self._latest_time

    def is_face_present(self, timeout_s: float) -> bool:
        """距上一帧超过 timeout_s 即认为丢脸。"""
        t = self.last_update_time()
        if t <= 0:
            return False
        return (time.time() - t) < timeout_s

    def get_stats(self) -> dict:
        return {
            "total_packets": self.total_packets,
            "total_bytes": self.total_bytes,
            "total_decoded": self.total_decoded,
            "total_rejected": self.total_rejected,
        }

    # ---- 接收线程 ----

    def _recv_loop(self) -> None:
        while not self._stop.is_set():
            try:
                data, addr = self._sock.recvfrom(_RECV_BUF)
            except socket.timeout:
                self._maybe_log_stats()
                continue
            except OSError:
                break

            self.total_packets += 1
            self.total_bytes += len(data)
            frame, reason = decode_frame_diag(data)

            # 诊断窗口：前 N 个包逐个打印
            if self._diag_seen < _DIAG_DATAGRAMS and \
                    (time.time() - self._start_time) < _DIAG_WINDOW_S:
                self._diag_seen += 1
                ok = "解析OK" if frame is not None else "拒绝"
                log.info(
                    "[诊断 %d/%d] %s:%d len=%d 前24字节=%s -> %s (%s)",
                    self._diag_seen, _DIAG_DATAGRAMS,
                    addr[0], addr[1], len(data), data[:24].hex(" "),
                    ok, reason,
                )

            if frame is None:
                self.total_rejected += 1
                # 诊断窗口过后，被拒包降频打印，避免刷屏
                if self._diag_seen >= _DIAG_DATAGRAMS and \
                        self.total_rejected % 50 == 1:
                    log.warning(
                        "收到但解析失败: len=%d 头=%s 原因=%s",
                        len(data), data[:24].hex(" "), reason,
                    )
                continue

            self.total_decoded += 1
            with self._lock:
                self._latest_frame = frame
                self._latest_time = time.time()

    def _maybe_log_stats(self) -> None:
        now = time.time()
        if now - self._last_stats_time < _STATS_INTERVAL_S:
            return
        self._last_stats_time = now
        log.info(
            "UDP 统计: 共收到 %d 包/%d 字节, 解码 %d, 拒绝 %d  |  %d 包/10秒",
            self.total_packets, self.total_bytes,
            self.total_decoded, self.total_rejected,
            int(self.total_packets * _STATS_INTERVAL_S / max(now - self._start_time, 1)),
        )
        if self.total_packets == 0:
            log.warning(
                "UDP 11111 一直没收到任何包。请检查: "
                "①Windows 防火墙是否拦截 python 入站；②iPhone 的 Live Link Face "
                "设置里是否填了本机局域网 IP 和端口 11111 并开始发送。"
            )
