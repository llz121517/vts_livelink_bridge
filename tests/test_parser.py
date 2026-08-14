"""live_link_parser 单元测试。

运行：
    .venv\\Scripts\\python -m pytest tests -q
（无 pytest 时：.venv\\Scripts\\python tests\\test_parser.py）
"""

import math
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from blendshape_order import BLEND_SHAPE_NAMES  # noqa: E402
from live_link_parser import decode_frame, decode_frame_diag, pack_frame  # noqa: E402


def _sample() -> dict:
    return {
        "browDownLeft": 0.1, "browInnerUp": 0.4, "cheekPuff": 0.2,
        "eyeBlinkLeft": 0.0, "eyeBlinkRight": 1.0,
        "eyeLookInLeft": 0.5, "eyeLookOutLeft": 0.1,
        "jawOpen": 0.8, "mouthSmileLeft": 0.3, "mouthSmileRight": 0.5,
        "tongueOut": 0.0,
        "headYaw": 0.2, "headPitch": -0.15, "headRoll": 0.05,
    }


def _close(a, b, tol=1e-6):
    return abs(a - b) < tol


def test_roundtrip_format_a():
    """真实 app 格式（格式 A）：pack_frame 往返解析应得到相同值。"""
    vals = _sample()
    frame = pack_frame(vals, name="iPhone")
    assert len(frame) == 312, f"格式A(name_len=6) 帧长度应为 312，实际 {len(frame)}"
    out = decode_frame(frame)
    assert out is not None
    assert _close(out["jawOpen"], 0.8)
    assert _close(out["eyeBlinkRight"], 1.0)
    assert _close(out["headYaw"], 0.2)
    assert _close(out["headPitch"], -0.15)


def test_format_a_real_header_signature():
    """按真实抓包特征构造：version=6 LE + '$' 开头的 37 字节 uuid。"""
    name = "TestDev"
    uuid = b"$FA0806B7-22F3-4108-" + b"0" * 17          # 20 + 17 = 37 字节
    frame = (
        struct.pack("<i", 6)
        + uuid
        + struct.pack(">i", len(name)) + name.encode()
        + struct.pack(">if2ib", 0, 0.0, 60, 1, 61)
        + struct.pack(">61f", *([0.0] * 61))
    )
    out = decode_frame(frame)
    assert out is not None
    assert out["headYaw"] == 0.0


def test_layout_b_big_endian():
    """旧 LLV 布局（格式 B，大端）兜底解析。"""
    vals = _sample()
    values = [float(vals.get(n, 0.0)) for n in BLEND_SHAPE_NAMES]
    header = struct.pack(">B ifii B", 6, 0, 0.0, 60, 1, len(values))
    frame = header + struct.pack(f">{len(values)}f", *values)
    out = decode_frame(frame)
    assert out is not None
    assert _close(out["jawOpen"], 0.8)


def test_layout_b_little_endian():
    """旧 LLV 布局（格式 B，小端）兜底解析（防御性端序）。"""
    vals = _sample()
    values = [float(vals.get(n, 0.0)) for n in BLEND_SHAPE_NAMES]
    header = struct.pack("<B ifii B", 6, 0, 0.0, 60, 1, len(values))
    frame = header + struct.pack(f"<{len(values)}f", *values)
    out = decode_frame(frame)
    assert out is not None, "格式B 小端帧应被兜底解析"
    assert _close(out["jawOpen"], 0.8)
    assert _close(out["headRoll"], 0.05)


def test_short_frame_rejected():
    assert decode_frame(b"\x06" * 5) is None
    frame, reason = decode_frame_diag(b"\x06" * 5)
    assert frame is None and "太短" in reason


def test_garbage_rejected():
    assert decode_frame(b"\xff" * 200) is None


def test_count_out_of_range_layout_b():
    """格式B 兜底：宣称的 count 超界应拒绝。"""
    header = struct.pack(">B ifii B", 6, 0, 0.0, 60, 1, 200)
    assert decode_frame(header + b"\x00" * 800) is None


if __name__ == "__main__":
    import traceback

    fns = [v for k, v in list(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS  {fn.__name__}")
        except Exception:
            failed += 1
            print(f"FAIL  {fn.__name__}")
            traceback.print_exc()
    print(f"\n{failed} failed / {len(fns)} tests")
    sys.exit(1 if failed else 0)
