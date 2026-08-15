"""安全表达式求值。

config.yaml 里的参数映射 ``expr`` 用这个求值：只允许数字常量、算术运算、
对 blendshape 名的查找、以及白名单函数。禁止属性访问/下标/字符串等，
保证配置文件不构成任意代码执行面。

可用函数：max/min/abs/sum/avg/sqrt/round/degrees/radians/clamp01/clamp(v,lo,hi)。
"""

from __future__ import annotations

import ast
import math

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
    """对算术表达式求值。env 提供 blendshape 名 → 值 的查找表。"""
    node = ast.parse(expr, mode="eval")
    return _eval(node.body, env)


def _eval(node, env: dict) -> float:
    if isinstance(node, ast.Constant):
        return float(node.value)
    if isinstance(node, ast.Name):
        # env 缺 key（本帧未解析出该 blendshape）→ 视为 0，不报错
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
