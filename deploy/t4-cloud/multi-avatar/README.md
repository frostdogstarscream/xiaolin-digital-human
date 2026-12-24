# 双数字人 50 FPS 发布说明

## 先识别当前角色和发布类型

94 只保留两个数字人网页入口。**6444 用于测试，6445 用于正式发布**。6445 继续冻结，待 6444 真人验收通过后另行发布。候选网关仅绑定回环地址，浏览器测试统一从 4090 发起。

2026 年 12 月 24 日 09:50，6444 切到范晓晴 D 版 `0364adabed02`，回退目标为 `096dc9d94fe7`。详见[端口清单、4090 实测和本次回退步骤](../../../docs/peizong-ports-20261224.md)。旧脚本里的 `formal` 和 `FORMAL_6444` 属于历史命名，不能据此判断 6445 已发布。

本文后面的历史小霖与双人版命令会改变角色、模型和路由。操作前应按当前健康信息、容器挂载和激活记录核验目标。

2026 年 12 月 22 日的小霖单人版由[第一阶段单人版](xiaolin-phase1-release.md)继续升级至[小霖双实时模型版](xiaolin-model-comparison-20261222.md)，默认千问 Audio 3.1 Flash。远端旧脚本存在同名删除风险，禁止混用。旧版交接文档中的固定端口、容器名和回滚路径不能用于新版本。

## 响应速度与断句验证

[P0-16 至 P0-18 验证记录](xiaolin-h01-20261222.md)包含千问首包、20/40/80 ms 麦克风分包、保护型断句、浏览器播放与同源画质对照。H01、H02 都是未激活候选。正式默认值保持不变。验证脚本只使用合成录音，续说实验需要独立的离线识别进程。

## 本地代码与打包

小霖起播优化已在独立候选验证，详见[测试报告](xiaolin-playback-20261222.md)与[交互式对照](xiaolin-playback-20261222.html)。测试和正式运行的计时分开保存。当前工作树的单人包包含候选参数，请在发布前核对正式版本。

响应速度优化的改动、测速口径和结果见[第一阶段验证记录](latency-phase1.md)。新建 50 FPS 设置默认使用 600 ms 对话断句。准备候选时默认保留原设置，给下方的 `stage_multi_avatar_release.py` 增加 `--vad-ms 600` 可仅覆盖候选版对话断句，也可指定 500 或 900。唤醒静音独立设置。

- 原始本地快照为 `099c140`。与现场核对的 10 个源文件、5 个脚本和 1 份知识库原版位于 `c62e1b7`。这两个提交用于追溯，部署请用包含后续修复的版本。
- 主入口为 `avatar-2d/experiments/qwen-realtime-v2/gateway50.py`。保留原 `gateway.py`。新引擎和渲染循环在本目录的 `presenter-50fps/` 内成对维护，旧预览的同名文件仍使用原来的函数签名。
- `build_package.py` 从当前工作树按文件清单打包。打包和落盘共用 `runtime_layout.py` 的应用文件清单。默认包还包含发布脚本、示例馆知识文档和问答表，文件数量与摘要以当次 `SHA256SUMS` 为准。不依赖会话暂存目录，不携带运行时配置、密钥、模型、素材缓存、对话库或本地备份。

仓库根目录运行以下本地检查。打包目标必须是新目录。

```powershell
$dir = 'deploy/t4-cloud/multi-avatar'
python -B -m unittest discover -s $dir -p 'test_*.py' -b -v
python -B "$dir/build_package.py" output/multi-avatar-payload
node --check avatar-2d/experiments/qwen-realtime-v2/demo.js
node --test avatar-2d/experiments/qwen-realtime-v2/test_latency50.js
$env:PYTHONPATH = (Get-ChildItem avatar-2d/vendor/LiveTalking-* -Directory | Select-Object -First 1).FullName
avatar-2d/.venv/Scripts/python.exe -B -m unittest discover -s avatar-2d/experiments/qwen-realtime-v2
python -B -m unittest discover -s avatar-2d/experiments/presenter-50fps -p test_scheduler.py
fay-ue4/.venv-fay/Scripts/python.exe -B avatar-2d/tests/check_automatic_gestures.py
```

模拟测试使用临时目录和假的 Docker、端口、Nginx 及健康响应。它不覆盖真实 GPU 余量、Linux 挂载和文件锁、浏览器连接、语音效果或公网证书。

## 范晓晴 D 版源码核对

在仓库根目录执行以下命令。输出目录必须是新目录。

```powershell
python -B deploy/t4-cloud/multi-avatar/verify_peizong_baseline.py
python -B deploy/t4-cloud/multi-avatar/build_package.py --peizong-d output/peizong-d-review
```

第一条命令按基线提交核验当时的运行文件。第二条命令按当前工作树生成 D 版目录结构和 `SHA256SUMS`，包含展台运行源码与独立示例馆问答资料，不包含镜像、素材、模型权重、运行配置、访客记录和激活脚本。请在独立候选环境核对源码、运行配置和挂载，不要覆盖当前服务的目录或在 D 版上执行下方旧版切流命令。

