# Congeal C++ SDK

Congeal was originally named ReverseMolten. The SDK exposes a C++17 subset of Metal and Foundation on Windows x64. Existing applications can keep the `ReverseMolten` CMake package, `reverse_molten.dll` and `rm_*` exports.

## Run Studio from the SDK

Use a Vulkan 1.3 driver that meets the [backend requirements](https://github.com/steelbrain/metal2vulkan/tree/be289d6d80ebe0f837402283ef1805ba4ab09677/crates/metal2vulkan-runtime#floor). Run the following command from the SDK root, which is `dist/` in a source checkout.

```powershell
.\bin\Studio-gnu.exe .\bin\Studio.metallib .\Studio.bmp
```

For the MSVC build, use `Studio.exe` in place of `Studio-gnu.exe`. The program renders offscreen and overwrites `Studio.bmp`. A build made with `-SkipShaders` needs a matching library supplied separately.

## Build options

To build from source, follow the [repository walkthrough](https://github.com/GOOFY-04/Congeal#run-the-studio-example). Run `.\build.ps1` in the repository root. The default build produces both C++ front ends. Choose `-Frontend GNU` for MinGW-w64 or `-Frontend MSVC` for Visual Studio 2022 with the x64 C++ tools. The Rust backend uses `stable-x86_64-pc-windows-gnu` in both cases. Use `-Offline` once Cargo dependencies are cached. Use `-SkipShaders` to omit the Studio shader build.

The build generates the following files under `dist/`.

| Path | Purpose |
| --- | --- |
| `include/Metal/Metal.hpp` | C++ API entry point |
| `bin/reverse_molten.dll` | Rust backend that loads the system Vulkan loader |
| `lib/ReverseMoltenCpp.lib` and `lib/reverse_molten.lib` | MSVC x64 Release `/MD` front end and DLL import library |
| `lib/libReverseMoltenCpp.a` and `lib/libreverse_molten.dll.a` | MinGW-w64 front end and DLL import library |
| `examples/Studio.cpp` and `examples/Studio.metal` | Example host and shader source |
| `bin/Studio.exe` and `bin/Studio-gnu.exe` | MSVC and MinGW examples that share `bin/Studio.metallib` |

Match the front end to your compiler. MSVC builds require the x64 Visual C++ runtime. Update headers, libraries and DLL together. Recompile clients when upgrading to the texture-view and layered render pass APIs. The C++ layouts for textures, texture descriptors and render pass descriptors and attachments have changed. The C record remains 184 bytes.

## Texture views

The C++ front end supports 2D, 2D array, cube and cube array textures. Use `Texture::newTextureView` with a format alone to keep the existing ranges. The four-argument form selects a format, type, range of mip levels and range of slices. Both ranges are relative to the immediate parent. A cube contributes six face slices. Views retain their parents and share the same allocation.

For normalized render targets, `PixelFormatRGB10A2Unorm` packs the red, green, blue and alpha channels into one 32-bit word with red in the low 10 bits. `PixelFormatRGBA16Unorm` uses four 16-bit unsigned channels. Use 4 and 8 bytes per pixel respectively for host transfers. A larger row pitch can include padding, which `getBytes` leaves untouched.

Use `device->supportsBCTextureCompression()` before allocating BC1 through BC7 textures. The device enables [Vulkan BC compression](https://docs.vulkan.org/refpages/latest/refpages/source/VkPhysicalDeviceFeatures.html) when the selected adapter reports the full family. Pitch is measured in bytes per row of 4 × 4 blocks. A block occupies eight bytes for BC1 and BC4 or sixteen bytes for the other formats. The smallest mip levels still occupy one full block. [The C++ test](https://github.com/GOOFY-04/Congeal/blob/main/tests/mrt.cpp) checks transfers over all 14 format variants, including padded rows and 1 × 1 mips.

Use `TextureDescriptor::textureCubeDescriptor(format, size, mipmapped)` for a cube. The array length is one and each level contains six square faces. The C++ `BlitCommandEncoder::copyFromTexture(src, dst)` overload finds the matching base size and copies all common mip levels and slices. Its eight-argument overload copies explicit ranges. The texture formats and starting dimensions must match, and source and destination subresources must not overlap.

```cpp
blit->copyFromTexture(src, srcSlice, srcLevel, dst, dstSlice, dstLevel, sliceCount, levelCount);
blit->synchronizeTexture(dst, dstSlice, dstLevel);  // For a managed destination
```

For managed textures, `synchronizeResource(texture)` makes all levels and slices of the texture or view visible to the CPU after the command finishes. The single-subresource form above synchronizes just the selected slice and level.

Call `RenderPassDescriptor::setRenderTargetArrayLength(count)` for a layered pass. A count of zero or one selects one layer. Each attachment and resolve destination must contain the entire range starting at its own slice. Shader layer indices are relative to that base. The ARM64 Objective-C bridge also supports 3D color targets. Use `depthPlane` as the first plane, keep `slice` at zero and ensure that all requested planes fit the chosen mip. The Vulkan view covers those planes while barriers cover the whole mip. Depth and stencil targets and resolves still exclude 3D textures. [The GPU test](../tests/render_subresources.py) writes red and green into consecutive slices of a nonzero mip in one instanced draw.

Use `setLevel` and `setSlice` on a render pass color attachment to select the destination. For example, the following code renders into one mip of the second layer of a 2D array with render-target usage.

```cpp
auto view = NS::TransferPtr(array->newTextureView(
    array->pixelFormat(), MTL::TextureType2DArray, NS::Range::Make(1, 1), NS::Range::Make(0, 2)));
auto color = pass->colorAttachments()->object(0);
color->setTexture(view.get());
color->setLevel(0); // Parent mip 1
color->setSlice(1);
```

The [C++ regression test](https://github.com/GOOFY-04/Congeal/blob/main/tests/mrt.cpp) verifies writes to multiple attachments, nested views and the contents of adjacent slices.

## Multisample rendering

Ask `device->supportsTextureSampleCount(4)` before allocating a 4× target. The backend checks the Vulkan device. A specific format or use can still fail at texture creation. Set the same sample count on the pipeline, color and depth attachments. The [Apple MSAA sample](https://developer.apple.com/documentation/metal/improving-edge-rendering-quality-with-multisample-antialiasing-msaa) describes the hardware resolve path.

```cpp
auto td = MTL::TextureDescriptor::texture2DDescriptor(output->pixelFormat(), width, height, false);
td->setTextureType(MTL::TextureType2DMultisample);
td->setSampleCount(4);
td->setStorageMode(MTL::StorageModePrivate);
td->setUsage(MTL::TextureUsageRenderTarget);
auto samples = NS::TransferPtr(device->newTexture(td));
pipelineDescriptor->setRasterSampleCount(4);
auto color = pass->colorAttachments()->object(0);
color->setTexture(samples.get());
color->setLoadAction(MTL::LoadActionClear);
color->setStoreAction(MTL::StoreActionMultisampleResolve);
color->setResolveTexture(output);
```

The destination must be single-sampled. Match the format and dimensions at the selected `resolveLevel` and `resolveSlice`. Use `StoreActionStoreAndMultisampleResolve` to preserve the source for a later load. For `Depth32Float_Stencil8`, use `BlitOptionDepthFromDepthStencil` or `BlitOptionStencilFromDepthStencil` to copy the individual planes between the resolved texture and a buffer. A depth value occupies four bytes and a stencil value one. The default resolve filter selects sample zero.

The [C++ test](https://github.com/GOOFY-04/Congeal/blob/main/tests/multisample.cpp) checks coverage along a triangle edge and compares both slices after a load. It also replaces the stencil values and verifies that all depth values are intact. Rebuild clients against the matching headers and library because the C++ descriptors have grown. Existing C texture allocation functions still request one sample.

```powershell
g++.exe -std=c++17 -O2 -Iinclude tests/multisample.cpp dist/lib/libReverseMoltenCpp.a dist/lib/libreverse_molten.dll.a -static -o dist/bin/multisample.exe
./dist/bin/multisample.exe 4060
```

## Dynamic vertex strides

Call `layout->setStride(MTL::BufferLayoutStrideDynamic)` before building the pipeline. Supply the stride in bytes when binding vertex data. The extra argument precedes the slot number. An array may include `MTL::AttributeStrideStatic` for a slot without a dynamic layout.

```cpp
encoder->setVertexBuffer(vertices, 16, 12, 1);
encoder->drawPrimitives(MTL::PrimitiveTypeTriangleStrip, 0, 4);
encoder->setVertexBufferOffset(64, 16, 1);
encoder->drawPrimitives(MTL::PrimitiveTypeTriangleStrip, 0, 4);
```

The [C++ test](https://github.com/GOOFY-04/Congeal/blob/main/tests/vertex_strides.cpp) also uses the stride overloads of `setVertexBytes` and `setVertexBuffers`. It checks descriptor lifetime, copied bytes, rejected ranges and 2,048 pixels. Both MinGW and MSVC passed on NVIDIA and Intel.

```powershell
g++.exe -std=c++17 -O2 -Idist/include tests/vertex_strides.cpp dist/lib/libReverseMoltenCpp.a dist/lib/libreverse_molten.dll.a -static -o dist/bin/vertex_strides.exe
./dist/bin/vertex_strides.exe 4060
```

## Raster state and depth tests

Set the depth and stencil pixel formats on the pipeline before creating it. For stencil tests, bind the same private `PixelFormatDepth32Float_Stencil8` texture, mip and slice on both pass attachments. Depth alone can use `PixelFormatDepth32Float`. Configure clear, load and store actions on each attachment separately. Set the viewport before drawing.

```cpp
auto face = NS::TransferPtr(MTL::StencilDescriptor::alloc()->init());
face->setStencilCompareFunction(MTL::CompareFunctionEqual);
face->setReadMask(0x0f);
auto desc = NS::TransferPtr(MTL::DepthStencilDescriptor::alloc()->init());
desc->setFrontFaceStencil(face.get());
desc->setBackFaceStencil(face.get());
auto state = NS::TransferPtr(device->newDepthStencilState(desc.get()));
encoder->setDepthStencilState(state.get());
encoder->setStencilFrontReferenceValue(5, 9);
encoder->setTriangleFillMode(MTL::TriangleFillModeLines);
encoder->setDepthClipMode(MTL::DepthClipModeClamp);
```

The descriptor copies each face. A new state takes a snapshot, and the command buffer keeps the device and textures alive through submission. Passing `nullptr` to `setDepthStencilState` resets the tests. For a constant blend, set the pipeline's source RGB and alpha factors to `BlendFactorBlendColor` and `BlendFactorBlendAlpha`, enable blending and call `setBlendColorRed(r,g,b,a)` on the render encoder. The scope-based render barrier accepts buffers, textures and render targets for vertex and fragment stages and orders the whole encoder at that point.

The [raster regression](https://github.com/GOOFY-04/Congeal/blob/main/tests/raster.cpp) compiles MSL at runtime. Build the MinGW SDK first and run from the repository root with the Metal compiler available.

```powershell
g++.exe -std=c++17 -O2 -Iinclude tests/raster.cpp dist/lib/libReverseMoltenCpp.a dist/lib/libreverse_molten.dll.a -static -o dist/bin/raster.exe
./dist/bin/raster.exe 4060
```

## Pipeline reflection

The [C++ test](https://github.com/GOOFY-04/Congeal/blob/main/tests/reflection.cpp) queries render and compute bindings. It checks reflected indices, access, buffer and threadgroup layouts, textures, samplers, a depth-only pass, object lifetimes and short output arrays. Rebuild the DLL and C++ library together.

```cpp
MTL::AutoreleasedRenderPipelineReflection info = nullptr;
NS::Error *error = nullptr;
auto options = MTL::PipelineOptionBindingInfo | MTL::PipelineOptionBufferTypeInfo;
auto state = NS::TransferPtr(device->newRenderPipelineState(descriptor, options, &info, &error));
if (state && info) {
    auto inputs = info->vertexBindings();
    for (NS::UInteger i = 0; i < inputs->count(); ++i) {
        auto binding = inputs->object<MTL::Binding>(i);
        if (binding->type() == MTL::BindingTypeBuffer) {
            auto buffer = inputs->object<MTL::BufferBinding>(i);
            // Use buffer->index(), buffer->bufferDataSize() and buffer->bufferAlignment().
        }
    }
}
```

Retain the reflection or an array with `NS::RetainPtr` before its autorelease pool drains. Use `fragmentBindings()` for fragment inputs. The compute overload takes a function and returns a `ComputePipelineReflection` with `bindings()`. Legacy argument arrays select bindings that report `isArgument()`. Stage arrays accept up to 1,024 entries. Nested struct and pointer reflection is outside this subset. See Apple's [Metal-cpp headers](https://github.com/apple/metal-cpp/tree/main/Metal) for the full API.

```powershell
g++.exe -std=c++17 -O2 -Iinclude tests/reflection.cpp dist/lib/libReverseMoltenCpp.a dist/lib/libreverse_molten.dll.a -static -o dist/bin/reflection.exe
./dist/bin/reflection.exe 4060
```

## Concurrent compute

`computeCommandEncoder()` defaults to serial dispatch. A caller can select `MTL::DispatchTypeConcurrent` directly or set it on a `MTL::ComputePassDescriptor` before creating the encoder. The encoder keeps a snapshot. Use a barrier before a dispatch that consumes earlier writes. A scope can select buffers, textures or both. This implementation also accepts resource lists and synchronizes the whole compute encoder for either form.

```cpp
auto pass = MTL::ComputePassDescriptor::computePassDescriptor();
pass->setDispatchType(MTL::DispatchTypeConcurrent);
auto encoder = commandBuffer->computeCommandEncoder(pass);
// Encode independent producers here.
encoder->memoryBarrier(MTL::BarrierScopeBuffers);
// Encode a dependent consumer here.
encoder->endEncoding();
```

The [compute test](https://github.com/GOOFY-04/Congeal/blob/main/tests/concurrent.cpp) verifies both barrier forms and the serial control. It checks data dependencies without measuring simultaneous GPU execution.

```powershell
g++.exe -std=c++17 -O2 -Iinclude tests/concurrent.cpp dist/lib/libReverseMoltenCpp.a dist/lib/libreverse_molten.dll.a -static -o dist/bin/concurrent.exe
./dist/bin/concurrent.exe 4060
```

## CMake

Set `ReverseMolten_DIR` to the SDK directory containing `ReverseMoltenConfig.cmake`. With an existing application target named `myApp`, link the front end and copy the runtime beside the executable.

```cmake
find_package(ReverseMolten CONFIG REQUIRED)
target_link_libraries(myApp PRIVATE ReverseMolten::Metal)
add_custom_command(TARGET myApp POST_BUILD
    COMMAND ${CMAKE_COMMAND} -E copy_if_different
    "$<TARGET_FILE:ReverseMolten::Runtime>" "$<TARGET_FILE_DIR:myApp>")
```

Use a matching Release configuration. Include only one implementation of the Metal C++ headers in a translation unit.

## Devices and shaders

- The default device is the first eligible non-CPU Vulkan device in enumeration order. A laptop may select its integrated GPU. Use `MTL::CreateDeviceAtIndex(i)` to select an adapter explicitly.
- `Device::newLibrary(path, error)` and `newLibraryFromBytes` take supported metallib or AIR input. The backend translates shaders and chooses bindings for the selected Vulkan device at pipeline creation.
- `Library::functionNames()` returns an autoreleased `NS::Array`. Iterate up to `count()` and use `object<NS::String>(index)` to borrow a name. Retain the array or a string if you need it beyond the autorelease pool. Rebuild the DLL alongside the C++ wrapper to include `rm_library_names`.
- `Device::newLibrary(source, options, error)` uses the Windows Metal tools to build a temporary macOS MSL 2.3 library with the requested fast-math setting. Pass only trusted, self-contained source. Set `RM_METAL_BIN` to the compiler directory if necessary.
- Disk caching is off by default. Set `RM_PIPELINE_CACHE` to a dedicated writable directory to enable it.

## Studio command sequence

[Studio.cpp](../examples/Studio.cpp) records four stages into a single command buffer.

1. A blit copies a palette from a shared buffer into a private buffer.
2. A compute kernel reads that buffer and writes an RGBA16Float texture.
3. A full-screen triangle samples the intermediate texture and renders to a BGRA8Unorm attachment.
4. A blit copies the result to shared memory. The CPU waits for completion and writes a BMP.

The first argument selects the shader library and the second selects the output file. The defaults are `Studio.metallib` and `Studio.bmp` in the working directory. Existing output is overwritten.

## Recording and lifetime rules

The optional Cargo feature `multi-draw` combines adjacent indirect draws in the Rust backend. The first draw uses the full scalar path. Matching primitive and index state, the same argument buffer, and tightly packed 16-byte or 20-byte arguments are required. With `multi-draw`, the runtime requests the core `multiDrawIndirect` feature when the device reports it, independently of mesh shader support. Mesh pipelines retain the full extension and feature checks. The backend respects `maxDrawIndirectCount` and falls back to individual draws when the core feature is absent. Cases involving attachment feedback, unbound reads, shader writes or draw-dependent viewports stay scalar. Arguments remain on the GPU. `rm_record_profiled` returns the number of draws in grouped calls and the number of such Vulkan calls, both per recording. `rm_record` keeps its existing ABI.

`rm_record_runs` accepts the same record array and an array of positive `uint32_t` lengths, one per record. The count is the number of records in memory. Each length includes the head. Only `DrawIndirect` and `DrawIndexedIndirect` can have a length greater than one. Each step advances the argument offset by 16 or 20 bytes, respectively. A call can represent up to 65,536 logical records. The caller keeps both arrays and their referenced handles alive through recording. Errors use the original logical command index, including an invalid argument in the middle of a run. The optional two-counter output uses the same layout as `rm_record_profiled`. Scalar backends expand these runs in order.

`rm_commit_unobserved` submits the same asynchronous work without installing a host completion callback. Keep the command alive and use `rm_wait` and the command status to check completion. The ARM64 bridge still delivers the guest’s scheduled and completed handlers. With an older DLL it uses `rm_commit` and an empty host callback.

Build a separate DLL with `cargo +stable-x86_64-pc-windows-gnu build --locked --release --features multi-draw --target-dir target/multi-draw`. To check the feature, run `.\tests\indirect.ps1 -TargetDir target/multi-draw -Ranges -GPU 'RTX 4060'` in the source checkout. Use `-RequireMultiDraw` for a device known to enable it or `-Scalar` for the control build. Each case exercises a private argument buffer, state and stride boundaries, an invalid final offset and 24 full image readbacks.

Record a command buffer on one thread with one encoder open at a time. Call `endEncoding()` before opening the next encoder. The C++ front end retains bound resources, copies 1–4096 bytes passed to `setBytes` immediately and snapshots attachments when the render encoder is created. At `commit()`, the backend processes the encoders in order and handles Vulkan dependencies and barriers. Events may require separate GPU submissions.

Create a fence with `device->newFence()` to order passes on the same device. Compute and blit encoders expose `updateFence(fence)` and `waitForFence(fence)`. On render encoders, pass a second argument selecting `RenderStageVertex`, `RenderStageFragment` or their bitwise union. The runtime conservatively orders the entire pass and rejects other stage masks.

For CPU and GPU synchronization, create a shared event on the device that owns the command queue. Use increasing 64-bit values. A zero timeout polls the current value. This example assumes a fresh command buffer and an event whose lifetime covers the wait.

```cpp
auto *event = device->newSharedEvent();
event->setSignaledValue(1);
cmd->encodeWait(event, 1);
// Encode the producer pass here, then end its encoder.
cmd->encodeSignal(event, 2);
cmd->commit();
bool reached = event->waitUntilSignaledValue(2, 30000); // milliseconds
cmd->waitUntilCompleted();
event->release();
```

The wait returns false on timeout and throws on a backend error. Check command status separately. Congeal does not export shared event handles to other processes.

If recording or submission fails, `commit()` throws and no completion notification is issued. For accepted submissions, use `waitUntilCompleted()` or inspect `status()` in the callback to detect GPU errors. Callbacks run on a device completion thread. Waiting for later submissions from that thread can stall progress.

Create an `NS::AutoreleasePool` on each calling thread and drain nested pools in reverse order each frame. Use `NS::TransferPtr` for owned `new`, `alloc` or `Create` results and `NS::RetainPtr` for objects that must survive a pool. Synchronize CPU access to shared storage. Private buffers return a null pointer from `contents()`. Wait for outstanding GPU work and release resources before exiting.

`RMRecord` contains process-local pointers. It cannot be serialized or sent over a network.

## Preparing a release

The [MIT License](../LICENSE) covers original Congeal code except for the AIR, translator and runtime patches. The Rust backend incorporates metal2vulkan with these modifications under [LGPL-3.0-or-later](../licenses/LICENSE-LGPL-3.0). That code is linked into `reverse_molten.dll`. The [third-party notices](../THIRD_PARTY.md) describe separate terms for dependencies and demo assets.

Run `python tests/sdk_docs.py` from the source checkout to check the SDK's local links and compare packaged notices with the originals. This uses a temporary directory and requires PowerShell. It leaves existing SDK builds untouched.

1. **Source release.** Identify the exact source revision. Retain the license texts, change notices, Rust manifests and lockfile, AIR modifications and build scripts. The public tree references upstream dependencies by revision. A Git archive of this tree alone omits those dependency sources.
2. **Binary SDK.** Build in a fresh checkout and record the commit, toolchains and build options. Incremental builds can leave older executables, checksums and shader libraries in `dist/`. Check the file list and run the packaged example for every included front end. The SDK contains the example source and dependency notices. Its contents alone cannot rebuild the backend.
3. **Rebuild and relink.** When distributing a binary, make the matching library sources, changes, application code and build instructions available together so recipients can rebuild the DLL with a modified library. Include the pinned upstream sources and check that the documented build works with them. Preserve the [GPLv3](../licenses/LICENSE-GPL-3.0) and [LGPLv3](../licenses/LICENSE-LGPL-3.0) texts and review LGPL section 4 and GPL section 6 for the distribution method. Keep third-party toolchains, application bundles and game assets outside the SDK.
