# Third-party notices

Congeal was previously called ReverseMolten. The [MIT License](LICENSE) covers its original code except for the local AIR and runtime patches, which use LGPL-3.0-or-later. Third-party code, libraries and artwork retain their own terms.

## GPU backend and shader translation

Congeal uses [steelbrain/metal2vulkan at be289d6](https://github.com/steelbrain/metal2vulkan/tree/be289d6d80ebe0f837402283ef1805ba4ab09677) for AIR translation and Vulkan execution. The upstream license offers GPL-2.0-or-later or LGPL-3.0-or-later. See the [upstream notice](licenses/LICENSE) and the [GPL 2.0](licenses/LICENSE-GPL-2.0), [GPL 3.0](licenses/LICENSE-GPL-3.0) and [LGPL 3.0](licenses/LICENSE-LGPL-3.0) texts.

Congeal's `reverse_molten.dll` includes the upstream translator and runtime under the LGPL option. The [Cargo patch](https://github.com/GOOFY-04/Congeal/blob/main/Cargo.toml) replaces `metal2vulkan-air`, `metal2vulkan` and `metal2vulkan-runtime`. The [shared build helper](https://github.com/GOOFY-04/Congeal/blob/main/pinned.rs) uses the build-only `metal2vulkan-devtools` dependency to locate the upstream checkout. It verifies the three source tree IDs at the pinned commit and extracts the committed files into separate build directories. The [AIR patch](https://github.com/GOOFY-04/Congeal/tree/main/air) handles resource selection and local tables. The [translator patch](https://github.com/GOOFY-04/Congeal/tree/main/translator) supports dynamic sampler IDs alongside a texture slot. The [runtime patch](https://github.com/GOOFY-04/Congeal/tree/main/runtime) supports checked indirect draw ranges, optional BC texture compression and layered rendering to 3D texture slices. These changes leave the shared checkout intact. The helper and the local changes to these crates are licensed under LGPL-3.0-or-later.

[Cargo.lock](Cargo.lock) identifies the Rust dependencies and revisions. The [licenses directory](licenses) contains upstream and dependency notices. Those notices cover the corresponding components only. See [preparing a release](docs/SDK.md#preparing-a-release) for source and binary packaging.

## Repository experiments and demo

The ARM64 experiments, recording and animated preview are separate from the C++ SDK. The SDK includes the media notices for attribution.

The experimental loader uses [Unicorn 2.1.4](https://pypi.org/project/unicorn/2.1.4/) for ARM64 execution. Install it separately for guest tests. The optional local engine build uses the pinned source distribution. Unicorn identifies the engine as GPLv2. The ARM translator and vector helper files in its QEMU tree retain their LGPL-2.0-or-later notices. The optional countdown also changes Unicorn's private hook registration and QEMU's generic block translator. The latter retains its GPL-2.0-or-later notice. The optional guest JIT permission helper and incremental RAM mapping helpers change QEMU’s `exec.c` and `softmmu/memory.c` under their existing LGPL and GPL notices respectively. Locally generated binaries and MinGW dependencies stay outside the SDK and repository.

The guest C++ build uses the build recipe and SDK stubs from [Scion](https://github.com/inigo99/scion/tree/86d31e817577e3e647cac49eb7182cf762bd4fc0) under MIT. It fetches [LLVM 18.1.8](https://github.com/llvm/llvm-project/releases/tag/llvmorg-18.1.8) sources for libc++, libc++abi and libunwind under Apache-2.0 WITH LLVM-exception. The resulting guest library is built locally. Keep all applicable upstream notices and terms with any redistribution.

[Geekbench](https://www.geekbench.com/) belongs to Primate Labs. The tests use separately obtained macOS applications. Application binaries, workloads, shaders, licenses and results from the Geekbench Browser are excluded. Apple's Metal Developer Tools for Windows are a separate installation.

The [Pebble recording](https://github.com/GOOFY-04/Congeal/blob/main/docs/media/pebble-arm64.mp4) and [animated preview](https://github.com/GOOFY-04/Congeal/blob/main/docs/media/pebble-arm64.gif) show [Pebble by Brian Gao](https://github.com/thebriangao/pebble/tree/2419b8d60f5bcdd99acb3b6b65e3a87d0b34e109). See [Pebble's MIT license](docs/media/PEBBLE-LICENSE.txt).

Textures and GUI visible in the recording come from [Faithful 32x by the Faithful team and contributors](https://faithfulpack.net/). The [Faithful license included with the application](docs/media/FAITHFUL-LICENSE.txt) applies to that artwork. The recording is provided for a noncommercial demonstration. See also the [Faithful license page](https://faithfulpack.net/license).

## Other experiments

The Windows source port of [PongMetal](https://github.com/Razormaron/PongMetal) uses rendering tests from [MacNativeGames](https://github.com/ly05010419/MacNativeGames). The [experiment notes](https://github.com/GOOFY-04/Congeal/blob/main/mng4060/README.md) link the pinned sources, upstream licenses and notices for SMAA, FXAA and Swift.

## Project scope

[MoltenVK](https://github.com/KhronosGroup/MoltenVK) is an architectural reference. Congeal is independent of Apple, Khronos, Tellusim and the projects cited above. This repository does not distribute Apple frameworks, Apple Metal Developer Tools, the MoltenVK runtime, game bundles or standalone texture packs.
