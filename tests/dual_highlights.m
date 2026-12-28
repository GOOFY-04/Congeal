// SPDX-License-Identifier: MIT
// Independent HDR ramp. Keep all inputs exactly representable in binary16.
// Compare explicit sRGB encoding in a UNORM pass and the sRGB attachment path.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <unistd.h>

static const char rampSource[] =
    "#include <metal_stdlib>\nusing namespace metal;\n"
    "fragment float4 ramp(float4 p [[position]]) { "
    "float t = (float(uint(p.x))-2.0f) * float(1u << uint(p.y)) / 8192.0f; "
    "return float4(t, t*0.5f, t*0.25f, float(__METAL_VERSION__ == 300)); }\n";

static const char vertexSource[] =
    "#include <metal_stdlib>\nusing namespace metal;\n"
    "vertex float4 cover(uint i [[vertex_id]]) { "
    "return float4(i == 1 ? 3.0f : -1.0f, i == 2 ? 3.0f : -1.0f, 0, 1); }\n";

static const char linearSource[] =
    "#include <metal_stdlib>\nusing namespace metal;\n"
    "fragment float4 linear_out(float4 p [[position]], texture2d<float, access::read> hdr [[texture(0)]]) { "
    "float4 h = hdr.read(uint2(p.xy)); float3 c = max(h.rgb, float3(0.0f)); "
    "return float4(c / (1.0f+c), h.a); }\n";

static const char encodedSource[] =
    "#include <metal_stdlib>\nusing namespace metal;\n"
    "fragment float4 encode_out(float4 p [[position]], texture2d<float, access::read> hdr [[texture(0)]]) { "
    "float4 h = hdr.read(uint2(p.xy)); float3 c = max(h.rgb, float3(0.0f)); "
    "float3 x = c / (1.0f+c); "
    "float3 s = select(1.055f * pow(x, float3(1.0f/2.4f)) - 0.055f, 12.92f*x, x <= 0.0031308f); "
    "return float4(s, h.a); }\n";

enum { W = 256, H = 16, N = W * H, ResultSize = N * 16 };

static id<MTLFunction> makeFunction(id<MTLDevice> device, MTLCompileOptions *options,
                                    const char *source, const char *name) {
    id<MTLLibrary> library = [device newLibraryWithSource:[NSString stringWithUTF8String:source]
                                                  options:options error:NULL];
    if (!library) return nil;
    id<MTLFunction> fn = [library newFunctionWithName:[NSString stringWithUTF8String:name]];
    [library release];
    return fn;
}

int main(void) {
    @autoreleasepool {
        id<MTLDevice> device = MTLCreateSystemDefaultDevice();
        id<MTLCommandQueue> queue = [device newCommandQueue];
        MTLCompileOptions *options = [MTLCompileOptions new];
        options.languageVersion = MTLLanguageVersion3_0;
        options.fastMathEnabled = NO;
        id<MTLFunction> ramp = makeFunction(device, options, rampSource, "ramp");
        id<MTLFunction> cover = makeFunction(device, options, vertexSource, "cover");
        id<MTLFunction> linear = makeFunction(device, options, linearSource, "linear_out");
        id<MTLFunction> encoded = makeFunction(device, options, encodedSource, "encode_out");
        [options release];
        if (!queue || !ramp || !cover || !linear || !encoded) return 11;
        const MTLPixelFormat formats[] = { MTLPixelFormatRGBA16Float, MTLPixelFormatBGRA8Unorm_sRGB,
                                           MTLPixelFormatBGRA8Unorm };
        id<MTLFunction> shaders[] = {ramp, linear, encoded};
        id<MTLTexture> targets[3];
        id<MTLBuffer> result = [device newBufferWithLength:ResultSize options:MTLResourceStorageModeShared];
        if (!result) return 12;
        id<MTLCommandBuffer> cmd = [queue commandBuffer];
        for (unsigned i = 0; i < 3; ++i) {
            MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:formats[i]
                                                                                         width:W height:H mipmapped:NO];
            td.storageMode = MTLStorageModePrivate;
            td.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget;
            targets[i] = [device newTextureWithDescriptor:td];
            MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
            pd.vertexFunction = cover;
            pd.fragmentFunction = shaders[i];
            pd.colorAttachments[0].pixelFormat = formats[i];
            id<MTLRenderPipelineState> pipeline = [device newRenderPipelineStateWithDescriptor:pd error:NULL];
            [pd release];
            if (!targets[i] || !pipeline) return 13;
            MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor renderPassDescriptor];
            pass.colorAttachments[0].texture = targets[i];
            pass.colorAttachments[0].loadAction = MTLLoadActionClear;
            pass.colorAttachments[0].storeAction = MTLStoreActionStore;
            pass.colorAttachments[0].clearColor = MTLClearColorMake(0, 1, 0, 1);
            id<MTLRenderCommandEncoder> enc = [cmd renderCommandEncoderWithDescriptor:pass];
            [enc setRenderPipelineState:pipeline];
            if (i) [enc setFragmentTexture:targets[0] atIndex:0];
            [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
            [enc endEncoding];
            [pipeline release];
        }
        id<MTLBlitCommandEncoder> blit = [cmd blitCommandEncoder];
        unsigned offset = 0;
        for (unsigned i = 0; i < 3; ++i) {
            unsigned pitch = W * (i ? 4 : 8);
            [blit copyFromTexture:targets[i] sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0)
                       sourceSize:MTLSizeMake(W,H,1) toBuffer:result destinationOffset:offset
           destinationBytesPerRow:pitch destinationBytesPerImage:0];
            offset += pitch * H;
        }
        [blit endEncoding];
        [cmd commit];
        [cmd waitUntilCompleted];
        if (cmd.status != MTLCommandBufferStatusCompleted) return 14;
        const unsigned char *p = result.contents;
        size_t left = ResultSize;
        while (left) {
            ssize_t n = write(1, p, left);
            if (n <= 0) return 15;
            left -= n;
            p += n;
        }
        for (unsigned i = 0; i < 3; ++i) {
            [shaders[i] release];
            [targets[i] release];
        }
        [cover release];
        [result release];
        [queue release];
    }
    return 0;
}
