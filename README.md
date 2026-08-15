# VTS × Live Link Face 桥接器

用 **Epic Live Link Face**（iPhone，ARKit 面捕）替代 VTube Studio 自带的 iPhone 面捕前端。

原理（方案 A：伪装成 VTS iOS app）：桥接器监听 Live Link Face 的 UDP 数据，把 ARKit
blendshape 转成 VTS 跟踪参数，然后**模拟 iOS app 连上 VTS PC 端 TCP 25565 服务器**发 JSON。
VTS 把它当真实 iPhone 处理，走原生 iOS 管线，**不需要改动 VTS 任何文件**。

```
Live Link Face (iPhone, UDP 11111)  ──►  bridge.py  ──►  VTube Studio (TCP 25565)
     二进制帧(ARKit 52 + head旋转)       解析→映射→JSON     当作"iPhone"驱动 Live2D
```

## 安装

```powershell
cd E:\Documents\Projects\Python\vts_livelink_bridge
python -m venv .venv
.venv\Scripts\activate        # 激活后 pip 装到虚拟环境
pip install -r requirements.txt
```

## 运行

1. 先开 VTube Studio：**Settings → Tracking → 打开 iPhone/ARKit 跟踪（网络服务器）**，端口保持 `25565`。
   看到状态变成 "server online and clients connected" 即服务器就绪。
2. 运行桥接器：
   ```powershell
   .venv\Scripts\python bridge.py
   ```
3. iPhone 上打开 Live Link Face → Settings → **Live Link** → 填 PC 的局域网 IP，端口 `11111` → 开始发送。
4. 加载模型。张嘴、转头、眨眼，应看到模型响应。

### 自检（不连 VTS）

```powershell
.venv\Scripts\python bridge.py --check
```
会合成一帧标准数据跑一遍解析+映射，打印每个 VTS 参数值，确认环境正常。

## 配置（config.yaml）

| 项 | 说明 |
|---|---|
| `livelink.udp_port` | Live Link Face 端口（默认 11111） |
| `livelink.timeout_s` | 超过该秒数无新帧判定"丢脸" |
| `vts.host/port` | VTS 跟踪服务器（默认 127.0.0.1:25565） |
| `fps` | 发送频率（30~60） |
| `head.angle_x/y/z` | 头部角度：`source`（headYaw/Pitch/Roll）、`sign`（符号）、`clamp` |
| `head.orientation` | 手机朝向：`portrait`/`landscape_right`/`landscape_left`/`upside_down`，横屏/倒置时自动把头部旋转轴转回竖屏系 |
| `params.<名>` | 表情参数表达式：`expr`、`enabled`、`clamp`、`threshold` |
| `blink_smoothing` | 眨眼平滑（强制完整眨眼）参数，见下 |

表达式里可用全部 blendshape 名 + 白名单函数：
`max/min/abs/sum/avg/sqrt/round/degrees/radians/clamp01/clamp(v,lo,hi)`。

### 后处理（两个可配置特性）

1. **参数级 `threshold`（噪声死区）**——每个参数都可加，例如：
   ```yaml
   MouthOpen: {expr: "jawOpen", threshold: 0.15, clamp: [0, 1]}
   ```
   低于 `threshold` 的输入归零，并按增益补偿重映射（`(v-th)/(1-th)`），
   避免厚嘴唇/口型松弛导致"嘴一直张着"的误判。数值可调到实际闭嘴时的 jawOpen 底噪。

2. **`blink_smoothing`（眨眼平滑）**——作用在原始 eyeBlink 上（0=睁 1=闭）：
   - 闭合度 ≥ `trigger` → 判定眨眼，强制闭到 1，至少保持 `hold_time`
     （补全 30fps 漏采的瞬间眨眼）
   - 眼睛确实还闭着（≥ `release`）→ 保持全闭
   - **睁眼一律限速**：每秒最多睁开 1/`open_time`，慢速眯眼后睁眼也平滑，不跳变
   - 作用在 raw 值上，不影响 `params` 里调好的左右眼对调

## 校准（轴方向/符号）

头部角度轴映射来自 `head` 段，默认 `headYaw→angle_x, headPitch→angle_y, headRoll→angle_z`。

- 转头方向反了 → 改对应 `sign` 为 `-1`
- 轴错位（抬头变成歪头）→ 交换 `source`（如 `angle_x: {source: headRoll}`）

表情参数在 VTS 里每个模型默认映射可能有差异，用 `params` 段的表达式微调。

### 手机朝向（横屏 / 倒置）

