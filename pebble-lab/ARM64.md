# 在 Windows 上运行原版 ARM64 Pebble.app

## 已验证的启动路径

在 Windows x64 上，现有 macOS ARM64 包从 Mach-O 的 `LC_MAIN` 启动，完成 `applicationDidFinishLaunching:`。兼容层调用注册的 `MTKViewDelegate`，游戏自行编码和提交带按钮、文字和贴图的菜单帧。Vulkan 设备为 NVIDIA GeForce RTX 4060 Laptop GPU。完整世界尚未验证。可双击 [run-arm64.cmd](run-arm64.cmd)，或在本目录运行下方命令。

```powershell
& .\run-arm64.cmd
& .\run-arm64.cmd --check --seconds 3
python darwin/launch.py --check
```

本机使用 [Actions 48993928041](https://github.com/GOOFY-04/pebble-arm64-lab/actions/runs/48993928041) 构建的 [上游 2419b8d](https://github.com/thebriangao/pebble/tree/2419b8d60f5bcdd99acb3b6b65e3a87d0b34e109)。启动前后检查 `input/actions-48993928041/Pebble.app/Contents/MacOS/Pebble` 的 SHA-256。

```text
cd5cc912b4674b5f8cbbffbed09fc11e81a7357e38f8776e73a44d780b2f72b7
```

## 工程进度

| 环节 | 已验证的行为 |
| --- | --- |
| Mach-O 与 Darwin | 读取程序段、修正重定位和导入，Unicorn 在用户态翻译 ARM64。缺失导入进入独立未映射页，记录首次访问。 |
| Swift 与 Objective-C | 注册 218 个类和 218 个元类，解析 507 个选择器引用。实现本程序需要的部分元数据、值见证、字符串、集合、引用计数、Block 捕获和消息派发。 |
| 游戏初始化 | 原版注册 879 个方块、1,188 个物品、63 个生物群系、741 个合成配方。校验模式核对 128 个按键查询。 |
| Foundation 与资源 | SQLite 在内存创建四张表。原版 ZIP 读取器索引 3,399 个文件。Faithful 提供 784/789 个方块贴图、581 个物品图标、25 个动画和 20 张界面图，最终图集为 789 层 64×64。 |
| 窗口 | Win32 承载 NSWindow 与 GameView。调度六次原版延迟回调，全屏不可用时应用自行回退到窗口模式。 |
| 图形 | 24 条 Metal 图形管线。原包发起背景、标志、UI 三次绘制和 presentDrawable。ReverseMolten 经 Vulkan 提交，GPU 回读 1440×810 BGRA，窗口按比例显示。 |

## 证据与边界

- `out/arm64-launch.json` 记录原包摘要、执行阶段、导入、窗口、数据表和绘制。查看 `display` 与 `guestFrame` 核对真实委托呈现。`out/arm64-frame.png` 为原版菜单的 GPU 回读。
- `titleProbe` 和 `out/arm64-title.png` 来自额外调用 `renderTitle` 的 1280×720 单独测试，只含背景与标志。
- 本机依赖 Python、Pillow、regex、`build/deps` 中的 Unicorn 2.1.4、Windows Swift 运行库、`build/reverse_molten.dll` 和已有的 `build/Pebble.metal`、`build/Pebble.metallib`。使用与客体 MSL 匹配的缓存，启动不编译游戏。校验模式读取 `input/official/Sources/Pebble/main.swift` 核对键位。源码仓库不含这些本机输入与产物。
- 只运行可信的本地样本。兼容层没有提供隔离边界。尚无完整的 dyld、线程、文件系统、对象析构或持久化存档。音频只做离线波形测试。启动可耗时一至数分钟，主机负载影响明显。
- [其余实验与构建](README.md) 中的 `play.cmd` 使用另行编译的 x64 游戏宿主，性能和可玩性不能用于衡量本路径。
