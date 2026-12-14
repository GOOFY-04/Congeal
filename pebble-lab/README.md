# Pebble 在 Windows 上的运行实验

测试对象是 [thebriangao/pebble 的固定提交 2419b8d](https://github.com/thebriangao/pebble/tree/2419b8d60f5bcdd99acb3b6b65e3a87d0b34e109)。这里有两条独立的运行路径。

## 直接运行原版 ARM64 包

本页的 `input/`、`build/` 和 `out/` 均为 `pebble-lab` 下的本地目录，仓库不含应用包、依赖和测试输出。先按 [ARM64 运行说明](ARM64.md) 准备运行环境。

双击 [run-arm64-world.cmd](run-arm64-world.cmd) 自动从原版菜单创建测试世界，等地形生成后显示窗口。双击 [run-arm64.cmd](run-arm64.cmd) 可从标题菜单自行操作。脚本直接加载已有的 `Pebble.app`、资源和着色器缓存，无需重编译游戏或启动 macOS 虚拟机。首次显示需要等待 ARM64 初始化和资源包加载，进入世界需要数分钟。可验证地形和交互，速度仍远低于实时。

普通运行不保留进度。使用 `& .\run-arm64-world.cmd --save` 在世界内关窗并通过校验后，可双击 [resume-arm64-world.cmd](resume-arm64-world.cmd) 从快照副本继续。读档过程不会覆盖快照。本次测试的读档报告和画面保存在 `out/arm64-resume.json` 和 `out/arm64-resume-frame.png`。

## 在 Windows 版测试宿主中游玩

双击本目录下的 `play.cmd`。也可以在 PowerShell 中运行 `& .\play.cmd`。首次启动会先在控制台生成区块，随后打开窗口。脚本设置工作目录、存档路径和本地 Vulkan 管线缓存。请保留本目录的 build 和 out 文件夹。

| 操作 | 按键 |
|---|---|
| 移动、跳跃 | WASD、空格 |
| 潜行、疾跑 | Shift、Ctrl |
| 转动视角 | 按住鼠标右键拖动 |
| 挖掘、选取、使用 | 左键、中键、F |
| 切换快捷栏位置 | 鼠标滚轮 |
| 保存并退出 | Esc 或关闭游戏窗口 |

使用创意模式、种子 12345、视距 3。窗口正常关闭时将世界写入 `out/world-test/Pebble/pebble.db`，并将活动存档 ID 写入 `out/world-test/session-id.txt`。下次启动时恢复。请勿同时运行多个实例。自动测试创建独立的测试世界。交互启动、窗口显示、脚本移动和转向、关闭和重开已测，未逐项人工验证按键。

界面仅显示第一人称场景和准星。菜单、背包、完整 HUD、音频、实体绘制、透明水体、阴影和资源包选择尚未接入。受视距和区块边界影响，远景可能有缺口。窗口播放使用同步 GPU 回读和 Win32 GDI 显示，尚未接入交换链。游戏核心会继续处理模拟和网格更新。

## 验证结果

| 路径 | 执行内容 | 本地输出 |
|---|---|---|
| Windows x64 Swift | 65 个原版 PebbleCore 源文件与上游 pebsmoke，461 项通过，未重录基准 | `out/pebsmoke.log` |
| Windows 游戏循环 | 创建世界、模拟按键和鼠标、加载 81 个区块、接收 600 个分段、SQLite 刷盘、另启进程核对时间和位置 | `out/world.log` |
| RTX 4060 Laptop GPU | 真正的 Metal 着色器编译为 AIR 和 metallib，ReverseMolten 转为 Vulkan 工作。30 个函数可解析，实际使用 7 条不同的图形管线 | `out/gpu.log`、`out/terrain.log` |
| Windows x64 测试宿主交互窗口 | 1280×720，48 帧第一人称脚本移动，Release 测得约 37.9 帧/秒。另有两次 10 帧的窗口保存、重开测试 | `out/walk.log`、`out/play-session1.log`、`out/play-session2.log` |
| macOS ARM64 | [Pebble 工作流](ci/pebble.yml) 构建原版、验证签名、运行 461 项基准、创建世界并由 PEBBLE_SHOT 抓取画面后退出 | `input/actions-48993928041/tests/mac.png`、`input/actions-48993928041/tests/launch.txt` |
| Windows 执行 macOS ARM64 机器码 | 直接从原版 Pebble 和 pebsmoke 的符号表找到 8 个函数，分别用同一批 4 组参考值和 896 组对照测试，全部通过 | `out/native-cases.log` |
| Windows 执行原版应用入口 | 已执行原版委托、资源包、GameView、六次主队列回调、重排布局及首帧提交 | `out/arm64-launch.json`、`out/arm64-frame.png`、`out/arm64-window-check.log` |
| Windows 执行 ARM64 单人世界 | 原版创建世界、区块生成、网格、Vulkan 地形和 HUD、脚本移动、退出写入 SQLite，另启进程调用原版 SaveDB 读回 | `out/arm64-world-frame.png`、`out/arm64-world.json`、`out/arm64-readback.log` |

帧率为世界预加载完成后的短时脚本运行结果，包含模拟、绘制、同步回读和窗口显示。脚本给每帧固定 50 毫秒模拟时间，手动运行使用真实时间。结果不代表完整应用、长时间游戏或 ARM64 翻译的性能。macOS 截图使用原版默认资源包和原始相机，Windows 运行的是 Swift 生成的 789 层程序纹理，两者不宜做逐像素比较。

本地画面包括第一人称视角 `out/walk24.png`、地形俯视图 `out/terrain0.png`、天空与后处理 `out/sky1.png`，以及 ARM64 测试程序的 GPU 回读 `out/arm-sky.png`。

## 实现范围

### 本机重编译

`official.py` 按 Git blob 哈希校验选取的 98 个上游文件。只读取 `input/official`，不读取其他来源的检出目录。Swift 5.10.1 的 Windows 工具链直接构建 Swift 5 语言模式的单模块。生成副本去掉 Apple simd 和跨模块导入，通过 `swift/WinMath.swift` 补充向量、矩阵和计时。世界测试另将设置和 SQLite 路径限定在实验目录中。原始源文件和 10 个 goldens 不改动。

`swift/WorldMain.swift`、`swift/Interactive.swift` 通过 GameHost 接收原版网格，传给 `play.cpp` 和 `terrain.cpp`。宿主提供 Win32 输入、相机和绘制命令。原版 Shaders.swift 中的 MSL 经 Windows Metal Developer Tools 编译。后端新增 C 接口支持二维纹理数组、按层上传、深度附件、深度测试和比较采样。交互版使用原始地形与天空着色器。另一个离屏程序单独验证云、天体、泛光、模糊和合成。地形测试对同一视角做逐像素复现，反序绘制允许少量共面像素差异。

### ARM64 诊断

`darwin/image.py` 读取 arm64 Mach-O、通用文件的 arm64 切片、LC_MAIN、段、间接符号以及部分 chained fixups。通过 [Unicorn 2.1.4](https://www.unicorn-engine.org/) 在 Windows x64 进程内动态翻译。无需启动 macOS 虚拟机。仅供可信的本地实验文件使用。

- `darwin/native_cases.py` 直接执行 Actions 产物中原有的 mix32、hash2、hash3、RandomX 初始化及 next、floorDiv、posMod 和 chunkKey。调用函数时不走 AppKit 主入口。另有 Apple 工具链编译的小型 NativeHash，LC_MAIN 正常退出。
- `darwin/check.py` 使用独立的 PebbleProbe 和 classic 测试程序。部分纯整数 Swift IR 在 Windows 重新定向为 ARM64，宿主另生成调用入口。它们执行部分 Darwin 系统调用、少量 Objective-C 消息、Swift 引用计数及天空绘制。两种绑定方式的 GPU 回读一致。
- `darwin/real.py` 诊断完整应用。在诊断模式中，缺失符号会指向独立的未映射地址，首次访问即停止并记录。严格模式会提前拒绝缺失导入。诊断返回 2 表示完整启动被阻挡。已解析的名字也可能只有部分行为。缺失数不能换算成完成比例。
- 支持原包所需的一部分 Swift 元数据、值操作、集合、引用计数、Objective-C 类和方法注册、AppKit、MetalKit、Foundation、CoreGraphics 以及离线音频。尚缺完整 dyld、线程、文件和析构语义，宿主堆对象使用进程内分配区。启动遇到不支持的操作会停下并记录，不对缺失函数通用返回成功。

## 复测与构建

在本目录 PowerShell 中执行。以下命令均使用本机文件，不会自动提交或触发新工作流。

```powershell
& .\play.cmd --walk
& .\terrain.ps1 -SkipBuild
python darwin/native_cases.py
python darwin/real.py input/actions-48993928041/Pebble.app
& .\verify.ps1 -Window
```

从现有开发环境重编译使用 `& .\verify.ps1 -Rebuild -Window`。需要上级目录的 ReverseMolten SDK、mng4060 辅助头、Rust stable GNU 及已缓存的依赖、MSVC 工具链和 rust-lld、MinGW-w64、Windows Swift 5.10.1、Anaconda SQLite、Metal Developer Tools、Python 和 ffmpeg。可用 PONG_SWIFT、SQLITE_ROOT、RM_METAL_BIN 指定相应目录。Unicorn 安装在 build/deps。原始 SDK 压缩包未重新发布，新增的 C API 来自上级源码树和本实验的 build/reverse_molten.dll。

默认复测保留原版应用的诊断结果。若最后的 `$LASTEXITCODE` 为 2 且有 `Full native launch blocked` 警告，表示本地子测试已通过，原版 ARM64 应用主入口仍被阻挡。`-SkipNative` 可单独运行 Windows 版和自建 ARM64 测试程序。测试窗口由 `-Window` 打开并自动关闭，普通交互请直接使用 `play.cmd`。

本次测试的应用包位于 `input/actions-48993928041/Pebble-arm64.zip`。首次构建因 lipo 参数顺序错误中止，第二次修正后完成。重新构建时可参考 [Pebble 工作流](ci/pebble.yml)，在自己的仓库中配置并手动运行。工作流的产物保留 1 天。下载时给 [ci/fetch.ps1](ci/fetch.ps1) 传入自己的 `-Repository` 和 `-Id`。新产物保存在 `input/actions-<运行 ID>/`，部分测试脚本需要相应调整默认输入目录。若不具备这些产物，可以用 `-SkipNative` 单独验证 Windows 路径。

请遵守 [Pebble 上游许可及第三方资源说明](https://github.com/thebriangao/pebble/blob/2419b8d60f5bcdd99acb3b6b65e3a87d0b34e109/LICENSE)。Windows x64 测试宿主使用程序纹理，原版 macOS 应用包中的 [Faithful 32x](https://faithfulpack.net/) 纹理由 Faithful 团队及其贡献者创作，适用包内附带的独立许可。
