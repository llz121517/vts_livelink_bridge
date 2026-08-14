"""mapper 单测：threshold 死区 + 眨眼平滑。

运行：
    .venv\\Scripts\\python tests\\test_mapper.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mapper import BlinkSmoother, Mapper  # noqa: E402

DT = 1 / 30  # 30fps


def make_cfg(blink: bool, threshold=None):
    cfg = {
        "head": {
            "angle_x": {"source": "headYaw", "sign": 1, "clamp": [-30, 30]},
            "angle_y": {"source": "headPitch", "sign": 1, "clamp": [-30, 30]},
            "angle_z": {"source": "headRoll", "sign": 1, "clamp": [-30, 30]},
        },
        "params": {
            "MouthOpen": {"expr": "jawOpen", "enabled": True, "clamp": [0, 1]},
            "EyeOpenLeft": {"expr": "clamp01(1 - eyeBlinkLeft)", "enabled": True},
            "EyeOpenRight": {"expr": "clamp01(1 - eyeBlinkRight)", "enabled": True},
        },
        "blink_smoothing": {
            "enabled": blink, "close_time": 0.05, "open_time": 0.15,
            "trigger": 0.35, "release": 0.2,
        },
    }
    if threshold is not None:
        cfg["params"]["MouthOpen"]["threshold"] = threshold
    return cfg


# ---------- threshold 死区 ----------

def test_threshold_noise_gate():
    m = Mapper(make_cfg(blink=False, threshold=0.15))
    assert m.map({"jawOpen": 0.10})[8] == 0.0, "低于阈值应归零"
    assert m.map({"jawOpen": 0.15})[8] == 0.0, "等于阈值应归零"
    expect = (0.5 - 0.15) / 0.85
    assert abs(m.map({"jawOpen": 0.5})[8] - expect) < 1e-6, "阈值后应做增益补偿重映射"
    assert m.map({"jawOpen": 1.0})[8] == 1.0


def test_no_threshold_no_effect():
    m = Mapper(make_cfg(blink=False))
    assert abs(m.map({"jawOpen": 0.10})[8] - 0.10) < 1e-9


# ---------- 眨眼平滑 ----------

def test_blink_forced_complete():
    """30fps 只采到 1 帧闭合（0.8），随后立刻睁开 → 应补全完整闭-开平滑。"""
    s = BlinkSmoother(close_time=0.05, open_time=0.15, trigger=0.35, release=0.2)
    assert s.update(0.0, DT) < 0.01, "睁开时应输出≈0"
    assert s.update(0.8, DT) == 1.0, "触发即强制全闭"
    # 之后 raw 已睁开，应平滑睁开（单调不减 → 单调降）
    prev = s.update(0.1, DT)
    assert prev < 1.0 and prev > 0.5, "第二帧应已开始睁但还接近闭"
    opened = False
    for _ in range(30):
        v = s.update(0.0, DT)
        assert v <= prev + 1e-9, "睁开阶段应单调下降"
        prev = v
        if v <= 0.01:
            opened = True
            break
    assert opened, "应在 open_time 内平滑睁开到 0，而不是瞬间跳开"


def test_blink_pass_through_below_trigger():
    s = BlinkSmoother(trigger=0.35, release=0.2)
    assert abs(s.update(0.1, DT) - 0.1) < 1e-9, "低于触发阈值应原样透传"


def test_blink_hold_while_closed():
    """眼睛一直闭着（长眨眼）→ 保持全闭。"""
    s = BlinkSmoother(close_time=0.05, open_time=0.15, trigger=0.35, release=0.2)
    s.update(0.9, DT)
    for _ in range(10):
        assert s.update(0.9, DT) == 1.0


def test_blink_no_flicker_on_first_closed_frame():
    """第一帧就已是闭合 → 不应先闪开一下。"""
    s = BlinkSmoother(close_time=0.05, open_time=0.15, trigger=0.35, release=0.2)
    assert s.update(1.0, DT) == 1.0, "第一帧已闭合应直接全闭"


# ---------- 撅嘴 / 鼓脸（用真实 config） ----------

def test_mouth_smile_centered_pout():
    """MouthSmile 应为 0.5 居中的嘴型：中性 0.5、笑>0.5、撅嘴<0.5。"""
    from pathlib import Path

    from mapper import load_config

    cfg = load_config(str(Path(__file__).resolve().parents[1] / "config.yaml"))
    cfg["blink_smoothing"]["enabled"] = False
    m = Mapper(cfg)

    assert abs(m.map({})[7] - 0.5) < 1e-9, "中性嘴 → MouthSmile=0.5"
    assert abs(m.map({"mouthSmileLeft": 1.0, "mouthSmileRight": 1.0})[7] - 1.0) < 1e-6, "大笑 → ≈1.0"
    out = m.map({"mouthPucker": 1.0})
    assert out[7] < 0.5, "撅嘴 → 嘴型压到 0.5 以下（ParamMouthForm 变负）"
    out = m.map({"mouthFunnel": 0.6})
    assert out[7] < 0.5, "圆嘴 → 也在 0.5 以下"


def test_pout_and_cheek_from_real_config():
    from pathlib import Path

    from mapper import load_config

    cfg = load_config(str(Path(__file__).resolve().parents[1] / "config.yaml"))
    cfg["blink_smoothing"]["enabled"] = False  # 状态性，禁用
    m = Mapper(cfg)

    # 撅嘴走 MouthSmile(嘴型 0.5 居中)：pucker 把 p=7 压到 0.5 以下
    out = m.map({"mouthPucker": 0.6, "mouthFunnel": 0.2})
    assert 7 in out
    assert out[7] < 0.5, "撅嘴 → MouthSmile 应在 0.5 以下"
    # VoiceU 备选默认关闭
    assert 56 not in out, "VoiceU 备选默认应关闭"
    # CheekPuff：Live Link Face 的 raw 只有 0.4 左右，需放大到满值触发模型
    out = m.map({"cheekPuff": 0.6})
    assert 17 in out, "CheekPuff 应被发送"
    assert out[17] == 1.0, "raw 0.6 → 应放大到 1.0"
    assert 0 < m.map({"cheekPuff": 0.3})[17] < 1, "raw 0.3 → 部分放大"
    assert m.map({"cheekPuff": 0.05})[17] == 0.0, "安静时（raw<0.12）不鼓脸"

    # 鼓脸不应让 MouthOpen 变（官方 app 鼓脸时 MouthOpen≈0）
    rest = m.map({})[8]
    puff = m.map({"cheekPuff": 0.6, "jawOpen": 0.05})[8]
    assert abs(puff - rest) < 1e-9, "鼓脸不应抬嘴（官方 MouthOpen≈0）"

    # 静止嘴不应误触发撅嘴
    assert abs(m.map({})[7] - 0.5) < 1e-9


def test_mouthx_side_pull():
    """嘴往一边提：对齐官方符号 = 嘴往主体左边 → MouthX 负。"""
    from pathlib import Path

    from mapper import load_config

    cfg = load_config(str(Path(__file__).resolve().parents[1] / "config.yaml"))
    cfg["blink_smoothing"]["enabled"] = False
    m = Mapper(cfg)

    assert m.map({})[27] == 0.0, "中性 MouthX=0"
    assert m.map({"mouthLeft": 1.0})[27] == -1.0, "嘴往左 → MouthX=-1（对齐官方）"
    assert m.map({"mouthRight": 1.0})[27] == 1.0, "嘴往右 → MouthX=+1"
    assert m.map({"mouthSmileLeft": 0.6})[27] < 0, "单侧嘴角上提也驱动 MouthX"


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
