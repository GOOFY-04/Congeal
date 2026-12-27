// Emit GPU readbacks on stdout in the order defined by compare_metal.py.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include "dual_fixture.h"

static void check(BOOL ok, const char *stage) {
    if (!ok) {
        fprintf(stderr, "FAIL %s\n", stage);
        exit(1);
    }
}

static id<MTLLibrary> library(id<MTLDevice> gpu, NSString *path, MTLLanguageVersion version, BOOL fast) {
    NSString *src = [NSString stringWithContentsOfFile:path encoding:NSUTF8StringEncoding error:NULL];
    check(src != nil, "source");
    MTLCompileOptions *opts = [MTLCompileOptions new];
    opts.languageVersion = version;
    opts.fastMathEnabled = fast;
    id<MTLLibrary> lib = [gpu newLibraryWithSource:src options:opts error:NULL];
    check(lib != nil, "native-compiler");
    return lib;
}

static id<MTLComputePipelineState> kernel(id<MTLLibrary> lib, NSString *name) {
    id<MTLFunction> fn = [lib newFunctionWithName:name];
    check(fn != nil, "function");
    id<MTLComputePipelineState> pipeline = [lib.device newComputePipelineStateWithFunction:fn error:NULL];
    check(pipeline != nil, "compute-pipeline");
    return pipeline;
}

static void execute(id<MTLCommandBuffer> cmd) {
    [cmd commit];
    [cmd waitUntilCompleted];
    check(cmd.status == MTLCommandBufferStatusCompleted, "command-buffer");
}

static id<MTLBuffer> output(id<MTLDevice> gpu, size_t bytes) {
    id<MTLBuffer> result = [gpu newBufferWithLength:bytes options:MTLResourceStorageModeShared];
    check(result != nil, "buffer");
    memset(result.contents, 0xff, bytes);
    return result;
}

static void handles(id<MTLCommandQueue> queue, id<MTLLibrary> lib) {
    id<MTLDevice> gpu = queue.device;
    MTLTextureDescriptor *desc = [MTLTextureDescriptor
        texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA16Float width:2 height:1 mipmapped:NO];
    desc.storageMode = MTLStorageModeShared;
    desc.usage = MTLTextureUsageShaderRead;
    id<MTLTexture> textures[8];
    for (unsigned i = 0; i < 8; ++i) {
        textures[i] = [gpu newTextureWithDescriptor:desc];
        check(textures[i] != nil, "input-texture");
        uint16_t pair[8];
        texture_pair(i, pair);
        [textures[i] replaceRegion:MTLRegionMake2D(0,0,2,1) mipmapLevel:0 withBytes:pair bytesPerRow:16];
    }
    for (unsigned k = 0; k < sizeof(fixtures) / sizeof(*fixtures); ++k) {
        Fixture f = fixtures[k];
        id<MTLComputePipelineState> shader = kernel(lib, [NSString stringWithUTF8String:f.name]);
        for (unsigned j = 0; j < 2; ++j) {
            MTLSamplerDescriptor *sd = [MTLSamplerDescriptor new];
            sd.minFilter = sd.magFilter = j ? MTLSamplerMinMagFilterLinear : MTLSamplerMinMagFilterNearest;
            id<MTLSamplerState> sampler = [gpu newSamplerStateWithDescriptor:sd];
            check(sampler != nil, "sampler");
            id<MTLBuffer> out = output(gpu, f.lanes * 16);
            id<MTLCommandBuffer> cmd = [queue commandBuffer];
            id<MTLComputeCommandEncoder> c = [cmd computeCommandEncoder];
            check(c != nil, "handle-encoder");
            [c setComputePipelineState:shader];
            [c setBuffer:out offset:0 atIndex:0];
            for (unsigned i = 0; i < f.textures; ++i) [c setTexture:textures[i] atIndex:i];
            [c setSamplerState:sampler atIndex:0];
            [c dispatchThreadgroups:MTLSizeMake(1,1,1) threadsPerThreadgroup:MTLSizeMake(f.lanes,1,1)];
            [c endEncoding];
            execute(cmd);
            emit(out.contents, f.lanes * 16);
        }
    }
}

