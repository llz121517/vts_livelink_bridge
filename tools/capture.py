"""抓取官方 VTS iOS app 的 TCP 跟踪数据（黑盒测试）。

原理：中间人代理。
    iOS app → capture(默认监听 25566) → 转发 → VTS(25565)
双向转发并解码 TelepathyVTS 分帧（4 字节大端长度前缀 + JSON），
实时打印官方 app 发来的每个跟踪参数（参数名: 值）。

用法：
  1. 打开 VTS，跟踪服务器保持 25565
  2. 运行:  python capture.py                 # 默认 25566 → 127.0.0.1:25565
  3. iPhone 上打开官方 VTS iOS app，连接目标 IP 填本机局域网 IP、端口填 25566
  4. 对着手机做表情（中性脸/笑/撅嘴/鼓脸/吐舌…），终端打印 app 实际发的数据
  5. 关键：做"撅嘴/鼓脸"时看 MouthSmile / CheekPuff 等参数怎么变
  6. Ctrl+C 退出；可用 --save 同时把原始 JSON 存下来
"""

from __future__ import annotations

import argparse
import json
import socket
import struct
import sys
import threading
import time
from datetime import datetime
from typing import Optional

# FaceTrackingParam 枚举（p 整数 → 名称），见反编译 FaceTrackingParamInfo.cs
PARAM_NAMES: list[str] = [
    "UnknownParameter", "FacePositionX", "FacePositionY", "FacePositionZ",
    "FaceAngleX", "FaceAngleY", "FaceAngleZ", "MouthSmile", "MouthOpen",
    "Brows", "TongueOut", "EyeOpenLeft", "EyeOpenRight", "EyeLeftX", "EyeLeftY",
    "EyeRightX", "EyeRightY", "CheekPuff", "FaceAngry", "BrowLeftY", "BrowRightY",
    "MousePositionX", "MousePositionY", "VoiceVolume", "VoiceFrequency",
    "VoiceVolumePlusMouthOpen", "VoiceFrequencyPlusMouthSmile", "MouthX",
    "HandLeftFound", "HandRightFound", "BothHandsFound", "HandDistance",
    "HandLeftPositionX", "HandLeftPositionY", "HandLeftPositionZ",
    "HandRightPositionX", "HandRightPositionY", "HandRightPositionZ",
    "HandLeftAngleX", "HandLeftAngleZ", "HandRightAngleX", "HandRightAngleZ",
    "HandLeftOpen", "HandRightOpen",
    "HandLeftFinger_1_Thumb", "HandLeftFinger_2_Index", "HandLeftFinger_3_Middle",
    "HandLeftFinger_4_Ring", "HandLeftFinger_5_Pinky",
    "HandRightFinger_1_Thumb", "HandRightFinger_2_Index", "HandRightFinger_3_Middle",
    "HandRightFinger_4_Ring", "HandRightFinger_5_Pinky",
    "VoiceA", "VoiceI", "VoiceU", "VoiceE", "VoiceO", "VoiceSilence",
    "MocopiConnected", "MocopiHipAngleZ", "MocopiAngleX", "MocopiAngleY",
    "MocopiAngleZ", "MocopiBodyAngleX", "MocopiBodyAngleY", "MocopiBodyAngleZ",
    "MocopiBodyPositionX", "MocopiBodyPositionY", "MocopiBodyPositionZ",
    "MocopiUpperArmLeftAngleY", "MocopiUpperArmLeftAngleZ",
    "MocopiUpperArmRightAngleY", "MocopiUpperArmRightAngleZ",
    "MocopiLowerArmLeftAngleX", "MocopiLowerArmLeftAngleY", "MocopiLowerArmLeftAngleZ",
    "MocopiLowerArmRightAngleX", "MocopiLowerArmRightAngleY", "MocopiLowerArmRightAngleZ",
    "MocopiUpperLegLeftAngleY", "MocopiUpperLegLeftAngleZ",
    "MocopiUpperLegRightAngleY", "MocopiUpperLegRightAngleZ",
    "MocopiLowerLegLeftAngleY", "MocopiLowerLegLeftAngleZ",
    "MocopiLowerLegRightAngleY", "MocopiLowerLegRightAngleZ",
    "ControllerStickLeftX", "ControllerStickLeftY", "ControllerStickRightX",
    "ControllerStickRightY", "ControllerStickPressLeft", "ControllerStickPressRight",
    "ControllerDPadX", "ControllerDPadY", "ControllerTriangle", "ControllerCross",
    "ControllerSquare", "ControllerCircle", "ControllerShoulderLeft",
    "ControllerShoulderRight", "ControllerTriggerLeft", "ControllerTriggerRight",
    "ControllerOptionLeft", "ControllerOptionRight", "ControllerHome",
    "ControllerTouchPadPress", "ControllerButtonsAnyLeft", "ControllerButtonsAnyRight",
    "ControllerButtonCountLeft", "ControllerButtonCountRight", "ControllerLean",
    "ControllerThumbPosLeft", "ControllerThumbPosRight", "ControllerFingerPosLeft",
    "ControllerFingerPosRight", "ControllerTouchPadTouchCount",
    "ControllerTouchPadFingerLeftActive", "ControllerTouchPadFingerRightActive",
    "ControllerTouchPadFingerLeftX", "ControllerTouchPadFingerLeftY",
    "ControllerTouchPadFingerRightX", "ControllerTouchPadFingerRightY",
    "ControllerOrientationX", "ControllerOrientationY", "ControllerOrientationZ",
]

