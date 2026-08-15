# VTS × Live Link Face 桥接器

用 **Epic 的 Live Link Face**（iPhone / ARKit）当 VTube Studio 的面捕前端。
桥接器把 iPhone 的 ARKit 表情数据转成 VTube Studio 能直接用的跟踪参数，不改动 VTS 任何文件。

```
Live Link Face (iPhone, UDP 11111) ──► bridge.py ──► VTube Studio (TCP 25565)
       ARKit 61 个 blendshape          解析→映射→JSON      以 iPhone 跟踪源驱动 Live2D
```

- 本项目由 LLM 驱动的 Agent 辅助开发

## 特性

- **iPhone 面捕接入**：接入 VTS 的 iPhone 网络跟踪服务器，走原生 iOS 跟踪管线
- **头部追踪**：转头 / 抬头 / 歪头，支持**手机四朝向**（竖屏 / 两个横屏 / 倒置）
- **表情驱动**：嘴型、眨眼、眉毛、眼球、吐舌、鼓脸、撇嘴，全部对齐官方 app 语义
- **眨眼平滑**：30fps 捕不到瞬间眨眼时自动补全，慢速眯眼也不跳变
- **纯配置调参**：所有映射 / 阈值 / 增益写在 `config.yaml`，改配置即可，不用碰代码
- **内置诊断**：`--check` 自检、`--diag` 抓包、`--debug` 实时查看原始数据
- **黑盒对照**：`tools/capture.py` 抓官方 app 的包，逐参数对齐行为

> ### 暂不支持
>
> - **面部位置跟踪（相对坐标）**：Live Link Face 的二进制流只含头部旋转
>   （headYaw/Pitch/Roll），不含头部位移。`FacePositionX/Y/Z` 恒为 0，
>   模型不做前后/左右/上下的轻微位移（头部旋转与全部表情正常）。

## 环境要求