static void indirect(id<MTLCommandQueue> queue, id<MTLLibrary> lib) {
    id<MTLDevice> gpu = queue.device;
    MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
    pd.vertexFunction = [lib newFunctionWithName:@"tile"];
    pd.fragmentFunction = [lib newFunctionWithName:@"paint"];
    pd.colorAttachments[0].pixelFormat = MTLPixelFormatBGRA8Unorm;
    id<MTLRenderPipelineState> pipe = [gpu newRenderPipelineStateWithDescriptor:pd error:NULL];
    check(pipe != nil, "render-pipeline");
    MTLTextureDescriptor *td = [MTLTextureDescriptor
        texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm width:WIDTH height:HEIGHT mipmapped:NO];
    td.usage = MTLTextureUsageRenderTarget;
    td.storageMode = MTLStorageModePrivate;
    id<MTLTexture> frame = [gpu newTextureWithDescriptor:td];
    id<MTLBuffer> args = [gpu newBufferWithLength:64 options:MTLResourceStorageModePrivate];
    id<MTLBuffer> index = [gpu newBufferWithBytes:indices length:sizeof(indices) options:MTLResourceStorageModeShared];
    check(frame && args && index, "render-resources");
    id<MTLBuffer> result = output(gpu, FRAME_BYTES + 4);
    id<MTLCommandBuffer> cmd = [queue commandBuffer];
    id<MTLComputeCommandEncoder> c = [cmd computeCommandEncoder];
    [c setComputePipelineState:kernel(lib, @"commands")];
    [c setBuffer:args offset:0 atIndex:0];
    [c dispatchThreadgroups:MTLSizeMake(1,1,1) threadsPerThreadgroup:MTLSizeMake(1,1,1)];
    [c endEncoding];
    MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor renderPassDescriptor];
    MTLRenderPassColorAttachmentDescriptor *color = pass.colorAttachments[0];
    color.texture = frame;
    color.loadAction = MTLLoadActionClear;
    color.storeAction = MTLStoreActionStore;
    color.clearColor = MTLClearColorMake(0,0,0,1);
    id<MTLRenderCommandEncoder> r = [cmd renderCommandEncoderWithDescriptor:pass];
    [r setRenderPipelineState:pipe];
    [r drawPrimitives:MTLPrimitiveTypeTriangle indirectBuffer:args indirectBufferOffset:16];
    [r drawIndexedPrimitives:MTLPrimitiveTypeTriangle indexType:MTLIndexTypeUInt16 indexBuffer:index
           indexBufferOffset:2 indirectBuffer:args indirectBufferOffset:32];
    [r endEncoding];
    id<MTLBlitCommandEncoder> b = [cmd blitCommandEncoder];
    [b copyFromTexture:frame sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0)
            sourceSize:MTLSizeMake(WIDTH,HEIGHT,1) toBuffer:result destinationOffset:0
            destinationBytesPerRow:WIDTH*4 destinationBytesPerImage:0];
    [b copyFromBuffer:args sourceOffset:0 toBuffer:result destinationOffset:FRAME_BYTES size:4];
    [b endEncoding];
    execute(cmd);
    emit(result.contents, FRAME_BYTES + 4);
}

