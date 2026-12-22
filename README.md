# 小霖 · 全息实时数字人系统（Xiaolin Realtime Digital Human）

> 📖 **面向展厅来宾与现场管理员的操作手册**：请查阅 **[小霖全息数字人 · 使用说明 (README_USER.md)](README_USER.md)**（零代码术语，涵盖唤醒对话、打断续讲、触控屏呼出控制台、现场抗噪调优与知识库录入）。

**小霖数字人**是一套面向**全息仓与立式展厅大屏（`1080×1920`、`9:16` 竖屏）**构建的低延迟真人全身实时语音交互数字人系统。系统以专人轻量 `DiT-v2` 全下半脸高精度口型渲染为视频底座，融合 **Qwen Realtime 端到端语音直连** 与 **Fay 完整认知引擎** 双大脑热切换架构，具备展厅级抗串音拟人打断续讲、零延迟日期/本地天气注入、公网联网检索、本地知识库（RAG）/记忆检索、MCP 工具协同与全息舱纯净交互前端，支持云端单张 Tesla T4 与局域网 RTX 4090 双端 **`50 fps`** 稳定 WebRTC 推流。

---

## 核心特性

- **真人全身 `1080×1920 @ 50fps` 高清口型渲染（`DiT-v2`）**
  - 采用 CVPR 2025 `Sonic`（`512×512`）离线扩散模型生成均衡音素说话母带，通过亚像素上颅骨刚性对齐与侧发轮廓保护融合后，蒸馏为 `XiaolinStudent256UNet`（9 通道「闭嘴微笑 + 高清真牙」双基准 ResUNet + Whisper 50Hz Audio-FiLM + PatchGAN，FP16 权重 `22.98 MB`）。
  - 结合 `rife-dit-v2` 50fps 全身动作底板与 `184` 条三次 Hermite 运动学姿态过渡桥，在待机、挥手、点头、摊手讲解之间自然切换；同时兼容 `wav2lip` 与 `musetalk` 唇动后端热配置切换。
- **A / B 双对话引擎零断流切换**
  - **模式 A（`qwen_realtime`，默认极速模式）**：直连百炼 `qwen-audio-3.1-realtime-flash` / `qwen-audio-3.1-realtime-plus`（默认音色 `longanqian_v3.1`），自动读取并同步 Fay `:5000` 的 12 项人设属性（`config.attribute`），动态发现并挂载 Fay MCP 服务中心（`:5010`）全部在线工具（含 JSON Schema 清洗及 `coordinate_turn` 自动降级容错）。
  - **模式 B（`fay_agent`，完整认知模式）**：本地 `FunASR / SenseVoiceSmall`（`:8780`）语音识别 → Fay（`:5000`）`/v1/chat/completions` SSE 流式认知 → `WS :10002` 音频与动作流桥接（文本结束 `1.8s` 内未收到音频时自动启用百炼 `qwen3-tts-flash-realtime` 兜底合成）。切换对话模式保持现有 WebRTC 画面不断流。
- **展厅级拟人交互与智能打断续讲**
  - **唤醒与自然续聊**：支持 `"小霖小霖"` 语音唤醒及 `"小霖小霖 + 问题"` 连贯直问；唤醒开场白预缓存秒播、多轮连续对话自动抑制重复开场白、长耗时检索超过 `1.0s` 自动插入思考垫词（`"嗯，我帮您看一下。"` / `"好，稍等一下。"`）、识别告别语自动挥手退回待机、无交互超时（默认 `30s`，可配置 `0` 或 `15–600s`）自动休眠。
  - **抗串音多模态打断**：播报窗口及播完后 `450ms` 回声消散期内自动启动保护；默认开启**语音口令打断**（`barge_in_enabled = false`，音量 `>= -24 dBFS` 触发 `420ms` 快速口令识别，智能区分纯急停 `stop_only`、打断并追问 `stop_and_ask` 与唤醒词直问，带词边界防误触）；可选开启**自由开口插话打断**（`barge_in_enabled = true`，需同时满足 `>= -24 dBFS` 且持续满 `400ms`，并缓存 5 帧预卷音频防吞字）；支持舞台底部提示或控制台手动触控瞬停（本地 `flush_talk` 清空队列，后台异步取消上游并具备 `2.5s` 早打断竞态防护）。
  - **断点记忆与「继续讲」续接**：打断瞬间按 `HumanPlayer` 实际已播毫秒数对齐标点切分已播前半段（`spoken`）与未播后半段（`unspoken`），向云端发送 `conversation.item.truncate` 并保持 `180s` 断点上下文提示；来宾追问 `"刚才讲完了吗"` 或 `"接着继续讲"` 时可自然从断点往后接续。
