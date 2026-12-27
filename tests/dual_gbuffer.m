// SPDX-License-Identifier: MIT
// Exercise a four-target deferred pass, depth rejection, and a dependent
// compute read. Keep this probe independent of all application binaries.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <unistd.h>

static const char fragmentSource[] =
    "#include <metal_stdlib>\nusing namespace metal;\n"
    "struct Surface { float4 hdr [[color(0)]]; float4 normal [[color(1)]]; "
    "float4 packed [[color(2)]]; float4 base [[color(3)]]; };\n"
    "fragment Surface shade(float4 p [[position]]) { "
    "float x = float(uint(p.x)%8u) * 0.25f, y = float(uint(p.y)); "
    "return {float4(x - 0.5f, 2.0f + y, 16.0f * x, float(__METAL_VERSION__ == 300)), "
    "float4(0.25f, 0.75f, x, 1.0f), float4(1.0f, x, 0.25f, 0.75f), "
    "float4(0.75f, 0.25f, 0.0f, 1.0f)}; }\n";

static const char vertexSource[] =
    "#include <metal_stdlib>\nusing namespace metal;\n"
    "vertex float4 cover(uint i [[vertex_id]], constant float &z [[buffer(0)]]) { "
    "return float4(i == 1 ? 3.0f : -1.0f, i == 2 ? 3.0f : -1.0f, z, 1.0f); }\n";

static const char computeSource[] =
    "#include <metal_stdlib>\nusing namespace metal;\n"
    "kernel void readSurface(texture2d<float, access::read> hdr [[texture(0)]], "
    "texture2d<float, access::read> normal [[texture(1)]], "
    "texture2d<float, access::read> packed [[texture(2)]], "
    "texture2d<float, access::read> base [[texture(3)]], "
    "depth2d<float, access::read> z [[texture(4)]], "
    "device float4 *out [[buffer(0)]], uint2 p [[thread_position_in_grid]]) { "
    "uint i = 5 * (p.y * 64 + p.x); float4 h = hdr.read(p); "
    "out[i] = h; out[i+1] = round(normal.read(p)*65535.0f); "
    "out[i+2] = round(packed.read(p)*float4(1023,1023,1023,3)); "
    "out[i+3] = round(base.read(p)*255.0f); "
    "out[i+4] = float4(z.read(p), h.x + h.y + h.z, h.z / (h.z+1.0f), float(__METAL_VERSION__)); }\n";

enum { W = 64, H = 8, N = W*H, Raw = 28*N, ResultSize = Raw+80*N };

static id<MTLFunction> function(id<MTLDevice> gpu, MTLCompileOptions *options,
                                const char *source, const char *name) {
    id<MTLLibrary> library = [gpu newLibraryWithSource:[NSString stringWithUTF8String:source]
                                               options:options error:NULL];
    if (!library) return nil;
    id<MTLFunction> fn = [library newFunctionWithName:[NSString stringWithUTF8String:name]];
    [library release];
    return fn;
}

