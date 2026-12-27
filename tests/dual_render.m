// Compile two distinct Metal libraries in reverse pipeline order, then
// render the same ARM64 program on macOS and Windows. No app resources.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <unistd.h>

static const char fragmentSource[] =
    "#include <metal_stdlib>\nusing namespace metal;\n"
    "struct Out { float4 p [[position]]; float2 flags [[user(locn0)]]; };\n"
    "fragment float4 shade(Out in [[stage_in]]) { "
    "return float4(in.flags, float(__METAL_VERSION__ == 300), float(in.p.y < 16)); }\n";

static const char vertexSource[] =
    "#include <metal_stdlib>\nusing namespace metal;\n"
    "struct In { float2 xy [[attribute(2)]]; };\n"
    "struct Out { float4 p [[position]]; float2 flags [[user(locn0)]]; };\n"
    "vertex Out tile(In v [[stage_in]], uint j [[instance_id]]) { "
    "Out o; o.p = float4(v.xy.x * 0.5 - 0.5 + j, v.xy.y, 0, 1); "
    "o.flags = float2(float(__METAL_VERSION__ == 300), float(j)); return o; }\n";

int main(void) {
    @autoreleasepool {
        id<MTLDevice> device = MTLCreateSystemDefaultDevice();
        if (!device) return 10;
        id<MTLCommandQueue> queue = [device newCommandQueue];
        MTLCompileOptions *options = [MTLCompileOptions new];
        options.languageVersion = MTLLanguageVersion3_0;
        options.fastMathEnabled = NO;
        id<MTLLibrary> fs = [device newLibraryWithSource:[NSString stringWithUTF8String:fragmentSource]
                                                options:options error:NULL];
        id<MTLLibrary> vs = [device newLibraryWithSource:[NSString stringWithUTF8String:vertexSource]
                                                options:options error:NULL];
        [options release];
        if (!fs || !vs || !queue) return 11;
        id<MTLFunction> vertex = [vs newFunctionWithName:[NSString stringWithUTF8String:"tile"]];
        id<MTLFunction> fragment = [fs newFunctionWithName:[NSString stringWithUTF8String:"shade"]];
        if (!vertex || !fragment) return 12;
        MTLVertexDescriptor *layout = [MTLVertexDescriptor vertexDescriptor];
        layout.attributes[2].format = MTLVertexFormatFloat2;
        layout.attributes[2].bufferIndex = 1;
        layout.layouts[1].stride = 8;
        MTLRenderPipelineDescriptor *desc = [MTLRenderPipelineDescriptor new];
        desc.vertexFunction = vertex;
        desc.fragmentFunction = fragment;
        desc.vertexDescriptor = layout;
        desc.colorAttachments[0].pixelFormat = MTLPixelFormatBGRA8Unorm;
        id<MTLRenderPipelineState> state = [device newRenderPipelineStateWithDescriptor:desc error:NULL];
        [desc release]; [vertex release]; [fragment release]; [vs release]; [fs release];
        if (!state) return 13;

        MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
                                                                                  width:64 height:32 mipmapped:NO];
        td.storageMode = MTLStorageModeShared;
        td.usage = MTLTextureUsageRenderTarget;
        id<MTLTexture> color = [device newTextureWithDescriptor:td];
        if (!color) return 14;
        MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor renderPassDescriptor];
        pass.colorAttachments[0].texture = color;
        pass.colorAttachments[0].loadAction = MTLLoadActionClear;
        pass.colorAttachments[0].storeAction = MTLStoreActionStore;
        pass.colorAttachments[0].clearColor = MTLClearColorMake(1, 1, 0, 1);
        id<MTLCommandBuffer> cmd = [queue commandBuffer];
        id<MTLRenderCommandEncoder> enc = [cmd renderCommandEncoderWithDescriptor:pass];
        const float quad[] = {-1, -1, 1, -1, -1, 1, 1, 1};
        [enc setRenderPipelineState:state];
        [enc setVertexBytes:quad length:sizeof quad atIndex:1];
        [enc drawPrimitives:MTLPrimitiveTypeTriangleStrip vertexStart:0 vertexCount:4 instanceCount:2];
        [enc endEncoding];
        [cmd commit]; [cmd waitUntilCompleted];
        if (cmd.status != MTLCommandBufferStatusCompleted) return 15;
        unsigned char pixels[64 * 32 * 4];
        [color getBytes:pixels bytesPerRow:256 bytesPerImage:sizeof pixels
             fromRegion:MTLRegionMake2D(0, 0, 64, 32) mipmapLevel:0 slice:0];
        size_t sent = 0;
        while (sent < sizeof pixels) {
            ssize_t n = write(1, pixels + sent, sizeof pixels - sent);
            if (n <= 0) return 16;
            sent += n;
        }
        [state release]; [color release]; [queue release]; [device release];
    }
    return 0;
}