- **全栈协同工具链（`coordinate_turn`）**
  - **零延迟环境注入**：系统提示词实时注入北京时间/星期与网关本地缓存天气（`/api/weather`），问及今天日期、星期、节假日倒计时或本地天气时 0 工具延迟直答。
  - **公网联网检索（`web_query`）**：询问外地实时天气、最新新闻热点或外部实时信息时，后端自动调用百炼 `qwen-flash` / `qwen-plus`（`enable_search=True`）提炼核心摘要喂回播报，无需改动原有知识库与 MCP 工具。
  - **本地知识库（RAG）、跨轮记忆与幂等执行**：基于 SQLite WAL（`capabilities.sqlite3`）存储，支持付费 Embedding 向量召回 + Rerank 重排、幂等副作用防重（`effects` 表防止重复考勤打卡）与全链路 `audit` 审计；正文输出自动过滤 `[Tool: ...]` / `<tool_call>` 标签并触发无工具安全重试兜底。
  - **全身动作协同**：支持 `idle`、`welcome-wave`、`explain-open-palms`、`acknowledge-nod`、`goodbye-wave` 五类全身状态，具备本地文本意图动作推断、倾听轻点头及长播报（`>= 8.5s`）自动穿插讲解手势。
- **全息舱竖屏纯净视图与隐藏管理台**
  - **访客纯净视图**：`9:16` 自适应黑底全息舞台，左上角显示实时时钟与本地天气，左侧展示唤醒状态与可点击推荐问题气泡，底部居中毛玻璃双行 KTV 实时字幕（支持 `智能淡出 4.2s` / `常驻显示` / `关闭字幕`）与声波状态条。
  - **隐藏管理员控制台**：右上悬浮入口打开右侧滑出式抽屉（手动测试对话、引擎/VAD/分贝门限热配置、知识库文档入库、对话与异常日志分级筛选及 JSONL 导出），并集成同源免密反代的 Fay 人设与 MCP 管理弹窗。

---

## 系统架构

```mermaid
flowchart TD
    UI["9:16 全息舱竖屏前端 (index.html + demo.js)"]
    WS["WebSocket /ws (控制指令 · 实时字幕 · 16kHz 麦克风 PCM)"]
    RTC["WebRTC 1080x1920 @ 50fps H.264 视频 + 音频流"]
    GW["双引擎实时网关 (gateway.py / gateway50.py)"]

    UI <--> WS
    UI <--> RTC
    WS <--> GW

    GW -->|"dialogue_mode = qwen_realtime"| MA["模式 A: Qwen Realtime (qwen-audio-3.1-realtime)"]
    GW -->|"dialogue_mode = fay_agent"| MB["模式 B: FunASR :8780 -> Fay :5000 / WS :10002"]

    MA <-->|"coordinate_turn 协同路由"| TOOLS["Router (SQLite RAG/记忆 · 百炼联网 web_query · Fay MCP :5010)"]
    MA -->|"16kHz PCM + 动作指令"| ENG["50fps 渲染引擎 (Presenter + DiT-v2 / Wav2Lip / MuseTalk)"]
    MB -->|"16kHz PCM + 动作指令"| ENG
    ENG --> RTC
```

---

## 目录结构

