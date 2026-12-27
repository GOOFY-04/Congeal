# GravityMark 1.89 的 macOS Metal 测试

测试平台为 Windows x64 和 NVIDIA GeForce RTX 4060 Laptop GPU。原版 macOS ARM64 应用以 1920×1080、一百万小行星和 Metal 渲染器运行。下表按实际着色器语言版本区分测试。早期测试使用显式 MSL 2.3 兼容模式。

## 2026-12-27 按原始 MSL 请求运行

Mac 的系统 Metal 编译器提前编译 244 份不同源码。Windows 上的 Congeal 加载原版 ARM64 应用，按请求校验并选取本地库，将 AIR 转成 SPIR-V，在本机 Vulkan 设备执行。复跑期间 Windows Metal 编译器已禁用，294 次请求全部命中，其中 290 次为 MSL 3.0，4 次为 MSL 1.2。下表各轮均无版本降级、无管线失败，程序正常退出。[复现步骤](docs/Launcher.md#reproduce-with-a-trusted-compiler)包含单独的私有采集与编译步骤。

| 运行条件 | 应用分数 | FPS | 计分秒数 | 场景帧 | 计分内 GPU 秒数 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 开启 CPU 采样，与另一项计算测试重叠 | 211 | 1.2 | 170.0 | 210 | 22.760 |
| 单独运行，默认线程策略 | 136 | 0.7 | 205.2 | 135 | 20.098 |
| 单独运行，HighQoS | 420 | 2.5 | 167.6 | 419 | 39.640 |
| `499e487`，默认线程策略 | 133 | 0.7 | 201.3 | 132 | 20.328 |
| `499e487`，HighQoS | 423 | 2.5 | 168.2 | 422 | 39.939 |
| `913058e`，HighQoS，间接绘制批处理 | 677 | 4.0 | 167.9 | 676 | 49.483 |
| `1f0bae9`，同配置，PowerShell 入口 | 666 | 4.0 | 167.7 | 665 | 49.061 |

使用 `--native-imports` 后，桥接器会在首次验证间接绘制命令后批量收集符合条件的参数偏移。每条绘制命令仍单独进入后端。两轮分别批量处理了 8,984,482 和 8,883,399 次间接绘制，覆盖率均超过 99.9%。相对 423 分这轮，分数分别提高约 60% 和 57%。计分帧间隔中位数从 0.350 秒降至 0.220 和 0.223 秒。首帧仍需约 20 秒。两次从启动到退出分别用时 252.719 和 253.094 秒。

第二至第七轮均关闭 CPU 采样，使用同一套 ARM64 引擎、编译库、Vulkan 后端和性能核偏好。第四、第五轮使用同一提交，仅改变 `--high-qos`。默认策略下，计分首帧耗时 63.090 秒，帧间隔中位数 1.041 秒。请求 HighQoS 后，这两项分别为 18.938 秒和 0.350 秒。423 分的测试从启动到退出共 251.422 秒，计分期间完成 5,392,067 次绘制和 72,574 次计算派发。1,268 个 Vulkan 批次均有 GPU 时间戳，422 个场景帧的读回哈希各不相同。两轮的总 GPU 时间对应不同的工作量。

136 分这轮总耗时 473.375 秒，计分开始后 64.608 秒呈现首帧，帧间隔中位数 1.029 秒。计分期间 407 个 Vulkan 批次的 GPU 时间戳完整，1,863,417 次绘制和 23,210 次计算派发均已核对。135 个场景帧的读回哈希各不相同。高光仍有偏亮现象，尚无原生 Metal 的同帧参考。各轮 CPU 用时差异较大，无法从这些数据分离出 MSL 版本对性能的影响。

### 同版本采集对照

在 `1f0bae9` 上单独启用 `-Msl23 -CaptureMsl`，原版程序报告 **647 分、3.9 FPS，计分 167.7 秒**。这一轮 290 次请求使用了显式的 MSL 2.3 上限。646 个场景帧均有不同的读回哈希，1,940 个 Vulkan 批次均有时间戳。重新采集的 244 份源码及编译选项与第一次一致。按请求内容还原引用后，44 组渲染配对也全部相同。两次采集的请求顺序发生变化，索引文件各有自己的 SHA-256。采集和精确复跑的时间差不能直接归因于着色器版本。

## 2026-12-18 通用启动器复测

在 `c074195` 上，原版应用报告 **268 分、1.6 FPS，计分 169.2 秒**。包含启动和退出共用 312.969 秒。本轮保留性能核心偏好，关闭 CPU 采样。计分开始后 30.636 秒首次呈现场景，268 个帧间隔的中位数为 0.526 秒。

计分期间完成 3,537,380 次绘制和 45,914 次计算派发。803 个 Vulkan 批次全部有 GPU 时间戳，合计 24.857 秒。267 帧场景读回哈希均不同。此次应用没有请求并发计算编码器。六张采样图仍有偏亮的高光，尚未与原生 Metal 逐像素对照。

## 2026-12-17 通用启动器实测

各轮的[汇总数据](docs/GravityMark-Runs.json)可用 `python -I -B tests/graphics_summary.py` 检查，无需安装应用。保存原始测试目录的机器还可以用 `--verify-only --check-published` 核对对应记录。逐帧统计的提交、绘制和计算派发总数均与计分区间的计数器差值一致。前五轮分别有 123、266、132、133 和 194 个不同的场景读回哈希。

在 `2a3a252` 上启用 CPU 采样并优先使用性能核后，原版程序报告 **133 分，0.5 FPS，计分 248.2 秒**。含启动和退出共用 898 秒，Windows 模拟线程累计消耗 851.719 秒 CPU 时间。72,668 次采样均命中最高性能等级，未丢弃样本。首次场景呈现耗时 108.716 秒，133 个间隔的中位数为 1.073 秒。

本轮计分区间执行 1,860,677 次绘制和 22,695 次计算派发。398 个 Vulkan 批次的 GPU 时间戳累计 19.840 秒，后端调用累计 22.025 秒。六张定时采样图覆盖了不同机位，部分向阳面仍明显过亮，尚未与原生 Metal 逐像素对照。不同轮次的运行时版本、统计开销和主机负载存在差异，不能单独归因于核心选择。

在 `67b1b52` 上以相同配置复测，原版程序报告 **134 分，0.5 FPS，计分 251.9 秒**。全程 843.985 秒，模拟线程累计使用 796.781 秒 CPU 时间。68,497 次采样全部落在最高性能等级。首次场景呈现耗时 110.774 秒，间隔中位数为 1.062 秒。计分区间执行 1,870,156 次绘制和 22,866 次计算派发，401 个 Vulkan 批次合计 18.018 秒 GPU 时间。总运行时间有所缩短，计分帧率基本持平。

在 `99687e3` 上复测，原版程序报告 **195 分，0.9 FPS，计分 209.7 秒**。全程 577.313 秒，模拟线程累计使用 541.766 秒 CPU 时间，46,196 次采样均落在最高性能等级。首次场景呈现耗时 70.112 秒，间隔中位数为 0.711 秒。计分区间执行 2,678,476 次绘制和 33,358 次计算派发，584 个 Vulkan 批次合计 17.413 秒 GPU 时间。此轮包含向量整数转浮点等多项改动，不能据此确定单项优化的增益。

在 `f5cd234` 上复测，原版程序报告 **267 分，1.4 FPS，计分 184.3 秒**，正常退出。使用更新的 ARM64 向量比较和 Objective-C 调用路径，保留时域抗锯齿与离屏读回。程序和资源的哈希在运行前后一致，未修改客体代码。含启动和退出共用 512.547 秒。

| 项目 | `f5cd234` 复测 |
| --- | ---: |
| 计分前加载画面 | 312 帧 |
| 正式场景呈现 | 266 帧 |
| 计分后首次呈现等待 | 46.238 秒 |
| 267 个时间间隔的中位数 | 0.495 秒 |
| 计分区间绘制与计算派发 | 3,520,568 次与 45,742 次 |
| 有设备时间戳的 Vulkan 提交 | 800 / 800 批 |
| 同步后端总耗时 | 25.938 秒 |
| 其中 GPU 时间戳合计 | 23.915 秒 |

程序全程有 8,712,966 次 Objective-C 调用经过原生桥接。294 次着色器库请求均成功，290 次使用显式 MSL 2.3 上限。第 3 帧通过场景检查，亮部仍偏白，尚未验证与原生 Metal 的像素一致性。

### 同日较早的测试

通过[通用启动器](docs/Launcher.md#graphics-through-the-same-launcher)，程序自行报告 **124 分，0.6 FPS，计分 199.7 秒**，正常退出。该轮使用可选的 ARM64 向量引擎、原生导入桥和显式 MSL 2.3 上限。计分阶段前排除 318 次加载画面呈现，正式场景呈现 123 帧，程序逐帧日志覆盖 124 个时间间隔。进入计分阶段后，首帧等待约 59.86 秒，全程计时间隔中位数约 1.11 秒。

计分区间内完成 1,717,865 次绘制、21,146 次计算派发。371 批 Vulkan 提交都返回了设备时间戳，区间累计 15.723 秒。同步后端调用合计 16.794 秒，包含等待 GPU 的时间。其余时间还包含客体执行、桥接、资源准备和读回，不能直接归给某一项开销。第 3 帧通过了场景内容、深度、多渲染目标、计算和间接绘制检查，亮部仍然偏白。原始程序和资源的哈希在运行前后一致。

通用启动器的引擎和跟踪选项与早期专用测试不同。四次记录都保留，单次跑分不足以证明某项优化的效果。

## 2026-12-15 完整跑分

| 完成的测试 | 程序分数 | 平均 FPS | 程序计时 | 正式呈现 | 绘制调用 | 计算派发 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 首次完成 | 74 | 0.3 | 281.8 秒 | 73 | 1,060,165 | 12,546 |
| 调整纹理对象上限后 | 168 | 0.7 | 240.9 秒 | 167 | 2,286,758 | 28,714 |

应用选择 Metal、光栅化和时间抗锯齿，关闭垂直同步、网格着色和光线追踪。两次运行都打开了本机编译库缓存和 Vulkan 管线缓存。分数和 FPS 取自 `Benchmark Finished` 之后的程序输出，绘制和计算统计来自基准期间完成的 GPU 命令。不能用呈现次数推算得分。

中间一次复测在第 77 次正式呈现后达到 1,024 个纹理对象的上限，未得到成绩。完整模式现在允许总计 16,384 个纹理和视图对象，底层纹理仍最多 1,024 个，纹理存储预算仍为 1 GiB。视图共享父纹理存储，保留独立的对象生命周期。其他模式仍使用 1,024 个对象的默认上限。两次成绩的差距不能单独归因于对象上限调整。

两次完成的测试都记录到 `Benchmark Finished`、`GravityMark 1.89 Done` 和客体退出码 0。应用输入在测试前后的哈希相同，两次使用相同的 Vulkan 后端 DLL。每次运行均成功处理 294 次编译库请求，其中 269 次命中磁盘缓存，创建 197 条计算管线和 49 条图形管线。完整测试的计时包括 ARM64 单线程调度、Objective-C 桥接、Metal 转 Vulkan、GPU 等待和每次呈现的离屏回读。高光仍偏亮，视觉一致性有待与原生 Metal 画面对照。没有上传排行榜。

首次完成时的 333 次加载呈现和调整后的 322 次加载呈现都不进入场景统计。程序逐帧报告保留一个初始时间点和一个开始时间点，其后各条时间记录与正式 GPU 呈现逐一对应。首次完成时，首个正式呈现前的间隔为 131.23 秒，约占程序计时的 46.6%。后续 72 次呈现耗时合计 150.60 秒，中位数为 1.684 秒。首次运行时采集器尚未自动识别得分，原始 JSON 保留空成绩，已通过[独立复核](tests/verify_gravitymark.py)从程序日志和逐帧记录验证结果。

复测的首个正式呈现占 100.93 秒，约占正式计时的 41.9%。后续 166 个间隔合计 140.00 秒，中位数 0.840 秒。含初始化和退出清理，客体全程耗时 772.55 秒。记录到 167 个不同的像素摘要，首次有明显场景内容的是第 3 次正式呈现。退出时桥接层还保留着 1,857 个纹理视图，已达到本次运行的视图峰值。放宽对象数量上限解决了本次中断，视图何时释放仍需排查。

## 2026-12-15 首次取得可见场景

在 Windows 本机从头运行，未使用 macOS 虚拟机或远端 GPU。正式启动后的第 3 次呈现得到第一张可见的 1920×1080 场景。已目视确认中央受光行星、行星阴影和环绕的小行星带。画面高光偏亮，尚未用同一机位的原生 Metal 帧验证视觉一致性。百万小行星是应用参数与生成日志确认的场景规模，不能推断屏幕上每一颗都可见。

本次使用[同步调度版运行时](https://github.com/GOOFY-04/Congeal/tree/f0844947ac1592f37350b483173450ec099ead48)，开启本机编译库和 Vulkan 管线缓存。第 310.4 秒开始创建 100 万颗小行星，第 417.5 秒更新场景，第 673.7 秒启动正式基准，第 824.6 秒结束捕获。此前有 349 次加载呈现。这个耗时包含启动、编译和场景生成，不能用于估算帧率。

| 正式呈现序号 | GPU 提交 | 绘制 | 其中间接绘制 | 计算派发 | 中央区域达到亮度阈值的像素 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 3 | 15,203 | 15,198 | 191 | 0 |
| 2 | 5 | 13,803 | 13,798 | 211 | 0 |
| 3 | 3 | 14,228 | 14,224 | 138 | 921,950 |

第 3 次呈现包含 4 次深度通道，最多同时使用 4 个颜色附件。14,220 次绘制使用多个颜色附件。GPU 命令和回读均为完成状态。PNG 解码为 BGRA 后的 SHA-256 为 `49b3f6fbc3fc5ce3c914c049865ba02cdc4f03dc5ebb69a22ae954b3f5901626`，与 GPU 读回一致。这是本次运行的摘要，不作为跨次运行的固定期望值。

累计创建 217 个纹理视图，记录 419 次资源屏障。294 次库请求全部成功，其中 269 次命中磁盘缓存。290 次使用 MSL 2.3 上限，4 次保留应用请求的 MSL 1.2。创建了 197 条计算管线和 49 条图形管线，没有使用优化重试，未记录管线失败。公开的[测试摘要](docs/GravityMark-1.89.json)仅保留复核所需的参数、计数和摘要，原始应用、缓存和截图留在本机。

## 纹理视图和渲染附件

已接通 `newTextureViewWithPixelFormat:textureType:levels:slices:` 和只传像素格式的变体。两个 NSRange 按 Darwin ARM64 的四个 64 位字段传入，先验证边界，再交给 Vulkan 后端。视图共享原图存储，保留直接父对象和堆分配，独立管理资源索引。首次重测创建了 28 个视图，随后停在计算编码器的 `memoryBarrierWithResources:count:`。现在会校验资源数组中的对象、设备和生命周期，并通过后端的计算编码器屏障同步。

修复屏障后，原版程序创建了 43 个纹理视图。正式场景的前两次 GPU 提交完成了 183 次计算派发和 140 次屏障，随后在 `MTLRenderPassColorAttachmentDescriptor setLevel:` 停止。颜色、深度和模板附件现已接入 `level` 与 `slice`，默认视口按所选 mip 计算。独立的[渲染附件测试](tests/render_subresources.py)验证了不同基础尺寸的双颜色附件、16 个相邻子资源、深度读回、深度模板一致性及范围错误。

应用向单层渲染通道显式传入 `renderTargetArrayLength = 1`，并为未使用的 Object 和 Mesh 阶段预绑定资源。桥接层分别保存这些绑定，检查设备和偏移量，保留资源到命令完成。当前运行使用顶点和片元管线，仍不支持多层渲染及网格着色器绘制。

[双端测试](docs/Differential.md) 在 Apple M3 上运行原生 Metal，在 RTX 4060 上运行 Vulkan。共享纹理、私有堆、父对象释放后读取、不同 mip 和 slice 的内容均与预期一致。[Objective-C 桥测试](tests/texture_view.py) 另行验证嵌套视图、范围溢出、屏障前后 GPU 数据、跨纹理复制和带行间距的读回。

## 复现

从 [Tellusim 官网](https://gravitymark.tellusim.com/) 取得 macOS 1.89 的原始应用。按随包手册使用，保留自己的应用和资源。仓库中只包含兼容层和测试代码。此实验会执行原生工具并编译客体提供的 MSL，仅适合可信的输入，不能作为安全沙箱。

本机使用 x64 Python 3.11 或更高版本、Unicorn 2.1.4、Pillow、现有的 `pebble-lab` 运行环境、GNU Rust 工具链、MinGW-w64 和 Metal Developer Tools for Windows。可用 `RM_METAL_BIN` 指定包含 `metal.exe` 与 `metallib.exe` 的绝对目录。脚本默认在 `target/gravitymark/GravityMark Installer/GravityMark_1.89.app` 查找应用。其他位置通过 `-App` 传入。

要按应用请求的 MSL 版本运行，请先按[私有编译步骤](docs/Launcher.md#reproduce-with-a-trusted-compiler)准备清单并保留可信摘要。将清单和摘要分别传给 `-MetalManifest` 和 `-ManifestSha256`，同时使用 `-Benchmark -Save 新目录`。复核时增加 `-VerifyOnly`。脚本不会向远程主机发送着色器，编译和测试分开执行。可增加 `-NativeImports -PreferPerformanceCores -HighQoS`，再通过 `-Engine` 选择已验证的 ARM64 引擎目录。

以下旧版 MSL 2.3 流程从仓库根目录执行，示例开启本地缓存。空目录首次执行时需要编译尚未缓存的库。

```powershell
$env:RM_METALLIB_CACHE = [IO.Path]::GetFullPath('target/gravitymark/library-cache')
$env:RM_PIPELINE_CACHE = (New-Item -ItemType Directory -Force -Path 'target/gravitymark/pipeline-cache').FullName
.\run-gravitymark.ps1 -Msl23 -Benchmark -TimedSlices
if ($LASTEXITCODE -ne 0) { throw 'Benchmark did not pass verification' }
python tests/verify_gravitymark.py --report target/gravitymark/metal-1080p-1m-msl23-full.json
```

`-Benchmark` 额外传入 `-status 1` 和 `-times`。时间文件写入客体临时目录，再由采集器导出到本机。完整模式的看门狗默认为 7,200 秒，可用 `-TimeoutSeconds` 调整。测试文件名带 `-full` 后缀，包含 JSON、日志、末帧 PNG 和 `.times.txt`。重复测试前应先保存该组文件。未完成时只认可当前 JSON 中明确关联的文件。

[成绩校验器](tests/gravitymark_result.py)只读取程序完成单轮基准后输出的结果。它检查分辨率、API、抗锯齿、小行星设置、退出码、原始输入、GPU 绘制、帧序和时间差，并逐帧比对客体时间与本机呈现时间。逐帧报告第四列的索引在一次完整运行内也会变化。轮次以 `Count: 1` 和程序结束标志确认。用 `python tests/benchmark_result.py` 和 `python tests/scene_capture.py` 运行离线回归。

只需首张可见场景时可单独执行以下命令。首帧测试不能给出完整分数。

```powershell
.\run-gravitymark.ps1 -Msl23 -FirstFrame -TimedSlices -SceneLimit 16 -TimeoutSeconds 3600
python tests/verify_gravitymark.py
```

单独执行 `.\run-gravitymark.ps1` 可测试原始语言版本。仅检查启动时可执行 `.\run-gravitymark.ps1 -Msl23 -CheckStartup -TimeoutSeconds 1200 -SkipBuild`。同一语言模式重复测试会覆盖对应报告，需留存时先备份报告、日志和 PNG。

脚本构建本机 DLL 并复制到 `pebble-lab/build`。已构建且后端没有改动时可用 `-SkipBuild`。非完整模式的默认看门狗为 300 秒，可用 `-TimeoutSeconds` 调整。严格模式与兼容模式各自输出 `target/gravitymark/metal-1080p-1m-<strict|msl23>.json` 和同名日志。有画面时还会写入 PNG。读取 JSON 中的 `frame` 字段确认该次执行有读回。各次运行的帧数随编译耗时而变。

- 默认退出码 2 表示尚未验证基准结果。程序自己的退出码在 `exitCode` 中。
- `-TimedSlices` 启用实验性的 ARM64 调度。通过 SVC 进入宿主函数，在调用返回后检查 25 毫秒时间片。首次使用时通过 MinGW-w64 的 `gcc.exe` 编译[计时回调](pebble-lab/darwin/slice_clock.c)到 `pebble-lab/build`。在长计算循环中每 4096 个翻译块检查一次时钟，从下一块开始前同步让出执行权。未启用时，多线程仍按指令数轮转。两种模式都只在一个执行线程上运行客体 ARM64 指令。
- [离线复核](tests/verify_gravitymark.py)检查当前应用包、后端 DLL、报告、日志和 PNG。可通过 `--app`、`--dll` 和 `--report` 指定自己的文件，PNG 和日志需与报告同名。脚本将 PNG 解码回 BGRA 后重新计算摘要，检查管线结果和正式场景的 GPU 工作量。它只验证文件的一致性，不能鉴定文件来源或替代目视确认。
- 多次测试可选用本地编译缓存。在仓库根目录执行 `$env:RM_METALLIB_CACHE = [IO.Path]::GetFullPath('target/gravitymark/library-cache')`，目录需可信且位于本地。默认关闭。缓存键包含源码摘要、实际编译参数和工具链信息，每次磁盘读取都校验长度和 SHA-256。缓存包含编译后的客体程序数据，请勿上传。启用后 `compilations[].diskCacheHit` 标明是否从磁盘复用。删除环境变量即可关闭缓存。
- `-FirstFrame` 在客体输出正式基准启动标志后统计已完成的 GPU 工作。要求一帧内有多颜色附件绘制、深度附件和计算派发，最终画面和回读均完成，且图像与加载画面不同。返回 0 还要求原版输入、场景、指定 GPU、管线和读回检查全部通过。通过后还要目视检查 PNG 中的场景内容。该选项在捕获时结束诊断运行，不提供 FPS。
- `-SceneLimit` 只控制 `-FirstFrame` 模式下正式启动后最多检查的呈现次数，默认 12 次。首次提交曾有 15,398 次绘制却只显示标题和角标。为排除此类画面，脚本检查中央 1440×810 区域，要求至少 64 种颜色且至少 1% 像素的 8 位亮度达到 4。逐次数据在 `scenePresentations` 中，超过 4096 种颜色记为 4097。这个条件只用于筛选，还需查看实际画面。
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

## 2026-12-14 的结果

| 观察点 | 本机结果 |
| --- | --- |
| 载入 | 解析 783 个应用到随包库的导入，完成 70 个初始化函数。318 个外部符号中还有 94 个未绑定，实际访问将报错 |
| 请求参数 | 原版窗口标题为 `GravityMark 1.89 Metal 1,000,000`，实际读回 1920×1080 BGRA |
| 严格模式 | 本机 Apple Windows 编译器拒绝 `-std=metal3.0`，没有完成绘制 |
| 修复前 | 185 次原始库请求，另有 10 次优化重试。成功创建 162 条计算管线和 11 条图形管线 |
| 句柄修复后 | 240 次原始库请求，无优化重试，成功创建 191 条计算管线和 24 条图形管线。随后遇到不支持的光栅化配置 |
| 转发光栅化选项后 | 270 次库请求，191 条计算管线和 40 条图形管线，通过 `Creating RenderManager`，进入 `Rasterization Mode` 和 `Creating Scene`。单次分配 64 MiB 加 105 字节时超过原有上限 |
| 扩大客体堆后 | 场景创建使用约 810 MiB 客体堆，第 272 次库请求后遇到颜色写入掩码限制 |
| 颜色掩码修复后 | 282 次库请求，191 条计算管线和 45 条图形管线。单次绘制需要多个颜色附件，客体桥在构建管线描述符时拒绝了该请求 |
| 多颜色附件接通后 | 287 次库请求，194 条计算管线和 47 条图形管线。原版成功创建了四附件管线，日志依次出现 `Creating 1,000,000 Asteroids` 和 `Updating Scene`。随后 2 GiB 客体堆耗尽 |
| 客体内存复用后 | 290 次库请求全部接受，197 条计算管线和 47 条图形管线，未记录管线失败。累计复用约 2.06 GiB，堆地址高水位约 1.39 GiB。程序在 511.6 秒时报告就绪并开始基准 |

12 月 14 日的兼容模式日志如下。511.6 秒是当时的加载和初始化时间。该次执行共有 317 次 GPU 提交、1,268 次绘制和 312 次离屏呈现，未验证首个正式基准帧。没有用这些计数计算帧率。

```text
Creating 1,000,000 Asteroids
Updating Scene
GravityMark 1.89 Metal is Ready in 511.6 s
Starting 1920x1080 Metal Benchmark
Resizing 1920x1080 frame
```

当时的阻塞点是 [Objective-C 纹理桥](pebble-lab/darwin/metal_abi.py) 缺少纹理视图接口。客体传入像素格式 125、纹理类型 2。现已接到后端的 [new_texture_view](https://github.com/steelbrain/metal2vulkan/blob/be289d6d80ebe0f837402283ef1805ba4ab09677/crates/metal2vulkan-runtime/src/texture.rs#L6006)。四颜色附件管线的像素格式按槽位依次为 115、110、90、70。

此前 `DEFERRED_LIGHT_SHADER` 在 `compute_main` 的块 1、指令 32 遇到 [资源句柄处理](https://github.com/steelbrain/metal2vulkan/blob/be289d6d80ebe0f837402283ef1805ba4ab09677/crates/metal2vulkan/src/lower/access/handle.rs) 的 `Access(HandleUse)`。修复前后输入均为 23,274 字节，SHA-256 为 `14899337d328418f0a53f9bee0f22f270c1b324de843c430778cb79260439e89`。这次同一输入在第一次编译后即创建 Vulkan 计算管线。复核时，先读报告中的 `deferredLight.ready` 和 `retryOptimization`，再用 `deferredLight.requests` 列出的请求序号（从 1 开始）查找对应的 `compilations[].compute`。哈希只用于结果比对，转译器不识别应用和着色器名。

[局部资源表处理](air/src/local_tables.rs) 将小型线程私有数组的动态读取拆成常量下标读取，由已有的单次写入分析验证对象没有逃逸，写入覆盖完整字节且在所有到达读取的路径上均已执行。只在能消除候选读取时保留结果。相同宽度的指针通过整数临时保存后，恢复原类型的句柄。每次处理一个动态下标，数组至多 32 项，每个入口最多增加 4096 条中间指令。无法确认安全的情况交回原有检查。

原版程序需要关闭光栅化的纯顶点管线，颜色格式为 80，深度格式为 260。新接口 `rm_pipeline_raster` 向 Vulkan 后端转发采样数、光栅化、Alpha 和间接命令缓冲区标志，原有接口保持默认值。验证范围是单采样纯顶点管线及已有的普通绘制。关闭光栅化但保留片元函数时，上游仍返回 `StageMismatch`，多采样纹理及间接命令缓冲区执行仍有限制。

本测试的客体堆从 512 MiB 按需增长，最初扩容至 2 GiB，复用内存后上限设为 3 GiB，单次分配最多 512 MiB。大块复制和填充按 1 MiB 分块，重叠复制按地址方向处理。`LibSystem` 为客体的 malloc 和 C++ new 维护单独的分配记录，按最小适用空闲块复用，释放时合并相邻块。calloc 会清零复用的内存。框架对象和 ABI 内部存储仍按客体进程生命周期回收。报告中的 `guestHeapUsed` 表示堆地址高水位，`guestReusedBytes` 为累计复用量，`guestLiveMallocBytes` 只统计仍在用的客体分配及对齐填充。Metal 缓冲区总量上限为 5 GiB。其他客体的默认限额不变。

兼容层只向客体暴露一个执行核心。回调在 GPU 完成后按调度、完成的顺序在客体线程执行。没有窗口交互，设备枚举只选择 RTX 4060。客体只能读取显式列出的资源包，客体文件写入留在内存中。外部进程与网络未转发，因此系统信息探测会有缺项。日志中的 5 GiB 是测试配置的资源预算，并非显卡物理显存。

大规模场景更新时，空闲块按大小和地址排序，分块存储。与原有平面列表相比，拆分和合并仅需移动局部数据，保留最小适用块和同大小优先低地址的分配规则。短字节比较和栈边界检查由受限 ARM64 例程执行。跨线程时重新发布当前栈的上下界，检查失败回退到宿主校验。报告中的 `frequentImports` 只统计进入宿主的调用。阶段耗时记录在 `milestones` 中，单位为秒，从测试启动开始累计。

早期测试使用 Unicorn 2.1.4 的异步超时轮转，在本机 ARM64 循环中出现过程序计数器仍然指向加载指令、目标寄存器却已经更新的情况。再次执行会把数据当作地址读取，触发 `UC_ERR_READ_UNMAPPED`。调度测试使用两个相依的加载指令和两个计数器，反复保存和恢复上下文，检查暂停位置、寄存器与计数器是否一致。

## 独立回归测试

```powershell
.\tests\indirect.ps1
python tests/indirect_guest.py
python tests/depth_only.py
python tests/guest_heap.py
python tests/mrt.py
python tests/render_subresources.py
python tests/guest_compares.py
python tests/guest_scheduler.py
python tests/msl_cache.py
python tests/scene_capture.py
```

前两项共用仓库自写的 [indirect.metal](tests/indirect.metal)。计算内核在 GPU 私有缓冲区生成非索引和索引两条间接绘制命令，每条 50 万个实例，每个实例覆盖一个像素。读回 1920×1080 的画面，逐像素检查中央 1000×1000 区域和四周边界。两个接口各自得到 100 万白色像素和零差异。另测无效间接偏移、堆生命周期、立方体纹理分配、缓冲区填充和复制。该工作量不代表 GravityMark 场景的几何量或性能。

Objective-C 测试需要前一项生成的 metallib、与本次构建匹配的 `pebble-lab/build/reverse_molten.dll` 和一个客体地址空间。默认使用本机 PebbleProbe.app，也可用 `--guest` 指定受信任的兼容 Mach-O。测试直接驱动选择器，不启动该应用。深度回归另需原有的 Pebble.metallib。开启光栅化时，64×64 深度图中有 1152 个像素的深度为 0.25，关闭后全部 4096 个像素保持清屏值 1.0。客体堆测试覆盖 64 MiB 加 105 字节分配、跨块重叠复制、填充、对齐和容量限制。

颜色写入掩码在 `rm_pipeline_color_mask` 中按 Metal 的位序传入。Objective-C 测试还会验证禁止写入、四个单通道及混合掩码 13，逐字节检查 1920×1080 BGRA 的目标像素和其余清屏区域。

### 多渲染目标

`rm_pipeline_mrt` 接收 8 个独立的颜色描述符，保留槽位、混合设置和写入掩码。`Render` 之前的 `RenderColor` 记录指定额外的绑定。兼容层在同一个 Vulkan 渲染通道内同时写入多个目标。原有单附件 C 接口仍可用。C++ 前端的描述符布局已变化，需用新版头文件与库一起重新编译。

[mrt.metal](tests/mrt.metal) 的片元函数向两个位置分别输出黄色和青色。`tests/indirect.ps1` 同时编译 [C++ 多目标测试](tests/mrt.cpp)，使用不同的清屏值和通道掩码。MinGW 和 MSVC 分别通过两张 64×64 BGRA8 图的逐像素校验。[Objective-C 测试](tests/mrt.py) 在两张 65×37 RGBA8 纹理上测试两组掩码，合计 9,620 个像素符合预期。另测单独清除第 7 号槽、录制后解绑、拒绝越界、重复和不完整的附件记录。这里验证的是单采样二维纹理。

### 资源句柄最小用例

```powershell
python tests/handles.py
python tests/handle_gpu.py
python tests/xcode_guest.py
```

[handles.metal](tests/handles.metal) 包含 8 个独立编写的计算内核。`selected` 在纹理数组元素和单独绑定的纹理之间做条件选择，随后采样。旧版在此返回 `Access(HandleUse)`。[AIR 规范化](air/src/handle_select.rs) 将局部槽与资源数组地址之间的选择改写为句柄值选择，交给已有的资源索引和 SPIR-V 生成逻辑处理。它只接受能证明来源、类型及读写关系的局部存储和非原子读取，不提前采样纹理。

前两项可用 `--guest` 指定客体，用 `--metallib` 指定预编译库。第一项要求 8 个内核全部创建管线，第二项在 RTX 4060 上派发 `selected`、`selected_color` 和 `selected_index`，交换最近邻与线性采样器，逐通道检查 48 个 `float4`。本机 MSL 2.3 与 Xcode 16.4 的 MSL 2.3、3.0 各两种数学模式共 5 组，40 次管线创建和 240 个向量均通过。其中 80 个向量来自原先失败的 `selected`。

第三项使用 [macOS 构建工作流](.github/workflows/metal.yml) 生成的独立测试产物。本次测试的默认目录为 `target/macos-metal/49213425335`，产物未随仓库分发。复测时可手动运行该工作流，在一天的保留期内下载并解压 `macos-metal`，将解压目录作为第一个参数传给 `tests/xcode_guest.py`，并用 `--manifest-sha256` 指定可信的清单哈希。

校验 12 份库与 ARM64 测试程序后，分别运行两个版本的间接绘制。GPU 读回的语言版本标记为 230 和 300，两个百万实例图像的 1920×1080 像素均与预期完全一致。这项测试只使用仓库源码，不能证明 GravityMark 的运行时 MSL 3.0 已可编译。

运行 `python tests/handle_arrays.py` 另测两个曾触发 `HandleUse` 的场景。相同下标访问两个纹理数组时，编译器可能先选择数组基址再索引。现在对等长同类数组分别计算候选句柄，按条件选择。运行时采样器与 `constexpr sampler` 混合时，只识别 AIR 元数据已声明的常量采样器。两项测试合计 32 个 `float4` 通过。

### 在 Apple M3 与 RTX 4060 上对照

在 Windows 运行 `python tests/handle_joins.py`。在 Mac 的仓库根目录执行以下命令，只需要系统框架和命令行开发工具。

```sh
clang -fobjc-arc -framework Metal -framework Foundation tests/native_handle_joins.m -o joins
./joins tests/handle_joins.metal
```

两个平台都读取 [handle_joins.metal](tests/handle_joins.metal)。测试覆盖嵌套选择、分别索引两个数组后跨基本块合并，以及固定字段和动态数组共存的局部结构体。每个用例分别使用最近邻和线性过滤。Windows MSL 2.3 经 Vulkan 执行，Apple M3 用原生 Metal 运行时分别编译 MSL 2.3 和 3.0，每组 128 个 `float4` 均与逐通道期望值一致。