MAX_MSG = 65535


def _read_exact(sock: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("连接关闭")
        buf += chunk
    return buf


def read_msg(sock: socket.socket) -> Optional[bytes]:
    """读一条 TelepathyVTS 消息：4 字节大端长度 + payload。"""
    header = _read_exact(sock, 4)
    (length,) = struct.unpack(">i", header)
    if length < 0 or length > MAX_MSG:
        raise ValueError(f"非法长度 {length}")
    return _read_exact(sock, length)


def write_msg(sock: socket.socket, payload: bytes) -> None:
    sock.sendall(struct.pack(">i", len(payload)) + payload)


def _pname(p) -> str:
    # p 可能是 int 或字符串枚举名（兼容两种情况）
    if isinstance(p, str):
        try:
            return PARAM_NAMES[int(p)]
        except (ValueError, IndexError):
            return p  # 名字字符串
    try:
        return PARAM_NAMES[p]
    except (TypeError, IndexError):
        return f"?{p}"


def _pid(p) -> int:
    if isinstance(p, str):
        try:
            return int(p)
        except ValueError:
            # 枚举名字 → 数值（遍历 PARAM_NAMES）
            for i, n in enumerate(PARAM_NAMES):
                if n == p:
                    return i
            return -1
    try:
        return int(p)
    except (TypeError, ValueError):
        return -1


def _fmt_data(data) -> tuple[str, int, bool]:
    """格式化 Data。返回 (显示字符串, 参数总数, 是否含 CheekPuff)。

    始终显示 CheekPuff(p=17)，即使值为 0，用于判断官方 app 是否发送。
    """
    if not data:
        return "(空)", 0, False
    face_ids = set(range(1, 28)) | {54, 55, 56, 57, 58, 59}  # 位置/角度/表情/语音口型
    always_show = {17}  # CheekPuff 永远显示
    parts = []
    has_puff = False
    for d in data:
        pid = _pid(d.get("p", -1))
        if pid == 17:
            has_puff = True
        try:
            v = float(d.get("v", 0.0))
        except (TypeError, ValueError):
            v = 0.0
        if pid in face_ids and (abs(v) > 0.004 or pid in always_show):
            parts.append(f"{_pname(d.get('p'))}={v:.3f}")
    txt = "  ".join(parts) if parts else "(全部为0)"
    if not has_puff:
        txt += "  [无CheekPuff]"
    return txt, len(data), has_puff


def _log_dir(direction: str, payload: bytes, save_file, verbose: bool) -> None:
    try:
        msg = json.loads(payload.decode("utf-8"))
    except Exception as exc:
        print(f"[{direction}] 无法解析JSON: {exc} payload前64={payload[:64]!r}")
        return

    found = msg.get("found", False)
    mtype = msg.get("Type", "?")
    cmd = msg.get("Command", 0)
    t = msg.get("Time", 0)
    ts = datetime.now().strftime("%H:%M:%S.") + f"{datetime.now().microsecond // 1000:03d}"
    txt, count, has_puff = _fmt_data(msg.get("Data"))
    line = (f"[{ts}] {direction} found={found} Type={mtype} Command={cmd} "
            f"ΔT={time.time()*1000 - t:.0f}ms | {txt}  [共{count}参数]")
    print(line, flush=True)
    if save_file:
        save_file.write(f"{ts} {direction} " + json.dumps(msg, ensure_ascii=False) + "\n")
        save_file.flush()
    if verbose:
        print("  RAW:", json.dumps(msg, ensure_ascii=False)[:400])


def _forward(src: socket.socket, dst: socket.socket, direction: str,
             save_file, verbose: bool, stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            payload = read_msg(src)
        except (ConnectionError, OSError, ValueError) as exc:
            if not stop.is_set():
                print(f"[{direction}] 连接结束: {exc}", flush=True)
            break
        if payload is None:
            break
        _log_dir(direction, payload, save_file, verbose)
        try:
            write_msg(dst, payload)
        except OSError as exc:
            print(f"[{direction}] 转发失败: {exc}", flush=True)
            break


def main() -> int:
    ap = argparse.ArgumentParser(description="抓取官方 VTS iOS app 跟踪数据（代理）")
    ap.add_argument("--listen-port", type=int, default=25566, help="代理监听端口（app 连这里）")
    ap.add_argument("--vts-host", default="127.0.0.1")
    ap.add_argument("--vts-port", type=int, default=25565, help="VTS 跟踪服务器端口")
    ap.add_argument("--save", default="", help="同时把原始 JSON 追加写入该文件")
    ap.add_argument("--verbose", action="store_true", help="每条消息再打印原始 JSON")
    args = ap.parse_args()

    save_file = open(args.save, "a", encoding="utf-8") if args.save else None
    print(f"代理监听 :{args.listen_port} → VTS {args.vts_host}:{args.vts_port}")
    print("在 iOS 官方 VTS app 里把连接目标改成 本机IP:{args.listen_port}，然后做表情。")
    print("Ctrl+C 退出。\n")

    listen = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listen.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listen.bind(("0.0.0.0", args.listen_port))
    listen.listen(1)

    stop = threading.Event()
    try:
        while True:
            app_sock, addr = listen.accept()
            print(f"\n=== 官方 app 已连接: {addr[0]}:{addr[1]} ===", flush=True)
            # 上游连接 VTS（失败则重试）
            vts_sock = None
            while vts_sock is None and not stop.is_set():
                try:
                    vts_sock = socket.create_connection((args.vts_host, args.vts_port), timeout=3)
                    print(f"已连接 VTS {args.vts_host}:{args.vts_port}", flush=True)
                except OSError:
                    print("VTS 未就绪，2 秒后重试…（确保 VTS 跟踪服务器已打开）", flush=True)
                    time.sleep(2)
            if vts_sock is None:
                break
            app_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            vts_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

            t1 = threading.Thread(target=_forward, args=(
                app_sock, vts_sock, "app→VTS", save_file, args.verbose, stop), daemon=True)
            t2 = threading.Thread(target=_forward, args=(
                vts_sock, app_sock, "VTS→app", save_file, args.verbose, stop), daemon=True)
            t1.start(); t2.start()
            t1.join(); t2.join()
            print("=== 连接断开，等待官方 app 重新连接… ===", flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        listen.close()
        if save_file:
            save_file.close()
        print("\n捕获结束。把上面 app→VTS 的日志贴出来分析。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
