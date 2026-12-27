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

// Archive creation needs a valid layout, even though no draws run here.
// These descriptors are used only by addRenderPipelineFunctions. The
// original layout supplied by the application is used for Vulkan draws.
static MTLVertexFormat inputFormat(MTLDataType type) {
#define formats(T) \
    case MTLDataType##T: return MTLVertexFormat##T; \
    case MTLDataType##T##2: return MTLVertexFormat##T##2; \
    case MTLDataType##T##3: return MTLVertexFormat##T##3; \
    case MTLDataType##T##4: return MTLVertexFormat##T##4;
    switch (type) {
        formats(Float) formats(Half) formats(Int) formats(UInt)
        formats(Short) formats(UShort) formats(Char) formats(UChar)
        default: return MTLVertexFormatInvalid;
    }
#undef formats
}

static BOOL describeVertex(id<MTLFunction> vertex, MTLRenderPipelineDescriptor *pd) {
    if (!vertex.vertexAttributes.count) return YES;
    MTLVertexDescriptor *vd = [MTLVertexDescriptor new];
    NSUInteger bytes = 0;
    for (MTLVertexAttribute *a in vertex.vertexAttributes) {
        if (!a.isActive) continue;
        MTLVertexFormat format = inputFormat(a.attributeType);
        NSUInteger i = a.attributeIndex;
        if (i >= 31 || format == MTLVertexFormatInvalid ||
            vd.attributes[i].format != MTLVertexFormatInvalid) return NO;
        vd.attributes[i].format = format;
        vd.attributes[i].offset = bytes;
        vd.attributes[i].bufferIndex = 30;
        bytes += 16;
    }
    if (bytes) {
        vd.layouts[30].stride = bytes;
        pd.vertexDescriptor = vd;
    }
    return YES;
}

static int render(id<MTLBinaryArchive> archive, NSArray<id<MTLFunction>> *vertices,
                  NSArray<id<MTLFunction>> *fragments) {
    if (!vertices.count) return fragments.count ? RenderPair : 0;
    if (vertices.count > 64 || fragments.count > 64 ||
        vertices.count*fragments.count > 256) return RenderPair;
    NSMutableIndexSet *used = [NSMutableIndexSet indexSet];
    for (id<MTLFunction> fragment in fragments) {
        BOOL linked = NO;
        for (NSUInteger i = 0; i < vertices.count; ++i) {
            MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
            if (!describeVertex(vertices[i], pd)) return VertexInput;
            pd.vertexFunction = vertices[i];
            pd.fragmentFunction = fragment;
            pd.colorAttachments[0].pixelFormat = MTLPixelFormatBGRA8Unorm;
            if ([archive addRenderPipelineFunctionsWithDescriptor:pd error:NULL]) {
                [used addIndex:i];
                linked = YES;
                break;
            }
        }
        if (!linked) return PipelineFailed;
    }
    for (NSUInteger i = 0; i < vertices.count; ++i) {
        if ([used containsIndex:i]) continue;
        MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
        if (!describeVertex(vertices[i], pd)) return VertexInput;
        pd.vertexFunction = vertices[i];
        pd.depthAttachmentPixelFormat = MTLPixelFormatDepth32Float;
        if (![archive addRenderPipelineFunctionsWithDescriptor:pd error:NULL]) {
            pd.depthAttachmentPixelFormat = MTLPixelFormatInvalid;
            pd.rasterizationEnabled = NO;
            if (![archive addRenderPipelineFunctionsWithDescriptor:pd error:NULL]) return PipelineFailed;
        }
    }
    return 0;
}

static NSString *symbolID(NSString *name) {
    NSData *raw = [name dataUsingEncoding:NSUTF8StringEncoding];
    unsigned char hash[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256(raw.bytes, (CC_LONG)raw.length, hash);
    NSMutableString *value = [NSMutableString string];
    for (unsigned i = 0; i < sizeof(hash); ++i) [value appendFormat:@"%02x", hash[i]];
    return value;
}

// A fragment from a separate source must be paired with a captured
// vertex entry. The host later keeps only this library's own functions.
static int renderLinked(id<MTLBinaryArchive> archive, NSArray<id<MTLFunction>> *fragments,
                        NSDictionary *record, NSDictionary *partners) {
    if (!fragments.count || fragments.count > 64) return RenderPair;
    for (id<MTLFunction> fragment in fragments) {
        BOOL linked = NO;
        NSString *key = symbolID(fragment.name);
        for (NSDictionary *pair in record[@"links"]) {
            if (![pair[@"fragmentSha256"] isEqual:key]) continue;
            id<MTLFunction> vertex = partners[pair[@"vertex"]][pair[@"vertexSha256"]];
            if (!vertex) return RenderPair;
            MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
            if (!describeVertex(vertex, pd)) return VertexInput;
            pd.vertexFunction = vertex;
            pd.fragmentFunction = fragment;
            pd.rasterSampleCount = [pair[@"samples"] unsignedIntegerValue];
            pd.depthAttachmentPixelFormat = [pair[@"depth"] unsignedIntegerValue];
            pd.stencilAttachmentPixelFormat = [pair[@"stencil"] unsignedIntegerValue];
            NSArray *colors = pair[@"colors"];
            if (colors.count > 8) return BadRequest;
            for (NSUInteger i = 0; i < colors.count; ++i)
                pd.colorAttachments[i].pixelFormat = [colors[i] unsignedIntegerValue];
            if ([archive addRenderPipelineFunctionsWithDescriptor:pd error:NULL]) {
                linked = YES;
                break;
            }
        }
        if (!linked) return PipelineFailed;
    }
    return 0;
}

static int compile(id<MTLDevice> device, NSData *meta, NSData *src, uint64_t *total,
                   NSMutableDictionary *partners) {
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
    NSMutableArray *vertices = [NSMutableArray array], *fragments = [NSMutableArray array];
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
                [vertices addObject:f];
                names[name] = @0;
                break;
            case MTLFunctionTypeFragment:
                [fragments addObject:f];
                names[name] = @1;
                break;
            default:
                return UnsupportedStage;
        }
    }
    if (record[@"retain"]) {
        NSMutableDictionary *functions = [NSMutableDictionary dictionary];
        for (id<MTLFunction> v in vertices) functions[symbolID(v.name)] = v;
        if (!functions.count) return RenderPair;
        partners[record[@"retain"]] = functions;
    }
    if (record[@"links"] && vertices.count) return RenderPair;
    int result = record[@"links"] ? renderLinked(archive, fragments, record, partners)
                                  : render(archive, vertices, fragments);
    if (result) return result;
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
        NSMutableDictionary *partners = [NSMutableDictionary dictionary];
        for (unsigned i = 0; i < count; ++i) {
            @autoreleasepool {
                uint32_t sizes[2];
                if (fread(sizes, sizeof(sizes), 1, stdin) != 1 || !sizes[0] || sizes[0] > 65536 ||
                    !sizes[1] || sizes[1] > 4<<20) return BadRequest;
                NSMutableData *meta = [NSMutableData dataWithLength:sizes[0]];
                NSMutableData *src = [NSMutableData dataWithLength:sizes[1]];
                if (fread(meta.mutableBytes, sizes[0], 1, stdin) != 1 ||
                    fread(src.mutableBytes, sizes[1], 1, stdin) != 1) return BadStream;
                int code = compile(device, meta, src, &total, partners);
                if (code) return code;
            }
        }
        return fgetc(stdin) == EOF && !ferror(stdin) && !fflush(stdout) ? 0 : BadStream;
    }
}
