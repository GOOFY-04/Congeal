# 依赖与来源

ReverseMolten 的 C++ 接口、命令录制、C ABI、运行时桥和 Studio 示例位于本项目。Vulkan 执行和 AIR 翻译基于 [steelbrain/metal2vulkan](https://github.com/steelbrain/metal2vulkan/tree/be289d6d80ebe0f837402283ef1805ba4ab09677)，固定提交为 `be289d6d80ebe0f837402283ef1805ba4ab09677`。上游的许可证声明和文本见 `licenses/LICENSE` 及其同目录的 GPL 与 LGPL 文件。

本项目通过 Cargo 的 `[patch]` 替换 `metal2vulkan-air`。构建需要 Git 和 tar。[构建脚本](air/build.rs) 从 Cargo 已取回的 Git 数据库中验证该提交的 AIR 源码树，将其解包到构建输出目录，接入 [资源句柄规范化](air/src/handle_select.rs)。它保留共享检出目录原样。新增修改采用 LGPL-3.0-or-later。

`Cargo.lock` 给出依赖版本和来源。随附的 `licenses` 目录包含本机构建使用的 Rust crates 的许可文本。此交付面向本地开发，未进行对外分发合规审查。

[MoltenVK](https://github.com/KhronosGroup/MoltenVK) 供架构参考。此项目与 Khronos、Apple 无隶属关系。SDK 未包含 Apple Metal Developer Tools、Apple 框架或 MoltenVK 运行库。