```text
.
├── Open-Xiaolin-4090-DiTv2.cmd        # 局域网 RTX 4090 (50fps DiT-v2) 一键启动入口
├── Open-Xiaolin-4090.cmd              # 局域网 RTX 4090 (MuseTalk) 一键启动入口
├── avatar-2d/
│   ├── Start-LocalASR.ps1             # 本地 CPU FunASR / SenseVoiceSmall (:8780) 启动脚本
│   ├── experiments/
│   │   ├── qwen-realtime-v2/          # 核心双引擎实时网关、协同路由、全息前端与单元测试
│   │   │   ├── gateway.py             # 主网关服务（WS / WebRTC / VAD / 打断 / REST API）
│   │   │   ├── capabilities.py        # 配置持久化、SQLite RAG/记忆、联网搜索、coordinate_turn
│   │   │   ├── fay_bridge.py          # Fay :5000 人设同步、MCP :5010 发现执行、模式 B 认知流
│   │   │   ├── human_turn_helpers.py  # 语音停顿口令解析、断点切分与续讲提示词、控制标签清洗
│   │   │   ├── provider.py            # 百炼 Qwen Realtime WebSocket 传输与早打断竞态降级
│   │   │   ├── wake_gate.py           # 16kHz 语音唤醒缓存与词边界检测
│   │   │   ├── dialogue_logger.py     # 对话轮次、打断断点、耗时与告警持久化日志
│   │   │   ├── index.html / demo.js   # 9:16 全息舞台界面、字幕切分与管理抽屉
│   │   │   └── README.md              # qwen-realtime-v2 模块开发速查文档
│   │   ├── xiaolin-dit-v2/            # Sonic 离线扩散母带 -> 256x256 双基准 GAN 蒸馏管线
│   │   └── presenter-v2-1080/         # 1080x1920 人物全身动作调度与 WebRTC Presenter
│   ├── models/                        # 本地 ASR 与口型推理权重目录
│   └── service/                       # WebRTC SDP/ICE 兼容与动作协调模块
├── deploy/
│   ├── t4-cloud/dit-v2-fay/           # 云端 Tesla T4 蓝绿部署与 Nginx 6444/6445 同源反代套件
│   └── lan-4090-dit-v2/               # 局域网 4090 50fps DiT-v2 服务端启动脚本
├── attendance-mcp/                    # 独立考勤占位 MCP 服务示例
└── docs/                              # 专人训练方法、双引擎架构与部署运维专题文档
```

---

## 快速启动与部署

### 方式一：局域网 RTX 4090（`50fps DiT-v2`）一键启动

1. 确保局域网 RTX 4090 主机已开机并登录目标桌面账号，且本机已配置对应 SSH 私钥。
2. 双击根目录下的 `Open-Xiaolin-4090-DiTv2.cmd`。
3. 脚本自动在 4090 上拉起 `Xiaolin-ASR-4090` 与 `Xiaolin-DiTv2-50fps-4090` 任务，建立本地 `127.0.0.1:18775` 端口转发并打开浏览器。
4. 首次进入页面点击舞台任意位置（或左下状态提示）授权浏览器麦克风并开启声音，即可开始与小霖对话。

### 方式二：本机开发与调试启动

1. **配置凭据**：通过环境变量 `FAY_SYSTEM_CONF` 指向包含 `[key]` 节的配置文件（默认读取 `fay-ue4/runtime/fay-local/app/system.conf`，内含 `bailian_tts_api_key`、`embedding_api_key`、`rerank_api_key` 等字段）。**切勿将任何真实密钥提交至 Git 仓库。**
2. **启动本地唤醒 / 语音识别服务**（监听 `127.0.0.1:8780`）：
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\avatar-2d\Start-LocalASR.ps1
   ```
3. **启动实时网关服务**（默认监听 `127.0.0.1:8771`）：
   ```powershell
   .\avatar-2d\.venv\Scripts\python.exe .\avatar-2d\experiments\qwen-realtime-v2\gateway.py
   ```
   常用环境变量：`QWEN_DEMO_PORT`（默认 `8771`）、`QWEN_DEMO_ORIGIN`、`QWEN_STATE_DIR`、`FAY_SYSTEM_CONF`、`XIAOLIN_FAY_URL`（默认 `http://127.0.0.1:5000`）、`XIAOLIN_FAY_MCP_URL`（默认 `http://127.0.0.1:5010`）。

### 方式三：云端 Tesla T4 蓝绿发布与回滚

云端发布目录 [deploy/t4-cloud/dit-v2-fay/README.md](deploy/t4-cloud/dit-v2-fay/README.md) 提供完整的零拷贝发布与一键回滚脚本：

1. `prepare-dit-v2-fay-release.py`：注入 `qwen-realtime-v2` 最新前后端与双引擎代码，零拷贝硬链接 33 GiB `rife-dit-v2` 动作缓存。
2. `start-dit-v2-fay-candidate.py`：启动候选 50fps 容器并校对 `/api/health` 与 Fay 状态。
3. `validate-dit-v2-fay-release.py`：执行 WebRTC `1080×1920 @ 50fps`、模式 A/B 热切换零断流及 MCP 在线数 E2E 验收。
4. `activate-dit-v2-fay-release.py`：平滑重载 Nginx（含 `/fay/`、`/fay/setting`、`/Page3`、`/api/mcp/`、`/fay-ws` 同源免密反代）。
5. `rollback-dit-v2-fay-release.py`：异常时一键回退上一版本。

---

## 核心配置参数与接口速查

### 运行期热配置（`settings.json` / `POST /api/settings`）