int main(void) {
    @autoreleasepool {
        id<MTLDevice> gpu = MTLCreateSystemDefaultDevice();
        if (!gpu) return 10;
        id<MTLCommandQueue> queue = [gpu newCommandQueue];
        MTLCompileOptions *options = [MTLCompileOptions new];
        options.languageVersion = MTLLanguageVersion3_0;
        options.fastMathEnabled = NO;
        id<MTLFunction> fs = function(gpu, options, fragmentSource, "shade");
        id<MTLFunction> vs = function(gpu, options, vertexSource, "cover");
        id<MTLFunction> cs = function(gpu, options, computeSource, "readSurface");
        [options release];
        if (!queue || !fs || !vs || !cs) return 11;
        const MTLPixelFormat format[] = {MTLPixelFormatRGBA16Float, MTLPixelFormatRGBA16Unorm,
            MTLPixelFormatRGB10A2Unorm, MTLPixelFormatRGBA8Unorm, MTLPixelFormatDepth32Float};
        const unsigned bpp[] = {8, 8, 4, 4, 4};
        id<MTLTexture> textures[5];
        MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
        MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor renderPassDescriptor];
        pd.vertexFunction = vs;
        pd.fragmentFunction = fs;
        for (unsigned i = 0; i < 5; ++i) {
            MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:format[i]
                                                                                         width:W height:H mipmapped:NO];
            td.storageMode = MTLStorageModePrivate;
            td.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget;
            textures[i] = [gpu newTextureWithDescriptor:td];
            if (!textures[i]) return 12;
            if (i < 4) {
                pd.colorAttachments[i].pixelFormat = format[i];
                MTLRenderPassColorAttachmentDescriptor *attachment = pass.colorAttachments[i];
                attachment.texture = textures[i];
                attachment.loadAction = MTLLoadActionClear;
                attachment.storeAction = MTLStoreActionStore;
                attachment.clearColor = MTLClearColorMake(0, 0, 0, 0);
            } else {
                pd.depthAttachmentPixelFormat = format[i];
                pass.depthAttachment.texture = textures[i];
                pass.depthAttachment.loadAction = MTLLoadActionClear;
                pass.depthAttachment.storeAction = MTLStoreActionStore;
                pass.depthAttachment.clearDepth = 0.5;
            }
        }
        id<MTLRenderPipelineState> render = [gpu newRenderPipelineStateWithDescriptor:pd error:NULL];
        id<MTLComputePipelineState> compute = [gpu newComputePipelineStateWithFunction:cs error:NULL];
        [pd release]; [fs release]; [vs release]; [cs release];
        MTLDepthStencilDescriptor *dd = [MTLDepthStencilDescriptor new];
        dd.depthCompareFunction = MTLCompareFunctionLess;
        dd.depthWriteEnabled = YES;
        id<MTLDepthStencilState> depth = [gpu newDepthStencilStateWithDescriptor:dd];
        [dd release];
        id<MTLBuffer> output = [gpu newBufferWithLength:ResultSize options:MTLResourceStorageModeShared];
        if (!render || !compute || !depth || !output) return 13;
        id<MTLCommandBuffer> cmd = [queue commandBuffer];
        id<MTLRenderCommandEncoder> enc = [cmd renderCommandEncoderWithDescriptor:pass];
        [enc setRenderPipelineState:render];
        [enc setDepthStencilState:depth];
        // The far draw must leave the clear values intact outside the scissor.
        const float nearZ = 0.25f, farZ = 0.75f;
        [enc setVertexBytes:&nearZ length:sizeof(float) atIndex:0];
        [enc setScissorRect:(MTLScissorRect){7, 1, 50, 6}];
        [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
        [enc setVertexBytes:&farZ length:sizeof(float) atIndex:0];
        [enc setScissorRect:(MTLScissorRect){0, 0, W, H}];
        [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
        [enc endEncoding];
        id<MTLComputeCommandEncoder> read = [cmd computeCommandEncoder];
        [read setComputePipelineState:compute];
        [read setBuffer:output offset:Raw atIndex:0];
        for (unsigned i = 0; i < 5; ++i) [read setTexture:textures[i] atIndex:i];
        [read dispatchThreads:MTLSizeMake(W,H,1) threadsPerThreadgroup:MTLSizeMake(8,4,1)];
        [read endEncoding];
        id<MTLBlitCommandEncoder> blit = [cmd blitCommandEncoder];
        unsigned offset = 0;
        for (unsigned i = 0; i < 5; ++i) {
            [blit copyFromTexture:textures[i] sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0)
                       sourceSize:MTLSizeMake(W,H,1) toBuffer:output destinationOffset:offset
           destinationBytesPerRow:W*bpp[i] destinationBytesPerImage:0];
            offset += N*bpp[i];
        }
        [blit endEncoding];
        [cmd commit]; [cmd waitUntilCompleted];
        if (cmd.status != MTLCommandBufferStatusCompleted) return 14;
        const unsigned char *p = output.contents;
        size_t left = ResultSize;
        while (left) {
            ssize_t n = write(1, p, left);
            if (n <= 0) return 15;
            left -= n; p += n;
        }
        for (unsigned i = 0; i < 5; ++i) [textures[i] release];
        [render release]; [compute release]; [depth release]; [output release];
        [queue release]; [gpu release];
    }
    return 0;
}
