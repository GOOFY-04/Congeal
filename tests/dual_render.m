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

// One distinct pixel per command, including deliberate gaps. The first
// half uses ordinary indirect draws, the second uses baseVertex, a
// nonzero indexStart and a nonzero index buffer offset.
static int pixelsIndirect(id<MTLDevice> device, id<MTLRenderCommandEncoder> enc) {
    enum { count = 1024, pitch = 32 };
    const uint16_t elements[] = {3, 2, 0, 1, 2, 3};
    id<MTLBuffer> indices = [device newBufferWithBytes:elements length:sizeof elements
                                               options:MTLResourceStorageModeShared];
    id<MTLBuffer> vertices = [device newBufferWithLength:count*8*sizeof(float)
                                                 options:MTLResourceStorageModeShared];
    id<MTLBuffer> commands = [device newBufferWithLength:(2*count+1)*pitch
                                                 options:MTLResourceStorageModeShared];
    if (!indices || !vertices || !commands) return 17;
    float *xy = vertices.contents;
    unsigned char *args = commands.contents;
    for (unsigned i = 0; i < count; ++i) {
        const float x = (int)(i & 31) / 16.f - 1.f;
        const float y = 1.f - (int)(i >> 5) / 16.f;
        const float quad[] = {x, y, x+1.f/16, y, x, y-1.f/16, x+1.f/16, y-1.f/16};
        for (unsigned k = 0; k < 8; ++k) xy[8*i+k] = quad[k];
        unsigned slot = (i*173u+97u) & (count-1);
        MTLDrawPrimitivesIndirectArguments *left = (void *)(args + (1+slot)*pitch);
        *left = (MTLDrawPrimitivesIndirectArguments){4, i%7 != 2, i*4, 0};
        MTLDrawIndexedPrimitivesIndirectArguments *right = (void *)(args + (count+1+slot)*pitch);
        *right = (MTLDrawIndexedPrimitivesIndirectArguments){4, i%11 != 3, 1, (int)(i*4), 1};
    }
    [enc setVertexBuffer:vertices offset:0 atIndex:1];
    for (unsigned i = 0; i < count; ++i)
        [enc drawPrimitives:MTLPrimitiveTypeTriangleStrip indirectBuffer:commands
       indirectBufferOffset:(1+((i*37u+9u) & (count-1)))*pitch];
    for (unsigned i = 0; i < count; ++i)
        [enc drawIndexedPrimitives:MTLPrimitiveTypeTriangleStrip indexType:MTLIndexTypeUInt16
                       indexBuffer:indices indexBufferOffset:2 indirectBuffer:commands
              indirectBufferOffset:(count+1+((i*13u+81u) & (count-1)))*pitch];
    [indices release];
    [vertices release];
    [commands release];
    return 0;
}

// Four strips, six rows each with two untouched rows between them. Poison
// the padding so the stride, bind offset and index all affect the image.
static void strip(float *xy, unsigned step, unsigned index) {
    const float top = 1.f - (float)index * 0.5f;
    for (unsigned i = 0; i < 4; ++i) {
        xy[i*step] = i & 1 ? 1.f : -1.f;
        xy[i*step+1] = top - (i & 2 ? 0.375f : 0);
    }
}

static int pixelsStrided(id<MTLDevice> device, id<MTLRenderCommandEncoder> enc) API_AVAILABLE(macos(14.0)) {
    float table[64], inlineXY[20];
    for (int i = 0; i < 64; ++i) table[i] = 9.f;
    for (int i = 0; i < 20; ++i) inlineXY[i] = 9.f;
    strip(table+4, 3, 0);
    strip(table+16, 4, 1);
    strip(inlineXY, 5, 2);
    strip(table+32, 6, 3);
    id<MTLBuffer> buffer = [device newBufferWithBytes:table length:sizeof table
                                              options:MTLResourceStorageModeShared];
    if (!buffer) return 18;
    [enc setVertexBuffer:buffer offset:16 attributeStride:12 atIndex:1];
    [enc drawPrimitives:MTLPrimitiveTypeTriangleStrip vertexStart:0 vertexCount:4 instanceCount:2];
    [enc setVertexBufferOffset:64 attributeStride:16 atIndex:1];
    [enc drawPrimitives:MTLPrimitiveTypeTriangleStrip vertexStart:0 vertexCount:4 instanceCount:2];
    [enc setVertexBytes:inlineXY length:sizeof inlineXY attributeStride:20 atIndex:1];
    for (int i = 0; i < 20; ++i) inlineXY[i] = -7.f;
    [enc drawPrimitives:MTLPrimitiveTypeTriangleStrip vertexStart:0 vertexCount:4 instanceCount:2];
    id<MTLBuffer> buffers[] = {nil, buffer};
    const NSUInteger offsets[] = {0, 128}, strides[] = {MTLAttributeStrideStatic, 24};
    [enc setVertexBuffers:buffers offsets:offsets attributeStrides:strides withRange:NSMakeRange(0, 2)];
    [enc drawPrimitives:MTLPrimitiveTypeTriangleStrip vertexStart:0 vertexCount:4 instanceCount:2];
    [buffer release];
    return 0;
}

int main(int argc, char **argv) {
    const int indirect = argc == 2 && argv[1][0] == 'i';
    const int strided = argc == 2 && argv[1][0] == 's';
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
        layout.layouts[1].stride = strided ? MTLBufferLayoutStrideDynamic : 8;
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
        if (strided) {
            if (@available(macOS 14.0, *)) {
                int status = pixelsStrided(device, enc);
                if (status) return status;
            } else return 19;
        } else if (indirect) {
            int status = pixelsIndirect(device, enc);
            if (status) return status;
        } else {
            [enc setVertexBytes:quad length:sizeof quad atIndex:1];
            [enc drawPrimitives:MTLPrimitiveTypeTriangleStrip vertexStart:0 vertexCount:4 instanceCount:2];
        }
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