| 参数名 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `dialogue_mode` | `qwen_realtime` | 对话引擎：`qwen_realtime`（极速语音）或 `fay_agent`（Fay 认知引擎） |
| `model` | `qwen-audio-3.1-realtime-flash` | 百炼实时模型（可选 `qwen-audio-3.1-realtime-plus`） |
| `lipsync_backend` | `wav2lip` | 口型后端开关（支持 `wav2lip` / `musetalk`，切换时按需重建渲染实例） |
| `wake_word` | `小霖小霖` | 自定义唤醒词（支持中英文与逗号分隔多个别名，2–12 字，热更新不断流） |
| `barge_in_enabled` | `false` | 播报期自由开口插话开关；关闭时默认仅响应语音口令打断（防展厅串音） |
| `barge_in_db_threshold` | `-24` | 打断音量门限（`-38` 至 `-10 dBFS`；小霖播报时 mic 超过该阈值电平条变橙色） |
| `listen_db_threshold` | `-40` | 平时收音降噪底噪门限（`-60` 至 `-20 dBFS`） |
| `vad_threshold` | `0.65` | 语音活动检测灵敏度（`0.35–0.90`） |
| `vad_silence_ms` / `wake_silence_ms` | `900` / `900` | 对话断句与唤醒识别静音判停时长（毫秒） |
| `idle_timeout_seconds` | `30` | 唤醒后无交互自动休眠超时（`0` 为永不休眠，或 `15–600` 秒） |
| `coordinator_enabled` | `true` | `coordinate_turn` 能力协同总开关，下挂 `mcp` / `knowledge` / `memory` / `gestures_enabled` |

### 主要服务接口

- **实时通道**：`GET /ws`（会话控制、16kHz 麦克风 PCM 上行与实时字幕/状态事件下行）、`POST /api/offer` & `GET /api/rtc-config`（WebRTC 建连与 ICE 配置）。
- **状态与配置**：`GET /api/health`、`GET/POST/PATCH /api/settings`、`GET /api/weather`、`GET /api/poster`。
- **Fay 与知识库**：`GET /api/fay/status`、`POST /api/fay/sync`、`GET /api/capabilities`、`POST /api/knowledge`、`DELETE /api/knowledge/{identifier}`。
- **日志审计**：`GET/DELETE /api/logs`、`GET /api/logs/export`（JSONL 下载）。

---

## 测试与验证

在仓库根目录执行核心网关单元测试与前端脚本语法校验：

```powershell
# 后端单元测试（协同路由、Fay 桥接、唤醒词、打断与 VAD 边界）
.\avatar-2d\.venv\Scripts\python.exe -m unittest discover -s avatar-2d/experiments/qwen-realtime-v2 -p "test_*.py" -v

# 前端脚本语法检查
node --check avatar-2d/experiments/qwen-realtime-v2/demo.js
```

---

## 专题技术文档索引

- [小霖全息数字人 · 使用说明（面向来宾与管理员）](README_USER.md)
- [qwen-realtime-v2 模块开发速查](avatar-2d/experiments/qwen-realtime-v2/README.md)
- [小霖 DiT-v2 嘴部与全下半脸权重生成方法](docs/小霖DiT-v2嘴部与全下半脸权重生成方法_20261116.md)
- [小霖双引擎（Qwen / Fay）接入、免密管理台与竖屏字幕前端说明](docs/小霖双引擎Fay接入与竖屏字幕前端部署_20261117.md)
- [云端 Tesla T4 双引擎蓝绿部署套件说明](deploy/t4-cloud/dit-v2-fay/README.md)
- [小霖 RTX 4090 独立部署与启动](docs/小霖4090部署与启动_20261113.md)
- [小霖数字人技术与部署交接](docs/数字人技术与部署交接_20261112.md)

---

## 附录：第一代全息仓 Unity 3D VRM 数字人说明（归档）

<details>
<summary>展开查看：第一代 Unity 3D VRM 本地数字人说明</summary>

Windows 原生 Unity 客户端，以黑底展示一个 VRM 人物；Python 本地服务负责知识检索、讲解进度、百炼语音和工具调用。管理界面内置于原生客户端，按 F2 或 F10 打开。

这是第一版开发实现。自动化检查、Windows 实机检查、百炼账号联调和全息仓现场验收分别记录在 [验证记录](docs/VALIDATION.md)。未配置百炼密钥时可以查看人物和管理设置，自由语音对话不可用；固定讲解也需要先生成音频缓存。

### 启动已打包版本

