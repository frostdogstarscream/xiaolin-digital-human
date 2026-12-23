# ai-knowledge · M3

版本 0.3.0 提供可选的 CPU 向量模型、中文混合检索、精确 FAQ、短窗口重排、授权缓存与 Fay 只读入口。见 [M3 使用和复测说明](M3.md) 和 [M3 验收报告](../docs/knowledge-m3-acceptance.md)。现有正式网关没有切换。

独立 Python 3.11+ 包。SQLite 兼容实现仅使用标准库，临时库自检无需网络、Fay 或 GPU。M2 新增可选的 PostgreSQL + pgvector 数据层和本地隔离迁移，见 [M2 使用说明](M2.md)。下文为 [M1 兼容路径](../docs/knowledge-m1-plan.md)，默认网关仍沿用原后端。

## 离线自检

在仓库根目录用包含 setuptools ≥70 的 Python 构建 wheel，再安装到空环境。下列命令使用本机已有的数字人虚拟环境作为构建器。工作目录应为新目录。

```powershell
$python = 'avatar-2d/.venv/Scripts/python.exe'
$run = (New-Item -ItemType Directory -Path 'output/m1-replay').FullName
& $python -c "import os,sys; os.chdir('ai-knowledge'); import setuptools.build_meta as b; print(b.build_wheel(sys.argv[1]))" $run
& $python -m venv --without-pip "$run/clean"
$clean = "$run/clean/Scripts/python.exe"
& $python -m pip --python $clean install --no-index --no-deps --find-links $run ai-knowledge
& $clean -I -m ai_knowledge
```

预期三项输出分别是 knowledge=ok、write=saved、memory=ok。示例见 [离线入口](src/ai_knowledge/__main__.py)。FixtureModels 是固定向量测试替身，不可用于业务检索。initialize_empty 只为新建测试文件提供最小表结构，不能对现有文件执行。宿主数据库需包含原有 Store 完整表结构。

## 进程内接入

SDK 通过 KnowledgeSDK.sqlite 显式接收租户、角色文件映射、共享用户键、向量与重排实现，可选注入审计和代次回调。不同角色不能指向同一库。调用方使用服务端构造的 RequestContext，deadline 为 time.monotonic() 的绝对秒数，关闭时调用 await sdk.close()。独立应用必须自行认证，不可直接把请求 JSON 反序列化为上下文。

现有 gateway50.main 和 Gateway 构造器新增两个可选的仅限服务端参数。下例仅描述参数组装，不会启动服务器。使用前需把 wheel 安装在调用进程的 Python 环境，并提供本地 knowledge_bridge.py。

```python
from knowledge_bridge import Principal

backends = {
    "xiaolin": {"knowledge_backend": "sdk_sqlite", "memory_backend": "sdk_sqlite"},
    "peizong": {"knowledge_backend": "legacy", "memory_backend": "legacy"},
}
# 仅演示授权表的接口，初始状态拒绝所有受限访问。
verified_sessions: dict[tuple[str, str], Principal] = {}

def resolve(session_id, avatar_id):
    return verified_sessions.get((session_id, avatar_id))

# 由宿主构造 Gateway(knowledge_backends=backends, identity_resolver=resolve)
```

- 默认两个参数都省略。原网关不导入 SDK，也不会改变身份策略。单小霖配置必须从映射中移除范总。启用时先检查角色库及索引。缺包、缺少解析器或库配置错误会阻止显式启用，禁止静默回落。
- 解析器只做线程安全、常数时间的本地快照读取，可能从事件循环和 SQLite 工作线程调用。禁止查库或联网。由可信宿主事先完成身份核验并在换人或撤权时更换快照、递增 version、终止旧会话。存量 user_key 为宿主映射的主体键加冒号和 scope。测试可使用不带冒号的旧键。不能直接信任 X-Xiaolin-User、浏览器 scope、展示会话 ID 和 Fay 固定用户名。
- Principal.kind 为 verified、visitor 或 manager。grants 使用 frozenset。knowledge_read 只读本人，shared_read 读角色共享块，knowledge_manage 管理本人块，shared_manage 管理共享块。memory_read 与 memory_write 独立。visitor 最多只读明确授权共享块。只有 manager 且有 audit_role 才能查看对应角色审计。未提供真实认证系统。
- 按角色和分类选择 legacy 或 sdk_sqlite。混用时可见性、管理检查和候选过滤共用授权层，旧分类仍使用旧检索算法及写入路径。受控回退时保留 identity_resolver，把两种后端都切到 legacy，排空写入并重建会话。完全移除桥会恢复历史权限行为，不适合已开放私有数据的场景。M1 无跨库双写。
- 只读 Fay 接口为 FayReadAdapter(sdk.knowledge).lookup(ctx, query)。只允许 mode 为 fay_reader 的可信检索调用方。小霖 B 保持原 SSE/WS 及本地跳写，范总 B 复用原 Router。没有修改 Fay vendor 或接管其内部记忆。
- 单租户 SQLite 查询仍受最近 1000 行限制，保留当次可比的模型与维度。混合向量返回 partial。已完成问答不视作用户确认的事实。外部进程更改数据库后须重建能力快照。
- 现有发布脚本仅列举历史文件，不会自动分发 SDK 和桥。本轮不要用它发布新模块。

## 重跑本地对照

本仓库的宿主集成测试使用数字人虚拟环境和本地 LiveTalking。部署测试仅模拟 Docker、端口与 Nginx。下面的单角色重跑仅用于新套件。

```powershell
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:QWEN_STATE_DIR = "$run/state"
$q = 'avatar-2d/experiments/qwen-realtime-v2'
$vendor = (Get-ChildItem avatar-2d/vendor/LiveTalking-* -Directory | Select-Object -First 1).FullName
$env:PYTHONPATH = "$vendor;$PWD/$q;$PWD/ai-knowledge/src"
$env:XIAOLIN_ONLY = '0'
& $python -m unittest discover -s $q -v
& $python -m unittest discover -s deploy/t4-cloud/multi-avatar -b -v
& $python -m unittest discover -s avatar-2d/experiments/presenter-50fps -v
& fay-ue4/.venv-fay/Scripts/python.exe -B avatar-2d/tests/check_automatic_gestures.py
node --test "$q/test_latency50.js"
& $python -m unittest discover -s ai-knowledge/tests -v
& $python ai-knowledge/benchmarks/dispatch.py
& $python ai-knowledge/benchmarks/media_cpu.py
$env:XIAOLIN_ONLY = '1'
& $python -m unittest discover -s ai-knowledge/tests -v
```

性能脚本只在临时库操作。dispatch 测 Session.refresh_lookups 缓存命中与 begin_turn，另做后台写压测。media_cpu 用合成固定图像驱动实际 YUV420P 转换和本地队列，分空闲和同负载组，第二轮逆序执行。未包含口型模型、H.264 编码、WebRTC 或扬声器。
