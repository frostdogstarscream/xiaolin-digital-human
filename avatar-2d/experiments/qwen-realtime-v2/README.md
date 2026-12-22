# `qwen-realtime-v2` 双引擎实时网关与全息前端

本目录是**小霖数字人**的核心实时交互服务与前端展示模块，负责维护浏览器 WebSocket 信令、WebRTC `1080×1920` 音视频推流、**Qwen Realtime（模式 A）↔ Fay 认知引擎（模式 B）** 双大脑路由、本地 ASR 唤醒与防串音打断控制，以及面向展厅的 `9:16` 全息舱交互界面。

如需了解整套系统（含 `DiT-v2` 模型蒸馏、RTX 4090 一键启动与云端 T4 蓝绿部署），请返回查看 [项目主 README](../../../README.md)。

---

## 模块文件清单

| 文件 | 职责说明 |
| :--- | :--- |
| `gateway.py` | aiohttp 主网关（`/ws`、`/api/*`、`Session` 生命周期、50fps `Presenter` 推流调度、双引擎热切换、唤醒/防串音打断协调） |
| `provider.py` | 百炼 `QwenConnection` WebSocket 传输封装，包含 `response.cancel` / `input_audio_buffer.clear` / `conversation.item.truncate` 早打断竞态告警降级 |
| `capabilities.py` | `Settings` 配置持久化校验、`Store`（SQLite WAL）、`Router`（知识库与记忆向量检索+重排、`web_search` 联网摘要、Fay MCP 调度、`coordinate_turn` 工具编排） |
| `fay_bridge.py` | 对接 Fay `:5000`（人设 `attribute` 读取、默认小霖人设初始化、`liveState` 联动与 `/v1/chat/completions` SSE 流式问答）、`:5010`（在线 MCP 工具发现/执行与停机重连）及 `:10002`（音频/动作桥接与百炼 TTS 兜底） |
| `human_turn_helpers.py` | 语音停顿口令解析（`parse_stop_command`）、告别语与碎音判定、按实播毫秒数切分已播/未播文本（`split_interrupted_text`）、180 秒断点续讲提示生成及控制标签过滤 |
| `wake_gate.py` | 16kHz PCM 分贝门限/VAD 语音唤醒缓冲（`WakeBuffer`）、`"小霖小霖"` 唤醒问句拆分与词边界防误触逻辑 |
| `dialogue_logger.py` | 对话轮次（`turns`）、事件/错误（`events`）、打断断点记录及 JSONL 日志导出 |
| `musetalk_engine.py` | 可选 `musetalk` 唇动推理引擎适配器（由 `Gateway.lipsync_engine` 按配置按需加载） |
| `index.html` / `demo.js` | `9:16` 全息舱竖屏展示前端（访客纯净舞台、KTV 双行实时字幕、左侧引导与示例气泡、右上隐藏管理抽屉与乐观打断控制） |
| `fay-https-shim.js` | 同源 HTTPS 代理注入脚本，自动改写 Fay 原生管理页内的 `:5000` / `:5010` / `:10003` 硬编码地址并通知展台实时同步人设/MCP |

---

## WebSocket `/ws` 交互协议

前端建立 `WebRTC`（`POST /api/offer`）前先通过 `GET /ws` 获取 `session_id`；`takeover=1` 可在受信任来源下接管旧会话。

### 上行消息（Client → Server）

- **二进制帧**：16kHz 单声道 PCM16 麦克风音频流（单帧 `<= 32000` 字节且长度为偶数）。
- **JSON 文本指令**：
  - `{"type": "listen"}`（或 `start`）：检查本地 ASR `:8780` 就绪后开启唤醒监听并进入待机等待态。
  - `{"type": "text", "text": "..."}`：手动输入文本或点击示例问题发起提问（1–500 字，自动触发 `new_input` 打断上一轮）。
  - `{"type": "interrupt"}`：手动点击打断当前思考/工具执行/语音播报。
  - `{"type": "sleep"}`：主动休眠（断开云端会话并清空缓冲，保持唤醒监听待命）。
  - `{"type": "stop"}`：完全停止唤醒监听与对话连接。

### 主要下行事件（Server → Client）

| `type` | 触发时机与核心字段 |
| :--- | :--- |
| `ready` | 建连成功，下发 `session_id`、`model`、`voice`、`settings`、`fay` 摘要 |
| `listen_ready` / `wake_state` | 唤醒服务就绪与当前唤醒状态切换（`waiting` / `checking` / `awake` / `off`） |
| `wake_detected` | 本地 ASR 命中 `"小霖小霖"` 唤醒词（含 `has_question`、`asr_seconds`） |
| `speech_started` / `user_text` | 检测到用户开口及 ASR/用户输入最终文本 |
| `response_started` / `assistant_text` | 模型开始生成与助手文本到达 |
| `subtitle_cue` / `subtitle_progress` | 字幕分段时间轴与 50fps 实播毫秒进度（`played_ms`、`total_ms`、`final`） |
| `playing` / `playback_done` | `Presenter` 首帧发声起播与本轮音频队列播完 |
| `interrupted` | 打断生效确认（本地已清空播报与动作队列） |
| `gesture` | 触发全身动作事件（`welcome-wave`、`explain-open-palms`、`acknowledge-nod`、`goodbye-wave` 等） |
| `settings_changed` / `fay_synced` / `error` | 配置热更新同步、Fay 人设/MCP 刷新完成或异常告警 |

---

## 环境变量

| 变量名 | 默认值 | 用途 |
| :--- | :--- | :--- |
| `QWEN_DEMO_PORT` | `8771` | HTTP / WebSocket 监听端口 |
| `QWEN_DEMO_ORIGIN` | `http://127.0.0.1:${PORT}` | CORS / WebSocket 来源白名单 |
| `QWEN_STATE_DIR` | `<ROOT>/runtime/qwen-realtime-v2` | `settings.json`、`capabilities.sqlite3` 等运行时状态目录 |
| `FAY_SYSTEM_CONF` | `fay-ue4/runtime/fay-local/app/system.conf` | 读取百炼实时语音、联网检索与 Embedding/Rerank 凭据 |
| `XIAOLIN_FAY_URL` | `http://127.0.0.1:5000` | Fay 认知核心与人设配置接口地址 |
| `XIAOLIN_FAY_MCP_URL` | `http://127.0.0.1:5010` | Fay MCP 服务中心地址 |
| `XIAOLIN_FAY_WS_URL` | `ws://127.0.0.1:10002` | Fay 数字人输出音频/动作 WebSocket 通道 |
| `XIAOLIN_DEPLOYMENT` | 空 | 云端部署时指定附加 `cloud_runtime` 所在目录（注入 TURN/ICE 配置） |

---

## 本地测试与检查

```powershell
# 运行全部单元测试
..\..\.venv\Scripts\python.exe -m unittest discover -s . -p "test_*.py" -v

# 检查前端 JavaScript 语法
node --check .\demo.js
```