## 小霖单人版

本地用 `python -B deploy/t4-cloud/multi-avatar/build_package.py --xiaolin-only output/xiaolin-payload` 生成单人版文件和校验清单，具体文件以本次输出的 `SHA256SUMS` 为准，省去范总知识库和导入脚本。将包内文件上传到服务器新的独立目录，保留双人版目录。按下文第 1 步检查并备份，在新目录内执行校验和准备，替换双人版的第 2 步和第 3 步开头。

启用豆包时，单人候选只读挂载部署目录中权限为 0600 的 `secrets/seeduplex.key`。启动脚本核对对应的 `seeduplex.verified` 与当前密钥文件的摘要，鉴权通过的密钥才可启用。更换密钥后需重新验证并重建候选。前端收到网关的 `ready` 消息后才会启用选项。切换模型会结束原对话，唤醒后开始下一轮，视频保持连接。

```bash
sha256sum -c SHA256SUMS
python3 -B stage_multi_avatar_release.py --xiaolin-only --vad-ms 600
```

继续按下文设置 ID、启动、验收和切流。单人验收只在候选的临时标记生效期间使用简短测试指令，禁用工具，隔离对话日志。它会调用外部模型生成合成问句和应答，验证 H.264、实际收声、帧率及范总相关入口已禁用。正式流量继续使用小霖原有配置。重新开放范总前须复核双人版资源、状态文件与挂载。

## 双人版 Linux 操作及共用切流流程

1. 确认当前上游、容器、挂载及 `current-runtime.json` 一致。核实同一张卡可同时运行两个实例。保存可恢复的状态和数据库备份，确认现场配置及回退窗口。确认本机能通过 HTTPS 回环端口 6444 读取健康接口。该回环探针不使用外部代理，不校验证书，仅检查本机路由到的发布 ID。
2. 把本地打包目录的**内容**整体同步到 `/opt/xiaolin/peizong-v2/`，保留其原有权重、缓存、素材和依赖。不能使用删除目标额外文件的同步选项。包依赖已有的双数字人正式目录、服务器镜像与 `/eval` 挂载，不能在空机器直接运行。
3. 在该目录执行下列准备步骤。确认每一步成功后再继续。所有操作使用同一发布 ID。脚本分别持有独占文件锁。出现占用、重名、重启、目录漂移或端口不匹配时，查明原因后再处理，勿强删容器。

```bash
cd /opt/xiaolin/peizong-v2
sha256sum -c SHA256SUMS
python3 stage_multi_avatar_release.py
# 将下面的值替换为 STAGED 输出的 12 位 ID
id='<release_id>'
python3 start_multi_avatar_candidate.py "$id"
python3 release_guard.py "$id"
```

`release_guard.py` 在已核验的候选容器 ID 内执行验收，端口来自容器自身，禁止指定固定的 8775。报告、容器 ID 和启动时间全部匹配才允许激活。验收包含真实 WebRTC、角色切换、语音和问答，会调用外部模型，且可能写入共享的记忆库与审计记录。候选版本继承旧版知识库链接。**不要在普通发布中运行 `ingest_peizong_kb.py`**，它会先清空范总知识文档再导入。配置和数据迁移应单独处理。验收会将候选角色切回小霖，激活前需核对候选设置。

4. 只有现场验收通过且允许切流时才执行以下命令。

```bash
python3 activate_multi_avatar_release.py "$id"
```

- 新版本使用 `xiaolin-formal50-multi-avatar-<id>`，通常在 8775、8776 间轮换。旧版仍有连接且已核对旧实例时，小霖单人版的准备命令可加 `--spare` 使用回环端口 8777。由 8777 再发布时使用 8775。保留仍有会话的旧实例，清理前逐一核对其发布记录和连接状态。脚本只替换唯一匹配的上游，先检查 Nginx 配置，重载后通过 6444 确认新 ID，再更新控制脚本和运行记录。
- 切流阶段失败会尝试恢复旧配置、重载 Nginx 和恢复元数据。若恢复本身报错，保持两个容器，先检查实际入口和上游，避免继续切流。断电或进程被强杀后也需现场确认。
- 出现 `RETIREMENT_DEFERRED` 表示已切流，旧实例仍有连接或状态未确认。待旧连接结束后用同一个 ID 重试激活命令，只处理旧实例，不重复切流。核对完成后按旧容器完整 ID 停止并保留容器，输出 `RETIRED`。
- 已完成切流后的人工回退，以该版本 `activated.json` 记录的旧容器 ID、目录和端口为准。先启动并确认旧实例健康，核对 `previous-nginx.conf`、`previous-control-current.sh`、`previous-current-runtime.json` 与现场的差异。切回旧上游并检查、重载 Nginx，确认入口返回旧版后才恢复控制脚本、元数据和重启策略，最后处理新实例。共享数据库不会随配置回退。

