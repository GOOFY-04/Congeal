// Native Metal reference for tests/handle_joins.py. Run on Apple Silicon.
// clang -fobjc-arc -framework Metal -framework Foundation tests/native_handle_joins.m -o joins
// ./joins tests/handle_joins.metal
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <stdio.h>
#include <string.h>

typedef struct {
    const char *name;
    unsigned textures, lanes;
    unsigned slots[32];
} Fixture;

static const Fixture fixtures[] = {
    {"nested", 6, 16, {5,5,5,5, 4,4,4,4, 5,5,5,5, 0,1,2,3}},
    {"two_arrays", 8, 32, {4,4,4,4, 0,1,2,3, 5,5,5,5, 0,1,2,3,
                           6,6,6,6, 0,1,2,3, 7,7,7,7, 0,1,2,3}},
    {"local_table", 4, 16, {1,1,1,1, 2,0,3,1, 0,0,0,0, 2,0,3,1}},
};

static int fail(const char *what, NSError *error) {
    fprintf(stderr, "FAIL %s %s\n", what, error ? error.localizedDescription.UTF8String : "");
    return 1;
}

static int exercise(id<MTLDevice> gpu, NSString *source, MTLLanguageVersion version) {
    NSError *error = nil;
    MTLCompileOptions *options = [MTLCompileOptions new];
    options.languageVersion = version;
    printf("MSL %lu.%lu\n", (unsigned long)(version >> 16), (unsigned long)(version & 0xffff));
    id<MTLLibrary> library = [gpu newLibraryWithSource:source options:options error:&error];
    if (!library) return fail("newLibraryWithSource", error);
    id<MTLCommandQueue> queue = [gpu newCommandQueue];
    if (!queue) return fail("queue", nil);

    MTLTextureDescriptor *desc = [MTLTextureDescriptor
        texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA16Float width:2 height:1 mipmapped:NO];
    desc.storageMode = MTLStorageModeShared;
    desc.usage = MTLTextureUsageShaderRead;
    id<MTLTexture> textures[8];
    for (unsigned i = 0; i < 8; ++i) {
        textures[i] = [gpu newTextureWithDescriptor:desc];
        if (!textures[i]) return fail("texture", nil);
        const __fp16 texels[8] = {i, 0, 0, 1, i, 1, i + 1, 1};
        [textures[i] replaceRegion:MTLRegionMake2D(0, 0, 2, 1) mipmapLevel:0
                         withBytes:texels bytesPerRow:sizeof(texels)];
    }
    id<MTLSamplerState> samplers[2];
    for (unsigned j = 0; j < 2; ++j) {
        MTLSamplerDescriptor *sd = [MTLSamplerDescriptor new];
        sd.minFilter = sd.magFilter = j ? MTLSamplerMinMagFilterLinear : MTLSamplerMinMagFilterNearest;
        samplers[j] = [gpu newSamplerStateWithDescriptor:sd];
        if (!samplers[j]) return fail("sampler", nil);
    }

    unsigned total = 0;
    for (unsigned k = 0; k < sizeof(fixtures) / sizeof(*fixtures); ++k) {
        const Fixture *f = &fixtures[k];
        id<MTLFunction> fn = [library newFunctionWithName:[NSString stringWithUTF8String:f->name]];
        if (!fn) return fail(f->name, nil);
        id<MTLComputePipelineState> pipeline = [gpu newComputePipelineStateWithFunction:fn error:&error];
        if (!pipeline) return fail(f->name, error);
        for (unsigned j = 0; j < 2; ++j) {
            const size_t size = f->lanes * 4 * sizeof(float);
            id<MTLBuffer> output = [gpu newBufferWithLength:size options:MTLResourceStorageModeShared];
            if (!output) return fail("buffer", nil);
            memset(output.contents, 0xff, size);
            id<MTLCommandBuffer> cmd = [queue commandBuffer];
            id<MTLComputeCommandEncoder> enc = [cmd computeCommandEncoder];
            if (!enc) return fail("encoder", nil);
            [enc setComputePipelineState:pipeline];
            [enc setBuffer:output offset:0 atIndex:0];
            for (unsigned i = 0; i < f->textures; ++i) [enc setTexture:textures[i] atIndex:i];
            [enc setSamplerState:samplers[j] atIndex:0];
            [enc dispatchThreadgroups:MTLSizeMake(1, 1, 1) threadsPerThreadgroup:MTLSizeMake(f->lanes, 1, 1)];
            [enc endEncoding];
            [cmd commit];
            [cmd waitUntilCompleted];
            if (cmd.status != MTLCommandBufferStatusCompleted) return fail(f->name, cmd.error);
            const float *pixels = output.contents;
            const float weight = j ? 0.5f : 1.0f;
            for (unsigned i = 0; i < f->lanes; ++i) {
                const float expected[4] = {f->slots[i], weight, (f->slots[i] + 1) * weight, 1};
                for (unsigned c = 0; c < 4; ++c) {
                    const float actual = pixels[4 * i + c];
                    if (actual != expected[c]) {
                        fprintf(stderr, "FAIL %s filter=%u lane=%u channel=%u got %g expected %g\n",
                                f->name, j, i, c, actual, expected[c]);
                        return 1;
                    }
                }
                ++total;
            }
        }
        printf("%s PASS %u float4 samples\n", f->name, 2 * f->lanes);
    }
    printf("PASS nearest + linear, %u float4 samples, mismatches=0\n", total);
    return 0;
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc != 2) return fail("expected path to handle_joins.metal", nil);
        NSError *error = nil;
        NSString *source = [NSString stringWithContentsOfFile:[NSString stringWithUTF8String:argv[1]]
                                                    encoding:NSUTF8StringEncoding error:&error];
        if (!source) return fail("source", error);
        id<MTLDevice> gpu = MTLCreateSystemDefaultDevice();
        if (!gpu) return fail("device", nil);
        printf("Native Metal GPU %s\n", gpu.name.UTF8String);
        int status = exercise(gpu, source, MTLLanguageVersion2_3);
        return status | exercise(gpu, source, MTLLanguageVersion3_0);
    }
}
