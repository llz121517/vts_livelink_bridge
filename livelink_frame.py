"""Live Link Face UDP 帧的编解码（纯函数，不涉及网络）。

真实 Live Link Face app 的线格式是**布局 A**（packet version 6，与
pylivelinkface 同款）：

    version      int32 小端       偏移 0
    uuid         '$'+36 字符       偏移 4  （37 字节，身份标识，解析时忽略）
    name_len     int32 大端       偏移 41
    name         name_len 字节
    frame_info   '>if2ib' (17B)   [frame_no, sub_frame, fps, denom, data_len]
    blendshapes  61 × float32 大端

另保留**布局 B**（旧 LLV 文档布局：version 1B + frame_time 16B + count 1B +
floats + names）作为兜底，供不同版本/来源的帧兼容。
"""

from __future__ import annotations

import logging
import struct
from typing import Optional

from blendshape_order import BLEND_SHAPE_NAMES, NUM_BLEND_SHAPES

log = logging.getLogger("livelink.frame")

# 布局 A 常量
A_FIXED_HEADER = 45          # version(4) + '$'+uuid(37) + name_len(4)
A_FRAME_INFO = 17            # '>if2ib'
A_BLEND_COUNT = 61           # 固定 61 个 blendshape

# 布局 B 常量（兜底）
HEADER_SIZE_B = 18           # version(1) + frame_time(16) + count(1)
MIN_COUNT = 51
MAX_COUNT = NUM_BLEND_SHAPES

# float 合理性范围：blendshape 一般 0..1，head 旋转弧度最多 ±π 量级。
# 若用错端序会解出天文数字或 1e-39 垃圾值，据此做防御性判定。
_FLOAT_LIMIT = 10.0


def decode_frame(data: bytes) -> Optional[dict]:
    """解析一帧，成功返回 ``{blendshape_name: float}`` 字典（含 head 旋转），失败 None。"""
    frame, _reason = decode_frame_diag(data)
    return frame


def decode_frame_diag(data: bytes) -> tuple[Optional[dict], str]:
    """同 decode_frame，额外返回失败原因（供诊断/日志）。"""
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
    """布局 A：当前真实 Live Link Face app 的格式。"""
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

    bad = next((v for v in values if not (v == v) or abs(v) > _FLOAT_LIMIT), None)
    if bad is not None:
        return None, f"float 越界(首个={bad:.3g})"
    return list(values), "ok"


def _try_layout_b(data: bytes, endian: str) -> tuple[Optional[list[float]], str]:
    """布局 B 兜底：旧 LLV 布局。"""
    try:
        _, _, _, _, _, count = struct.unpack_from(f"{endian}B ifii B", data, 0)
        if not (MIN_COUNT <= count <= MAX_COUNT):
            return None, f"count={count} 不在 [{MIN_COUNT},{MAX_COUNT}]"
        values = struct.unpack_from(f"{endian}{count}f", data, HEADER_SIZE_B)
    except struct.error as exc:
        return None, f"struct: {exc}"

    bad = next((v for v in values if not (v == v) or abs(v) > _FLOAT_LIMIT), None)
    if bad is not None:
        return None, f"float 越界(首个={bad:.3g})"
    return list(values), "ok"


def pack_frame(values: dict, name: str = "Python_LiveLinkFace") -> bytes:
    """构造一帧布局 A（测试/回放用），镜像 pylivelinkface 的 encode。"""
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