1. 将完整的 `dist/HoloKiosk-Quaternius` 文件夹复制到 Windows 10/11 64 位电脑的可写目录。
2. 双击 `Start-Kiosk.vbs`。它启动本地服务、独立演示接口和原生人物窗口。
3. 按 F2 或 F10，在“语音与AI”中输入自己的百炼密钥并保存。不要把密钥发送到聊天或写入 Unity 资源。
4. 在“讲解内容”中生成讲解缓存，在“知识资料”中建立知识向量索引。这两项会调用百炼服务并消耗账号额度。
5. 默认按住空格讲话，松开后结束录音。Esc 停止当前播报，Ctrl+Shift+Q 退出程序。退出后启动器关闭由它启动的服务。

正常展示隐藏管理台、字幕和聊天窗口；启动与异常提示短暂显示后消失。显示器、比例、位置、朝向和亮度在“人物与显示”中调整。扬声器使用 Windows 默认播放设备；选择后重启客户端。

### 源码开发

固定开发基线：Unity `6000.0.65f1`，标准渲染管线，Windows Mono；ChatdollKit `0.8.16`、UniVRM `0.131.4`、uLipSync `3.1.4`。依赖归档的哈希在 `dependencies.lock.json`。

```powershell
# 在项目根目录执行，需 Python 3.11/12 与已激活的 Unity 编辑器
.\tools\Setup.ps1
.\.venv\Scripts\python.exe -m pytest -q
.\tools\Build-Windows.ps1 -UnityEditor 'D:\Develop\Unity\6000.0.65f1\Editor\Unity.exe'
.\tools\Package.ps1
.\Start-Kiosk.ps1
```

`Setup.ps1` 安装 Python 依赖并获取开源 Unity 组件；Unity 引擎和许可由开发者单独安装、激活。现场使用打包版无需安装 Python 或 Unity 编辑器。仅调试后端时运行 `Start-Kiosk.ps1 -ServicesOnly`。

### 配置与内容

- 预设“亲切接待、正式讲解、技术介绍”三个角色。名称、身份、性格、回答长短、欢迎语、音色、语速、动作频率和知识库均可改。
- 默认模型：`qwen-plus`、`fun-asr-realtime`、`cosyvoice-v3-flash`、`text-embedding-v4`；默认音色 `longxiaochun_v3`。模型在管理台设置，地域和服务地址在 `.env.local` 配置。
- 资料支持 TXT、MD、DOCX、文字 PDF，单文件最多 15 MB / 50 万字，PDF 最多 300 页。扫描 PDF 提示先转文字。未建立向量索引时使用本地词匹配检索。
- 三个主题的标识固定为 `overview`、`workflow`、`value`；标题和逐句稿件可改。每行一句，最长 300 字。被打断后保留当前句，继续讲解会重播该句。
- 导入 VRM 后先预览并核对授权，再启用。要求有效人形骨骼、眨眼和 A/I/U/E/O 五个口型，文件小于 150 MB，蒙皮网格顶点不超过 30 万。预览被拒绝时保留旧人物。
- 默认人物是 pixiv 的公开 VRM 示例模型，非定制职业女性。源信息、模型授权字段和组件许可见 `licenses/`。

设置和讲解进度存于 `runtime/avatar.sqlite3`；提取后的资料在 `runtime/documents`，完整 PCM 音频缓存在 `runtime/audio`，服务日志在 `runtime/logs`。应备份整个 `runtime`，升级时保留 `.env.local` 和用户数据。新导入的 VRM 会复制到 Unity 的用户数据目录（`%USERPROFILE%/AppData/LocalLow/HoloKiosk/全息仓数字人/Avatars`），迁移电脑时需重新导入模型。

### 交互边界

免按键模式使用麦克风音量检测和 ASR 文字确认插话。当前没有内置软件声学回声消除；需要带 AEC 的麦克风/声卡或经过验证的系统音频链路。管理台的“已验证回声消除”是现场测试声明，不会自动开启硬件 AEC。未通过现场测试时使用按键模式。

回答通过百炼流式接口接收；为避免工具调用前误报成功，先完成工具判定和回执，再分句合成与流式播放。因此实际首音延迟必须实测。断网可播放已缓存的固定讲解，未缓存内容及自由问答会明确报错。

演示接口是真实运行的本地 HTTP 服务，其统计数据是模拟数据。真实业务接入点在 `service/business.py`。接口协议、事件和扩展方式见 [协议说明](docs/PROTOCOL.md)，现场检查步骤见 [验收清单](docs/ACCEPTANCE.md)。

### Quaternius 动作版

待机与交谈已接入真实人形动作，管理台可预览完整 42 项动作。操作、验证和来源见 [动作接入说明](docs/QUATERNIUS.md)。旧版交付目录保留。

</details>
