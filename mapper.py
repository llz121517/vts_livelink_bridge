"""ARKit blendshape → VTS FaceTrackingParam 映射。

读取 config.yaml 中的映射规则，把一帧 blendshape 字典转成
``{FaceTrackingParam 枚举整数: float}`` 字典，供 VTS 网络协议使用。

每个参数由一条 ``expr`` 定义（安全表达式，只允许算术 + 白名单函数），
支持在配置文件里调整符号/缩放/夹取，无需改代码。
"""

from __future__ import annotations

import ast
import logging
import math
from typing import Optional

log = logging.getLogger("mapper")

# FaceTrackingParam 枚举整数（见反编译 FaceTrackingParamInfo.cs）
# 只用面部相关子集。
PARAM_ID = {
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

_FUNCS = {
    "max": max,
    "min": min,
    "abs": abs,
    "sum": sum,
    "avg": lambda *a: sum(a) / len(a),
    "sqrt": math.sqrt,
    "degrees": math.degrees,
    "radians": math.radians,
    "round": round,
    "clamp01": lambda v: min(1.0, max(0.0, v)),
    "clamp": lambda v, lo, hi: min(hi, max(lo, v)),
}

_BIN_OPS = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
    ast.Pow: lambda a, b: a ** b,
}


def safe_eval(expr: str, env: dict) -> float:
    """安全求值一个算术表达式。

    只允许数字常量、算术运算、对 blendshape 名的查找，
    以及白名单函数（max/min/clamp01/degrees...）。不允许属性访问/下标/字符串。
    """
    node = ast.parse(expr, mode="eval")
    return _eval(node.body, env)


def _eval(node, env: dict) -> float:
    if isinstance(node, ast.Constant):
        return float(node.value)
    if isinstance(node, ast.Name):
        # env 里缺 key（本帧未解析出该 blendshape）→ 视为 0，不报错
        return env.get(node.id, 0.0)
    if isinstance(node, ast.BinOp):
        return _BIN_OPS[type(node.op)](_eval(node.left, env), _eval(node.right, env))
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.USub):
            return -_eval(node.operand, env)
        if isinstance(node.op, ast.UAdd):
            return _eval(node.operand, env)
        raise ValueError(f"不支持的运算符 {type(node.op).__name__}")
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id in _FUNCS:
            args = [_eval(a, env) for a in node.args]
            return _FUNCS[node.func.id](*args)
        raise ValueError("表达式里只能用白名单函数")
    raise ValueError(f"表达式里有不允许的节点: {type(node).__name__}")


class Mapper:
    """把一帧 blendshape dict 映射为 VTS 参数。"""

    def __init__(self, cfg: dict):
        self.head_cfg = cfg.get("head", {})
        self.param_cfg = cfg.get("params", {})

        # 预编译每个参数的表达式
        self._param_specs = {}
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
            )
        log.info("启用 %d 个跟踪参数", len(self._param_specs))

    def map(self, bs: dict) -> dict[int, float]:
        """bs: {blendshape_name: float}。返回 {p: value}。"""
        out: dict[int, float] = {}

        # 头部角度（弧度 → 度，符号/夹取由配置控制）
        env = {k: v for k, v in bs.items()}
        for angle_name, pid in (("angle_x", 4), ("angle_y", 5), ("angle_z", 6)):
            spec = self.head_cfg.get(angle_name, {})
            src = spec.get("source", "")
            sign = float(spec.get("sign", 1.0))
            scale = float(spec.get("scale", 1.0))
            clamp = spec.get("clamp", [-30, 30])
            v = math.degrees(bs.get(src, 0.0)) * sign * scale
            v = min(float(clamp[1]), max(float(clamp[0]), v))
            out[pid] = v

        # 位置固定为 0（二进制流无位移数据）
        out[1] = 0.0
        out[2] = 0.0
        out[3] = 0.0

        # blendshape 参数
        for name, (expr, clamp) in self._param_specs.items():
            try:
                v = safe_eval(expr, env)
            except Exception as exc:  # noqa: BLE001 - 表达式问题不应中断主循环
                log.warning("表达式求值失败 %r: %s", expr, exc)
                v = 0.0
            if not (v == v):  # NaN
                v = 0.0
            if clamp:
                v = min(float(clamp[1]), max(float(clamp[0]), v))
            out[PARAM_ID[name]] = v

        return out


def load_config(path: str) -> dict:
    import yaml

    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}
