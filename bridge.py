"""VTS × Live Link Face 桥接器入口（编排层）。

链路：Live Link Face (iPhone, UDP 11111) → livelink_udp 收帧 → mapper 映射 →
      vts_client 发送 → VTube Studio (TCP 25565)。

本模块只做装配和循环编排，具体逻辑在各子模块：
- 帧编解码   : livelink_frame
- UDP 收包   : livelink_udp
- 参数映射   : mapper
- VTS 协议   : vts_client
- 配置       : config

命令：
    python bridge.py               正常运行
    python bridge.py --check       配置/映射自检（合成一帧看输出）
    python bridge.py --diag        纯 UDP 监听诊断（不连 VTS）
    python bridge.py --debug       运行 + 每 0.5s 打印关键 raw 值（校准用）
"""

from __future__ import annotations

import argparse
import logging
import sys
import time

import blendshape_order

from config import DEFAULT_CONFIG, load_config
from livelink_frame import decode_frame, pack_frame
from livelink_udp import LiveLinkFaceListener
from mapper import Mapper
from vts_client import VTSClient, build_payload

# 入口脚本直接运行时 __name__ 是 __main__，这里固定为 bridge，日志显示一致
log = logging.getLogger("bridge")


# ---------------------------------------------------------------- 基础设施