static void views(id<MTLCommandQueue> queue, id<MTLLibrary> lib) {
    id<MTLDevice> gpu = queue.device;
    MTLTextureDescriptor *td = [MTLTextureDescriptor
        texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA32Float width:4 height:4 mipmapped:YES];
    td.textureType = MTLTextureType2DArray;
    td.arrayLength = 2;
    td.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite |
               MTLTextureUsagePixelFormatView | MTLTextureUsageRenderTarget;
    td.storageMode = MTLStorageModeShared;
    id<MTLTexture> parent = [gpu newTextureWithDescriptor:td];
    MTLRegion region = MTLRegionMake2D(0,0,2,2), one = MTLRegionMake2D(0,0,1,1);
    [parent replaceRegion:region mipmapLevel:1 slice:0 withBytes:adjacent bytesPerRow:32 bytesPerImage:0];
    [parent replaceRegion:one mipmapLevel:2 slice:1 withBytes:last_mip bytesPerRow:16 bytesPerImage:0];
    id<MTLTexture> view = [parent newTextureViewWithPixelFormat:MTLPixelFormatRGBA32Float
        textureType:MTLTextureType2D levels:NSMakeRange(1,1) slices:NSMakeRange(1,1)];
    check(view && view.width == 2 && view.height == 2 && view.mipmapLevelCount == 1, "view-descriptor");
    id<MTLCommandBuffer> cmd = [queue commandBuffer];
    MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor renderPassDescriptor];
    MTLRenderPassColorAttachmentDescriptor *color = pass.colorAttachments[0];
    color.texture = parent;
    color.level = 1;
    color.slice = 1;
    color.loadAction = MTLLoadActionClear;
    color.storeAction = MTLStoreActionStore;
    color.clearColor = MTLClearColorMake(0.625,0.75,0.125,1);
    [[cmd renderCommandEncoderWithDescriptor:pass] endEncoding];
    execute(cmd);
    color.texture = nil;
    float pixels[16];
    [view getBytes:pixels bytesPerRow:32 fromRegion:region mipmapLevel:0];
    emit(pixels, 64);
    [parent getBytes:pixels bytesPerRow:32 bytesPerImage:0 fromRegion:region mipmapLevel:1 slice:0];
    emit(pixels, 64);
    [parent getBytes:pixels bytesPerRow:16 bytesPerImage:0 fromRegion:one mipmapLevel:2 slice:1];
    emit(pixels, 16);
    cmd = [queue commandBuffer];
    id<MTLComputeCommandEncoder> c = [cmd computeCommandEncoder];
    [c setComputePipelineState:kernel(lib, @"paint_view")];
    [c setTexture:view atIndex:0];
    [c dispatchThreadgroups:MTLSizeMake(1,1,1) threadsPerThreadgroup:MTLSizeMake(2,2,1)];
    [c endEncoding];
    execute(cmd);
    float data[16];
    [parent getBytes:data bytesPerRow:32 bytesPerImage:0 fromRegion:region mipmapLevel:1 slice:1];
    emit(data, 64);
    [parent getBytes:data bytesPerRow:32 bytesPerImage:0 fromRegion:region mipmapLevel:1 slice:0];
    emit(data, 64);
    [parent getBytes:data bytesPerRow:16 bytesPerImage:0 fromRegion:one mipmapLevel:2 slice:1];
    emit(data, 16);
    [parent replaceRegion:one mipmapLevel:1 slice:1 withBytes:update bytesPerRow:16 bytesPerImage:0];
    parent = nil;
    id<MTLBuffer> out = output(gpu, 64);
    cmd = [queue commandBuffer];
    c = [cmd computeCommandEncoder];
    [c setComputePipelineState:kernel(lib, @"read_view")];
    [c setTexture:view atIndex:0];
    [c setBuffer:out offset:0 atIndex:0];
    [c dispatchThreadgroups:MTLSizeMake(1,1,1) threadsPerThreadgroup:MTLSizeMake(2,2,1)];
    [c endEncoding];
    execute(cmd);
    emit(out.contents, 64);
}

static void clear(id<MTLCommandQueue> queue, id<MTLTexture> target, NSUInteger level, double red) {
    id<MTLCommandBuffer> cmd = [queue commandBuffer];
    MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor renderPassDescriptor];
    MTLRenderPassColorAttachmentDescriptor *color = pass.colorAttachments[0];
    color.texture = target;
    color.level = level;
    color.loadAction = MTLLoadActionClear;
    color.storeAction = MTLStoreActionStore;
    color.clearColor = MTLClearColorMake(red,0.5,0.25,1);
    [[cmd renderCommandEncoderWithDescriptor:pass] endEncoding];
    execute(cmd);
}

