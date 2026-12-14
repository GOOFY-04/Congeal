# 在 Windows 上运行原版 ARM64 Pebble.app

## 本机验证 · 2026-12-13

在 Windows x64 上从原版 Mach-O 的 `LC_MAIN` 启动，进入单人世界。游戏自行生成地形、照明、网格和 Metal 命令。ReverseMolten 经 Vulkan 在 NVIDIA GeForce RTX 4060 Laptop GPU 执行，回读 1440×810 BGRA 图像，由 Win32 窗口显示。无须 macOS 虚拟机，也无须在 Windows 重编译游戏。

**当前适合兼容性验证。** 首次画面和区块生成需要数分钟，单帧可耗时数秒甚至数十秒。近景、植被、准星和 HUD 已可见，远景未生成完，局部可见悬空树叶。脚本验证了输入结果，尚未验证长时间手动游玩。

## 在本机复现

先按[本机输入与证据](#本机输入与证据)准备应用包、依赖和着色器。在 `pebble-lab` 下从 PowerShell 执行，也可双击启动脚本。每次运行使用独立的内存数据库。

| 目的 | 命令 |
| --- | --- |
| 从标题菜单手动操作 | [run-arm64.cmd](run-arm64.cmd) 或 `& .\run-arm64.cmd --continuous` |
| 自动从原版菜单创建固定种子世界，地形出来后显示窗口 | [run-arm64-world.cmd](run-arm64-world.cmd) 或 `& .\run-arm64-world.cmd` |
| 短时窗口、脚本操作、退出并导出快照 | `& .\run-arm64-world.cmd --controls --save --seconds 5` |
| 无窗口重复验证创建世界和存档 | `python darwin/world_probe.py --seed 1207954218 --controls --save` |
| 在新进程执行原版 SaveDB 读取测试 | `python darwin/test_snapshot.py` |
| 从上次快照继续，关窗时保留原快照 | [resume-arm64-world.cmd](resume-arm64-world.cmd) 或 `& .\resume-arm64-world.cmd` |
| 在后台验证菜单读档和地形绘制 | `python darwin/world_probe.py --resume` |
| 测试启动、菜单、鼠标和 Esc | `& .\run-arm64.cmd --check --menus --continuous --seconds 3` |

窗口脚本会先在控制台显示加载阶段。普通窗口默认按输入或队列工作重绘，`--continuous` 启用持续绘制。世界脚本在窗口出现后持续绘制。按 Esc 暂停或返回，WASD 移动，移动鼠标改变视角，滚轮切换快捷栏。鼠标只在客户区内隐藏，不会锁住桌面。关窗退出。`--seconds` 从显示窗口后开始计时，退出会等待正在执行的游戏回调完成。

## 测试记录

固定种子通过原版 `GameView` 在创建表单中逐位输入。脚本依次点击 Singleplayer、Create New、Create World。读回的每项统计均来自本次原包执行，队列调度和随机内容会令计数变化。

| 观察点 | 窗口复测结果 |
| --- | --- |
| 世界 | 3 个维度已初始化，当前维度内存中有 35 个区块，渲染器有 9 个分段。检查区块坐标、非空气方块和天空光范围。 |
| 图形 | 末帧 8 个渲染阶段、39 次绘制，包括 5 次 `chunk_vs` 索引绘制，共 6,480 个地形索引。绘制和回读命令状态均为 4。 |
| 输入 | 对原版 GameView 发送事件，检查 Esc 暂停与恢复、水平和垂直视角变化、快捷栏从 0 切换到 1、W 使位置改变。Win32 键鼠映射另有隐藏窗口测试。 |
| 退出 | 窗口第 12 帧显示，第 13 帧后调用原版 `applicationWillTerminate:` 并退出。进程内记录的测试耗时 282.579 秒，含加载、脚本和存档。另一次无窗口验证耗时 197.212 秒。 |
| 存档 | 原版选择写出 15 个 VCK1 区块。逐个对照存档与内存中的方块和生物群系，核对玩家的位置、视角、快捷栏及维度。SQLite 完整性检查通过。 |
| 独立读回 | 新进程只读打开快照，复制到内存，再由 ARM64 `getWorld`、`getPlayer`、`getAdvancements`、`getChunkKeys`、`getChunk` 读取。区块数组、5 个实体、4 个方块实体与快照逐项匹配。非空物品栏、嵌套物品、附魔和装饰有额外构造样本。 |
| 菜单读档 | 另一次无窗口启动从 Play Selected 进入同一世界。玩家的位置、视角、维度和快捷栏与退出前一致。第 10 帧有 5 次地形索引绘制，35 个区块已载入，正常退出。测试用时 364.027 秒。 |

普通运行不会保留进度。只有 `--save` 在世界内退出并通过校验后才会替换本机的 `out/arm64-world.sqlite3`。这个诊断快照仅包含原版写出的区块，其余区块可能需要按种子生成。只使用本实验产生的可信快照。

`--resume` 把快照只读复制到本次运行的内存数据库，从原版 Singleplayer 列表选中首行，点击 Play Selected。测试会在第一帧模拟前核对玩家位置、视角、维度和快捷栏，再检查地形提交。此次读档不会覆盖原快照，也不自动保存新的进度。读档和新建使用独立的输出报告。

## 实现与限制

- Unicorn 在 Windows 进程内动态翻译 ARM64。加载器处理 Mach-O 段、重定位和导入。宿主只在自己的导入区实现常用 Swift 引用计数等操作。未解析的导入在首次调用时停下并记录。
- 注册 218 个 Objective-C 类和 218 个元类，解析 507 个选择器引用。补齐当前路径所需的 Swift 可选值、元组、字典、值见证和 JSON 类型，含 `StructurePlan?`、实体、容器和物品。布局及类型支持针对固定版本。
- 原版注册 879 个方块、1,188 个物品、63 个生物群系和 741 个配方。兼容层载入原包资源，处理 Metal 多阶段渲染、阴影深度附件、深度状态、偏移、剔除和索引绘制。窗口通过同步回读和 GDI 显示。
- 主队列、生成、网格及串行写入队列在单个 ARM64 执行线程上协作调度。新增读档绑定后，541 个导入中仍有 133 个未解析。已绑定符号也有部分实现。尚无通用 dyld、完整线程、文件系统和内存回收。客体堆上限 512 MiB，长时间运行可能耗尽。音频只有离线测试。兼容层不提供隔离边界。
- [本机 x64 移植实验](README.md) 的 `play.cmd` 使用另行编译的宿主，帧率数据仅适用于该路径。

## 本机输入与证据

测试使用 [Pebble 上游提交 2419b8d](https://github.com/thebriangao/pebble/tree/2419b8d60f5bcdd99acb3b6b65e3a87d0b34e109) 的 macOS ARM64 构建，构建过程见 [Pebble 工作流参考](ci/pebble.yml)。脚本默认从 `input/actions-48993928041/Pebble.app` 加载应用包。下方是本次测试启动前后核对的 `Contents/MacOS/Pebble` 的 SHA-256，其他构建的哈希可能不同。

```text
cd5cc912b4674b5f8cbbffbed09fc11e81a7357e38f8776e73a44d780b2f72b7
```

本机使用 Python、Pillow、regex、`build/deps` 中的 Unicorn 2.1.4、Windows Swift 运行库、支持深度命令的 `build/reverse_molten.dll` 和匹配的 `build/Pebble.metal`、`build/Pebble.metallib`。使用 `--save` 需要 Python 的 SQLite 支持 `Connection.serialize`。菜单校验模式从 `input/official/Sources/Pebble/main.swift` 核对键位。仓库不含这些本机依赖、应用包和测试输出。

本次验证的输出保存在 `pebble-lab/out/` 目录下。

| 验证阶段 | 本地输出 |
| --- | --- |
| 启动菜单 | `arm64-frame.png`、`arm64-launch.json` |
| 创建世界 | `arm64-world-frame.png`、`arm64-world.json`、`arm64-world-window.log` |
| 独立读回 | `arm64-readback.log` |
| 菜单读档 | `arm64-resume-frame.png`、`arm64-resume.json` |