def _fix_console() -> None:
    """Windows 控制台默认 cp936，强制 stdout/stderr 用 UTF-8 输出中文。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass


def _setup_logging(debug: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(asctime)s %(levelname)-7s [%(name)s] %(message)s",
        datefmt="%H:%M:%S",
    )


# ---------------------------------------------------------------- 子命令

def run_check(cfg: dict) -> None:
    """自检：合成一帧标准 blendshape，跑一遍映射打印结果。"""
    cfg.setdefault("blink_smoothing", {})["enabled"] = False  # 关掉有状态平滑，只看原始映射
    mapper = Mapper(cfg)

    sample = {
        "jawOpen": 0.8, "mouthSmileLeft": 0.3, "mouthSmileRight": 0.5,
        "eyeBlinkLeft": 0.0, "eyeBlinkRight": 1.0,
        "browInnerUp": 0.4, "browDownLeft": 0.0, "browDownRight": 0.0,
        "eyeLookInLeft": 0.1, "eyeLookOutLeft": 0.0,
        "cheekPuff": 0.45,
        "mouthLeft": 0.0, "mouthRight": 0.5,
        "headYaw": 0.2, "headPitch": -0.1, "headRoll": 0.05,
    }
    bs = dict.fromkeys(blendshape_order.BLEND_SHAPE_NAMES, 0.0)
    bs.update(sample)

    out = mapper.map(bs)
    print("=== 自检输出（p → value）===")
    for p, v in sorted(out.items()):
        print(f"  p={p:>2}  {v:+.4f}")

    decoded = decode_frame(pack_frame(bs))
    print(f"\n帧往返解析一致: {decoded is not None and abs(decoded['jawOpen'] - 0.8) < 1e-6}")
    print("\n配置加载 OK。")


def run_diag(cfg: dict) -> None:
    """纯监听诊断：只开 UDP，不连 VTS，把收到的包和统计打出来。"""
    llf = cfg["livelink"]
    listener = LiveLinkFaceListener(
        udp_port=int(llf.get("udp_port", 11111)),
        bind_ip=llf.get("bind", "0.0.0.0"),
    )
    listener.start()
    log.info("诊断模式：只监听 UDP %d，不连 VTS。Ctrl+C 退出。", listener.udp_port)
    last_total = 0
    try:
        while True:
            time.sleep(2)
            s = listener.get_stats()
            rate = s["total_packets"] - last_total
            last_total = s["total_packets"]
            log.info(
                "最近2秒 +%d 包 | 累计 %d 包 / 解码 %d / 拒绝 %d",
                rate, s["total_packets"], s["total_decoded"], s["total_rejected"],
            )
    except KeyboardInterrupt:
        pass
    finally:
        listener.stop()
    log.info("诊断结束。请把上面的日志贴出来分析。")


# ---------------------------------------------------------------- 主循环

def run(cfg: dict, debug: bool = False) -> None:
    llf = cfg["livelink"]
    vts = cfg["vts"]
    fps = min(60, max(1, int(cfg.get("fps", 30))))
    timeout_s = float(llf.get("timeout_s", 1.0))

    listener = LiveLinkFaceListener(
        udp_port=int(llf.get("udp_port", 11111)),
        bind_ip=llf.get("bind", "0.0.0.0"),
    )
    mapper = Mapper(cfg)
    client = VTSClient(vts.get("host", "127.0.0.1"), int(vts.get("port", 25565)))

    listener.start()
    log.info("目标 VTS: %s:%d, 发送频率 %d fps", vts.get("host"), int(vts.get("port")), fps)

    interval = 1.0 / fps
    last_connect_try = 0.0
    was_connected = False
    last_debug_print = 0.0
    try:
        while True:
            t0 = time.time()
            frame = None

            face_present = listener.is_face_present(timeout_s)
            if face_present:
                frame = listener.get_latest()
                data = mapper.map(frame) if frame is not None else {}
            else:
                data = {}

            # 断线重连（每 2s 试一次，不阻塞主循环）
            if not client.connected and (t0 - last_connect_try) >= 2.0:
                last_connect_try = t0
                client.connect()
            if client.connected and not was_connected:
                log.info("已连接到 VTube Studio，开始发送跟踪数据")
            if not client.connected and was_connected:
                log.warning("与 VTube Studio 的连接断开")
            was_connected = client.connected

            if client.connected:
                client.send(build_payload(face_present, data))

            # 校准调试：每 0.5s 打印关键 raw 值
            if debug and frame is not None and (t0 - last_debug_print) >= 0.5:
                last_debug_print = t0
                log.info(
                    "DBG yaw=%+.3f pitch=%+.3f roll=%+.3f | "
                    "blinkL=%.2f blinkR=%.2f | smL=%.2f smR=%.2f | jawOpen=%.2f | "
                    "cheekPuff=%.2f pucker=%.2f funnel=%.2f mouthL=%.2f mouthR=%.2f | "
                    "angleX=%+.1f eyeOL=%.2f eyeOR=%.2f cheekOut=%.2f",
                    frame.get("headYaw", 0.0), frame.get("headPitch", 0.0), frame.get("headRoll", 0.0),
                    frame.get("eyeBlinkLeft", 0.0), frame.get("eyeBlinkRight", 0.0),
                    frame.get("mouthSmileLeft", 0.0), frame.get("mouthSmileRight", 0.0),
                    frame.get("jawOpen", 0.0),
                    frame.get("cheekPuff", 0.0), frame.get("mouthPucker", 0.0), frame.get("mouthFunnel", 0.0),
                    frame.get("mouthLeft", 0.0), frame.get("mouthRight", 0.0),
                    data.get(4, 0.0), data.get(11, 0.0), data.get(12, 0.0), data.get(17, 0.0),
                )

            # 按目标 fps 节拍
            elapsed = time.time() - t0
            if elapsed < interval:
                time.sleep(interval - elapsed)
    except KeyboardInterrupt:
        log.info("收到 Ctrl+C，退出")
    finally:
        listener.stop()
        client.close()


# ---------------------------------------------------------------- 入口

def main() -> int:
    ap = argparse.ArgumentParser(description="VTS × Live Link Face 桥接器")
    ap.add_argument("--config", default=DEFAULT_CONFIG, help="配置文件路径")
    ap.add_argument("--check", action="store_true", help="只做自检，不运行")
    ap.add_argument("--diag", action="store_true", help="纯 UDP 监听诊断，不连 VTS")
    ap.add_argument("--debug", action="store_true", help="实时打印关键 raw 值（校准用）")
    args = ap.parse_args()

    _fix_console()
    # --debug / --diag 开启 DEBUG 级别，显示 UDP 诊断窗口、包统计、丢包提示等
    _setup_logging(debug=args.debug or args.diag)
    try:
        cfg = load_config(args.config)
    except Exception as exc:  # noqa: BLE001
        log.error("配置文件加载失败: %s", exc)
        return 1

    if args.check:
        run_check(cfg)
        return 0
    if args.diag:
        run_diag(cfg)
        return 0

    run(cfg, debug=args.debug)
    return 0


if __name__ == "__main__":
    sys.exit(main())