- Windows 10/11（Python 3.10+）
- [VTube Studio](https://store.steampowered.com/app/1325860/)（已安装并可用）
- iPhone（装有 [Live Link Face](https://apps.apple.com/us/app/live-link-face/id1495370836)），与 PC 同一局域网

## 安装

```powershell
git clone https://github.com/llz121517/vts_livelink_bridge.git
cd vts_livelink_bridge
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt        # 只需 pyyaml
```

## 快速开始

1. **VTS 侧**：Settings → Tracking → 打开 **iPhone/ARKit 跟踪（网络服务器）**，端口保持 `25565`，
   看到 "server online and clients connected" 即就绪。
2. **运行桥接器**：
   ```powershell
   .venv\Scripts\python bridge.py
   ```
3. **iPhone 侧**：打开 Live Link Face → Settings → Live Link → 填 PC 的局域网 IP 和端口 `11111` → 开始发送。
4. 加载模型。转头、张嘴、眨眼，模型应随之而动。

> 手机可以竖屏、横屏甚至倒置——在 `config.yaml` 的 `head.orientation` 选对应朝向即可。

### 自检

```powershell
.venv\Scripts\python bridge.py --check
```
合成一帧标准数据跑一遍 解析→映射，打印每个 VTS 参数值，确认环境正常。

## 配置（config.yaml）

| 段 | 说明 |
|---|---|
| `livelink` | UDP 端口（默认 11111）、监听地址、丢脸判定超时 |
| `vts` | VTS 跟踪服务器地址/端口（默认 127.0.0.1:25565） |
| `fps` | 发送频率（30~60） |
| `head` | 头部角度符号/缩放/夹取，以及 `orientation`（手机朝向） |
| `params` | 表情参数表达式 `expr` + `enabled` + `clamp` + `threshold`（噪声死区） |
| `blink_smoothing` | 眨眼平滑参数 |

表达式里可用全部 blendshape 名 + 白名单函数：
`max/min/abs/sum/avg/sqrt/round/degrees/radians/clamp01/clamp(v,lo,hi)`。

### 常用调参

- **眼睛闭不够**：`EyeOpenLeft/Right` 表达式里的 `/0.5` 调小；闭太猛调大
- **张嘴误判**（厚嘴唇）：`MouthOpen` 的 `threshold` 调大
- **嘴角向下不明显**：`MouthSmile` 里 frown 项的 `/0.5` 调小
- **鼓脸没反应/太猛**：`CheekPuff` 的 `clamp01((cheekPuff-0.12)/0.2)` 调分母
- **转头方向反了**：`head.angle_x` 的 `sign` 改 `-1`

### 手机朝向（横屏 / 倒置）

LLF 在横屏/倒置时仍能识脸，但头部旋转轴是竖屏系的，手机一转 90° 轴就乱了
（转头变抬头、前后/左右对调）。`head.orientation` 选对应朝向即自动转回竖屏系
（含 roll 基线补偿和 ±π 回绕处理，倒置时歪头不会跳变）：

- `portrait`：竖屏（默认）
- `landscape_right`：朝右横屏（顶部朝右）
- `landscape_left`：朝左横屏（顶部朝左）
- `upside_down`：倒置

## 诊断

| 命令 | 用途 |
|---|---|
| `bridge.py --check` | 自检：合成帧跑一遍映射，打印各参数值 |
| `bridge.py --diag` | 纯 UDP 监听：确认包有没有到、能不能解析 |
| `bridge.py --debug` | 运行时实时打印关键原始值（校准用） |

`--diag` / `--debug` 会把日志级别提到 DEBUG，显示收到包的头字节、解析结果、丢包统计等。

## 测试

```powershell
.venv\Scripts\python tests\test_frame.py     # 帧编解码（真实帧格式 + 防御性端序）
.venv\Scripts\python tests\test_mapper.py    # 映射/阈值/眨眼平滑/朝向
.venv\Scripts\python tests\test_protocol.py  # VTS 协议分帧/JSON + 自检可用性
.venv\Scripts\python tests\test_e2e.py       # 端到端：mock TCP 服务器验证全链路
```

## 项目结构

```
bridge.py               入口/编排：CLI、主循环、check/diag/debug
config.py               配置加载 + 默认值兜底
livelink_frame.py       Live Link Face 帧编解码（纯函数）
livelink_udp.py         UDP 接收线程 + 最新帧槽 + 连接诊断
blendshape_order.py     61 blendshape 名称顺序常量表
expr.py                 安全表达式求值（config 的 expr 用）
mapper.py               ARKit → VTS 参数映射（含眨眼平滑、朝向矫正）
vts_client.py           VTS 协议：大端长度前缀 + JSON + TCP 客户端
config.yaml             配置
tools/capture.py        黑盒抓包工具（对照官方 app 行为）
tests/                  帧 / 映射 / 协议 / 端到端测试
```

## 常见问题

- **Live Link Face 连不上 / 模型没反应**：`bridge.py --diag` 看包有没有到。
  - 一直 0 个包 → 防火墙放行 `python.exe`（UDP 11111 入站），确认 iPhone 的
    目标 IP = 本机局域网 IP、端口 11111、且已开始发送。
  - 有包但 "拒绝" → 帧格式问题，把日志里前 24 字节 hex 贴出来。
- **VTS 没反应 / 状态栏不显示客户端**：确认 VTS 跟踪服务器已打开、端口一致；
  bridge 日志应出现 `已连接 VTube Studio`。`netstat -ano | findstr 25565` 可查。
- **表情数值错位（张嘴变眨眼）**：blendshape 顺序问题。用
  [LLV](https://github.com/imclab/LLV) 录制几秒 `unpack` 成 JSON，对照
  `blendshape_order.py` 的 61 个名字顺序修正。
- **想在 VTS 里确认收到的参数值**：用官方插件 API（WebSocket 8001）发
  `InputParameterListRequest` 查看。

## 协议要点

- VTS 跟踪服务器：TCP，TelepathyVTS，每消息 = **4 字节大端长度前缀 + JSON**。
- JSON 为 Unity `JsonUtility` 格式，枚举序列化为整数
  （`Type=1`=FaceTrackingUpdate，`Command=0`）。
- **必须始终包含 p=1..6**（FacePositionX/Y/Z、FaceAngleX/Y/Z），否则 VTS 内部会抛异常。
- 无握手/认证；单连接即可；`found=false` 时 `Data` 发空数组。

## 许可证

[MIT](LICENSE)

## 致谢

- [Live Link Face](https://apps.apple.com/us/app/live-link-face/id1495370836)（Epic Games）——iPhone 面捕源
- [VTube Studio](https://store.steampowered.com/app/1325860/)（DenchiSoft）——接收端
- [LLV](https://github.com/imclab/LLV)、[pylivelinkface](https://github.com/nmfisher/blender_livelinkface) —— Live Link Face 帧格式参考
- [DeepSeek](https://deepseek.com) —— LLM 辅助开发支持
