# 依赖与来源

ReverseMolten 的 C++ 接口、命令录制、C ABI、运行时桥和 Studio 示例位于本项目。Vulkan 执行和 AIR 翻译调用 [steelbrain/metal2vulkan](https://github.com/steelbrain/metal2vulkan/tree/be289d6d80ebe0f837402283ef1805ba4ab09677) 上游 Rust 库，固定提交为 `be289d6d80ebe0f837402283ef1805ba4ab09677`。未修改上游源码。上游的许可证声明和文本见 `licenses/LICENSE` 及其同目录的 GPL 与 LGPL 文件。

`Cargo.lock` 给出依赖版本和来源。随附的 `licenses` 目录包含本机构建使用的 Rust crates 的许可文本。此交付面向本地开发，未进行对外分发合规审查。

[MoltenVK](https://github.com/KhronosGroup/MoltenVK) 供架构参考。此项目与 Khronos、Apple 无隶属关系。SDK 未包含 Apple Metal Developer Tools、Apple 框架或 MoltenVK 运行库。
