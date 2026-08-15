"""ARKit blendshape → VTS FaceTrackingParam 映射。

职责：
- ``PARAM_ID``：VTS 跟踪参数枚举整数表（p → 名称），与反编译
  ``FaceTrackingParamInfo.cs`` 一致，只用面部相关子集。
- ``BlinkSmoother``：眨眼平滑（30fps 捕不到完整眨眼时强制补全，逻辑类似官方 app）。
- ``Mapper``：把一帧 ``{blendshape_name: float}`` 映射为 ``{p: float}``。

映射规则全部由 config.yaml 的 ``params``/``head``/``blink_smoothing`` 段驱动，
表达式用 ``expr.safe_eval`` 求值，改配置即可调参，无需改代码。
"""

from __future__ import annotations

import logging
import math
import time
from typing import Optional

from expr import safe_eval

log = logging.getLogger("mapper")

# FaceTrackingParam 枚举整数（见反编译 FaceTrackingParamInfo.cs），仅面部子集。
PARAM_ID: dict[str, int] = {
    "FacePositionX": 1,
    "FacePositionY": 2,
    "FacePositionZ": 3,
    "FaceAngleX": 4,
    "FaceAngleY": 5,
    "FaceAngleZ": 6,
    "MouthSmile": 7,
    "MouthOpen": 8,
    "Brows": 9,
    "TongueOut": 10,
    "EyeOpenLeft": 11,
    "EyeOpenRight": 12,
    "EyeLeftX": 13,
    "EyeLeftY": 14,
    "EyeRightX": 15,
    "EyeRightY": 16,
    "CheekPuff": 17,
    "FaceAngry": 18,
    "BrowLeftY": 19,
    "BrowRightY": 20,
    "MouthX": 27,
}

# 位置参数固定为 0（二进制流不含位移数据），但必须始终发送（VTS 内部会直接索引）。
_POSITION_PIDS = (1, 2, 3)

# 手机朝向 → 头部旋转矫正：(yaw/pitch 置换矩阵, roll 基线, roll 符号)。
# 真机抓包（orientation=portrait 直通）测得：
#   朝右横屏：往右转头 → LLF pitch、抬头 → LLF yaw、歪头 → LLF roll（yaw↔pitch 交换），
#     中性 roll=-π/2（手机横放泄漏），需补基线。
#   倒置：轴向不置换（转头→yaw、抬头→pitch、歪头→roll），
#     但中性 roll=+π 且欧拉角会在 ±π 处回绕（抬头时 roll 从 +π 跳到 -π），
#     需 roll 基线归一化 + 回绕处理，否则模型 angleZ 会瞬间 +30↔-30 跳变。
# 眼部/嘴部 blendshape 不受朝向影响，无需矫正。
_ORIENT_CORRECTION = {
    "portrait":        (((1, 0), (0, 1)), 0.0, 1.0),
    "landscape_right": (((0, -1), (1, 0)), -math.pi / 2, 1.0),   # yaw=-pitch, pitch=yaw, 去 -π/2 基线
    "landscape_left":  (((0, 1), (-1, 0)), math.pi / 2, 1.0),    # yaw=+pitch, pitch=-yaw（与右横相反）
    "upside_down":     (((-1, 0), (0, -1)), math.pi, -1.0),      # yaw/pitch 取反, roll 去 +π 基线 + 取反
}


def _wrap_pi(a: float) -> float:
    """把角度归一化到 (-π, π]，消除欧拉角 ±π 回绕跳变。"""
    while a > math.pi:
        a -= 2 * math.pi
    while a < -math.pi:
        a += 2 * math.pi
    return a


def _orient_head(yaw: float, pitch: float, roll: float, matrix, roll_baseline: float, roll_sign: float) -> tuple[float, float, float]:
    """按朝向置换矩阵 + roll 基线归一化/回绕，把设备系头部旋转转回竖屏系。"""
    m = matrix
    return (
        m[0][0] * yaw + m[0][1] * pitch,
        m[1][0] * yaw + m[1][1] * pitch,
        roll_sign * _wrap_pi(roll - roll_baseline),
    )


class BlinkSmoother:
    """眨眼平滑（作用在原始 eyeBlink：0=睁, 1=闭）。

    阈值触发 + **限速睁开**：
    - raw 闭合度 ≥ trigger → 判定眨眼，强制全闭并至少保持 hold_time
      （补全 30fps 漏采的瞬间眨眼）
    - 闭眼（闭合度上升）：瞬时跟随（眼睛能快速闭上）
    - 睁眼（闭合度下降）：**限速**，每秒最多睁开 1/open_time，任何来源都不跳变
      —— 睁眼动画基于"当前闭合位置"而非"触发后经过的时间"，
      所以慢速眯眼后睁眼也会平滑，不会瞬间跳开。
    """

    def __init__(self, close_time: float = 0.05, open_time: float = 0.15,
                 trigger: float = 0.35, release: float = 0.2,
                 hold_time: float = 0.08):
        self.close_time = close_time  # 保留兼容（闭眼为瞬时，未使用）
        self.open_time = open_time
        self.trigger = trigger
        self.release = release
        self.hold_time = hold_time  # 眨眼最小全闭保持时间（秒）
        self._active = False
        self._t = 0.0
        self._last_close = 0.0

    def update(self, raw_close: float, dt: float) -> float:
        if not self._active and raw_close >= self.trigger:
            self._active = True
            self._t = 0.0
        if self._active:
            self._t += max(dt, 0.0)
            # 眼睛已睁开 且 已保持足够久 → 结束强制，进入限速睁开
            if raw_close < self.release and self._t >= self.hold_time:
                self._active = False

        target = 1.0 if self._active else raw_close

        if target < self._last_close:
            # 睁眼：限速，每秒最多睁开 1/open_time
            max_open = dt / self.open_time
            close = max(target, self._last_close - max_open)
        else:
            close = target  # 闭眼：瞬时跟随
        self._last_close = close
        return close


