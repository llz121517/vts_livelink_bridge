"""配置加载。

从 YAML 文件读取桥接器配置，并为缺失的顶层段补默认值，
保证调用方（mapper / listener / client）不需要关心字段是否为空。
"""

from __future__ import annotations

from typing import Any

import yaml

DEFAULT_CONFIG = "config.yaml"

_DEFAULTS: dict[str, Any] = {
    "livelink": {"udp_port": 11111, "bind": "0.0.0.0", "timeout_s": 1.0},
    "vts": {"host": "127.0.0.1", "port": 25565},
    "fps": 30,
    "head": {},
    "params": {},
    "blink_smoothing": {"enabled": False},
}


def load_config(path: str = DEFAULT_CONFIG) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}

    # 顶层段缺省补默认值，深层字段由各模块自行 get 兜底
    for key, default in _DEFAULTS.items():
        if isinstance(default, dict):
            merged = dict(default)
            if isinstance(cfg.get(key), dict):
                merged.update(cfg[key])
            cfg[key] = merged
        else:
            cfg.setdefault(key, default)
    return cfg
