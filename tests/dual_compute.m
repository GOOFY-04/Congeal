// Build once on Apple Silicon. Run the exact same ARM64 executable on both GPUs.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <unistd.h>

static const char source[] =
    "#include <metal_stdlib>\n"
    "using namespace metal;\n"
    "kernel void reduceTree(device const float *src [[buffer(0)]], device uint2 *dst [[buffer(1)]], "
    "uint i [[thread_position_in_grid]], uint lane [[thread_index_in_threadgroup]], "
    "uint n [[threads_per_threadgroup]]) { "
    "threadgroup float tree[64]; tree[lane] = src[i]; "
    "for (uint stride = n/2; stride > 0; stride /= 2) { "
    "threadgroup_barrier(mem_flags::mem_threadgroup); "
    "if (lane < stride) tree[lane] += tree[lane+stride]; } "
    "threadgroup_barrier(mem_flags::mem_threadgroup); "
    "dst[i] = uint2(as_type<uint>(src[i]) ^ i, as_type<uint>(tree[0])); }\n"
    "kernel void exchange(device uint *out [[buffer(0)]], threadgroup uint *scratch [[threadgroup(0)]], "
    "uint i [[thread_position_in_grid]], uint lane [[thread_index_in_threadgroup]], "
    "uint n [[threads_per_threadgroup]]) { "
    "threadgroup uint local[64]; local[lane] = i+11u; scratch[lane] = i+7u; "
    "threadgroup_barrier(mem_flags::mem_threadgroup); "
    "out[i] = local[n-1u-lane]+3u*scratch[(lane+1u)%n]+100000u*n; }\n"
    "kernel void appendWinner(device atomic_uint *count [[buffer(0)]], device uint *out [[buffer(1)]], "
    "constant uint &shift [[buffer(2)]], uint i [[thread_position_in_grid]], "
    "uint lane [[thread_index_in_threadgroup]], uint n [[threads_per_threadgroup]]) { "
    "if (lane != shift % n) return; "
    "uint j = atomic_fetch_add_explicit(count, 1u, memory_order_relaxed); "
    "if (j < 256) { out[3*j] = i; out[3*j+1] = i*17u+23u; out[3*j+2] = n + __METAL_VERSION__*1000u; } }\n";

static id<MTLComputePipelineState> pipeline(id<MTLDevice> device, id<MTLLibrary> lib, const char *name) {
    id<MTLFunction> fn = [lib newFunctionWithName:[NSString stringWithUTF8String:name]];
    if (!fn) return nil;
    id<MTLComputePipelineState> state = [device newComputePipelineStateWithFunction:fn error:NULL];
    [fn release];
    return state;
}

static BOOL finish(id<MTLCommandBuffer> cmd, id<MTLBuffer> out) {
    [cmd commit];
    [cmd waitUntilCompleted];
    if (cmd.status != MTLCommandBufferStatusCompleted) return NO;
    const unsigned char *p = out.contents;
    size_t remain = out.length;
    while (remain) {
        ssize_t n = write(1, p, remain);
        if (n <= 0) return NO;
        p += n;
        remain -= n;
    }
    return YES;
}

int main(int argc, const char *argv[]) {
    if (argc != 1 && (argc != 2 || argv[1][0] != '3' || argv[1][1])) return 9;
    @autoreleasepool {
        id<MTLDevice> gpu = MTLCreateSystemDefaultDevice();
        if (!gpu) return 10;
        id<MTLCommandQueue> queue = [gpu newCommandQueue];
        MTLCompileOptions *options = [MTLCompileOptions new];
        options.languageVersion = argc == 2 ? MTLLanguageVersion3_0 : MTLLanguageVersion2_3;
        options.fastMathEnabled = NO;
        id<MTLLibrary> lib = [gpu newLibraryWithSource:[NSString stringWithUTF8String:source]
                                              options:options error:NULL];
        [options release];
        if (!lib || !queue) return 11;
        id<MTLComputePipelineState> reduce = pipeline(gpu, lib, "reduceTree");
        id<MTLComputePipelineState> swap = pipeline(gpu, lib, "exchange");
        id<MTLComputePipelineState> append = pipeline(gpu, lib, "appendWinner");
        if (!reduce || !swap || !append) return 12;

        id<MTLBuffer> input = [gpu newBufferWithLength:4096 options:MTLResourceStorageModeShared];
        id<MTLBuffer> result = [gpu newBufferWithLength:8192 options:MTLResourceStorageModeShared];
        if (!input || !result) return 13;
        uint32_t *bits = input.contents;
        for (unsigned i = 0; i < 1024; ++i) {
            unsigned k = i % 64;
            bits[i] = k == 0 ? 0x4b800000 : k == 16 ? 0xcb800000 : k == 32 ? 0x3f800000 : 0;
        }
        for (unsigned width = 32; width <= 64; width *= 2) {
            id<MTLCommandBuffer> cmd = [queue commandBuffer];
            id<MTLComputeCommandEncoder> enc = [cmd computeCommandEncoder];
            [enc setComputePipelineState:reduce];
            [enc setBuffer:input offset:0 atIndex:0];
            [enc setBuffer:result offset:0 atIndex:1];
            [enc dispatchThreads:MTLSizeMake(1024,1,1) threadsPerThreadgroup:MTLSizeMake(width,1,1)];
            [enc endEncoding];
            if (!finish(cmd, result)) return 14;
        }

        id<MTLBuffer> out = [gpu newBufferWithLength:1088 options:MTLResourceStorageModeShared];
        if (!out) return 15;
        memset(out.contents, 0xcc, out.length);
        id<MTLCommandBuffer> cmd = [queue commandBuffer];
        id<MTLComputeCommandEncoder> enc = [cmd computeCommandEncoder];
        [enc setComputePipelineState:swap];
        [enc setBuffer:out offset:0 atIndex:0];
        [enc setThreadgroupMemoryLength:256 atIndex:0];
        [enc dispatchThreadgroups:MTLSizeMake(2,1,1) threadsPerThreadgroup:MTLSizeMake(64,1,1)];
        [enc setBufferOffset:512 atIndex:0];
        [enc dispatchThreads:MTLSizeMake(131,1,1) threadsPerThreadgroup:MTLSizeMake(64,1,1)];
        [enc endEncoding];
        if (!finish(cmd, out)) return 16;

        // Bind the counter and the table at different offsets of the same buffer.
        id<MTLBuffer> table = [gpu newBufferWithLength:256+256*12 options:MTLResourceStorageModeShared];
        if (!table) return 17;
        for (unsigned width = 32; width <= 64; width *= 2) {
            for (unsigned rep = 0; rep < 8; ++rep) {
                memset(table.contents, 0xcc, table.length);
                *(uint32_t *)table.contents = 0;
                uint32_t shift = 13;
                cmd = [queue commandBuffer];
                enc = [cmd computeCommandEncoder];
                [enc setComputePipelineState:append];
                [enc setBuffer:table offset:0 atIndex:0];
                [enc setBuffer:table offset:256 atIndex:1];
                [enc setBytes:&shift length:sizeof(shift) atIndex:2];
                [enc dispatchThreadgroups:MTLSizeMake(8192/width,1,1)
                    threadsPerThreadgroup:MTLSizeMake(width,1,1)];
                [enc endEncoding];
                if (!finish(cmd, table)) return 18;
            }
        }
        [table release]; [out release]; [input release]; [result release];
        [reduce release]; [swap release]; [append release]; [lib release]; [queue release];
        [gpu release];
        return 0;
    }
}
