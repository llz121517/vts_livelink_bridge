"""Live Link Face UDP 二进制帧解析器。

支持两种布局（自动识别，格式 A 优先）：
- **布局 A**：当前真实 Live Link Face app（packet version 6，与 pylivelinkface 同款）
    version(int32 LE) + '$'+uuid(37B) + name_len(int32 BE) + name
    + frame_info('>if2ib', 17B) + 61×float32(BE)
- **布局 B**：旧 LLV 布局（兜底）
    version(uint8) + frame_time(16B) + count(uint8) + float[count] + names

由于 UDP 接收与发送频率解耦，本类在独立线程收包并维护 "最新一帧" 槽，
主线程按目标 fps 轮询读取。
"""

from __future__ import annotations

import logging
import socket
import struct
import threading
import time
from typing import Optional

from blendshape_order import BLEND_SHAPE_NAMES, NUM_BLEND_SHAPES

log = logging.getLogger("livelink")

# ---- 布局 A（真实 Live Link Face app, packet version 6）----
A_FIXED_HEADER = 45        # version(4) + '$'+uuid(37) + name_len(4)
A_FRAME_INFO = 17          # '>if2ib'
A_BLEND_COUNT = 61

# ---- 布局 B（旧 LLV 布局，兜底）----
HEADER_SIZE_B = 18         # version(1) + frame_time(16) + count(1)
MIN_COUNT = 51
MAX_COUNT = NUM_BLEND_SHAPES


def decode_frame(data: bytes) -> Optional[dict]:
    """解析一帧 Live Link Face 数据。

    成功返回 ``{blendshape_name: float}`` 字典（含 headYaw/Pitch/Roll），
    失败返回 None。先按真实 app 格式（布局 A）解析，失败再按 LLV 布局（布局 B）兜底。
    """
    frame, _reason = decode_frame_diag(data)
    return frame


def decode_frame_diag(data: bytes) -> tuple[Optional[dict], str]:
    """同 decode_frame，但额外返回失败原因（用于诊断）。"""
    if data is None or len(data) < 32:
        return None, f"包太短: {0 if data is None else len(data)} 字节"

    values, reason = _try_layout_a(data)
    if values is not None:
        return dict(zip(BLEND_SHAPE_NAMES, values)), f"ok(格式A:{reason})"
    reasons = [f"格式A:{reason}"]

    for endian in (">", "<"):
        values, reason = _try_layout_b(data, endian)
        if values is not None:
            if endian == "<":
                log.info("检测到小端帧（格式B），已按小端解析")
            return dict(zip(BLEND_SHAPE_NAMES, values)), f"ok(格式B:{endian})"
        reasons.append(f"格式B{endian}:{reason}")
    return None, " | ".join(reasons)


def _try_layout_a(data: bytes) -> tuple[Optional[list[float]], str]:
    """真实 Live Link Face app（packet version 6，pylivelinkface 同款）格式：
        version: int32 LE
        uuid:    '$' + 36 字符 (37 字节)
        name_len: int32 BE
        name:    name_len 字节
        frame_info: '>if2ib' (17 字节)  [frame_no, sub_frame, fps, denom, data_len]
        blendshapes: 61 × float32 BE
    """
    try:
        version = struct.unpack_from("<i", data, 0)[0]
        if not (1 <= version <= 20):
            return None, f"version={version} 异常"
        if data[4] != ord("$"):
            return None, "uuid 不以 $ 开头"
        name_len = struct.unpack_from(">i", data, 41)[0]
        if not (0 <= name_len <= 256):
            return None, f"name_len={name_len} 异常"
        info_off = A_FIXED_HEADER + name_len
        need = info_off + A_FRAME_INFO + A_BLEND_COUNT * 4
        if len(data) < need:
            return None, f"长度不足 {len(data)} (需 {need})"
        _, _, _, _, data_len = struct.unpack_from(">if2ib", data, info_off)
        if data_len != A_BLEND_COUNT:
            return None, f"data_len={data_len} 期望 {A_BLEND_COUNT}"
        values = struct.unpack_from(">61f", data, info_off + A_FRAME_INFO)
    except struct.error as exc:
        return None, f"struct: {exc}"

    bad = next((v for v in values if not (v == v) or v < -10.0 or v > 10.0), None)
    if bad is not None:
        return None, f"float 越界(首个={bad:.3g})"
    return list(values), "ok"