static void heap_view(id<MTLCommandQueue> queue, id<MTLLibrary> lib) {
    id<MTLDevice> gpu = queue.device;
    MTLTextureDescriptor *td = [MTLTextureDescriptor
        texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA32Float width:4 height:4 mipmapped:YES];
    td.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget;
    td.storageMode = MTLStorageModePrivate;
    MTLHeapDescriptor *hd = [MTLHeapDescriptor new];
    hd.storageMode = MTLStorageModePrivate;
    hd.type = MTLHeapTypePlacement;
    hd.size = [gpu heapTextureSizeAndAlignWithDescriptor:td].size;
    id<MTLHeap> heap = [gpu newHeapWithDescriptor:hd];
    id<MTLTexture> parent = [heap newTextureWithDescriptor:td offset:0];
    id<MTLTexture> view = [parent newTextureViewWithPixelFormat:MTLPixelFormatRGBA32Float
        textureType:MTLTextureType2D levels:NSMakeRange(1,1) slices:NSMakeRange(0,1)];
    check(view != nil, "heap-view");
    clear(queue, view, 0, 0.75);
    id<MTLBuffer> out = output(gpu, 64);
    id<MTLCommandBuffer> cmd = [queue commandBuffer];
    id<MTLBlitCommandEncoder> b = [cmd blitCommandEncoder];
    [b copyFromTexture:parent sourceSlice:0 sourceLevel:1 sourceOrigin:MTLOriginMake(0,0,0)
            sourceSize:MTLSizeMake(2,2,1) toBuffer:out destinationOffset:0
            destinationBytesPerRow:32 destinationBytesPerImage:0];
    [b endEncoding];
    execute(cmd);
    emit(out.contents, 64);
    clear(queue, parent, 1, 0.125);
    parent = nil;
    heap = nil;
    cmd = [queue commandBuffer];
    id<MTLComputeCommandEncoder> c = [cmd computeCommandEncoder];
    [c setComputePipelineState:kernel(lib, @"read_view")];
    [c setTexture:view atIndex:0];
    [c setBuffer:out offset:0 atIndex:0];
    [c dispatchThreadgroups:MTLSizeMake(1,1,1) threadsPerThreadgroup:MTLSizeMake(2,2,1)];
    [c endEncoding];
    execute(cmd);
    emit(out.contents, 64);
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        check(argc == 2 || argc == 3, "arguments");
        id<MTLDevice> gpu = MTLCreateSystemDefaultDevice();
        id<MTLCommandQueue> queue = [gpu newCommandQueue];
        check(queue != nil, "device");
        fprintf(stderr, "GPU %s\n", gpu.name.UTF8String);
        BOOL extended = !strcmp(argv[1], "extended");
        BOOL paired = extended || !strcmp(argv[1], "paired");
        BOOL core = !strcmp(argv[1], "core");
        check(paired || core || !strcmp(argv[1], "all"), "arguments");
        // Keep the order in sync with compare_archive.py. Use numeric values
        // for newer dialects to allow a base run with older SDKs.
        const MTLLanguageVersion versions[] = {MTLLanguageVersion2_3, MTLLanguageVersion3_0,
                                               0x20004, 0x30001, 0x30002, 0x40000};
        unsigned modes = paired ? 2 : 1;
        for (unsigned i = 0; i < (extended ? 6 : 2)*modes; ++i) @autoreleasepool {
            MTLLanguageVersion version = versions[i/modes];
            BOOL fast = i % modes == 0;
            handles(queue, library(gpu, @"handle_joins.metal", version, fast));
            indirect(queue, library(gpu, @"indirect.metal", version, fast));
            if (!core) {
                id<MTLLibrary> lib = library(gpu, @"dual_views.metal", version, fast);
                views(queue, lib);
                heap_view(queue, lib);
            }
        }
        if (argc == 3) {
            NSURL *url = [NSURL fileURLWithPath:[NSString stringWithUTF8String:argv[2]]];
            id<MTLLibrary> lib = [gpu newLibraryWithURL:url error:NULL];
            check(lib != nil, "xcode-library");
            indirect(queue, lib);
        }
        return fflush(stdout) == 0 ? 0 : 23;
    }
}
