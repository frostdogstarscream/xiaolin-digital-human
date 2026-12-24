# C1 角色业务隔离

前序 [B10](avatar-engine-b10-offline.md)，撤回到 `f24d98f`。未切现有 Fay 或角色入口。

[会话与业务接口](../avatar-2d/experiments/qwen-realtime-v2/scoped_dialogue.py)由宿主绑定租户、角色、服务端访客、作用域、授权版本和角色配置代次。查询参数只能传问题、记忆查询意图或已授权的工具名。上下文按轮创建，入口、异步返回和交付确认都检查代次和撤权。每轮只指定一位回答方，Fay 失败直接失败。人设、问答和工具可分别接入，Fay 读路径复用 `FayReadAdapter`。访客标识与旧版固定通信用户名无关。未获核验的访客只能看角色共享资料。不保存打断、工具结果、记忆回看或未确认交付的轮次。

[离线资料和工具](../avatar-2d/experiments/avatar-lab/lab_services.py)使用 M3.1 的 `search(ctx, query, rerank=True)` 读接口和仓库 KnowledgeSDK SQLite。每个角色的知识和记忆物理分库，库内校验所有者、资源标识和向量模型。FAQ 只有精确问题且当前可见的已审核来源一致才直答。普通命中明确显示为资料摘录。离线没有接 PostgreSQL、生产 Fay、个人资料或云端工具。默认索引为字频测试实现，BGE 单独执行。

## 可重放结果

在 `avatar-2d/experiments/avatar-lab` 执行 `python -B -m unittest discover`。13 项通过，含本阶段 6 项。覆盖并发同问、同访客跨角色、第二访客回看、空库、撤权、打断、错轮、行缺失、错库、工具越权、超时、8 种 Fay 开关及单次回答。Fay 业务端为本地模拟。

[真实推理检查](../avatar-2d/experiments/avatar-lab/check_bge.py)用本机 M3 Python 环境执行 `python -B check_bge.py <离线模型目录>`。两个虚构角色并发，中文 BGE 512 维修订 `8dbf15180694` 和重排修订 `119fafd70128`，CPU 首次加载 1468 ms。数字为业务层从提问到文本结果，未含语音和网络。

| 角色 | 回答路径 | FAQ ms | 记忆 ms | 改写问法三次 ms |
| --- | --- | ---: | ---: | --- |
| 琥珀 | 本地 | 2.417 | 25.084 | 58.581 / 55.981 / 54.012 |
| 青蓝 | Fay 接口模拟 | 2.905 | 26.083 | 43.585 / 40.232 / 42.555 |

均返回各自的开放时间，另一访客回看为空。测试目录随用例清理。正式 M3.1 混合检索、真实 Fay、真人体验与 B4 均保留独立验收。