def _try_layout_b(data: bytes, endian: str) -> tuple[Optional[list[float]], str]:
    """旧 LLV 布局兜底：version(1B)+frame_time(16B)+count(1B)+floats+names。"""
    try:
        _, _, _, _, _, count = struct.unpack_from(f"{endian}B ifii B", data, 0)
        if not (MIN_COUNT <= count <= MAX_COUNT):
            return None, f"count={count} 不在 [{MIN_COUNT},{MAX_COUNT}]"
        values = struct.unpack_from(f"{endian}{count}f", data, HEADER_SIZE_B)
    except struct.error as exc:
        return None, f"struct: {exc}"

    bad = next((v for v in values if not (v == v) or v < -10.0 or v > 10.0), None)
    if bad is not None:
        return None, f"float 越界(首个={bad:.3g})"
    return list(values), "ok"


def pack_frame(values: dict, name: str = "Python_LiveLinkFace") -> bytes:
    """构造一帧格式 A（测试/回放用），镜像 pylivelinkface 的 encode。"""
    values_list = [float(values.get(n, 0.0)) for n in BLEND_SHAPE_NAMES]
    uuid = "$" + "0" * 36
    frame_info = struct.pack(">if2ib", 0, 0.0, 60, 1, A_BLEND_COUNT)
    return (
        struct.pack("<i", 6)
        + uuid.encode("ascii")
        + struct.pack(">i", len(name))
        + name.encode("ascii")
        + frame_info
        + struct.pack(">61f", *values_list)
    )


class LiveLinkFaceParser:
    """UDP 监听线程 + 最新帧槽。

    内置诊断：
    - 前 ``_DIAG_DATAGRAMS`` 个包（或前 10 秒）逐个打印 大小 + 头字节 hex + 解析结果，
      方便第一时间判断"包没到"还是"包到了但解析不了"。
    - 之后每 10 秒打印一次统计（收到/解码成功/拒绝）。
    """

    _DIAG_DATAGRAMS = 20
    _DIAG_WINDOW_S = 10.0
    _STATS_INTERVAL_S = 10.0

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
            self._DIAG_DATAGRAMS, self.udp_port,
        )

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass

    def get_stats(self) -> dict:
        return {
            "total_packets": self.total_packets,
            "total_bytes": self.total_bytes,
            "total_decoded": self.total_decoded,
            "total_rejected": self.total_rejected,
        }

    def _recv_loop(self) -> None:
        while not self._stop.is_set():
            try:
                data, addr = self._sock.recvfrom(65535)
            except socket.timeout:
                self._maybe_log_stats()
                continue
            except OSError:
                break

            self.total_packets += 1
            self.total_bytes += len(data)
            frame, reason = decode_frame_diag(data)

            # 诊断窗口：前 N 个包逐个打印
            if self._diag_seen < self._DIAG_DATAGRAMS and \
                    (time.time() - self._start_time) < self._DIAG_WINDOW_S:
                self._diag_seen += 1
                ok = "解析OK" if frame is not None else "拒绝"
                log.info(
                    "[诊断 %d/%d] %s:%d len=%d 前24字节=%s -> %s (%s)",
                    self._diag_seen, self._DIAG_DATAGRAMS,
                    addr[0], addr[1], len(data), data[:24].hex(" "),
                    ok, reason,
                )

            if frame is None:
                self.total_rejected += 1
                # 诊断窗口过后，被拒包降频打印（避免刷屏）
                if self._diag_seen >= self._DIAG_DATAGRAMS and \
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
        if now - self._last_stats_time < self._STATS_INTERVAL_S:
            return
        self._last_stats_time = now
        log.info(
            "UDP 统计: 共收到 %d 包/%d 字节, 解码 %d, 拒绝 %d  |  %d 包/10秒",
            self.total_packets, self.total_bytes,
            self.total_decoded, self.total_rejected,
            int(self.total_packets * self._STATS_INTERVAL_S / max(now - self._start_time, 1)),
        )
        if self.total_packets == 0:
            log.warning(
                "UDP 11111 一直没收到任何包。请检查: "
                "①Windows 防火墙是否拦截 python 入站；②iPhone 的 Live Link Face "
                "设置里是否填了本机局域网 IP 和端口 11111 并开始发送。"
            )

    def get_latest(self) -> Optional[dict]:
        with self._lock:
            return self._latest_frame

    def last_update_time(self) -> float:
        with self._lock:
            return self._latest_time

    def is_face_present(self, timeout_s: float) -> bool:
        """距上一帧时间超过 timeout_s 即认为丢脸。"""
        t = self.last_update_time()
        if t <= 0:
            return False
        return (time.time() - t) < timeout_s
