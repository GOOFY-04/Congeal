# ReverseMolten 0.1.0

Windows x64 上的 Metal 到 Vulkan 兼容层，支持 C++ 源码接入，也有一条实验性的 ARM64 Mach-O 二进制运行路径。

**通用图形测试**　[GravityMark 1.89 macOS ARM64](GRAVITYMARK.md) 在 Windows 的 RTX 4060 上通过 100 万小行星场景初始化，开始 1920×1080 Metal 基准。原先触发 `HandleUse` 的延迟光照管线已成功创建。当前使用 MSL 2.3 兼容模式，准备首帧时缺少纹理视图接口，暂无跑分。独立的 C++ 和 Objective-C 间接绘制均通过百万实例逐像素校验。纹理选择与局部资源表已用 Apple M3 原生 Metal 和 RTX 4060 Vulkan 验证。

**当前里程碑**　[原版 ARM64 Pebble.app](pebble-lab/ARM64.md) 已在 Windows x64 上从原包进入单人世界。原版代码生成区块、照明和网格，经 MTKView 和 ReverseMolten 在 RTX 4060 Laptop GPU 上绘制 1440×810 地形和 HUD。已验证窗口显示、脚本输入、退出存档和在新进程调用原版 SaveDB 读回快照。运行仍需数分钟，远景有缺口，尚未达到实时游玩水平。

仓库备份源码、测试与进度。应用包、第三方游戏资源、工具链、着色器缓存、二进制及本地运行报告不随仓库分发。[Windows 本机移植测试](pebble-lab/README.md) 单独记录另一条运行路径。

## 交付内容

| 路径 | 用途 |
| --- | --- |
| `bin/reverse_molten.dll` | Rust 后端，动态加载系统的 Vulkan loader |
| `include/Metal/Metal.hpp` | C++17 接口入口，含少量 Foundation 类型 |
| `lib/ReverseMoltenCpp.lib`、`lib/reverse_molten.lib` | MSVC x64 Release /MD 静态前端与 DLL 导入库 |
| `lib/libReverseMoltenCpp.a`、`lib/libreverse_molten.dll.a` | MinGW-w64 前端与导入库 |
| `examples/Studio.cpp`、`examples/Studio.metal` | 离屏图像示例的程序与着色器 |
| `bin/Studio.exe`、`bin/Studio-gnu.exe`、`bin/Studio.metallib` | 两个编译器各自生成的程序，共用同一个 Metal 库 |

源码仓库中上述文件位于 `dist`。不同编译器应使用各自的 C++ 静态库。MSVC 版本依赖 x64 Visual C++ 运行库。

## 接入应用

在 CMake 配置时将 `ReverseMolten_DIR` 指向解压后的 SDK 根目录。下面的 `myApp` 是应用已有的 CMake 目标。使用与库匹配的 Release 配置和 C++17，避免同时包含另一份 metal-cpp 头文件。

```cmake
find_package(ReverseMolten CONFIG REQUIRED)
target_link_libraries(myApp PRIVATE ReverseMolten::Metal)
add_custom_command(TARGET myApp POST_BUILD
    COMMAND ${CMAKE_COMMAND} -E copy_if_different
    "$<TARGET_FILE:ReverseMolten::Runtime>" "$<TARGET_FILE_DIR:myApp>")
```

示例从首个参数读取 Metal 库，第二个参数指定输出 BMP。两个参数缺省时，从工作目录读取 `Studio.metallib`，并写入 `Studio.bmp`。输出文件如已存在会被覆盖。示例没有窗口。

## 构建

AIR 前端通过 Cargo 补丁引入，具体版本与修改范围见 [依赖与来源](THIRD_PARTY.md)。需要 Git 与 tar，首次构建前可用 `cargo fetch --locked` 取回上游依赖。

引入多渲染目标后，两种 C++ 颜色附件数组都扩展至 8 个槽位。升级时请同步更新头文件、前端库与 DLL，并重新编译使用旧描述符的 C++ 代码。

