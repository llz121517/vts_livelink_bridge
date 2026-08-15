"""mapper 单测：threshold 死区 + 眨眼平滑 + 表情映射。

运行：
    .venv\\Scripts\\python tests\\test_mapper.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import load_config  # noqa: E402
from mapper import BlinkSmoother, Mapper  # noqa: E402

DT = 1 / 30  # 30fps

CFG_PATH = str(Path(__file__).resolve().parents[1] / "config.yaml")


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
    """瞬间眨眼 → 强制全闭并保持，然后限速平滑睁开。"""
    s = BlinkSmoother(close_time=0.05, open_time=0.15, trigger=0.35, release=0.2, hold_time=0.08)
    assert s.update(0.0, DT) < 0.01, "睁开时应输出≈0"
    assert s.update(0.8, DT) == 1.0, "触发即强制全闭"
    assert s.update(0.1, DT) == 1.0, "应保持全闭（hold_time 内）"
    # 之后限速平滑睁开（单调下降）
    prev = 1.0
    opened = False
    for _ in range(30):
        v = s.update(0.0, DT)
        assert v <= prev + 1e-9, "睁开阶段应单调下降"
        prev = v
        if v <= 0.01:
            opened = True
            break
    assert opened, "应在 open_time 内平滑睁开到 0，而不是瞬间跳开"


def test_blink_slow_open_rate_limited():
    """慢速眯眼（不触发强制）后睁眼：睁眼限速，不瞬间跳开。"""
    s = BlinkSmoother(close_time=0.05, open_time=0.15, trigger=0.35, release=0.2, hold_time=0.08)
    for r in (0.05, 0.15, 0.25, 0.30):  # 眯到 0.30（低于 trigger 0.35，不触发强制）
        s.update(r, DT)
    v1 = s.update(0.0, DT)  # 眼睛瞬间全开
    assert 0.0 < v1 < 0.30, "睁眼第一帧应限速，不直接跳 0"
    assert s.update(0.0, DT) < v1, "继续睁开"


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


# ---------- 表情映射（用真实 config） ----------

def _real_mapper():
    cfg = load_config(CFG_PATH)
    cfg["blink_smoothing"]["enabled"] = False  # 状态性，禁用，专注静态映射
    return Mapper(cfg)


def test_mouth_smile():
    """嘴型 MouthSmile：中性 0.5、微笑升高、嘴角向下(皱眉)压低到 0；pucker 不影响。"""
    m = _real_mapper()

    assert abs(m.map({})[7] - 0.5) < 1e-9, "中性嘴 → MouthSmile=0.5"
    assert abs(m.map({"mouthSmileLeft": 1.0, "mouthSmileRight": 1.0})[7] - 1.0) < 1e-6, "大笑 → ≈1.0"
    out = m.map({"mouthFrownLeft": 0.6, "mouthFrownRight": 0.6})
    assert out[7] == 0.0, "强皱眉 → MouthSmile=0（嘴角向下拉到最大）"
    # pucker/funnel 不影响嘴型（撅嘴功能已移除）
    assert abs(m.map({"mouthPucker": 1.0})[7] - 0.5) < 1e-9


def test_eye_blink_amplified():
    """eyeBlink 放大（鼓脸同款）：弱 raw 也比 raw 更闭；睁眼=1，全闭≈0。"""
    m = _real_mapper()

    assert abs(m.map({})[11] - 1.0) < 1e-9, "睁眼 → EyeOpen=1"
    v = m.map({"eyeBlinkRight": 0.4})[11]
    assert 0.0 <= v < (1 - 0.4), "放大后应比 raw 更闭"
    assert m.map({"eyeBlinkRight": 0.9})[11] <= 0.05, "全闭 → EyeOpen≈0"


def test_cheek_puff_from_real_config():
    """鼓脸：raw 只有 0.4 左右，需放大到满值触发模型；且不应抬高 MouthOpen。"""
    m = _real_mapper()

    out = m.map({"cheekPuff": 0.6})
    assert 17 in out, "CheekPuff 应被发送"
    assert out[17] == 1.0, "raw 0.6 → 应放大到 1.0"
    assert 0 < m.map({"cheekPuff": 0.3})[17] < 1, "raw 0.3 → 部分放大"
    assert m.map({"cheekPuff": 0.05})[17] == 0.0, "安静时（raw<0.12）不鼓脸"

    # 鼓脸不应让 MouthOpen 变（官方 app 鼓脸时 MouthOpen≈0）
    rest = m.map({})[8]
    puff = m.map({"cheekPuff": 0.6, "jawOpen": 0.05})[8]
    assert abs(puff - rest) < 1e-9, "鼓脸不应抬嘴（官方 MouthOpen≈0）"


def test_orientation_correction():
    """朝向矫正：横屏 yaw↔pitch 交换 + roll 基线归一化，倒置 ±π 回绕不跳变。"""
    import math

    from mapper import _ORIENT_CORRECTION, _orient_head

    # landscape_right: yaw=-pitch, pitch=yaw；roll 去 -π/2 基线
    m, rb, rs = _ORIENT_CORRECTION["landscape_right"]
    y, p, r = _orient_head(0.1, 0.2, -math.pi / 2 + 0.5, m, rb, rs)
    assert abs(y + 0.2) < 1e-9 and abs(p - 0.1) < 1e-9, "yaw=-pitch, pitch=yaw"
    assert abs(r - 0.5) < 1e-9, "roll 去基线后应等于 0.5"

    # upside_down: 跨 ±π 回绕不跳变（roll 从 +π 到 -π 都是同一角度）
    m, rb, rs = _ORIENT_CORRECTION["upside_down"]
    y, p, r1 = _orient_head(0.1, 0.2, math.pi - 0.1, m, rb, rs)
    _, _, r2 = _orient_head(0.1, 0.2, -math.pi + 0.1, m, rb, rs)
    assert abs(y + 0.1) < 1e-9 and abs(p + 0.2) < 1e-9, "yaw/pitch 取反"
    assert abs(r1) < 0.2 and abs(r2) < 0.2, "跨 ±π 不应跳变"
    assert abs(r1 + r2) < 0.3, "±π 两侧应接近同一个角度"

    # portrait: 恒等
    m, rb, rs = _ORIENT_CORRECTION["portrait"]
    y, p, r = _orient_head(0.1, 0.2, 0.3, m, rb, rs)
    assert abs(y - 0.1) < 1e-9 and abs(p - 0.2) < 1e-9 and abs(r - 0.3) < 1e-9


def test_mouthx_side_pull():
    """嘴往一边提：对齐官方符号 = 嘴往主体左边 → MouthX 负。"""
    m = _real_mapper()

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
