# PongMetal 与 MacNativeGames 在 RTX 4060 上的实测

按下方步骤完成构建后，双击 `play/PongMetal.exe` 打开 800 × 600 的窗口。程序选中名称含 RTX 4060 的 Vulkan 设备，默认开启 SMAA High。窗口停留在等待画面或最小化时，程序会暂停连续渲染。运行依赖同目录的 DLL、本机 NVIDIA Vulkan 驱动和已安装的 Apple Metal Developer Tools for Windows。

| 按键 | 功能 |
| --- | --- |
| 空格 | 开球。七分结束后按一次重置，再按一次发球 |
| W / S 或 ↑ / ↓ | 上下移动左侧球拍 |
| F | 在原始画面、FXAA、SMAA High 中循环切换 |
| M | 静音或恢复声音 |
| Esc | 退出 |

## 验证范围

[MacNativeGames](https://github.com/ly05010419/MacNativeGames/tree/d8c1cf58b6dcd8c67542467bb262ae321cc1637c) 要求使用者提供游戏内容。本次使用其公开的渲染代码和测试数据生成方法，没有使用商业游戏文件、密钥、虚拟机或远程 GPU。

可玩的游戏采用 [Razormaron/PongMetal](https://github.com/Razormaron/PongMetal/tree/2a477b1ad0598d42409b592d54a5d77a8562731e) 的 MIT 许可源码。Swift 5.10.1 直接编译 GameState.swift 和 ShaderSource.swift。prepare.ps1 只对 Renderer.swift 的副本替换平台导入，并把窗口标题更新放在 Win32 UI 线程执行。原有的顶点生成、球拍与球的物理逻辑、AI、计分、渲染管线描述、绘制调用和 Metal 着色器都参与运行。上游未提供音效，Windows 版本用合成音响应同一批事件。

[pong/Bridge.swift](pong/Bridge.swift) 实现这个游戏用到的单窗口、单管线 Swift 接口子集。[pong/Host.cpp](pong/Host.cpp) 适配 Win32 输入、音效与显示。Swift 的 MSL 源码在运行时交给本机 Apple 编译器，ReverseMolten 通过 metal2vulkan 将 AIR 翻译为 SPIR-V 并由 Vulkan 执行。GDI 展示 GPU 回读的 BGRA 图像。每帧同步回读会限制大分辨率和复杂场景下的性能。

[aa.hpp](aa.hpp) 使用 MacNativeGames 的 totk_smaa_shader.h、totk_fxaa_shader.h 和原始查找表。两个滤镜直接作用在游戏画面上。C++ 端重写了命令编码和绑定，未运行上游的 Objective-C Metal 4 主机程序。BC2 解码为独立合成数据测试。这里验证的是 Windows x64 源码移植和这部分 Metal 能力，未实现 Mach-O 加载、ARM64 指令翻译或通用 AppKit / MetalKit。

## 本机复测

在此目录打开 PowerShell 7。首次使用需要先按下方来源说明取回上游文件并准备编译工具。游戏启动时无需 Swift 编译器。重新编译时请先退出交互窗口，以便更新 EXE 和 DLL。

```powershell
.\build-game.cmd
.\test-game.ps1
.\run-probe.ps1
```

- 对局日志 `output/game-test.log` 记录 GPU、着色器、三种模式的命令数、自动输入、得分、重开、回读核对和六秒限速结果。自动输入通过隐藏窗口的 WM_KEYDOWN 和 WM_KEYUP 发送，使用游戏原生随机发球，每次测试总帧数可能不同。六秒测试使用 Win32 内存 DC，不含桌面合成或显示器刷新。FFmpeg 可选，用于把 BMP 导出成 PNG `output/match.png`。
- 进程记录 `output/gpu.log` 含已加载模块及 Windows 3D 引擎计数器。与 Vulkan 枚举 `output/devices.log` 对照，可验证同一设备的 LUID。该标识可能在重启后变化。
- 抗锯齿 `output/aa.log` 覆盖四种 SMAA 质量与 FXAA、四种图案、三种像素格式，按上游 [smaa_gpu_probe.m](https://github.com/ly05010419/MacNativeGames/blob/d8c1cf58b6dcd8c67542467bb262ae321cc1637c/tests/smaa_gpu_probe.m) 比对平坦区域、边缘变化、透明度和灰度。BC2 `output/bc2.log` 对共享的 nvn_bctc.metal 进行 64 块解码并检查输出和前后保护字节。
- 编译依赖本机 VS 2022 Build Tools、上层 dist 中的 ReverseMolten 库，以及 ../target/mng-swift/swift 下从官方 Swift 5.10.1 解出的精简 x64 工具链。build-game.cmd 通过 swift-frontend 生成 Game.obj，MSVC 完成链接。独立探针使用 MinGW g++。本机没有为此全局安装 Swift。

## 来源与许可

[MacNativeGames 清单](upstream.json) 和 [PongMetal 清单](pong/upstream.json) 固定提交。sources.txt 和 pong/sources.txt 为对应的 Git blob 哈希。需要恢复上游文件时，可在此目录运行 `./fetch.ps1` 和 `./fetch.ps1 -Project ./pong`，依赖 gh、git、curl 和网络。

上游许可及声明见 [PongMetal MIT](https://github.com/Razormaron/PongMetal/blob/2a477b1ad0598d42409b592d54a5d77a8562731e/LICENSE)、[MacNativeGames MIT](https://github.com/ly05010419/MacNativeGames/blob/d8c1cf58b6dcd8c67542467bb262ae321cc1637c/LICENSE)、[上游第三方说明](https://github.com/ly05010419/MacNativeGames/blob/d8c1cf58b6dcd8c67542467bb262ae321cc1637c/THIRD_PARTY_NOTICES.md)、[SMAA](https://github.com/ly05010419/MacNativeGames/blob/d8c1cf58b6dcd8c67542467bb262ae321cc1637c/games/totk/third_party/smaa/LICENSE.txt)、[FXAA](https://github.com/ly05010419/MacNativeGames/blob/d8c1cf58b6dcd8c67542467bb262ae321cc1637c/games/totk/third_party/fxaa/LICENSE.txt)、[Swift](pong/Swift-LICENSE.txt) 及 [Congeal 依赖说明](../THIRD_PARTY.md)。本目录用于本机研究。
