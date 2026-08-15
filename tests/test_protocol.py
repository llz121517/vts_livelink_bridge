"""vts_client 协议单测 + 自检可用性。

- build_payload：4 字节大端长度前缀、JSON 字段结构、Data 格式
- run_check：--check 自检命令应能跑通并输出结果（诊断可用性）

运行：
    .venv\\Scripts\\python tests\\test_protocol.py
"""

import contextlib
import io
import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bridge import run_check  # noqa: E402
from config import load_config  # noqa: E402
from vts_client import build_payload  # noqa: E402

CFG_PATH = str(Path(__file__).resolve().parents[1] / "config.yaml")


def _parse(payload: bytes) -> dict:
    """解析一帧：先读 4 字节大端长度，再解 JSON。"""
    (n,) = struct.unpack(">i", payload[:4])
    assert n == len(payload) - 4, "长度前缀应与 payload 长度一致"
    return json.loads(payload[4:].decode("utf-8"))


def test_payload_structure():
    """发一帧：字段齐全、p 为整数、v 为数字、分帧正确。"""
    msg = _parse(build_payload(True, {1: 0.0, 4: -5.0}))
    assert msg["Ver"] == 0
    assert msg["Type"] == 1          # FaceTrackingUpdate
    assert msg["Command"] == 0
    assert msg["found"] is True
    assert msg["Hotkey"] == -1
    assert msg["Fwd"] == 0 and msg["USB"] == 0
    assert isinstance(msg["Time"], int)
    by_p = {d["p"]: d["v"] for d in msg["Data"]}
    assert by_p == {1: 0.0, 4: -5.0}
    for d in msg["Data"]:
        assert isinstance(d["p"], int) and isinstance(d["v"], (int, float))


def test_found_false_empty_data():
    """丢脸帧：found=false 且 Data 为空数组。"""
    msg = _parse(build_payload(False, {}))
    assert msg["found"] is False
    assert msg["Data"] == []


def test_frame_length_prefix_big_endian():
    """长度前缀必须是大端：小端解析会把长度变成天文数字。"""
    payload = build_payload(True, {8: 0.12345})
    (be,) = struct.unpack(">i", payload[:4])
    (le,) = struct.unpack("<i", payload[:4])
    assert be == len(payload) - 4
    assert le != be, "小端读出的长度应不同（证明是大端分帧）"


def test_self_check_runs():
    """--check 自检命令应能跑通并输出结果。"""
    cfg = load_config(CFG_PATH)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        run_check(cfg)
    out = buf.getvalue()
    assert "自检输出" in out, "自检应打印映射结果"
    assert "配置加载 OK" in out, "自检应正常完成"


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