class Mapper:
    """把一帧 blendshape dict 映射为 VTS 参数。"""

    def __init__(self, cfg: dict):
        self.head_cfg = cfg.get("head", {})
        self.param_cfg = cfg.get("params", {})
        self.blink_cfg = cfg.get("blink_smoothing", {}) or {}

        # 预编译每个参数的表达式
        self._param_specs: dict[str, tuple[str, tuple, float]] = {}
        for name, spec in self.param_cfg.items():
            if not isinstance(spec, dict) or not spec.get("enabled", True):
                continue
            if name not in PARAM_ID:
                log.warning("未知参数 %s，忽略", name)
                continue
            if "expr" not in spec:
                log.warning("参数 %s 缺少 expr，忽略", name)
                continue
            self._param_specs[name] = (
                spec["expr"],
                tuple(spec.get("clamp", ())),
                float(spec.get("threshold", 0.0)),
            )
        log.info("启用 %d 个跟踪参数", len(self._param_specs))

        # 眨眼平滑：每只眼一个追踪器，作用在原始 eyeBlink 上
        self._blink: Optional[dict[str, BlinkSmoother]] = None
        if self.blink_cfg.get("enabled", False):
            def _mk() -> BlinkSmoother:
                return BlinkSmoother(
                    close_time=float(self.blink_cfg.get("close_time", 0.05)),
                    open_time=float(self.blink_cfg.get("open_time", 0.15)),
                    trigger=float(self.blink_cfg.get("trigger", 0.35)),
                    release=float(self.blink_cfg.get("release", 0.2)),
                    hold_time=float(self.blink_cfg.get("hold_time", 0.08)),
                )
            self._blink = {"left": _mk(), "right": _mk()}
            log.info(
                "眨眼平滑已启用 (open=%.2fs hold=%.2fs trigger=%.2f release=%.2f)",
                float(self.blink_cfg.get("open_time", 0.15)),
                float(self.blink_cfg.get("hold_time", 0.08)),
                float(self.blink_cfg.get("trigger", 0.35)),
                float(self.blink_cfg.get("release", 0.2)),
            )
        self._last_time: Optional[float] = None

    def map(self, bs: dict) -> dict[int, float]:
        """bs: {blendshape_name: float}。返回 {p: value}。"""
        out: dict[int, float] = {}

        # dt（供眨眼平滑）：用单调时钟测两次 map 的间隔
        now = time.monotonic()
        dt = 0.033
        if self._last_time is not None:
            dt = now - self._last_time
        self._last_time = now

        # 拷贝一帧，便于原地修改（眨眼平滑 / 朝向矫正）
        bs = dict(bs)

        # 眨眼平滑先作用于原始 eyeBlink，再走 expr（含配置里的左右对调）
        if self._blink is not None:
            bs["eyeBlinkLeft"] = self._blink["left"].update(bs.get("eyeBlinkLeft", 0.0), dt)
            bs["eyeBlinkRight"] = self._blink["right"].update(bs.get("eyeBlinkRight", 0.0), dt)

        # 设备朝向矫正：横屏/倒置时把头部旋转轴转回竖屏系（含 roll 基线归一化 + 回绕）
        orientation = self.head_cfg.get("orientation", "portrait")
        if orientation != "portrait":
            matrix, roll_baseline, roll_sign = _ORIENT_CORRECTION.get(
                orientation, _ORIENT_CORRECTION["portrait"])
            y, p, r = _orient_head(
                bs.get("headYaw", 0.0), bs.get("headPitch", 0.0), bs.get("headRoll", 0.0),
                matrix, roll_baseline, roll_sign)
            bs["headYaw"], bs["headPitch"], bs["headRoll"] = y, p, r

        env = {k: v for k, v in bs.items()}

        # 头部角度（弧度 → 度，符号/缩放/夹取由配置控制）
        for angle_name, pid in (("angle_x", 4), ("angle_y", 5), ("angle_z", 6)):
            spec = self.head_cfg.get(angle_name, {})
            src = spec.get("source", "")
            sign = float(spec.get("sign", 1.0))
            scale = float(spec.get("scale", 1.0))
            clamp = spec.get("clamp", [-30, 30])
            v = math.degrees(bs.get(src, 0.0)) * sign * scale
            v = min(float(clamp[1]), max(float(clamp[0]), v))
            out[pid] = v

        # 位置固定为 0
        for pid in _POSITION_PIDS:
            out[pid] = 0.0

        # blendshape 参数
        for name, (expr, clamp, threshold) in self._param_specs.items():
            try:
                v = safe_eval(expr, env)
            except Exception as exc:  # noqa: BLE001 - 表达式问题不应中断主循环
                log.warning("表达式求值失败 %r: %s", expr, exc)
                v = 0.0
            if not (v == v):  # NaN
                v = 0.0
            # 噪声死区：低于 threshold 归零，并按增益补偿重映射，避免跳变
            if threshold > 0:
                v = min(1.0, max(0.0, (v - threshold) / (1.0 - threshold)))
            if clamp:
                v = min(float(clamp[1]), max(float(clamp[0]), v))
            out[PARAM_ID[name]] = v

        return out
