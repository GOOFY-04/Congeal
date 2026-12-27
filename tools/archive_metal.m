// SPDX-License-Identifier: MIT
// Compile trusted MSL with the system Metal framework. No guest is run here.
// stdin and stdout are length-prefixed binary streams. Diagnostics never
// include source text, macro values, function names or compiler paths.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <CommonCrypto/CommonDigest.h>
#include <stdio.h>

enum { BadRequest = 10, MissingDevice, CompileFailed, UnsupportedStage, Constants,
       VertexInput, RenderPair, PipelineFailed, SerializeFailed, Oversized, BadStream };

static int compile(id<MTLDevice> device, NSData *meta, NSData *src, uint64_t *total) {
    NSDictionary *record = [NSJSONSerialization JSONObjectWithData:meta options:0 error:nil];
    NSString *text = [[NSString alloc] initWithData:src encoding:NSUTF8StringEncoding];
    if (!text || ![record isKindOfClass:NSDictionary.class]) return BadRequest;
    MTLCompileOptions *opts = [MTLCompileOptions new];
    opts.languageVersion = (MTLLanguageVersion)[record[@"language"] unsignedIntegerValue];
    // Request the same legacy boolean option as the guest caller, including
    // the corresponding math library selection on newer system compilers.
    opts.fastMathEnabled = [record[@"fastMath"] boolValue];
    // Metal tokenizes the dictionary values again when it constructs its
    // compiler arguments. Preserve each -D replacement as one literal token,
    // including spaces, backslashes and quotes in the replacement text.
    NSMutableDictionary *definitions = [NSMutableDictionary dictionary];
    for (NSString *name in record[@"macros"]) {
        NSString *value = record[@"macros"][name];
        value = [value stringByReplacingOccurrencesOfString:@"\\" withString:@"\\\\"];
        value = [value stringByReplacingOccurrencesOfString:@"\"" withString:@"\\\""];
        definitions[name] = [NSString stringWithFormat:@"\"%@\"", value];
    }
    opts.preprocessorMacros = definitions;
    NSError *error = nil;
    id<MTLLibrary> lib = [device newLibraryWithSource:text options:opts error:&error];
    if (!lib) return CompileFailed;
    if (!lib.functionNames.count || lib.functionNames.count > 1024) return UnsupportedStage;
    NSMutableDictionary *names = [NSMutableDictionary dictionary];
    MTLBinaryArchiveDescriptor *desc = [MTLBinaryArchiveDescriptor new];
    id<MTLBinaryArchive> archive = [device newBinaryArchiveWithDescriptor:desc error:&error];
    if (!archive) return SerializeFailed;
    id<MTLFunction> vertex = nil, fragment = nil;
    for (NSString *name in lib.functionNames) {
        id<MTLFunction> f = [lib newFunctionWithName:name];
        if (!f || names[name]) return UnsupportedStage;
        if (f.functionConstantsDictionary.count) return Constants;
        switch (f.functionType) {
            case MTLFunctionTypeKernel: {
                MTLComputePipelineDescriptor *pd = [MTLComputePipelineDescriptor new];
                pd.computeFunction = f;
                if (![archive addComputePipelineFunctionsWithDescriptor:pd error:&error]) return PipelineFailed;
                names[name] = @2;
                break;
            }
            case MTLFunctionTypeVertex:
                if (vertex) return RenderPair;
                if (f.vertexAttributes.count) return VertexInput;
                vertex = f;
                names[name] = @0;
                break;
            case MTLFunctionTypeFragment:
                if (fragment) return RenderPair;
                fragment = f;
                names[name] = @1;
                break;
            default:
                return UnsupportedStage;
        }
    }
    if (vertex || fragment) {
        if (!vertex || !fragment) return RenderPair;
        MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
        pd.vertexFunction = vertex;
        pd.fragmentFunction = fragment;
        pd.colorAttachments[0].pixelFormat = MTLPixelFormatBGRA8Unorm;
        if (![archive addRenderPipelineFunctionsWithDescriptor:pd error:&error]) return PipelineFailed;
    }
    NSURL *url = [NSURL fileURLWithPath:@"archive.bin"];
    if (![archive serializeToURL:url error:&error]) return SerializeFailed;
    NSData *data = [NSData dataWithContentsOfURL:url options:NSDataReadingMappedIfSafe error:&error];
    if (!data || ![NSFileManager.defaultManager removeItemAtURL:url error:&error]) return SerializeFailed;
    NSData *table = [NSJSONSerialization dataWithJSONObject:names options:0 error:&error];
    if (!table || table.length > 1<<20 || !data.length || data.length > 96<<20 ||
        (*total += data.length + table.length) > 256<<20) return Oversized;
    uint32_t header[] = {(uint32_t)table.length, (uint32_t)data.length};
    uint8_t hashes[96];
    CC_SHA256(meta.bytes, (CC_LONG)meta.length, hashes);
    CC_SHA256(src.bytes, (CC_LONG)src.length, hashes + 32);
    CC_SHA256(data.bytes, (CC_LONG)data.length, hashes + 64);
    if (fwrite(header, sizeof(header), 1, stdout) != 1 || fwrite(hashes, sizeof(hashes), 1, stdout) != 1 ||
        fwrite(table.bytes, table.length, 1, stdout) != 1 || fwrite(data.bytes, data.length, 1, stdout) != 1)
        return BadStream;
    return 0;
}

int main(void) {
    @autoreleasepool {
        uint32_t count = 0;
        uint64_t total = 0;
        if (fread(&count, 4, 1, stdin) != 1 || !count || count > 512) return BadRequest;
        id<MTLDevice> device = MTLCreateSystemDefaultDevice();
        if (!device) return MissingDevice;
        for (unsigned i = 0; i < count; ++i) {
            @autoreleasepool {
                uint32_t sizes[2];
                if (fread(sizes, sizeof(sizes), 1, stdin) != 1 || !sizes[0] || sizes[0] > 65536 ||
                    !sizes[1] || sizes[1] > 4<<20) return BadRequest;
                NSMutableData *meta = [NSMutableData dataWithLength:sizes[0]];
                NSMutableData *src = [NSMutableData dataWithLength:sizes[1]];
                if (fread(meta.mutableBytes, sizes[0], 1, stdin) != 1 ||
                    fread(src.mutableBytes, sizes[1], 1, stdin) != 1) return BadStream;
                int code = compile(device, meta, src, &total);
                if (code) return code;
            }
        }
        return fgetc(stdin) == EOF && !ferror(stdin) && !fflush(stdout) ? 0 : BadStream;
    }
}
