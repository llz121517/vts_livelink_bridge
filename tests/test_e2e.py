"""端到端集成测试：解析(UDP) → 映射 → VTS 分帧/JSON，全程用 mock TCP 服务器验证。

不依赖 VTube Studio 本体。跑通即代表协议链路正确：
1. 向桥接器 UDP 端口灌一帧合成 blendshape
2. 桥接器映射为 VTS 参数
3. VTSClient 以 大端长度前缀 + JSON 发给 mock 服务器
4. 校验 mock 收到的 JSON 字段、枚举整数、数值

运行：
    .venv\\Scripts\\python tests\\test_e2e.py
"""

import json
import socket
import struct
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import yaml  # noqa: E402

from livelink_frame import pack_frame  # noqa: E402
from livelink_udp import LiveLinkFaceListener  # noqa: E402
from mapper import Mapper  # noqa: E402
from vts_client import VTSClient, build_payload  # noqa: E402

CFG_PATH = Path(__file__).resolve().parents[1] / "config.yaml"


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            break
        buf += chunk
    return buf


class MockVTSServer:
    """模拟 VTS 的 TCP 跟踪服务器：读 4 字节大端长度 + JSON，记录收到的帧。"""

    def __init__(self, port: int):
        self.port = port
        self.received: list[dict] = []
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", port))
        self._sock.listen(1)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        conn, _ = self._sock.accept()
        conn.settimeout(5)
        try:
            while True:
                header = _recv_exact(conn, 4)
                if len(header) < 4:
                    break
                (length,) = struct.unpack(">i", header)
                body = _recv_exact(conn, length)
                if len(body) < length:
                    break
                self.received.append(json.loads(body.decode("utf-8")))
        except (socket.timeout, OSError):
            pass
        finally:
            conn.close()

    def close(self) -> None:
        self._sock.close()


def _sample_frame() -> dict:
    values = {
        "jawOpen": 0.8, "mouthSmileLeft": 0.3, "mouthSmileRight": 0.5,
        "eyeBlinkLeft": 0.0, "eyeBlinkRight": 1.0,
        "browInnerUp": 0.4, "headYaw": 0.2, "headPitch": -0.1, "headRoll": 0.05,
    }
    from blendshape_order import BLEND_SHAPE_NAMES
    return {name: float(values.get(name, 0.0)) for name in BLEND_SHAPE_NAMES}


def _close(a, b, tol=1e-3):
    return abs(a - b) < tol


def main() -> int:
    with open(CFG_PATH, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    cfg["vts"]["host"] = "127.0.0.1"
    cfg["vts"]["port"] = _free_port()
    udp_port = _free_port()
    # e2e 只喂一帧，禁用有状态的眨眼平滑、固定朝向，聚焦协议链路
    cfg["blink_smoothing"]["enabled"] = False
    cfg.setdefault("head", {})["orientation"] = "portrait"

    mock = MockVTSServer(cfg["vts"]["port"])
    parser = LiveLinkFaceListener(udp_port=udp_port, bind_ip="127.0.0.1")
    parser.start()
    mapper = Mapper(cfg)
    client = VTSClient(cfg["vts"]["host"], cfg["vts"]["port"])

    assert client.connect(), "应能连上 mock 服务器"

    # 1. 灌一帧
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.sendto(pack_frame(_sample_frame()), ("127.0.0.1", udp_port))
    time.sleep(0.3)

    # 2. 读最新帧 → 映射
    frame = parser.get_latest()
    assert frame is not None, "解析器应收到帧"
    data = mapper.map(frame)

    # 3. 发送（found=true）
    payload = build_payload(True, data)
    assert client.send(payload)
    time.sleep(0.3)

    # 4. 发送丢脸（found=false, 空 Data）
    assert client.send(build_payload(False, {}))
    time.sleep(0.3)

    msgs = mock.received
    assert len(msgs) >= 2, f"mock 应收到 ≥2 帧，实际 {len(msgs)}"

    m1 = msgs[0]
    assert m1["found"] is True
    assert m1["Type"] == 1 and m1["Command"] == 0 and m1["Ver"] == 0
    assert m1["Hotkey"] == -1
    by_p = {d["p"]: d["v"] for d in m1["Data"]}
    # 固定 p=1..6 都在
    for p in (1, 2, 3, 4, 5, 6):
        assert p in by_p, f"缺 p={p}"
    # 数值（MouthOpen threshold 从 config 读，避免硬编码过时；眨眼已按用户配置对调）
    mouth_th = float(cfg["params"]["MouthOpen"].get("threshold", 0.0))
    assert _close(by_p[8], (0.8 - mouth_th) / (1 - mouth_th)), "MouthOpen≈jawOpen 过 threshold"
    assert _close(by_p[11], 0.0), "EyeOpenLeft=1-eyeBlinkRight(镜像对调)"
    assert _close(by_p[12], 1.0), "EyeOpenRight=1-eyeBlinkLeft"
    assert _close(by_p[4], -0.2 * 180 / 3.14159265), "FaceAngleX≈-degrees(headYaw)(sign=-1)"
    assert _close(by_p[5], -0.1 * 180 / 3.14159265), "FaceAngleY≈degrees(headPitch)"

    m2 = msgs[1]
    assert m2["found"] is False
    assert m2["Data"] == []

    print("E2E PASS: 解析→映射→分帧→JSON 全链路正确，mock 收到 %d 帧" % len(msgs))
    parser.stop()
    client.close()
    mock.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        pass