LLF 在横屏/倒置时仍能识脸，但头部旋转轴还是竖屏系的，手机一转 90° 轴就乱了
（转头变抬头、前后/左右对调）。在 `head.orientation` 选对应朝向即可自动转回竖屏系
（含 roll 基线补偿和 ±π 回绕处理，倒置时歪头不会跳变）：

- `portrait`：竖屏（默认）
- `landscape_right`：朝右横屏
- `landscape_left`：朝左横屏
- `upside_down`：倒置

## 黑盒抓包（对照官方 app 行为）

想看官方 VTS iOS app 到底发了哪些参数值（比如鼓脸怎么映射），用中间人代理：

1. 打开 VTS，跟踪服务器保持 25565
2. `python tools/capture.py`（代理监听 25566 → 转发到 25565）
3. iPhone 官方 VTS app 连接目标改为 **本机 IP:25566**
4. 对着手机做表情，终端实时打印 app 发的每个跟踪参数（`参数名: 值`）
5. 可用 `--save 文件.txt` 同时存原始 JSON

## 测试

```powershell
.venv\Scripts\python tests\test_frame.py    # 帧编解码单测（合成帧）
.venv\Scripts\python tests\test_mapper.py   # 映射/阈值/眨眼平滑/朝向单测
.venv\Scripts\python tests\test_e2e.py      # 端到端：解析→映射→JSON，mock TCP 服务器验证
```

## 常见问题

- **Live Link Face 连不上 / 模型没反应**：先跑诊断看包有没有到、能不能解析：
  ```powershell
  .venv\Scripts\python bridge.py --diag
  ```
  让 iPhone 上的 Live Link Face 开始发送，看日志：
  - **一直 0 个包** → 网络/防火墙问题：Windows 防火墙放行 `python.exe`（或 UDP 11111 入站）；
    确认 iPhone 上 Live Link Face 的 **目标 IP = 本机局域网 IP**、**端口 11111**、且开始发送了。
  - **有包但显示"拒绝"** → 帧格式问题：把日志里前 24 字节的 hex 和原因贴出来，按实际格式修正
    `livelink_frame.py`。
  - **显示"解析OK"** → 解析正常，再查 VTS 侧（见下一条）。
- **VTS 没反应 / 状态栏不显示客户端**：确认 VTS 的跟踪服务器已打开、端口一致；bridge 日志应出现
  `已连接 VTube Studio`。也可用 `netstat -ano | findstr 25565` 确认。
- **表情数值错位（张嘴变眨眼）**：八成是 blendshape 顺序问题。用
  [LLV](https://github.com/imclab/LLV) `record` 录制几秒 → `unpack` 成 JSON，对照
  `blendshape_order.py` 里的 61 个名字顺序。若顺序与真实 app 不一致，改这个常量表即可。
- **headYaw 弧度/符号不准**：config 的 `head` 段调 `sign`/`scale`。
- **丢脸频繁**：`livelink.timeout_s` 调大，或检查 iPhone 与 PC 网络。
- **想在 VTS 里确认收到的参数值**：用官方插件 API（WebSocket 8001）发 `InputParameterListRequest`
  查看跟踪参数实时值。

## 项目结构

```
bridge.py               入口/编排：CLI、主循环、check/diag/debug 子命令
config.py               配置加载 + 默认值兜底
livelink_frame.py       Live Link Face 帧编解码（纯函数，防御性端序）
livelink_udp.py         UDP 接收线程 + 最新帧槽 + 连接诊断
blendshape_order.py     61 blendshape 名称顺序常量表（真实线格式顺序）
expr.py                 安全表达式求值（config 里的 expr 用）
mapper.py               ARKit → VTS 参数映射（PARAM_ID + BlinkSmoother + Mapper）
vts_client.py           VTS 协议：大端长度前缀 + JSON + TCP 客户端
config.yaml             配置
tools/capture.py        黑盒抓包工具（对照官方 app 行为）
tests/                  帧编解码 + 映射 + 端到端集成测试
```

## 协议要点（来自对 Assembly-CSharp.dll 的反编译）

- VTS 跟踪服务器：TCP，TelepathyVTS，**每个消息 = 4 字节大端长度前缀 + JSON**。
- JSON 为 Unity `JsonUtility` 格式，`VTubeStudioNetworkMessage` 字段名原样，
  枚举序列化为整数（`Type=1`=FaceTrackingUpdate，`Command=0`）。
- **必须始终包含 p=1..6**（FacePositionX/Y/Z、FaceAngleX/Y/Z），否则 VTS 内部
  `GetAll()[FacePositionX]` 会抛 `KeyNotFoundException`。
- 无握手/认证；单连接即可；`found=false` 时 `Data` 发空数组。
- p 值见 `mapper.py` 的 `PARAM_ID`（FaceTrackingParam 枚举整数）。
