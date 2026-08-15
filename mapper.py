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


def _smoothstep(t: float) -> float:
    """0→1 三次 Hermite 平滑，带夹取。"""
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


class BlinkSmoother:
    """眨眼平滑（作用在原始 eyeBlink：0=睁, 1=闭）。

    阈值触发逻辑（简单可靠）：
    - raw 闭合度 ≥ trigger → 触发一次"完整眨眼"，强制闭到 1
    - 闭眼期间若 raw 确实还闭着（≥ release）→ 保持全闭（长眨眼）
    - raw 已睁开 → 按 open_time 平滑睁开；即使 30fps 漏采到完整眨眼也会补全
    """

    def __init__(self, close_time: float = 0.05, open_time: float = 0.15,
                 trigger: float = 0.35, release: float = 0.2):
        self.close_time = close_time
        self.open_time = open_time
        self.trigger = trigger
        self.release = release
        self._active = False
        self._t = 0.0

    def update(self, raw_close: float, dt: float) -> float:
        if not self._active:
            if raw_close >= self.trigger:
                self._active = True
                # 触发时眼睛已确实闭合 → 跳过闭合斜坡直接全闭（避免闪开一下）；
                # 否则从 0 走闭合斜坡。
                self._t = self.close_time if raw_close >= self.release else 0.0
            else:
                return raw_close  # 未触发：原样透传，部分闭合如实显示
        else:
            self._t += max(dt, 0.0)
            total = self.close_time + self.open_time
            if self._t >= total and raw_close < self.release:
                self._active = False

        if self._t < self.close_time:
            # 闭合斜坡（只在"触发时尚未真正闭合"的短暂眨眼场景出现）
            return _smoothstep(self._t / self.close_time)

        if raw_close >= self.release:
            # 眼睛仍闭着 → 保持全闭，等睁开再平滑复位
            return 1.0

        k = (self._t - self.close_time) / self.open_time
        return 1.0 - _smoothstep(k)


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
                    float(self.blink_cfg.get("close_time", 0.05)),
                    float(self.blink_cfg.get("open_time", 0.15)),
                    float(self.blink_cfg.get("trigger", 0.35)),
                    float(self.blink_cfg.get("release", 0.2)),
                )
            self._blink = {"left": _mk(), "right": _mk()}
            log.info(
                "眨眼平滑已启用 (close=%.2fs open=%.2fs trigger=%.2f release=%.2f)",
                float(self.blink_cfg.get("close_time", 0.05)),
                float(self.blink_cfg.get("open_time", 0.15)),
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

        # 眨眼平滑先作用于原始 eyeBlink，再走 expr（含配置里的左右对调）
        if self._blink is not None:
            bs = dict(bs)
            bs["eyeBlinkLeft"] = self._blink["left"].update(bs.get("eyeBlinkLeft", 0.0), dt)
            bs["eyeBlinkRight"] = self._blink["right"].update(bs.get("eyeBlinkRight", 0.0), dt)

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