## 候选容器 GPU 绑定

新版准备脚本优先读取服务器上的 `/opt/xiaolin/deployment/xiaolin-candidate-gpu.json`，字段 `gpu_uuid` 指定单张物理卡的完整 NVIDIA UUID。用 `nvidia-smi --query-gpu=index,uuid --format=csv` 核对宿主机卡号。配置缺失时沿用旧的选卡逻辑，配置无效时停止准备。容器内只有一张可见卡时，内部编号 0 无法单独证明宿主机卡号，需要核对 UUID 和宿主机的进程采样。

该配置只影响之后使用新版脚本准备的容器。已停止的历史容器保留原绑定，旧版脚本不读取此配置。验证结果与容器 ID 和启动时间关联，换卡重建后须重新验收才能发布。

## 建连和慢请求排查

- 新包把 `cloud_runtime.py` 随网关一起校验和安装。浏览器首连收集到 UDP 的 srflx、relay 两类候选后，最快在开始收集约 200 ms 时提前提交。缺候选时保留 8 秒上限，重连保留 12 秒。服务端 STUN 和 TURN 共用一次超时，已有本地 UDP 端口和上述两类远端候选时预算为 200 ms，其余情况保留 5 秒。
- Windows Chromium 使用独立的 20 Hz、−120 dBFS 输出支路维持音频时钟，关闭麦克风时释放。新版 `browser.jsonl` 的 `tail_to_reply_ms` 按页面单调时钟计算，`audio_clock_ms` 保留音频采样时间，`clock_delta_ms` 是两者之差。首声表示浏览器收到解码音频的检测回调，硬件出声仍需单独测量。旧版仅有音频时钟，跨版本比较需统一口径。
- 通过响应 ID 关联 `requests.jsonl` 和 `browser.jsonl`。先看判停至创建的 `created_arrival_ms`，再看创建至首包的 `signal_to_pcm_ms` 和首包排队的 `pcm_queue_ms`。工具请求以恢复后的创建事件计算第二段，缺少该事件时留空。上游到达时间包含链路耗时。
- `XIAOLIN_RTP_PACING=1` 在 aiortc 1.14 上按编码帧实际包数分批，仅作用于主视频流。`XIAOLIN_RTP_PROBE=1` 可单独记录发送统计。对照 `media.jsonl` 的 `max_burst_bytes`（两次主动等待之间累计字节数）、`max_frame_bytes`、`max_pacing_ms`、`nack_requests`（请求包数，可能重复）和 `history_misses`。缓存命中不能等同于浏览器成功恢复。
- 新版启动脚本给小霖展厅候选容器使用 L 组设置。除主视频分批发送外，`XIAOLIN_RTP_HISTORY=512` 扩大当前网关进程的 aiortc 发送历史，`XIAOLIN_RTP_SNDBUF=1` 申请 4 MiB UDP 发送缓存，`XIAOLIN_VIDEO_RATE=5m` 选择 5 Mbps 初始、6 Mbps 上限的 NVENC 编码参数。码率仍受浏览器反馈影响。检查 `max_pacing_oversleep_ms` 可区分单次调度超时和单帧累计等待。已启动的容器沿用原配置。
- `XIAOLIN_SHORT_TRIAL=1` 仅用于未激活的小霖验证会话。400 ms 组出现过误切，保留原 600 ms 设置。语义判断超时时查看 `endpoint_timeout`、`endpoint_asr_ms` 和 `endpoint_input_ms`。ASR 服务的 WAV 解码优化需独立打包，单独更新网关不改变 8780。

## 识别、语音连续性和检索

- 展厅句尾判断最多取最后 2.4 秒音频，360 ms 内无结果时走保守判停。专用请求带 `X-Avatar-Endpoint: 1`。云端 ASR 服务通过 `XIAOLIN_ENDPOINT_INT8` 控制单独的中文量化副本。新版 Compose 默认开启，设为 0 可关闭。检查回环地址的 `/health` 中 `endpoint_int8` 确认是否加载成功。加载失败回退到原模型，唤醒和通用识别始终使用原模型。
- 50 fps 渲染保留 30 帧历史、4 帧当前和 10 帧未来的特征窗口。首批有 11 帧可预取 2 帧，有 12 帧及以上可预取 3 帧。说话时每批合计等待最多 16 ms。将来得及补齐的缺包留在播放队列之外，只给当前特征补零。用 `speech_gaps` 的增量排查实际空帧，用 `alignment_checks` 和 `alignment_errors` 检查音频与特征的对应关系。
- 千问转写完成后仅对命中业务词的独立库请求预查。工具填“原句”时查本轮文本，改写的追问按工具参数检索。对照 `prefetch_at_ms`、`prefetch_hit`、`knowledge_ms` 及 `tool_args_at_ms`。未命中、内容更新或查询变化时仍走正常检索。取消、换轮及结束均清理任务。若工具先到且要求使用原句，最多等同轮转写 350 ms，缺失则返回不可核实。
