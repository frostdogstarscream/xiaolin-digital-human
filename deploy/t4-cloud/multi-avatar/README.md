# 双数字人 50 FPS 发布说明

适用于小霖和范晓晴共用的 `:6444`。本次改动仅在本地验证。远端旧脚本存在同名删除风险，禁止混用。旧版交接文档中的固定端口、容器名和回滚路径不能用于新版本。

## 本地代码与打包

- 原始本地快照为 `099c140`。与现场核对的 10 个源文件、5 个脚本和 1 份知识库原版位于 `c62e1b7`。这两个提交用于追溯，部署请用包含后续修复的版本。
- 主入口为 `avatar-2d/experiments/qwen-realtime-v2/gateway50.py`。保留原 `gateway.py`。新引擎和渲染循环在本目录的 `presenter-50fps/` 内成对维护，旧预览的同名文件仍使用原来的函数签名。
- `build_package.py` 从当前工作树按文件清单打包。输出含 10 个核心文件、2 个共用模块、6 个脚本、1 份知识库及 `SHA256SUMS`。不依赖会话暂存目录，不携带运行时配置、密钥、模型、素材缓存、对话库或本地备份。

仓库根目录运行以下本地检查。打包目标必须是新目录。

```powershell
$dir = 'deploy/t4-cloud/multi-avatar'
python -B -m unittest discover -s $dir -p 'test_*.py' -b -v
python -B "$dir/build_package.py" output/multi-avatar-payload
node --check avatar-2d/experiments/qwen-realtime-v2/demo.js
$env:PYTHONPATH = (Get-ChildItem avatar-2d/vendor/LiveTalking-* -Directory | Select-Object -First 1).FullName
avatar-2d/.venv/Scripts/python.exe -B -m unittest discover -s avatar-2d/experiments/qwen-realtime-v2
python -B -m unittest discover -s avatar-2d/experiments/presenter-50fps -p test_scheduler.py
fay-ue4/.venv-fay/Scripts/python.exe -B avatar-2d/tests/check_automatic_gestures.py
```

模拟测试使用临时目录和假的 Docker、端口、Nginx 及健康响应。它不覆盖真实 GPU 余量、Linux 挂载和文件锁、浏览器连接、语音效果或公网证书。

## 未来获准发布时的 Linux 操作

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

- 新版本使用 `xiaolin-formal50-multi-avatar-<id>` 和当前 8775、8776 中的另一端口。脚本只替换唯一匹配的上游，先检查 Nginx 配置，重载后通过 6444 确认新 ID，再更新控制脚本和运行记录。
- 切流阶段失败会尝试恢复旧配置、重载 Nginx 和恢复元数据。若恢复本身报错，保持两个容器，先检查实际入口和上游，避免继续切流。断电或进程被强杀后也需现场确认。
- 出现 `RETIREMENT_DEFERRED` 表示已切流，旧实例仍有连接或状态未确认。待旧连接结束后用同一个 ID 重试激活命令，只处理旧实例，不重复切流。核对完成后按旧容器完整 ID 停止并保留容器，输出 `RETIRED`。
- 已完成切流后的人工回退，以该版本 `activated.json` 记录的旧容器 ID、目录和端口为准。先启动并确认旧实例健康，核对 `previous-nginx.conf`、`previous-control-current.sh`、`previous-current-runtime.json` 与现场的差异。切回旧上游并检查、重载 Nginx，确认入口返回旧版后才恢复控制脚本、元数据和重启策略，最后处理新实例。共享数据库不会随配置回退。
