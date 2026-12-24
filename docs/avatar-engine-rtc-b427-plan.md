# B4.27　Opus 编码内存对照

## 问题与两条候选

[B4.25](avatar-engine-rtc-b425.md) 发现音频发送端约每 20 ms 多保留两次分配。复现用原有 16 kHz 单声道测试片段，SHA-256 见[协议](rtc-b427/protocol.csv)。不读取真实用户录音，不导出音视频内容。

A 是 aiortc 1.14.0 和 PyAV 16.1.0。B 在同版本的独立进程启动时尝试一次[兼容处理](../deploy/t4-cloud/multi-avatar/rtc_opus_compat.py)。仅对精确的 PyAV BlockingIOError、整数 EAGAIN、纯字符串消息、无日志且无文件名的情况只初始化一次底层 OSError。这样避免先写入 strerror 再由底层初始化接手时持续保留原引用。其余情况交给原始构造函数。先检查异常的类型、参数、文本、日志和文件名，安装后再次自检，不兼容时撤销或停止。本试验的更改作用于整个隔离进程，关闭进程即回退。没有改动依赖文件或现网模块。

C 作为 Windows 独立进程参考，使用官方 [PyAV 17.1.0](https://github.com/PyAV-Org/PyAV/releases/tag/v17.1.0) 和 [aiortc 1.15.0](https://github.com/aiortc/aiortc/blob/1.15.0/pyproject.toml)。前者包含 FFmpegError 和 AudioLayout 内存修复。[1.14.0](https://github.com/aiortc/aiortc/blob/1.14.0/pyproject.toml) 要求 av 小于 17。两者打包升级涉及 ICE、PeerConnection 和 SCTP，需要重新做传输回归，未改项目依赖或服务器环境。

## 控制条件

1. 每场在新进程执行[音频检查](../deploy/t4-cloud/multi-avatar/rtc_opus_probe.py)。比较 10、20、40、20 ms 输入的编码包边界及内容、输入与输出时钟、回读的双声道 48 kHz s16 采样摘要。每次重建编码器。每包时间戳步长 960，允许重采样器结尾仍有一帧在缓冲区。摘要一致只说明与原实现等价，仍要用真实会话检查语音首尾。
2. 以 320 样本为一帧。预热 1,000 帧，关闭跟踪测 18,000 帧的每帧进程 CPU 用时、墙钟中位和 P95。再单独跟踪 60,000 帧，完整回收一次，统计 opus.py 活跃字节。快速回放不等同于真实 20 分钟或系统 RSS。B 的音频摘要必须全部相同，线性分配应消失，若耗时异常则追加对照，不将其纳入默认开关。
3. 本机顺序 A/B/B/A、A/C/C/A。另用 B4.17 原有测试卡，A/B/C/C/B/A [解码 250 帧并重编码前 50 帧](../deploy/t4-cloud/multi-avatar/rtc_opus_video_check.py)，检查 1080×1920 和 50 Hz 时钟及压缩流、像素摘要。限定本机软件 H.264。
4. [R01–04](rtc-b427/protocol.csv) 由 4090 对应的隔离测试环境协调，94 GPU 0 上的 6445 验证容器内分别启动 CPU 进程。复用 B4.3 构建。先核对 Python、PyAV、aiortc，再按 A/B/B/A 顺序执行同一音频探针。若版本不符则停止 B。只比较同一系统的结果。超过隔离时限或 6444 被占用即中止、回收。无云模型调用，不能代替千问 Flash 和 4090 端到端回归。

部署工具 253 项 Python、26 项 JS 通过。关闭验证容器和独立进程后不留运行时补丁。