源码根目录下执行 `./build.ps1`。构建依赖 Rust 1.98 或更高版本的 `stable-x86_64-pc-windows-gnu` 工具链、MinGW-w64、Visual Studio 2022 的 x64 C++ 工具以及 Apple Metal Developer Tools for Windows。使用 `-Frontend MSVC` 或 `-Frontend GNU` 可只生成相应的 C++ 库。Rust 后端仍使用 GNU 工具链。依赖已缓存时可传 `-Offline`。使用 `-SkipShaders` 可跳过示例着色器构建。

- `Device::newLibrary(path, error)` 和 `newLibraryFromBytes` 接受上游能解析的 metallib 或 AIR。程序创建管线时，后端按实际 Vulkan 设备描述处理着色器和绑定。
- `Device::newLibrary(source, options, error)` 使用 Windows Metal 工具链，以 macOS MSL 2.3 和指定的 fast math 设置生成临时库。只传可信、自包含的源码。工具目录可通过 `RM_METAL_BIN` 指定绝对路径。未打包 Apple 编译器。
- 通过 `RM_PIPELINE_CACHE` 可指定允许后端写入的专用管线缓存目录。默认不启用磁盘缓存。
- 默认设备按 Vulkan 枚举顺序选择首个符合要求的非 CPU 设备。可用 `MTL::CreateDeviceAtIndex(i)` 显式选择。驱动需要 Vulkan 1.3 及[上游设备要求](https://github.com/steelbrain/metal2vulkan/tree/be289d6d80ebe0f837402283ef1805ba4ab09677/crates/metal2vulkan-runtime#floor)所列特性。仅有版本号并不足以判断兼容性。

## 命令和资源

C++ 前端在 `commit()` 前保存完整的编码序列，立即复制 `setBytes` 的 1 至 4096 字节值，保留绑定资源，并在创建 Render Encoder 时冻结附件状态。提交时按原顺序创建同一个后端 CommandBuffer 的多个编码器。后端负责 Vulkan 资源依赖和屏障，事件可能令后端拆分实际提交。

示例在一条命令缓冲区中依次执行以下步骤。

1. Blit 从 Shared Buffer 复制调色板到 Private Buffer。
2. Compute 读取该 Private Buffer 并写入 RGBA16Float 纹理。
3. Render 读取中间纹理，用全屏三角形写入 BGRA8Unorm 颜色附件。
4. Blit 将最终图像写入 Shared Buffer，等待 GPU 完成后由 CPU 写入 BMP。

每个命令缓冲区由一个线程录制，同一时间仅打开一个编码器。调用 `endEncoding()` 后方可切换编码器。完成回调在设备完成线程执行，请避免在回调中等待后续提交。若命令录制或提交被拒绝，`commit()` 抛出异常，不发送伪造的完成通知。提交成功后通过 `waitUntilCompleted()` 或回调中的 `status()` 区分完成与 GPU 错误。调用者负责同步 CPU 对 Shared 内存的访问，Private Buffer 的 `contents()` 返回空指针。

每个调用线程建立 `NS::AutoreleasePool`，按逆序释放，逐帧回收。使用 `NS::TransferPtr` 管理 new/alloc/Create 返回的拥有型指针，跨池使用临时对象时调用 `NS::RetainPtr`。退出进程前等待已提交的工作完成并释放资源。接口中的 `RMRecord` 含进程内指针，不能序列化或跨网络发送。

## 范围

已编写直接和间接计算派发、Buffer 与二维纹理复制、动态采样器、顶点描述符、多颜色附件、逐附件写入掩码与混合、裁剪、普通与索引绘制、Compute 和 Blit Fence、Event 等接口。支持范围还取决于 AIR、资源格式及设备能力。上游报告的精度差异可能影响输出。

实验性的 ARM64 路径覆盖了部分 Objective-C、Swift、macOS 应用加载、离屏 CAMetalLayer 和深度模板操作。当前仍缺少完整 Metal 3、通用 Argument Buffer、Resolve Hook 和 WiCi MFP/MIR1 网络桥。已有 Resolve 工程没有被修改。测试范围限于文中列出的应用、设备与用例。
