"""VTube Studio 网络跟踪客户端（伪装 iOS app）。

协议（反编译 ``VTubeStudioNetworkServer`` / ``VTubeStudioNetworkClient`` 确认）：
- TCP 连接 VTS PC 端跟踪服务器，默认 25565
- 每消息 = 4 字节大端长度前缀 + JSON payload（TelepathyVTS 分帧）
- JSON 为 Unity ``JsonUtility.ToJson(VTubeStudioNetworkMessage)`` 格式：
    {"Ver":0,"Time":<ms>,"Type":1,"Command":0,"found":true,"Hotkey":-1,
     "Fwd":0,"USB":0,"Data":[{"p":<枚举整数>,"v":<float>}, ...]}
- 服务器无握手；连上直接发即可。p=1..6（位置/角度）必须始终包含。
"""

from __future__ import annotations

import json
import logging
import socket
import struct
import time
from typing import Optional

log = logging.getLogger("vts")

# 对齐 VTubeStudioNetworkMessage 枚举
MESSAGE_TYPE_FACE_TRACKING_UPDATE = 1
VTS_COMMAND_NONE = 0
VTS_VER = 0

# 服务器 MaxMessageSize = 16384，单帧远小于此


def build_payload(found: bool, data: dict[int, float], time_ms: Optional[int] = None) -> bytes:
    """构造一帧 JSON（UTF-8），含 4 字节大端长度前缀。"""
    if time_ms is None:
        time_ms = int(time.time() * 1000)
    msg = {
        "Ver": VTS_VER,
        "Time": time_ms,
        "Type": MESSAGE_TYPE_FACE_TRACKING_UPDATE,
        "Command": VTS_COMMAND_NONE,
        "found": bool(found),
        "Hotkey": -1,
        "Fwd": 0,
        "USB": 0,
        "Data": [{"p": int(p), "v": round(float(v), 4)} for p, v in data.items()],
    }
    body = json.dumps(msg, separators=(",", ":")).encode("utf-8")
    return struct.pack(">i", len(body)) + body


class VTSClient:
    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port
        self._sock: Optional[socket.socket] = None
        self.connected = False

    def connect(self) -> bool:
        """尝试连接；成功返回 True。带超时，不阻塞主循环。"""
        if self.connected:
            return True
        try:
            sock = socket.create_connection((self.host, self.port), timeout=3.0)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._sock = sock
            self.connected = True
            log.info("已连接 VTube Studio %s:%d", self.host, self.port)
            return True
        except OSError as exc:
            log.debug("连接失败: %s", exc)
            return False

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None
        self.connected = False

    def send(self, payload: bytes) -> bool:
        if not self.connected or self._sock is None:
            return False
        try:
            self._sock.sendall(payload)
            return True
        except OSError as exc:
            log.warning("发送失败，连接断开: %s", exc)
            self.close()
            return False
