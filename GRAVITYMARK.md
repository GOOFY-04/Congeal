# GravityMark 1.89 的 macOS Metal 测试

2026-12-13 在 Windows x64 和 NVIDIA GeForce RTX 4060 Laptop GPU 上测试。**启动和离屏读回通过，百万小行星基准未完成**。最后一张图是带有初始化计时的加载界面。程序没有开始正式的基准计时，没有可报告的 FPS 或分数。

## 复现

从 [Tellusim 官网](https://gravitymark.tellusim.com/) 取得 macOS 1.89 的原始应用。按随包手册使用，保留自己的应用和资源。仓库中只包含兼容层和测试代码。此实验会执行原生工具并编译客体提供的 MSL，仅适合可信的输入，不能作为安全沙箱。

本机使用 x64 Python 3.11 或更高版本、Unicorn 2.1.4、Pillow、现有的 `pebble-lab` 运行环境、GNU Rust 工具链、MinGW-w64 和 Metal Developer Tools for Windows。可用 `RM_METAL_BIN` 指定包含 `metal.exe` 与 `metallib.exe` 的绝对目录。脚本默认在 `target/gravitymark/GravityMark Installer/GravityMark_1.89.app` 查找应用。其他位置通过 `-App` 传入。

从仓库根目录执行下列命令。第一条按应用请求的语言版本编译，第二条显式启用兼容测试，并检查 GPU 读回。

```powershell
.\run-gravitymark.ps1
.\run-gravitymark.ps1 -Msl23 -RetryOptimization -CheckStartup -SkipBuild
```

脚本构建本机 DLL 并复制到 `pebble-lab/build`。已构建且后端没有改动时可用 `-SkipBuild`。默认看门狗为 300 秒，可用 `-TimeoutSeconds` 调整。严格模式与兼容模式各自输出 `target/gravitymark/metal-1080p-1m-<strict|msl23>.json` 和同名日志。有画面时还会写入 PNG。读取 JSON 中的 `frame` 字段确认该次执行有读回。各次运行的帧数随编译耗时而变。

- 默认退出码 2 表示尚未验证基准结果。程序自己的退出码在 `exitCode` 中。
- `-CheckStartup` 只改变测试判定。返回 0 要求原始输入保持一致、构造函数和主入口已执行、标题与日志确认目标设置、管线创建成功、实际提交绘制并读回非单色 1080p 图像，以及程序请求创建场景管理器。它允许后续基准创建失败。完整状态仍由 `status`、`reason`、`pipelineFailures` 及客体日志说明。
- `-Msl23` 仅限制编译时的语言版本，不编辑应用或着色器文本。`-RetryOptimization` 对后端拒绝的计算管线尝试不同的编译优化选项，维持相同的数学模式。没有使用替代着色器。这些选项不能证明符合 Metal 3 的语义。

## 应用和调用路径

按应用附带的窗口启动脚本，直接运行 `Contents/MacOS/GravityMark` 的 ARM64 切片，加载同目录的 `libTellusim_arm64.dylib`。跳过浏览器启动器。命令行采用手册中的小行星数量参数，单轮、窗口模式、时间抗锯齿开启，关闭垂直同步、计算光栅、网格着色、光追与传感器。没有上传结果。

```text
-metal -width 1920 -height 1080 -asteroids 1000000 -fullscreen 0 -temporal 1 -vsync 0 -raster 0 -meshlet 0 -raytracing 0 -nosensors 1 -sensors 0 -benchmark 1 -count 1 -close 1
```

```text
macOS arm64 主程序 + 随包 dylib
  → Mach-O 重定位、导入解析、构造函数和 LC_MAIN
  → Unicorn ARM64、Darwin 线程和 Objective-C 消息
  → AppKit 离屏窗口、CAMetalLayer 及 Metal 命令编码器
  → Apple Metal 编译器 → AIR / metallib
  → metal2vulkan → SPIR-V 和 Vulkan 命令
  → RTX 4060 → GPU 读回 → PNG
```

Windows 提取 DMG 时 7-Zip 19 报告过 HFS 头警告。启动器校验两个 Mach-O 和两个资源包的 SHA-256，校验 ARM64 代码目录的 130 与 3140 个页哈希，以及两个 ZIP 中 313 和 14 项的 CRC。这些检查用于检测文件损坏和变化，未验证 Apple 签名信任链。原始 DMG 的 SHA-256 为 `3e6538e488977cff803d7da9f54f1430a96a5500c2a7e865e76eba628f340399`。

## 2026-12-13 的结果

| 观察点 | 本机结果 |
| --- | --- |
| 载入 | 解析 783 个应用到随包库的导入，完成 70 个初始化函数。318 个外部符号中还有 94 个未绑定，实际访问将报错 |
| 请求参数 | 原版窗口标题为 `GravityMark 1.89 Metal 1,000,000`，实际读回 1920×1080 BGRA |
| 严格模式 | 本机 Apple Windows 编译器拒绝 `-std=metal3.0`，没有完成绘制 |
| 兼容模式 | 185 次原始库请求，另有 10 次优化重试。成功创建 162 条计算管线和 11 条图形管线 |
| 一次兼容模式复测 | 28 次提交，100 次绘制，1 次计算派发，21 次离屏呈现。包含初始化与退出清理，不能用来计算帧率 |
| 失败位置 | 进入 `Creating RenderManager`，延迟光照 `DEFERRED_LIGHT_SHADER` 的计算管线创建失败，原程序退出码 1 |

失败来自 [metal2vulkan 的资源句柄处理](https://github.com/steelbrain/metal2vulkan/blob/be289d6d80ebe0f837402283ef1805ba4ab09677/crates/metal2vulkan/src/lower/access/handle.rs)。默认编译结果在 `compute_main` 的块 1、指令 32 得到 `Lowering(Access) / HandleUse`。九组编译优化重试仍然得到 `HandleUse`，另一组 `-O0` 得到 `PointerStore`。下一步是为转换器补充资源句柄选择支持，分别用下述独立用例和原版程序验证。

兼容层只向客体暴露一个执行核心，多个线程按指令数轮转。回调在 GPU 完成后按调度、完成的顺序在客体线程执行。没有窗口交互，设备枚举只选择 RTX 4060。客体只能读取显式列出的资源包，日志和客体缓存留在内存中。外部进程与网络未转发，因此系统信息探测会有缺项。日志中的 5 GiB 是测试配置的资源预算，并非显卡物理显存。

## 独立的 GPU 回归测试

```powershell
.\tests\indirect.ps1
python tests/indirect_guest.py
python tests/depth_only.py
```

前两项共用仓库自写的 [indirect.metal](tests/indirect.metal)。计算内核在 GPU 私有缓冲区生成非索引和索引两条间接绘制命令，每条 50 万个实例，每个实例覆盖一个像素。读回 1920×1080 的画面，逐像素检查中央 1000×1000 区域和四周边界。两个接口各自得到 100 万白色像素和零差异。另测无效间接偏移、堆生命周期、立方体纹理分配、缓冲区填充和复制。该工作量不代表 GravityMark 场景的几何量或性能。

Objective-C 测试需要前一项生成的 metallib、与本次构建匹配的 `pebble-lab/build/reverse_molten.dll` 和一个客体地址空间。默认使用本机 PebbleProbe.app，也可用 `--guest` 指定受信任的兼容 Mach-O。测试直接驱动选择器，不启动该应用。深度回归另需原有的 Pebble.metallib。

### 资源句柄最小用例

```powershell
python tests/handles.py
python tests/handles.py --strict
```

[handles.metal](tests/handles.metal) 包含 8 个独立编写的 MSL 2.3 计算内核，不依赖 GravityMark 的资源。它们使用上述客体地址空间，只检查管线创建，不派发 GPU 工作。7 个用例通过。`selected` 在纹理数组元素和单独绑定的纹理之间做条件选择，随后采样，触发 `Access(HandleUse)`。在两个分支中分别采样的 `selected_color` 和只在同一数组内选择的 `selected_index` 均通过。

默认测试仅将 `selected` 的这一特定错误标为预期失败（XFAIL）。`--strict` 对任何失败都返回 1。该用例复现了相同的错误类别，尚无法据此确定 GravityMark 内部触发错误的具体操作。
