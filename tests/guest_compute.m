// A freestanding Objective-C ABI and memory-lifetime test. No Apple SDK is
// needed to cross-link this small ARM64 Mach-O. All work runs in the guest.
typedef unsigned long Size;
typedef struct { Size x, y, z; } Grid;
typedef struct { Grid origin, size; } Region;
typedef struct { Size location, length; } Range;
typedef struct { double width, height; } Dimensions;
typedef void (^Cleanup)(void *, Size);
extern id MTLCreateSystemDefaultDevice(void);
extern SEL sel_registerName(const char *);
extern signed char objc_opt_respondsToSelector(id, SEL);
extern int posix_memalign(void **, Size, Size);
extern void *malloc(Size);
extern Size malloc_size(const void *);
extern void *realloc(void *, Size);
extern int *__error(void);
extern void free(void *);
extern int puts(const char *);
extern double CACurrentMediaTime(void);
typedef void (^DataDestructor)(void);
extern DataDestructor const _dispatch_data_destructor_free;
extern char _dispatch_data_empty;
extern id dispatch_get_global_queue(long, Size);
extern id dispatch_data_create(const void *, Size, id, DataDestructor);
extern id dispatch_data_create_subrange(id, Size, Size);
extern id dispatch_data_create_concat(id, id);
extern id dispatch_data_create_map(id, const void **, Size *);
extern Size dispatch_data_get_size(id);
extern void dispatch_retain(id);
extern void dispatch_release(id);
extern id dispatch_semaphore_create(long);
extern long dispatch_semaphore_wait(id, Size);
extern long dispatch_semaphore_signal(id);
extern Size pthread_self(void);
extern int usleep(unsigned);
extern Size dispatch_time(Size, long);
extern Size dispatch_walltime(const void *, long);
extern char _dispatch_queue_attr_concurrent;
extern id dispatch_queue_create(const char *, const void *);
extern id dispatch_group_create(void);
extern void dispatch_group_enter(id);
extern void dispatch_group_leave(id);
extern long dispatch_group_wait(id, Size);
extern void dispatch_group_async(id, id, void (^)(void));
extern void dispatch_group_notify(id, id, void (^)(void));
extern void dispatch_async(id, void (^)(void));
extern void dispatch_sync(id, void (^)(void));
typedef void (*DispatchFunction)(void *);
extern void dispatch_async_f(id, void *, DispatchFunction);
extern void dispatch_sync_f(id, void *, DispatchFunction);
extern void dispatch_group_async_f(id, id, void *, DispatchFunction);
extern void dispatch_group_notify_f(id, id, void *, DispatchFunction);
extern void dispatch_barrier_async(id, void (^)(void));
extern void dispatch_barrier_sync(id, void (^)(void));
extern void dispatch_barrier_async_f(id, void *, DispatchFunction);
extern void dispatch_barrier_sync_f(id, void *, DispatchFunction);
extern void dispatch_once(Size *, void (^)(void));
extern void dispatch_once_f(Size *, void *, DispatchFunction);
extern void swift_once(Size *, DispatchFunction, void *);
extern void dispatch_apply(Size, id, void (^)(Size));
extern void dispatch_apply_f(Size, id, void *, void (*)(void *, Size));

__attribute__((objc_root_class))
@interface NSString
+ (id)stringWithUTF8String:(const char *)string;
+ (id)stringWithFormat:(id)format, ...;
- (const char *)UTF8String;
- (signed char)isEqualToString:(id)other;
@end

__attribute__((objc_root_class))
@interface NSURL
+ (id)URLWithString:(id)url;
@end
__attribute__((objc_root_class))
@interface NSMutableURLRequest
+ (id)requestWithURL:(id)url;
- (void)setHTTPMethod:(id)method;
- (void)addValue:(id)value forHTTPHeaderField:(id)key;
- (void)setHTTPBody:(id)data;
@end
__attribute__((objc_root_class))
@interface NSURLConnection
+ (id)sendSynchronousRequest:(id)request returningResponse:(id *)response error:(id *)error;
@end
__attribute__((objc_root_class))
@interface NSData
+ (id)dataWithBytes:(const void *)bytes length:(Size)size;
+ (id)dataWithContentsOfURL:(id)url;
- (Size)length;
- (const unsigned char *)bytes;
- (long)code;
- (id)domain;
- (id)localizedDescription;
@end

__attribute__((objc_root_class))
@interface NSFileManager
+ (id)defaultManager;
- (signed char)fileExistsAtPath:(id)path isDirectory:(signed char *)dir;
- (id)contentsAtPath:(id)path;
@end

__attribute__((objc_root_class))
@interface NSBundle
+ (id)mainBundle;
+ (id)bundleWithPath:(id)path;
+ (id)bundleWithURL:(id)url;
- (id)bundlePath;
- (id)bundleURL;
- (id)resourcePath;
- (id)pathForResource:(id)name ofType:(id)extension;
- (id)URLForResource:(id)name withExtension:(id)extension;
@end

__attribute__((objc_root_class))
@interface NSProcessInfo
+ (id)processInfo;
- (id)arguments;
- (id)environment;
- (id)objectForKey:(id)key;
- (int)processIdentifier;
@end

__attribute__((objc_root_class))
@interface MTLFunctionConstantValues
+ (id)new;
- (void)setConstantValue:(const void *)value type:(Size)type withName:(id)name;
- (void)setConstantValues:(const void *)values type:(Size)type withRange:(Range)range;
- (void)reset;
@end

__attribute__((objc_root_class))
@interface MTLFunctionDescriptor
+ (id)new;
+ (id)functionDescriptor;
- (void)setName:(id)name;
- (void)setSpecializedName:(id)name;
- (void)setConstantValues:(id)values;
- (void)setOptions:(Size)options;
- (Size)options;
- (id)specializedName;
- (id)constantValues;
@end

__attribute__((objc_root_class))
@interface NSNumber
+ (id)numberWithInt:(int)value;
+ (id)numberWithDouble:(double)value;
@end

__attribute__((objc_root_class))
@interface NSDictionary
+ (id)dictionaryWithObjects:(const id *)objects forKeys:(const id *)keys count:(Size)count;
@end

__attribute__((objc_root_class))
@interface MTLCompileOptions
+ (id)new;
- (void)setFastMathEnabled:(signed char)on;
- (void)setPreprocessorMacros:(id)macros;
- (id)preprocessorMacros;
@end

__attribute__((objc_root_class))
@interface MTLComputePipelineDescriptor
+ (id)new;
- (void)setComputeFunction:(id)fn;
- (void)setMaxTotalThreadsPerThreadgroup:(Size)n;
- (void)setThreadGroupSizeIsMultipleOfThreadExecutionWidth:(signed char)b;
- (void)setRequiredThreadsPerThreadgroup:(Grid)size;
- (Grid)requiredThreadsPerThreadgroup;
- (Size)maxTotalThreadsPerThreadgroup;
- (Size)staticThreadgroupMemoryLength;
- (Size)threadExecutionWidth;
- (void)setSupportIndirectCommandBuffers:(signed char)enabled;
@end

__attribute__((objc_root_class))
@interface CAMetalLayer
+ (id)layer;
- (void)setDrawableSize:(Dimensions)size;
- (Dimensions)drawableSize;
- (void)setDevice:(id)device;
- (void)setFramebufferOnly:(signed char)value;
- (id)nextDrawable;
- (Size)pixelFormat;
@end

#include "raster_shared.h"
#include "reflection_shared.h"
#include "multisample_shared.h"
typedef struct { double x, y, w, h, znear, zfar; } RasterViewport;
typedef struct { Size x, y, width, height; } RasterScissor;

__attribute__((objc_root_class))
@interface MTLStencilDescriptor
+ (id)new;
- (void)setStencilCompareFunction:(Size)compare;
- (void)setDepthStencilPassOperation:(Size)op;
- (void)setWriteMask:(unsigned)mask;
- (void)setReadMask:(unsigned)mask;
- (unsigned)readMask;
@end

__attribute__((objc_root_class))
@interface MTLDepthStencilDescriptor
+ (id)new;
- (void)setDepthWriteEnabled:(signed char)enabled;
- (void)setDepthCompareFunction:(Size)func;
- (void)setFrontFaceStencil:(id)descriptor;
- (void)setBackFaceStencil:(id)descriptor;
- (id)frontFaceStencil;
- (id)backFaceStencil;
- (id)newDepthStencilStateWithDescriptor:(id)descriptor;
- (id)depthAttachment;
- (id)stencilAttachment;
- (void)setDepthAttachmentPixelFormat:(Size)format;
- (void)setStencilAttachmentPixelFormat:(Size)format;
- (void)setClearStencil:(unsigned)stencil;
- (void)setClearDepth:(double)depth;
- (void)setDepthResolveFilter:(Size)mode;
- (Size)depthResolveFilter;
- (void)setStencilResolveFilter:(Size)mode;
- (Size)stencilResolveFilter;
- (void)setBlendingEnabled:(signed char)enabled;
- (void)setSourceRGBBlendFactor:(Size)factor;
- (void)setSourceAlphaBlendFactor:(Size)factor;
- (void)setDepthStencilState:(id)state;
- (void)setFrontFacingWinding:(Size)winding;
- (void)setDepthClipMode:(Size)mode;
- (void)setTriangleFillMode:(Size)mode;
- (void)setViewport:(RasterViewport)vp;
- (void)setScissorRect:(RasterScissor)scissor;
- (void)setBlendColorRed:(float)r green:(float)g blue:(float)b alpha:(float)a;
- (void)setStencilReferenceValue:(unsigned)value;
- (void)setStencilFrontReferenceValue:(unsigned)front backReferenceValue:(unsigned)back;
- (void)memoryBarrierWithScope:(Size)scope afterStages:(Size)after beforeStages:(Size)before;
- (void)memoryBarrierWithResources:(const id *)resources count:(Size)count
                      afterStages:(Size)after beforeStages:(Size)before;
@end

__attribute__((objc_root_class))
@interface MTLRenderPassDescriptor
+ (id)renderPassDescriptor;
- (id)objectAtIndexedSubscript:(Size)index;
@end

__attribute__((objc_root_class))
@interface MTLVertexDescriptor
+ (id)vertexDescriptor;
- (id)attributes;
- (id)layouts;
- (void)setFormat:(Size)format;
- (void)setBufferIndex:(Size)index;
- (void)setStride:(Size)stride;
@end

__attribute__((objc_root_class))
@interface MTLRenderPipelineDescriptor
+ (id)new;
- (void)setVertexDescriptor:(id)descriptor;
- (void)setVertexFunction:(id)fn;
- (void)setVertexBytes:(const void *)bytes length:(Size)length atIndex:(Size)index;
- (void)setFragmentBytes:(const void *)bytes length:(Size)length atIndex:(Size)index;
- (void)setFragmentFunction:(id)fn;
- (id)colorAttachments;
- (void)setPixelFormat:(Size)format;
- (id)newRenderPipelineStateWithDescriptor:(id)descriptor error:(id *)error;
- (void)setTexture:(id)texture;
- (id)texture;
- (void)setLoadAction:(Size)action;
- (void)setStoreAction:(Size)action;
- (signed char)supportsTextureSampleCount:(Size)n;
- (void)setSampleCount:(Size)n;
- (void)setRasterSampleCount:(Size)n;
- (Size)rasterSampleCount;
- (void)setResolveTexture:(id)texture;
- (id)resolveTexture;
- (void)setResolveLevel:(Size)n;
- (Size)resolveLevel;
- (void)setResolveSlice:(Size)n;
- (Size)resolveSlice;
- (void)setResolveDepthPlane:(Size)n;
- (Size)resolveDepthPlane;
- (id)renderCommandEncoderWithDescriptor:(id)pass;
- (void)setRenderPipelineState:(id)pipeline;
- (void)drawPrimitives:(Size)primitive vertexStart:(Size)start vertexCount:(Size)count;
- (void)presentDrawable:(id)drawable;
@end

__attribute__((objc_root_class))
@interface MTLComputePassDescriptor
+ (id)alloc;
+ (id)computePassDescriptor;
+ (signed char)respondsToSelector:(SEL)selector;
- (id)init;
- (void)setDispatchType:(Size)mode;
- (Size)dispatchType;
@end

__attribute__((objc_root_class))
@interface MTLCommandBufferDescriptor
+ (id)new;
- (void)setRetainedReferences:(signed char)retain;
- (void)setErrorOptions:(Size)options;
- (Size)errorOptions;
@end

__attribute__((objc_root_class))
@interface MTLIndirectCommandBufferDescriptor
+ (id)new;
- (void)setCommandTypes:(Size)mask;
- (void)setInheritBuffers:(signed char)inherit;
- (void)setInheritPipelineState:(signed char)inherit;
- (void)setMaxKernelBufferBindCount:(Size)n;
@end

__attribute__((objc_root_class))
@interface MTLTextureDescriptor
+ (signed char)respondsToSelector:(SEL)selector;
+ (id)new;
+ (id)textureCubeDescriptorWithPixelFormat:(Size)pixel size:(Size)width mipmapped:(signed char)mip;
- (id)copy;
- (Size)width;
- (Size)height;
- (Size)textureType;
- (Size)arrayLength;
- (Size)depth;
- (Size)sampleCount;
- (Size)mipmapLevelCount;
- (signed char)allowGPUOptimizedContents;
+ (id)texture2DDescriptorWithPixelFormat:(Size)pixel width:(Size)w height:(Size)h mipmapped:(signed char)mip;
- (void)setResourceOptions:(Size)options;
- (void)setStorageMode:(Size)mode;
- (void)setTextureType:(Size)type;
- (void)setArrayLength:(Size)n;
- (void)setUsage:(Size)usage;
@end

__attribute__((objc_root_class))
@interface MTLSharedEventListener
+ (id)new;
+ (id)alloc;
- (id)initWithDispatchQueue:(id)queue;
- (id)dispatchQueue;
@end

__attribute__((objc_root_class))
@interface MetalObjects
- (signed char)respondsToSelector:(SEL)selector;
- (signed char)supportsRaytracing;
- (id)newDefaultLibrary;
- (id)newDefaultLibraryWithBundle:(id)bundle error:(id *)error;
- (id)newLibraryWithFile:(id)path error:(id *)error;
- (id)newLibraryWithURL:(id)url error:(id *)error;
- (id)newLibraryWithData:(id)data error:(id *)error;
- (id)functionNames;
- (id)newLibraryWithSource:(id)source options:(id)opts error:(id *)error;
- (id)newFunctionWithName:(id)name;
- (id)newFunctionWithName:(id)name constantValues:(id)values error:(id *)error;
- (id)newFunctionWithDescriptor:(id)desc error:(id *)error;
- (void)newLibraryWithSource:(id)source options:(id)opts completionHandler:(void (^)(id,id))block;
- (void)newFunctionWithName:(id)name constantValues:(id)values completionHandler:(void (^)(id,id))block;
- (void)newFunctionWithDescriptor:(id)desc completionHandler:(void (^)(id,id))block;
- (void)newComputePipelineStateWithFunction:(id)fn completionHandler:(void (^)(id,id))block;
- (void)newComputePipelineStateWithFunction:(id)fn options:(Size)flags
                          completionHandler:(void (^)(id,id,id))block;
- (void)newComputePipelineStateWithDescriptor:(id)desc options:(Size)flags
                            completionHandler:(void (^)(id,id,id))block;
- (void)newRenderPipelineStateWithDescriptor:(id)desc completionHandler:(void (^)(id,id))block;
- (id)name;
- (id)functionConstantsDictionary;
- (Size)functionType;
- (id)bindings;
- (id)newRenderPipelineStateWithDescriptor:(id)desc options:(Size)flags
                                reflection:(id *)reflection error:(id *)error;
- (void)newRenderPipelineStateWithDescriptor:(id)desc options:(Size)flags
                           completionHandler:(void (^)(id,id,id))block;
- (id)vertexBindings;
- (id)fragmentBindings;
- (id)vertexArguments;
- (id)fragmentArguments;
- (Size)type;
- (Size)bufferDataSize;
- (Size)bufferAlignment;
- (Size)bufferDataType;
- (Size)textureDataType;
- (signed char)isUsed;
- (signed char)isActive;
- (signed char)isArgument;
- (Size)count;
- (id)objectAtIndex:(Size)index;
- (Size)index;
- (Size)access;
- (id)newComputePipelineStateWithDescriptor:(id)desc options:(Size)flags
                                 reflection:(id *)reflection error:(id *)error;
- (id)newComputePipelineStateWithFunction:(id)fn options:(Size)flags
                               reflection:(id *)reflection error:(id *)error;
- (id)newCommandQueue;
- (id)newCommandQueueWithMaxCommandBufferCount:(Size)limit;
- (id)commandBufferWithDescriptor:(id)descriptor;
- (id)commandBufferWithUnretainedReferences;
- (id)newEvent;
- (id)newSharedEvent;
- (Size)signaledValue;
- (void)setSignaledValue:(Size)value;
- (signed char)waitUntilSignaledValue:(Size)value timeoutMS:(Size)timeout;
- (void)notifyListener:(id)listener atValue:(Size)value block:(void (^)(id, Size))block;
- (id)newFence;
- (void)waitForFence:(id)fence;
- (void)updateFence:(id)fence;
- (void)waitForFence:(id)fence beforeStages:(Size)stages;
- (id)device;
- (void)encodeSignalEvent:(id)event value:(Size)value;
- (void)encodeWaitForEvent:(id)event value:(Size)value;
- (id)newBufferWithBytesNoCopy:(void *)p length:(Size)n options:(Size)opts deallocator:(Cleanup)cleanup;
- (void *)contents;
- (Size)storageMode;
- (Size)resourceOptions;
- (Size)cpuCacheMode;
- (Size)minimumLinearTextureAlignmentForPixelFormat:(Size)pixel;
- (id)newTextureWithDescriptor:(id)descriptor;
- (id)newTextureViewWithPixelFormat:(Size)pixel textureType:(Size)kind levels:(Range)levels slices:(Range)slices;
- (id)newTextureWithDescriptor:(id)desc offset:(Size)offset bytesPerRow:(Size)pitch;
- (id)buffer;
- (Size)bufferOffset;
- (Size)bufferBytesPerRow;
- (void)replaceRegion:(Region)region mipmapLevel:(Size)level slice:(Size)slice withBytes:(const void *)bytes
          bytesPerRow:(Size)pitch bytesPerImage:(Size)image;
- (void)getBytes:(void *)bytes bytesPerRow:(Size)pitch bytesPerImage:(Size)image
      fromRegion:(Region)region mipmapLevel:(Size)level slice:(Size)slice;
- (void)setTexture:(id)texture atIndex:(Size)index;
- (void)setTextures:(const id *)textures withRange:(Range)range;
- (id)newComputePipelineStateWithFunction:(id)fn error:(id *)error;
- (void)didModifyRange:(Range)range;
- (id)commandBuffer;
- (id)commandQueue;
- (signed char)retainedReferences;
- (Size)retainCount;
- (void)setLabel:(id)name;
- (id)label;
- (void)pushDebugGroup:(id)name;
- (void)popDebugGroup;
- (void)insertDebugSignpost:(id)name;
- (id)computeCommandEncoder;
- (id)computeCommandEncoderWithDescriptor:(id)pass;
- (id)computeCommandEncoderWithDispatchType:(Size)mode;
- (void)memoryBarrierWithScope:(Size)scope;
- (void)memoryBarrierWithResources:(const id *)resources count:(Size)count;
- (void)setBytes:(const void *)bytes length:(Size)length atIndex:(Size)index;
- (id)blitCommandEncoder;
- (void)setComputePipelineState:(id)p;
- (signed char)supportIndirectCommandBuffers;
- (id)newBufferWithLength:(Size)n options:(Size)opts;
- (id)newIndirectCommandBufferWithDescriptor:(id)desc maxCommandCount:(Size)count options:(Size)opts;
- (id)indirectComputeCommandAtIndex:(Size)index;
- (void)resetWithRange:(Range)range;
- (void)setKernelBuffer:(id)buffer offset:(Size)offset atIndex:(Size)index;
- (void)concurrentDispatchThreadgroups:(Grid)groups threadsPerThreadgroup:(Grid)threads;
- (void)concurrentDispatchThreads:(Grid)grid threadsPerThreadgroup:(Grid)threads;
- (void)setBarrier;
- (void)useResource:(id)resource usage:(Size)usage;
- (void)useResources:(const id *)resources count:(Size)n usage:(Size)usage;
- (void)executeCommandsInBuffer:(id)buffer withRange:(Range)range;
- (void)setBuffer:(id)b offset:(Size)n atIndex:(Size)slot;
- (void)setBuffers:(const id *)buffers offsets:(const Size *)offsets withRange:(Range)range;
- (void)dispatchThreadgroups:(Grid)groups threadsPerThreadgroup:(Grid)threads;
- (void)dispatchThreads:(Grid)grid threadsPerThreadgroup:(Grid)threads;
- (void)setThreadgroupMemoryLength:(Size)length atIndex:(Size)index;
- (void)synchronizeResource:(id)resource;
- (void)fillBuffer:(id)buffer range:(Range)range value:(unsigned char)value;
- (void)synchronizeTexture:(id)texture slice:(Size)slice level:(Size)level;
- (void)copyFromTexture:(id)src toTexture:(id)dst;
- (void)copyFromTexture:(id)src sourceSlice:(Size)sourceSlice sourceLevel:(Size)sourceLevel
              toTexture:(id)dst destinationSlice:(Size)dstSlice destinationLevel:(Size)dstLevel
             sliceCount:(Size)slices levelCount:(Size)levels;
- (void)copyFromTexture:(id)src sourceSlice:(Size)sourceSlice sourceLevel:(Size)sourceLevel
           sourceOrigin:(Grid)origin sourceSize:(Grid)size toBuffer:(id)buffer destinationOffset:(Size)offset
 destinationBytesPerRow:(Size)pitch destinationBytesPerImage:(Size)image options:(Size)options;
- (void)copyFromBuffer:(id)buffer sourceOffset:(Size)offset sourceBytesPerRow:(Size)pitch
   sourceBytesPerImage:(Size)image sourceSize:(Grid)size toTexture:(id)texture
      destinationSlice:(Size)slice destinationLevel:(Size)level destinationOrigin:(Grid)origin options:(Size)options;
- (void)copyFromBuffer:(id)buffer sourceOffset:(Size)offset sourceBytesPerRow:(Size)pitch
   sourceBytesPerImage:(Size)image sourceSize:(Grid)size toTexture:(id)texture
      destinationSlice:(Size)slice destinationLevel:(Size)level destinationOrigin:(Grid)origin;
- (void)endEncoding;
- (void)addCompletedHandler:(void (^)(id))handler;
- (void)addScheduledHandler:(void (^)(id))handler;
- (Size)status;
- (double)kernelStartTime;
- (double)kernelEndTime;
- (double)GPUStartTime;
- (double)GPUEndTime;
- (void)commit;
- (void)waitUntilScheduled;
- (void)waitUntilCompleted;
- (id)retain;
- (void)release;
@end

static id str(const char *s) { return [NSString stringWithUTF8String:s]; }
static unsigned callbacks, completions;

static int timed(id cmd, double before) {
    double now = CACurrentMediaTime();
    return [cmd kernelStartTime] >= before && [cmd kernelEndTime] >= [cmd kernelStartTime]
        && [cmd kernelEndTime] <= now && [cmd GPUStartTime] > 0
        && [cmd GPUEndTime] >= [cmd GPUStartTime] && [cmd GPUEndTime] <= now;
}

#include "concurrent_shared.h"

static int concurrent_compute(id dev) {
    if (![MTLComputePassDescriptor respondsToSelector:@selector(computePassDescriptor)]) return 161;
    id pass = [MTLComputePassDescriptor computePassDescriptor];
    id other = [[MTLComputePassDescriptor alloc] init];
    if (!pass || !other || [pass dispatchType] || [other dispatchType] ||
        ![pass respondsToSelector:@selector(setDispatchType:)]) return 162;
    [other release];
    id lib = [dev newLibraryWithSource:str(concurrentSource) options:0 error:0];
    id generate = [lib newFunctionWithName:str("generate_values")];
    id join = [lib newFunctionWithName:str("join_values")];
    id genPSO = [dev newComputePipelineStateWithFunction:generate error:0];
    id joinPSO = [dev newComputePipelineStateWithFunction:join error:0];
    if (!genPSO || !joinPSO) return 163;
    id buffers[] = {[dev newBufferWithLength:1024 options:32], [dev newBufferWithLength:1024 options:32]};
    id out = [dev newBufferWithLength:3072 options:16];
    id queue = [dev newCommandQueue];
    id cmd = [queue commandBuffer];
    if (![cmd respondsToSelector:@selector(computeCommandEncoderWithDispatchType:)] ||
        ![cmd respondsToSelector:@selector(computeCommandEncoderWithDescriptor:)]) return 164;
    [pass setDispatchType:1];
    for (unsigned k = 0; k < 3; ++k) {
        id enc = k == 0 ? [cmd computeCommandEncoder] :
                 k == 1 ? [cmd computeCommandEncoderWithDispatchType:1] :
                          [cmd computeCommandEncoderWithDescriptor:pass];
        if (k == 2) [pass setDispatchType:0];
        if (![enc respondsToSelector:@selector(dispatchType)] || [enc dispatchType] != (k > 0)) return 165;
        [enc setComputePipelineState:genPSO];
        for (unsigned j = 0; j < 2; ++j) {
            unsigned seed = 2 * k + 1 + j;
            [enc setBuffer:buffers[j] offset:0 atIndex:0];
            [enc setBytes:&seed length:sizeof(seed) atIndex:1];
            [enc dispatchThreads:(Grid){256,1,1} threadsPerThreadgroup:(Grid){32,1,1}];
        }
        if (k == 1) [enc memoryBarrierWithScope:1];
        if (k == 2) [enc memoryBarrierWithResources:buffers count:2];
        [enc setComputePipelineState:joinPSO];
        [enc setBuffer:buffers[0] offset:0 atIndex:0];
        [enc setBuffer:buffers[1] offset:0 atIndex:1];
        [enc setBuffer:out offset:1024*k atIndex:2];
        [enc dispatchThreadgroups:(Grid){8,1,1} threadsPerThreadgroup:(Grid){32,1,1}];
        [enc endEncoding];
        if ([enc dispatchType] != (k > 0)) return 166;
    }
    id blit = [cmd blitCommandEncoder];
    [blit synchronizeResource:out];
    [blit endEncoding];
    [cmd commit];
    [cmd waitUntilCompleted];
    if ([cmd status] != 4) return 167;
    int code = concurrentCheck([out contents]);
    [buffers[0] release]; [buffers[1] release]; [out release]; [queue release];
    [genPSO release]; [joinPSO release]; [generate release]; [join release]; [lib release];
    return code;
}

static int macros(id dev) {
    id source = str("#include <metal_stdlib>\nusing namespace metal;\n"
                    "kernel void generated(device uint *out [[buffer(0)]], uint i [[thread_position_in_grid]]) "
                    "{ out[i] = uint(int(i) * SCALE + BIAS + int(GAIN * 2.0f)); }\n");
    id opts = [MTLCompileOptions new];
    id queue = [dev newCommandQueue];
    if ([opts preprocessorMacros]) return 91;
    for (unsigned index = 0; index < 3; ++index) {
        // Reuse the source after the old dictionary has left its pool.
        int bias = index == 1 ? -3 : 4;
        @autoreleasepool {
            id keys[] = {str("BIAS"), str("SCALE"), str("GAIN")};
            id values[] = {[NSNumber numberWithInt:bias], str("(2 + 1)"), [NSNumber numberWithDouble:2.5]};
            [opts setPreprocessorMacros:[NSDictionary dictionaryWithObjects:values forKeys:keys count:3]];
        }
        if (!([opts preprocessorMacros] && [[opts preprocessorMacros] count] == 3)) return 92;
        id lib = [dev newLibraryWithSource:source options:opts error:0];
        if (!lib) return 93;
        id fn = [lib newFunctionWithName:str("generated")];
        id pso = [dev newComputePipelineStateWithFunction:fn error:0];
        if (!pso) return 94;
        id out = [dev newBufferWithLength:1024 options:16];
        id cmd = [queue commandBuffer];
        id enc = [cmd computeCommandEncoder];
        [enc setComputePipelineState:pso];
        [enc setBuffer:out offset:0 atIndex:0];
        [enc dispatchThreads:(Grid){256,1,1} threadsPerThreadgroup:(Grid){32,1,1}];
        [enc endEncoding];
        id blit = [cmd blitCommandEncoder];
        [blit synchronizeResource:out];
        [blit endEncoding];
        [cmd commit]; [cmd waitUntilCompleted];
        const unsigned *data = [out contents];
        for (unsigned i = 0; i < 256; ++i)
            if (data[i] != i * 3 + bias + 5) return 95;
        [out release]; [pso release]; [fn release]; [lib release];
    }
    [opts setPreprocessorMacros:0];
    if ([opts preprocessorMacros]) return 96;
    [opts release]; [queue release];
    return 0;
}

static int reuse_pipelines(id dev, id lib) {
    // The function and input table are destroyed before encoding. Reuse A,
    // replace B with C at capacity two, then re-create B after its eviction.
    const unsigned values[] = {17, 91, 17, 6, 91};
    id queue = [dev newCommandQueue];
    for (unsigned pass = 0; pass < 5; ++pass) {
        @autoreleasepool {
            id constants = [MTLFunctionConstantValues new];
            unsigned k = values[pass];
            [constants setConstantValue:&k type:33 withName:str("k")];
            id fn = [lib newFunctionWithName:str("adjust") constantValues:constants error:0];
            k = 0;
            [constants setConstantValue:&k type:33 withName:str("k")];
            [constants release];
            if (!fn) return 129;
            id state = [dev newComputePipelineStateWithFunction:fn error:0];
            [fn release];
            if (!state || [state label]) return 130;
            [state setLabel:str("one guest object")];
            id out = [dev newBufferWithLength:256 options:16];
            unsigned *data = [out contents];
            for (unsigned i = 0; i < 64; ++i) data[i] = i;
            [out didModifyRange:(Range){0,256}];
            id cmd = [queue commandBuffer];
            id enc = [cmd computeCommandEncoder];
            [enc setComputePipelineState:state];
            [state release];
            [enc setBuffer:out offset:0 atIndex:0];
            [enc dispatchThreads:(Grid){64,1,1} threadsPerThreadgroup:(Grid){32,1,1}];
            [enc endEncoding];
            id blit = [cmd blitCommandEncoder];
            [blit synchronizeResource:out];
            [blit endEncoding];
            [cmd commit];
            [cmd waitUntilCompleted];
            for (unsigned i = 0; i < 64; ++i)
                if (data[i] != 3*i + values[pass]) return 131;
            [out release];
        }
    }
    [queue release];
    [lib release];
    return 0;
}

static id scale_source(void) {
    return str(
        "#include <metal_stdlib>\nusing namespace metal;\n"
        "constant uint gain [[function_constant(2)]];\n"
        "constant uint additive [[function_constant(3)]];\n"
        "kernel void scale(device uint *out [[buffer(0)]], uint i [[thread_position_in_grid]]) { "
        "out[i] = gain * i + additive; }\n");
}

static int check_scale(id dev, id pso);

// Fill every callback worker with a blocking global block. Remaining
// requests must queue, then reuse the same stacks as workers finish.
static id gate, drained;
static unsigned completed_jobs, failed_jobs;
static int queued_errors(id lib, id desc) {
    gate = dispatch_semaphore_create(0);
    drained = dispatch_semaphore_create(0);
    for (unsigned i = 0; i < 12; ++i)
        [lib newFunctionWithDescriptor:desc completionHandler:^(id fn, id error) {
            if (dispatch_semaphore_wait(gate, ~0ul) || fn || [error code] != 5) ++failed_jobs;
            ++completed_jobs;
            dispatch_semaphore_signal(drained);
        }];
    if (completed_jobs || !dispatch_semaphore_wait(drained, 0)) return 152;
    for (unsigned i = 0; i < 12; ++i) dispatch_semaphore_signal(gate);
    for (unsigned i = 0; i < 12; ++i)
        if (dispatch_semaphore_wait(drained, ~0ul)) return 153;
    dispatch_release(gate); dispatch_release(drained);
    return completed_jobs == 12 && !failed_jobs ? 0 : 154;
}

static int check_colors(id drawable, Size format) {
    id target = [drawable texture];
    if (!target || [target pixelFormat] != format) return 225;
    unsigned char bytes[16 * 8 * 4];
    [target getBytes:bytes bytesPerRow:64 bytesPerImage:sizeof bytes
            fromRegion:(Region){{0,0,0},{16,8,1}} mipmapLevel:0 slice:0];
    // BGRA storage of linear RGBA (0.25, 0.5, 0.75, 0.4). Alpha is linear
    // in both formats. Permit a one-code rounding difference per channel.
    const int linear[] = {191,128,64,102}, srgb[] = {225,188,137,102};
    for (Size i = 0; i < sizeof bytes; ++i) {
        int diff = bytes[i] - (format == 80 ? linear : srgb)[i % 4];
        if (diff < -1 || diff > 1) return format == 80 ? 226 : 227;
    }
    return 0;
}

static int drawable_colors(id dev) {
    id old = 0;
    Size before = [dev retainCount];
    @autoreleasepool {
        id layer = [CAMetalLayer layer];
        if (!layer || [layer pixelFormat] != 80 || [layer nextDrawable]) return 228;
        if (![layer respondsToSelector:@selector(nextDrawable)] ||
            ![layer respondsToSelector:@selector(setPixelFormat:)]) return 235;
        [layer setDevice:dev];
        [layer setFramebufferOnly:0];
        [layer setDrawableSize:(Dimensions){16,8}];
        Dimensions size = [layer drawableSize];
        if (size.width != 16 || size.height != 8) return 229;
        id lib = [dev newLibraryWithSource:str(
            "#include <metal_stdlib>\nusing namespace metal;\n"
            "vertex float4 pos(uint i [[vertex_id]]) {\n"
            "  return float4(i==1?3.f:-1.f, i==2?3.f:-1.f, 0.5f, 1.f); }\n"
            "fragment float4 color() { return float4(0.25f, 0.5f, 0.75f, 0.4f); }\n")
            options:0 error:0];
        if (!lib) return 230;
        id vertex = [lib newFunctionWithName:str("pos")];
        id fragment = [lib newFunctionWithName:str("color")];
        id queue = [dev newCommandQueue];
        for (Size format = 80; format <= 81; ++format) @autoreleasepool {
            [layer setPixelFormat:format];
            id drawable = [layer nextDrawable];
            if (!drawable || [layer pixelFormat] != format || old == drawable) return 231;
            id desc = [MTLRenderPipelineDescriptor new];
            [desc setVertexFunction:vertex]; [desc setFragmentFunction:fragment];
            [[[desc colorAttachments] objectAtIndex:0] setPixelFormat:format];
            id pipeline = [dev newRenderPipelineStateWithDescriptor:desc error:0];
            [desc release];
            if (!pipeline) return 232;
            id pass = [MTLRenderPassDescriptor renderPassDescriptor];
            if (![pass respondsToSelector:@selector(colorAttachments)] ||
                ![drawable respondsToSelector:@selector(texture)]) return 236;
            id attachment = [[pass colorAttachments] objectAtIndexedSubscript:0];
            if (![attachment respondsToSelector:@selector(setTexture:)]) return 237;
            [attachment setTexture:[drawable texture]];
            [attachment setLoadAction:2]; [attachment setStoreAction:1];
            id cmd = [queue commandBuffer];
            id enc = [cmd renderCommandEncoderWithDescriptor:pass];
            [enc setRenderPipelineState:pipeline];
            [enc drawPrimitives:3 vertexStart:0 vertexCount:3];
            [enc endEncoding];
            [pipeline release];
            [cmd presentDrawable:drawable];
            [cmd commit];
            [cmd waitUntilCompleted];
            int result = check_colors(drawable, format);
            if (result) return result;
            if (format == 80) old = [drawable retain];
        }
        [layer setDrawableSize:(Dimensions){0,0}];
        if ([layer nextDrawable]) return 233;
        [queue release]; [vertex release]; [fragment release]; [lib release];
    }
    int result = check_colors(old, 80);
    [old release];
    if ([dev retainCount] != before) return 234;
    return result;
}

static int depth_samples(id dev) {
    id td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:260 width:msWidth
                              height:msWidth mipmapped:0];
    [td setStorageMode:2]; [td setUsage:4]; [td setTextureType:4]; [td setSampleCount:4];
    id src = [dev newTextureWithDescriptor:td];
    [td setTextureType:2]; [td setSampleCount:1];
    id dst = [dev newTextureWithDescriptor:td];
    id queue = [dev newCommandQueue], cmd = [queue commandBuffer];
    id pass = [MTLRenderPassDescriptor renderPassDescriptor];
    id z = [pass depthAttachment], s = [pass stencilAttachment];
    [z setTexture:src]; [z setResolveTexture:dst]; [z setLoadAction:2]; [z setStoreAction:2];
    [s setTexture:src]; [s setResolveTexture:dst]; [s setLoadAction:2]; [s setStoreAction:2];
    [z setClearDepth:.375]; [s setClearStencil:0x53];
    [z setDepthResolveFilter:0]; [s setStencilResolveFilter:0];
    if ([z depthResolveFilter] || [s stencilResolveFilter]) return 198;
    [[cmd renderCommandEncoderWithDescriptor:pass] endEncoding];
    id buf = [dev newBufferWithLength:msBytes*3 options:0];
    unsigned char *bytes = [buf contents];
    for (unsigned i = 0; i < msPixels; ++i)
        bytes[2*msBytes + i] = (unsigned char)(i*13+7);
    id blit = [cmd blitCommandEncoder];
    for (unsigned i = 0; i < 3; ++i) {
        if (i == 1)
            [blit copyFromBuffer:buf sourceOffset:msBytes*2 sourceBytesPerRow:msWidth
                   sourceBytesPerImage:0 sourceSize:(Grid){msWidth,msWidth,1} toTexture:dst
                   destinationSlice:0 destinationLevel:0 destinationOrigin:(Grid){0,0,0} options:2];
        [blit copyFromTexture:dst sourceSlice:0 sourceLevel:0 sourceOrigin:(Grid){0,0,0}
              sourceSize:(Grid){msWidth,msWidth,1} toBuffer:buf
              destinationOffset:i == 2 ? 0 : msBytes+i*msPixels
              destinationBytesPerRow:i == 2 ? msWidth*4 : msWidth destinationBytesPerImage:0
              options:i == 2 ? 1 : 2];
    }
    [blit endEncoding];
    [src release]; [dst release];
    [cmd commit]; [cmd waitUntilCompleted];
    if ([cmd status] != 4) return 199;
    for (unsigned i = 0; i < msPixels; ++i)
        if (((float *)bytes)[i] != .375f || bytes[msBytes+i] != 0x53 ||
            bytes[msBytes+msPixels+i] != (unsigned char)(i*13+7)) return 200;
    [buf release]; [queue release];
    return 0;
}

static int multisample(id dev) {
    Size before = [dev retainCount];
    @autoreleasepool {
        if (![dev respondsToSelector:@selector(supportsTextureSampleCount:)] ||
            ![dev supportsTextureSampleCount:1] || ![dev supportsTextureSampleCount:4] ||
            [dev supportsTextureSampleCount:3] || [dev supportsTextureSampleCount:0x100000004ul]) return 185;
        id lib = [dev newLibraryWithSource:str(msSource) options:0 error:0];
        id vs = [lib newFunctionWithName:str("ms_pos")], fs = [lib newFunctionWithName:str("ms_white")];
        id pd = [MTLRenderPipelineDescriptor new];
        [pd setVertexFunction:vs]; [pd setFragmentFunction:fs];
        [[[pd colorAttachments] objectAtIndexedSubscript:0] setPixelFormat:70];
        [pd setSampleCount:2];
        if ([pd rasterSampleCount] != 2) return 186;
        [pd setRasterSampleCount:4];
        if ([pd sampleCount] != 4) return 187;
        id pipeline = [dev newRenderPipelineStateWithDescriptor:pd error:0];
        [pd release]; [vs release]; [fs release]; [lib release];
        if (!pipeline) return 188;
        id td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:70 width:msWidth
                                  height:msWidth mipmapped:0];
        [td setStorageMode:2]; [td setUsage:4]; [td setTextureType:4]; [td setSampleCount:4];
        id src = [dev newTextureWithDescriptor:td];
        td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:70 width:2*msWidth
                                height:2*msWidth mipmapped:1];
        [td setStorageMode:2]; [td setUsage:4]; [td setTextureType:3]; [td setArrayLength:2];
        id dst = [dev newTextureWithDescriptor:td];
        if ([src sampleCount] != 4 || [src textureType] != 4 || [dst sampleCount] != 1) return 189;
        id result = [dev newBufferWithLength:2*msBytes options:0];
        id queue = [dev newCommandQueue], cmd = [queue commandBuffer];
        id pass = [MTLRenderPassDescriptor renderPassDescriptor];
        id out = [[pass colorAttachments] objectAtIndexedSubscript:0];
        if (![out respondsToSelector:@selector(setResolveTexture:)] || [out resolveTexture]) return 190;
        [out setResolveTexture:dst]; [out setTexture:src];
        [out setLoadAction:2]; [out setStoreAction:3];
        [out setResolveLevel:1]; [out setResolveSlice:1]; [out setResolveDepthPlane:0];
        if ([out resolveTexture] != dst || [out texture] != src || [out resolveLevel] != 1 ||
            [out resolveSlice] != 1 || [out resolveDepthPlane]) return 191;
        id enc = [cmd renderCommandEncoderWithDescriptor:pass];
        [enc setRenderPipelineState:pipeline];
        [enc drawPrimitives:3 vertexStart:0 vertexCount:3];
        [enc endEncoding]; [pipeline release];
        [out setLoadAction:1]; [out setStoreAction:2]; [out setResolveSlice:0];
        [[cmd renderCommandEncoderWithDescriptor:pass] endEncoding];
        id blit = [cmd blitCommandEncoder];
        for (unsigned i = 0; i < 2; ++i)
            [blit copyFromTexture:dst sourceSlice:1-i sourceLevel:1 sourceOrigin:(Grid){0,0,0}
                  sourceSize:(Grid){msWidth,msWidth,1} toBuffer:result destinationOffset:i*msBytes
                  destinationBytesPerRow:msWidth*4 destinationBytesPerImage:0 options:0];
        [blit endEncoding];
        [out setTexture:0]; [out setResolveTexture:0];
        [src release]; [dst release];
        [cmd commit]; [cmd waitUntilCompleted];
        if ([cmd status] != 4) return 192;
        int code = msCheck([result contents]);
        [result release]; [queue release];
        if (code) return code;
        code = depth_samples(dev);
        if (code) return code;
    }
    return [dev retainCount] == before ? 0 : 197;
}

static int raster_states(id dev) {
    Size before = [dev retainCount];
    @autoreleasepool {
        id lib = [dev newLibraryWithSource:str(rasterSource) options:0 error:0];
        if (!lib) return 201;
        id vs = [lib newFunctionWithName:str("raster_pos")];
        id fs = [lib newFunctionWithName:str("raster_white")];
        id pd = [MTLRenderPipelineDescriptor new];
        [pd setVertexFunction:vs]; [pd setFragmentFunction:fs];
        [pd setDepthAttachmentPixelFormat:260]; [pd setStencilAttachmentPixelFormat:260];
        id c = [[pd colorAttachments] objectAtIndexedSubscript:0];
        [c setPixelFormat:70]; [c setBlendingEnabled:1];
        [c setSourceRGBBlendFactor:11]; [c setSourceAlphaBlendFactor:13];
        id pipeline = [dev newRenderPipelineStateWithDescriptor:pd error:0];
        [vs release]; [fs release]; [lib release]; [pd release];
        if (!pipeline) return 202;

        id td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:70
                          width:rasterWidth height:rasterHeight mipmapped:0];
        [td setStorageMode:2]; [td setUsage:4];
        id color = [dev newTextureWithDescriptor:td];
        [td setPixelFormat:260];
        id z = [dev newTextureWithDescriptor:td];
        id result = [dev newBufferWithLength:rasterBytes options:0];
        id queue = [dev newCommandQueue], cmd = [queue commandBuffer];
        id pass = [MTLRenderPassDescriptor renderPassDescriptor];
        id out = [[pass colorAttachments] objectAtIndexedSubscript:0];
        [out setTexture:color]; [out setLoadAction:2]; [out setStoreAction:1];
        id depth = [pass depthAttachment], stencil = [pass stencilAttachment];
        [depth setTexture:z]; [depth setLoadAction:2]; [depth setClearDepth:1.];
        [stencil setTexture:z]; [stencil setLoadAction:2]; [stencil setClearStencil:0xa0];
        id enc = [cmd renderCommandEncoderWithDescriptor:pass];
        if (![enc respondsToSelector:@selector(setBlendColorRed:green:blue:alpha:)] ||
            ![enc respondsToSelector:@selector(setStencilFrontReferenceValue:backReferenceValue:)] ||
            ![enc respondsToSelector:@selector(memoryBarrierWithResources:count:afterStages:beforeStages:)])
            return 203;
        [enc setRenderPipelineState:pipeline];
        [pipeline release];
        id d = [MTLDepthStencilDescriptor new], f = [MTLStencilDescriptor new];
        id states[4] = {0};
        [d setDepthWriteEnabled:1]; [d setDepthCompareFunction:1];
        states[writeDepth] = [dev newDepthStencilStateWithDescriptor:d];
        [d setDepthWriteEnabled:0]; [d setDepthCompareFunction:7];
        [f setDepthStencilPassOperation:2]; [f setWriteMask:15];
        [d setFrontFaceStencil:f]; [d setBackFaceStencil:f];
        [f setDepthStencilPassOperation:0]; [f setStencilCompareFunction:2];
        if ([d frontFaceStencil] == f || [d frontFaceStencil] == [d backFaceStencil]) return 204;
        states[writeStencil] = [dev newDepthStencilStateWithDescriptor:d];
        [d setFrontFaceStencil:f];
        [f setReadMask:15]; [d setBackFaceStencil:f];
        if ([[d frontFaceStencil] readMask] != 0xffffffffu || [[d backFaceStencil] readMask] != 15)
            return 205;
        states[testStencil] = [dev newDepthStencilStateWithDescriptor:d];
        [[d frontFaceStencil] setStencilCompareFunction:0]; [d setBackFaceStencil:0];
        [d release]; [f release];
        for (Size i=0; i < sizeof(rasterActions)/sizeof(*rasterActions); ++i) {
            const RasterAction *a = &rasterActions[i];
            unsigned x = a->at%4 * tile, y = a->at/4 * tile;
            [enc setViewport:(RasterViewport){x,y,tile,tile,0,1}];
            [enc setScissorRect:(RasterScissor){x,y,tile,tile}];
            [enc setBlendColorRed:a->r green:a->g blue:a->b alpha:a->a];
            [enc setTriangleFillMode:a->at == 2];
            [enc setDepthClipMode:a->at == 1];
            [enc setFrontFacingWinding:a->at != 6];
            [enc setDepthStencilState:states[a->state]];
            if (a->front == a->back) [enc setStencilReferenceValue:a->front];
            else [enc setStencilFrontReferenceValue:a->front backReferenceValue:a->back];
            [enc drawPrimitives:3 vertexStart:a->first vertexCount:3];
            if (a->state == writeStencil && a->at == 5)
                [enc memoryBarrierWithScope:4 afterStages:2 beforeStages:2];
            if (a->state == writeStencil && a->at == 6)
                [enc memoryBarrierWithResources:&z count:1 afterStages:2 beforeStages:2];
        }
        [enc endEncoding];
        for (unsigned i = 1; i < 4; ++i) [states[i] release];
        id blit = [cmd blitCommandEncoder];
        [blit copyFromTexture:color sourceSlice:0 sourceLevel:0 sourceOrigin:(Grid){0,0,0}
              sourceSize:(Grid){rasterWidth,rasterHeight,1} toBuffer:result destinationOffset:0
              destinationBytesPerRow:rasterWidth*4 destinationBytesPerImage:0 options:0];
        [blit endEncoding];
        [depth setTexture:0]; [stencil setTexture:0]; [out setTexture:0];
        [z release]; [color release];
        [cmd commit]; [cmd waitUntilCompleted];
        if ([cmd status] != 4) return 206;
        int code = rasterCheck([result contents]);
        [result release]; [queue release];
        if (code) return code;
    }
    return [dev retainCount] == before ? 0 : 207;
}

// Use reflected indices to bind both the stage input and shader arguments.
static int render_reflection(id dev) {
    if (![dev respondsToSelector:@selector(newRenderPipelineStateWithDescriptor:options:reflection:error:)] ||
        ![dev respondsToSelector:@selector(newRenderPipelineStateWithDescriptor:options:completionHandler:)])
        return 51;
    id lib = [dev newLibraryWithSource:str(reflectionSource) options:0 error:0];
    if (!lib) return 52;
    id vs = [lib newFunctionWithName:str("movePoint")], fs = [lib newFunctionWithName:str("paint")];
    id layout = [MTLVertexDescriptor vertexDescriptor];
    id attr = [[layout attributes] objectAtIndexedSubscript:2];
    [attr setFormat:29]; [attr setBufferIndex:1];
    [[[layout layouts] objectAtIndexedSubscript:1] setStride:8];
    id desc = [MTLRenderPipelineDescriptor new];
    [desc setVertexDescriptor:layout]; [desc setVertexFunction:vs]; [desc setFragmentFunction:fs];
    id slot = [[desc colorAttachments] objectAtIndex:0];
    [slot setPixelFormat:80];
    [vs release]; [fs release]; [lib release];
    id info = dev, error = dev;
    id state = [dev newRenderPipelineStateWithDescriptor:desc options:0 reflection:&info error:&error];
    if (!state || info || error) return 53;
    [state release];
    info = dev;
    if ([dev newRenderPipelineStateWithDescriptor:desc options:0x80000000ul reflection:&info error:&error] ||
        info || !error || ![[error localizedDescription] UTF8String]) return 54;
    state = [dev newRenderPipelineStateWithDescriptor:desc options:1 reflection:&info error:&error];
    if (!state || !info || error || ![info respondsToSelector:@selector(vertexBindings)] ||
        ![info respondsToSelector:@selector(fragmentArguments)] || [[info vertexBindings] count] != 2 ||
        [[info vertexArguments] count] != 1 || [[info fragmentBindings] count] != 1 ||
        [[info fragmentArguments] count] != 1) return 55;
    id pos = [[info vertexBindings] objectAtIndex:0], shift = [[info vertexBindings] objectAtIndex:1];
    id tint = [[info fragmentBindings] objectAtIndex:0];
    if ([pos index] != 1 || ![pos isUsed] || [pos isArgument] || [pos type] ||
        [shift index] != 3 || ![shift isUsed] || ![shift isArgument] || [shift access] ||
        [tint index] != 4 || ![tint isActive] || ![tint isArgument] || [tint type] ||
        [pos bufferDataSize] != 8 || [shift bufferAlignment] != 8 || [shift bufferDataSize] != 8 ||
        [tint bufferDataSize] != 16 || [tint bufferDataType] != 6 ||
        ![tint respondsToSelector:@selector(bufferAlignment)] || [tint respondsToSelector:@selector(textureDataType)] ||
        ![tint respondsToSelector:@selector(isUsed)] || ![[shift name] isEqualToString:str("shift")] ||
        ![[tint name] isEqualToString:str("tint")] || [[info vertexArguments] objectAtIndex:0] != shift)
        return 56;
    // Block until the caller has changed and released the originating descriptor.
    id ready = dispatch_semaphore_create(0), done = dispatch_semaphore_create(0);
    __block id copy = 0;
    Size caller = pthread_self();
    [dev newRenderPipelineStateWithDescriptor:desc options:3 completionHandler:^(id pipeline, id data, id err) {
        if (!dispatch_semaphore_wait(ready, ~0ul) && pipeline && !err && pthread_self() != caller)
            copy = [data retain];
        dispatch_semaphore_signal(done);
    }];
    [desc setFragmentFunction:0]; [slot setPixelFormat:0]; [desc setDepthAttachmentPixelFormat:252];
    id depth = [dev newRenderPipelineStateWithDescriptor:desc options:1 reflection:&info error:&error];
    if (!depth || error || [[info vertexBindings] count] != 2 ||
        ![info fragmentBindings] || [[info fragmentBindings] count] || [[info fragmentArguments] count])
        return 57;
    [depth release]; [desc release]; [attr setBufferIndex:6];
    dispatch_semaphore_signal(ready);
    if (dispatch_semaphore_wait(done, ~0ul) || [[copy fragmentBindings] count] != 1 ||
        [[[copy vertexBindings] objectAtIndex:0] index] != 1) return 58;
    [copy release]; dispatch_release(ready); dispatch_release(done);

    id layer = [CAMetalLayer layer];
    [layer setDevice:dev]; [layer setFramebufferOnly:0]; [layer setDrawableSize:(Dimensions){16,8}];
    id drawable = [layer nextDrawable], queue = [dev newCommandQueue], cmd = [queue commandBuffer];
    id pass = [MTLRenderPassDescriptor renderPassDescriptor];
    id color = [[pass colorAttachments] objectAtIndexedSubscript:0];
    [color setTexture:[drawable texture]]; [color setLoadAction:2]; [color setStoreAction:1];
    id encoder = [cmd renderCommandEncoderWithDescriptor:pass];
    [encoder setRenderPipelineState:state];
    const float coords[] = {-2,-1, 2,-1, -2,3}, delta[] = {1,0}, rgba[] = {0.25f,0.5f,0.75f,0.4f};
    [encoder setVertexBytes:coords length:sizeof coords atIndex:[pos index]];
    [encoder setVertexBytes:delta length:sizeof delta atIndex:[shift index]];
    [encoder setFragmentBytes:rgba length:sizeof rgba atIndex:[tint index]];
    [encoder drawPrimitives:3 vertexStart:0 vertexCount:3];
    [encoder endEncoding]; [state release];
    [cmd presentDrawable:drawable]; [cmd commit]; [cmd waitUntilCompleted];
    [queue release];
    return check_colors(drawable, 80);
}

static int callback_render(id dev, id done) {
    id lib = [dev newLibraryWithSource:str(
        "#include <metal_stdlib>\nusing namespace metal;\n"
        "vertex float4 position(uint i [[vertex_id]]) { return float4(float(i), 0, 0, 1); }\n"
        "fragment float4 color() { return float4(0.25f, 0.5f, 0.75f, 1); }\n")
        options:0 error:0];
    if (!lib || ![dev respondsToSelector:@selector(newRenderPipelineStateWithDescriptor:completionHandler:)])
        return 150;
    id vertex = [lib newFunctionWithName:str("position")];
    id fragment = [lib newFunctionWithName:str("color")];
    id desc = [MTLRenderPipelineDescriptor new];
    [desc setVertexFunction:vertex]; [desc setFragmentFunction:fragment];
    [[[desc colorAttachments] objectAtIndex:0] setPixelFormat:80];
    [vertex release]; [fragment release]; [lib release];
    __block int valid = 0;
    [dev newRenderPipelineStateWithDescriptor:desc completionHandler:^(id state, id error) {
        valid = [state device] == dev && !error;
        dispatch_semaphore_signal(done);
    }];
    [desc release];
    if (dispatch_semaphore_wait(done, ~0ul) || !valid) return 151;
    return 0;
}

// Every wait uses a separate translated guest stack. An inline callback
// would deadlock on the first go signal or the nested pipeline request.
static int callback_compute(id dev) {
    if (![dev respondsToSelector:@selector(newLibraryWithSource:options:completionHandler:)] ||
        !objc_opt_respondsToSelector(dev, @selector(newComputePipelineStateWithFunction:completionHandler:)))
        return 141;
    Size caller = pthread_self();
    id start = dispatch_semaphore_create(0), go = dispatch_semaphore_create(0);
    id done = dispatch_semaphore_create(0), nested = dispatch_semaphore_create(0);
    __block id library = 0, pipeline = 0, function = 0;
    __block unsigned failures = 0, replies = 0;
    // A Block field has its own copy and dispose helpers for captured objects.
    id witness = [dev newBufferWithLength:64 options:0];
    void (^loaded)(id) = ^(id item) {
        if ([witness device] != dev || [witness retainCount] != 2) ++failures;
        library = [item retain];
    };
    [dev newLibraryWithSource:scale_source() options:0 completionHandler:^(id lib, id error) {
        if (pthread_self() == caller || !lib || error) ++failures;
        dispatch_semaphore_signal(start);
        if (dispatch_semaphore_wait(go, dispatch_time(0, 5000000000l))) ++failures;
        loaded(lib);
        ++replies;
        dispatch_semaphore_signal(done);
    }];
    if (dispatch_semaphore_wait(start, dispatch_walltime(0, 5000000000l)) ||
        library || dispatch_semaphore_wait(done, dispatch_time(0, 2000000)) != 49) return 142;
    dispatch_semaphore_signal(go);
    if (dispatch_semaphore_wait(done, ~0ul) || failures || !library || replies != 1) return 143;
    if ([witness retainCount] != 1) return 155;
    [witness release];
    if (![library respondsToSelector:@selector(newFunctionWithDescriptor:completionHandler:)]) return 144;
    id desc = [MTLFunctionDescriptor new];
    [desc setName:str("absent")];
    int queued = queued_errors(library, desc);
    if (queued) return queued;
    // Repeated error callbacks must not consume the launcher's pthread limit.
    for (unsigned i = 0; i < 36; ++i) {
        [library newFunctionWithDescriptor:desc completionHandler:^(id fn, id error) {
            if (fn || [error code] != 5 || i != replies-1) ++failures;
            ++replies;
            dispatch_semaphore_signal(done);
        }];
        if (dispatch_semaphore_wait(done, ~0ul) || failures) return 145;
    }
    id values = [MTLFunctionConstantValues new];
    unsigned inputs[] = {5, 23};
    [values setConstantValues:inputs type:33 withRange:(Range){2, 2}];
    [desc setName:str("scale")];
    [desc setConstantValues:values];
    [library newFunctionWithDescriptor:desc completionHandler:^(id fn, id error) {
        if (!fn || error) ++failures;
        function = [fn retain];
        ++replies;
        dispatch_semaphore_signal(done);
    }];
    [desc release];
    if (dispatch_semaphore_wait(done, ~0ul) || !function || failures) return 146;
    [dev newComputePipelineStateWithFunction:function completionHandler:^(id state, id error) {
        if (![state threadExecutionWidth] || error) ++failures;
        ++replies;
        dispatch_semaphore_signal(done);
    }];
    if (dispatch_semaphore_wait(done, ~0ul) || failures) return 147;
    id config = [MTLComputePipelineDescriptor new];
    [config setComputeFunction:function];
    [function release];
    [dev newComputePipelineStateWithDescriptor:config options:1 completionHandler:^(id state, id info, id error) {
        if (!state || [[info bindings] count] != 1 || error) ++failures;
        ++replies;
        dispatch_semaphore_signal(done);
    }];
    [config release];
    if (dispatch_semaphore_wait(done, ~0ul) || failures) return 148;
    [library newFunctionWithName:str("scale") constantValues:values completionHandler:^(id fn, id error) {
        Size outer = pthread_self();
        if (fn && !error) {
            [dev newComputePipelineStateWithFunction:fn options:1 completionHandler:^(id state, id info, id err) {
                if (!state || err || [[info bindings] count] != 1 || pthread_self() == outer) ++failures;
                pipeline = [state retain];
                ++replies;
                dispatch_semaphore_signal(nested);
            }];
            if (dispatch_semaphore_wait(nested, ~0ul)) ++failures;
        } else ++failures;
        ++replies;
        dispatch_semaphore_signal(done);
    }];
    [values reset]; [values release]; [library release];
    if (dispatch_semaphore_wait(done, ~0ul) || failures || !pipeline || replies != 42) return 149;
    int rendered = callback_render(dev, done);
    if (rendered) return rendered;
    dispatch_release(start); dispatch_release(go); dispatch_release(done); dispatch_release(nested);
    return check_scale(dev, pipeline);
}

static int descriptor_compute(id dev);

static void increment(void *context) {
    ++*(unsigned *)context;
}

static Size onceDevice, onceNested, onceSwift;

static int once_compute(id dev) {
    id q = dispatch_queue_create("tasks", &_dispatch_queue_attr_concurrent);
    id global = dispatch_get_global_queue(0, 0);
    id resume = dispatch_semaphore_create(0), arrived = dispatch_semaphore_create(0);
    id end = dispatch_semaphore_create(0);
    __block unsigned done = 0, failed = 0, stage = 0;
    __block int result = -1;
    unsigned counter = 0;
    unsigned *count = &counter;
    dispatch_async(q, ^{
        dispatch_once(&onceDevice, ^{
            dispatch_once_f(&onceNested, count, increment);
            dispatch_semaphore_signal(arrived);
            if (dispatch_semaphore_wait(resume, ~0ul)) ++failed;
            result = descriptor_compute(dev);
            swift_once(&onceSwift, increment, count);
        });
        if (onceDevice != ~0ul || result || *count != 2) ++failed;
        ++done;
    });
    if (dispatch_semaphore_wait(arrived, dispatch_time(0, 1000000000l))) return 172;
    dispatch_async(q, ^{
        dispatch_semaphore_signal(arrived);
        // The Swift ABI passes the same predicate with reversed callback
        // and context arguments. No initializer may publish early.
        swift_once(&onceDevice, increment, count);
        if (onceDevice != ~0ul || result || *count != 2) ++failed;
        ++done;
    });
    if (dispatch_semaphore_wait(arrived, dispatch_time(0, 1000000000l))) return 173;
    dispatch_barrier_async(q, ^{
        if (done != 2 || stage || failed) ++failed;
        stage = 1;
    });
    dispatch_async(q, ^{
        if (stage != 1) ++failed;
        stage = 2;
    });
    if (counter != 1 || done || failed || stage || onceDevice == ~0ul) return 174;
    dispatch_semaphore_signal(resume);
    dispatch_barrier_sync(q, ^{
        if (stage != 2 || failed || result) ++failed;
        stage = 3;
    });
    if (failed || stage != 3 || counter != 2) return 175;
    dispatch_once(&onceDevice, ^{ ++failed; });
    dispatch_once_f(&onceSwift, &counter, increment);
    swift_once(&onceNested, increment, &counter);
    dispatch_barrier_async_f(q, &counter, increment);
    dispatch_barrier_sync_f(q, &counter, increment);
    if (failed || counter != 4) return 176;
    // Global queues treat a barrier as an ordinary submission. The
    // synchronous job must be able to wake this already-running block.
    dispatch_async(global, ^{
        if (dispatch_semaphore_wait(resume, dispatch_time(0, 2000000000l))) ++failed;
        dispatch_semaphore_signal(end);
    });
    dispatch_barrier_sync(global, ^{ dispatch_semaphore_signal(resume); });
    if (dispatch_semaphore_wait(end, ~0ul) || failed) return 177;
    dispatch_release(q); dispatch_release(resume); dispatch_release(arrived); dispatch_release(end);
    return 0;
}

static int queue_compute(id dev) {
    id serial = dispatch_queue_create("private label", 0);
    id parallel = dispatch_queue_create("tasks", &_dispatch_queue_attr_concurrent);
    id global = dispatch_get_global_queue(0, 0);
    id group = dispatch_group_create();
    id proceed = dispatch_semaphore_create(0), done = dispatch_semaphore_create(0);
    if (!serial || !parallel || !global || !group || dispatch_group_wait(group, 0)) return 161;
    __block unsigned step = 0, failures = 0;
    __block int result = -1;
    dispatch_group_enter(group);
    dispatch_group_notify(group, serial, ^{
        if (step != 4 || result) ++failures;
        step = 5;
        dispatch_semaphore_signal(done);
    });
    dispatch_async(serial, ^{
        if (step || dispatch_semaphore_wait(proceed, ~0ul)) ++failures;
        step = 1;
    });
    // The serial queue must not start this block before the preceding
    // block returns. The GPU command itself is built on a guest worker.
    dispatch_group_async(group, serial, ^{
        if (step != 1) ++failures;
        result = descriptor_compute(dev);
        step = 2;
    });
    if (dispatch_group_wait(group, dispatch_time(0, 1000000)) != 49 || step || failures) return 162;
    dispatch_semaphore_signal(proceed);
    dispatch_sync(serial, ^{
        if (step != 2 || result) ++failures;
        step = 3;
    });
    if (step != 3 || failures || !dispatch_group_wait(group, 0)) return 163;
    dispatch_group_async(group, parallel, ^{
        if (step != 3) ++failures;
        step = 4;
    });
    dispatch_group_leave(group);
    if (dispatch_group_wait(group, dispatch_time(0, 10000000000l)) ||
        dispatch_semaphore_wait(done, dispatch_time(0, 10000000000l)) ||
        step != 5 || failures || result) return 164;
    // Reuse the group, submit both kinds of function callbacks, notify an
    // already empty group and force the serial queue to drain.
    unsigned count = 0;
    dispatch_group_enter(group);
    dispatch_group_async_f(group, serial, &count, increment);
    dispatch_group_notify_f(group, serial, &count, increment);
    dispatch_group_leave(group);
    if (dispatch_group_wait(group, ~0ul)) return 165;
    dispatch_async_f(serial, &count, increment);
    dispatch_sync_f(serial, &count, increment);
    if (count != 4) return 166;
    dispatch_group_notify(group, global, ^{
        dispatch_semaphore_signal(done);
    });
    if (dispatch_semaphore_wait(done, dispatch_time(0, 1000000000l))) return 167;
    // Occupy every worker. The queue and an additional notification must
    // outlive the caller's references while work is waiting to finish.
    unsigned slots[4] = {0};
    unsigned *out = slots;
    for (unsigned i = 0; i < 4; ++i) {
        dispatch_group_async(group, parallel, ^{
            dispatch_semaphore_signal(done);
            if (!dispatch_semaphore_wait(proceed, ~0ul)) out[i] = i + 1;
        });
    }
    dispatch_group_notify(group, serial, ^{
        for (unsigned i = 0; i < 4; ++i)
            if (out[i] != i + 1) ++failures;
        dispatch_semaphore_signal(done);
    });
    dispatch_release(parallel);
    dispatch_release(serial);
    for (unsigned i = 0; i < 4; ++i)
        if (dispatch_semaphore_wait(done, dispatch_time(0, 1000000000l))) return 168;
    if (dispatch_group_wait(group, 0) != 49) return 169;
    for (unsigned i = 0; i < 4; ++i) dispatch_semaphore_signal(proceed);
    if (dispatch_group_wait(group, ~0ul)) return 170;
    dispatch_release(group);
    if (dispatch_semaphore_wait(done, dispatch_time(0, 1000000000l)) || failures) return 171;
    dispatch_release(proceed); dispatch_release(done);
    return 0;
}

static int descriptor_compute(id dev) {
    id lib = [dev newLibraryWithSource:scale_source() options:0 error:0];
    if (!lib || ![lib respondsToSelector:@selector(newFunctionWithDescriptor:error:)]) return 132;
    id desc = [MTLFunctionDescriptor functionDescriptor];
    id error = 0;
    if ([desc name] || [desc options] || [desc specializedName] || [desc constantValues]) return 133;
    [desc setName:str("missing")];
    if ([lib newFunctionWithDescriptor:desc error:&error] || [error code] != 5) return 134;
    [desc setName:str("scale")];
    [desc setOptions:1];
    if ([lib newFunctionWithDescriptor:desc error:&error] || !error) return 135;
    [desc setOptions:0];
    id base = [lib newFunctionWithDescriptor:desc error:&error];
    if (!base || error || ![[base name] isEqualToString:str("scale")] ||
            [[base functionConstantsDictionary] count] != 2) return 136;
    [base release];
    id constants = [MTLFunctionConstantValues new];
    unsigned inputs[] = {5, 23};
    [constants setConstantValues:inputs type:33 withRange:(Range){2, 2}];
    [desc setConstantValues:constants];
    [constants release];
    [desc setSpecializedName:str("adjusted")];
    id fn = [lib newFunctionWithDescriptor:desc error:&error];
    [[desc constantValues] reset];
    [desc setConstantValues:0];
    [desc setSpecializedName:0];
    [desc setName:0];
    [lib release];
    if (!fn || error || ![[fn name] isEqualToString:str("adjusted")]) return 137;
    id info = 0;
    id pso = [dev newComputePipelineStateWithFunction:fn options:1 reflection:&info error:&error];
    [fn release];
    if (!pso || error || [[info bindings] count] != 1 || [[[info bindings] objectAtIndex:0] index]) return 138;
    return check_scale(dev, pso);
}

static int submit_scale(id dev, id pso, id out) {
    id queue = [dev newCommandQueue];
    id cmd = [queue commandBuffer];
    id enc = [cmd computeCommandEncoder];
    [enc setComputePipelineState:pso];
    [enc setBuffer:out offset:0 atIndex:0];
    [enc dispatchThreads:(Grid){128,1,1} threadsPerThreadgroup:(Grid){32,1,1}];
    [enc endEncoding];
    id blit = [cmd blitCommandEncoder];
    [blit synchronizeResource:out];
    [blit endEncoding];
    [cmd commit];
    [cmd waitUntilCompleted];
    const unsigned *output = [out contents];
    for (unsigned i = 0; i < 128; ++i)
        if (output[i] != 5*i+23) return 139;
    [pso release]; [out release]; [queue release];
    return 0;
}

static int check_scale(id dev, id pso) {
    return submit_scale(dev, pso, [dev newBufferWithLength:512 options:16]);
}

static void apply_fill(void *context, Size i) {
    ((unsigned *)context)[i] = (unsigned)i;
}

static int apply_compute(id dev) {
    id serial = dispatch_queue_create("serial", 0);
    id parallel = dispatch_queue_create("parallel", &_dispatch_queue_attr_concurrent);
    id out = [dev newBufferWithLength:512 options:16];
    unsigned *data = [out contents];
    if (!data) return 178;
    // Empty apply must return immediately and never call the block.
    __block Size position = 0;
    dispatch_apply(0, 0, ^(Size i) { position = i + 1; });
    if (position) return 179;
    dispatch_apply_f(128, 0, data, apply_fill);
    // Exercise more iterations than the job limit without enqueuing
    // one dispatch job per iteration. Verify serial submission order.
    dispatch_apply(384, serial, ^(Size i) {
        if (i == position) {
            data[i % 128] += 1;
            ++position;
        }
    });
    if (position != 384) return 180;
    dispatch_apply(4, parallel, ^(Size row) {
        dispatch_apply(32, 0, ^(Size column) {
            data[row * 32 + column] += 1;
        });
    });
    for (unsigned i = 0; i < 128; ++i)
        if (data[i] != i+4) return 181;
    [out didModifyRange:(Range){0,512}];
    dispatch_release(serial); dispatch_release(parallel);
    id lib = [dev newLibraryWithSource:str(
        "#include <metal_stdlib>\nusing namespace metal;\n"
        "kernel void applyScale(device uint *out [[buffer(0)]], uint i [[thread_position_in_grid]]) { "
        "out[i] = 5u * out[i] + 3u; }") options:0 error:0];
    id fn = [lib newFunctionWithName:str("applyScale")];
    id pso = [dev newComputePipelineStateWithFunction:fn error:0];
    [fn release]; [lib release];
    return pso ? submit_scale(dev, pso, out) : 182;
}

static int reduction_order(id dev) {
    // Identical inputs, shader and extent. Only the group width changes.
    // With 64 lanes the first combine rounds 2^24 + 1 down to 2^24.
    // With 32 lanes the two large values cancel before reaching the one.
    id opts = [MTLCompileOptions new];
    [opts setFastMathEnabled:0];
    id lib = [dev newLibraryWithSource:str(
        "#include <metal_stdlib>\nusing namespace metal;\n"
        "kernel void reduceTree(device const float *src [[buffer(0)]], device uint2 *dst [[buffer(1)]], "
        "uint i [[thread_position_in_grid]], uint lane [[thread_index_in_threadgroup]], "
        "uint n [[threads_per_threadgroup]]) { "
        "threadgroup float tree[64]; tree[lane] = src[i]; "
        "for (uint stride = n/2; stride > 0; stride /= 2) { "
        "threadgroup_barrier(mem_flags::mem_threadgroup); "
        "if (lane < stride) tree[lane] += tree[lane+stride]; } "
        "threadgroup_barrier(mem_flags::mem_threadgroup); "
        "dst[i] = uint2(as_type<uint>(src[i]) ^ i, as_type<uint>(tree[0])); }\n") options:opts error:0];
    [opts release];
    if (!lib) return 87;
    id fn = [lib newFunctionWithName:str("reduceTree")];
    id pso = [dev newComputePipelineStateWithFunction:fn error:0];
    if (!pso || [pso staticThreadgroupMemoryLength] != 256) return 88;
    id queue = [dev newCommandQueue];
    id input = [dev newBufferWithLength:4096 options:16];
    unsigned *bits = [input contents];
    for (unsigned i = 0; i < 1024; ++i) {
        unsigned k = i % 64;
        bits[i] = k == 0 ? 0x4b800000 : k == 16 ? 0xcb800000 : k == 32 ? 0x3f800000 : 0;
    }
    [input didModifyRange:(Range){0,4096}];
    for (unsigned width = 32; width <= 64; width *= 2) {
        id output = [dev newBufferWithLength:8192 options:16];
        id cmd = [queue commandBuffer];
        id enc = [cmd computeCommandEncoder];
        [enc setComputePipelineState:pso];
        if (width == 32) {
            [enc setBuffer:input offset:0 atIndex:0];
            [enc setBuffer:output offset:0 atIndex:1];
        } else {
            id inputs[] = {input, output};
            Size offsets[] = {0, 0};
            [enc useResources:inputs count:2 usage:3];
            [enc setBuffers:inputs offsets:offsets withRange:(Range){0,2}];
            inputs[0] = 0;
            offsets[1] = 256;
        }
        [enc dispatchThreads:(Grid){1024,1,1} threadsPerThreadgroup:(Grid){width,1,1}];
        [enc endEncoding];
        id blit = [cmd blitCommandEncoder];
        [blit synchronizeResource:output];
        [blit endEncoding];
        [cmd commit];
        [cmd waitUntilCompleted];
        const unsigned *data = [output contents];
        for (unsigned i = 0; i < 1024; ++i) {
            if (data[2*i] != (bits[i] ^ i)) return 89;
            unsigned expected = (width == 32 && i%64 >= 32) ? 0x3f800000 : 0;
            if (data[2*i+1] != expected) return 90;
        }
        [output release];
    }
    [input release]; [queue release]; [pso release]; [fn release]; [lib release];
    return 0;
}

static int threadgroups(id dev) {
    // Keep both static and dynamic threadgroup arrays live across a barrier.
    // The second dispatch has only three active lanes in its final group.
    id lib = [dev newLibraryWithSource:str(
        "#include <metal_stdlib>\nusing namespace metal;\n"
        "kernel void share(device uint *out [[buffer(0)]], threadgroup uint *scratch [[threadgroup(0)]], "
        "uint i [[thread_position_in_grid]], uint lane [[thread_index_in_threadgroup]], "
        "uint n [[threads_per_threadgroup]]) { "
        "threadgroup uint local[64]; local[lane] = i+11u; scratch[lane] = i+7u; "
        "threadgroup_barrier(mem_flags::mem_threadgroup); "
        "out[i] = local[n-1u-lane]+3u*scratch[(lane+1u)%n]+100000u*n; }\n") options:0 error:0];
    if (!lib) return 80;
    id fn = [lib newFunctionWithName:str("share")];
    id desc = [MTLComputePipelineDescriptor new];
    [desc setComputeFunction:fn];
    [desc setMaxTotalThreadsPerThreadgroup:64];
    [desc setThreadGroupSizeIsMultipleOfThreadExecutionWidth:1];
    [desc setRequiredThreadsPerThreadgroup:(Grid){64,1,1}];
    Grid r = [desc requiredThreadsPerThreadgroup];
    if (r.x != 64 || r.y != 1 || r.z != 1 || [desc maxTotalThreadsPerThreadgroup] != 64) return 81;
    id fixed = [dev newComputePipelineStateWithDescriptor:desc options:0 reflection:0 error:0];
    [desc setThreadGroupSizeIsMultipleOfThreadExecutionWidth:0];
    [desc setRequiredThreadsPerThreadgroup:(Grid){0,0,0}];
    id partial = [dev newComputePipelineStateWithDescriptor:desc options:0 reflection:0 error:0];
    if (!fixed || !partial) return 82;
    [desc release];
    r = [fixed requiredThreadsPerThreadgroup];
    Grid zero = [partial requiredThreadsPerThreadgroup];
    if (r.x != 64 || r.y != 1 || r.z != 1 || zero.x || zero.y || zero.z) return 83;
    if ([fixed maxTotalThreadsPerThreadgroup] != 64 || [partial maxTotalThreadsPerThreadgroup] != 64 ||
        [fixed threadExecutionWidth] != 32 || [fixed staticThreadgroupMemoryLength] != 256 ||
        [partial staticThreadgroupMemoryLength] != 256) return 84;
    id buf = [dev newBufferWithLength:1088 options:16];
    unsigned *a = [buf contents];
    for (unsigned i = 0; i < 272; ++i) a[i] = 0xccccccccu;
    [buf didModifyRange:(Range){0,1088}];
    id queue = [dev newCommandQueue];
    id cmd = [queue commandBuffer];
    id enc = [cmd computeCommandEncoder];
    [enc setComputePipelineState:fixed];
    [enc setBuffer:buf offset:0 atIndex:0];
    [enc setThreadgroupMemoryLength:256 atIndex:0];
    [enc dispatchThreadgroups:(Grid){2,1,1} threadsPerThreadgroup:(Grid){64,1,1}];
    [enc setComputePipelineState:partial];
    [enc setBuffers:&buf offsets:(Size[]){512} withRange:(Range){0,1}];
    [enc setThreadgroupMemoryLength:256 atIndex:0];
    [enc dispatchThreads:(Grid){131,1,1} threadsPerThreadgroup:(Grid){64,1,1}];
    [enc endEncoding];
    id blit = [cmd blitCommandEncoder];
    [blit synchronizeResource:buf];
    [blit endEncoding];
    [cmd commit];
    [cmd waitUntilCompleted];
    for (unsigned i = 0; i < 259; ++i) {
        unsigned j = i < 128 ? i : i-128, base = j & ~63u, n = j < 128 ? 64 : 3, lane = j-base;
        if (a[i] != base+n-1-lane+11 + 3*(base+(lane+1)%n+7) + 100000*n) return 85;
    }
    for (unsigned i = 259; i < 272; ++i) if (a[i] != 0xccccccccu) return 86;
    [buf release]; [queue release]; [fixed release]; [partial release]; [fn release]; [lib release];
    return 0;
}

static int check_plane(id texture, Size level, Size slice, unsigned seed) {
    // Read the full 6 x 4 plane. Each row has two untouched padding words.
    unsigned pixels[32];
    for (unsigned i = 0; i < 32; ++i) pixels[i] = 0xdeadc0de;
    [texture getBytes:pixels bytesPerRow:32 bytesPerImage:sizeof pixels
           fromRegion:(Region){{0,0,0},{6,4,1}} mipmapLevel:level slice:slice];
    for (unsigned i = 0; i < 32; ++i)
        if (pixels[i] != (i%8 < 6 ? seed+i : 0xdeadc0de)) return 0;
    return 1;
}

static void plane_copy(id blit, id src, Size off, id texture, Size slice) {
    [blit copyFromBuffer:src sourceOffset:off sourceBytesPerRow:32 sourceBytesPerImage:128
              sourceSize:(Grid){6,4,1} toTexture:texture destinationSlice:slice
        destinationLevel:1 destinationOrigin:(Grid){0,0,0}];
}

static int mip_copies(id dev) {
    if (![MTLTextureDescriptor respondsToSelector:@selector(textureCubeDescriptorWithPixelFormat:size:mipmapped:)])
        return 196;
    id cube = [MTLTextureDescriptor textureCubeDescriptorWithPixelFormat:70 size:13 mipmapped:1];
    if (![cube respondsToSelector:@selector(setArrayLength:)] || [cube textureType] != 5 ||
        [cube mipmapLevelCount] != 4 || [cube sampleCount] != 1 || [cube depth] != 1 ||
        [cube arrayLength] != 1 || [cube height] != 13 || [cube width] != 13) return 197;
    id other = [cube copy];
    [other setTextureType:6];
    [other setArrayLength:2];
    if (cube == other || [other arrayLength] != 2 || [cube arrayLength] != 1 || [cube textureType] != 5)
        return 198;
    [other release];
    id base = [MTLTextureDescriptor new];
    if ([base pixelFormat] != 70 || [base textureType] != 2 || [base sampleCount] != 1 ||
        [base width] != 1 || ![base allowGPUOptimizedContents]) return 199;
    [base release];
    // The two arrays share 6x4, 3x2 and 1x1 levels. A full copy skips
    // 13x9. The range copy then moves the two slices by one.
    id desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:70 width:13 height:9 mipmapped:1];
    [desc setTextureType:3];
    [desc setArrayLength:2];
    id src = [dev newTextureWithDescriptor:desc];
    [desc setStorageMode:1];
    [desc setArrayLength:3];
    id dst = [dev newTextureWithDescriptor:desc];
    desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:70 width:6 height:4 mipmapped:1];
    [desc setStorageMode:2];
    [desc setTextureType:3];
    [desc setArrayLength:2];
    id temp = [dev newTextureWithDescriptor:desc];
    if (!src || !dst || !temp) return 191;
    if (![src respondsToSelector:@selector(sampleCount)] || [src sampleCount] != 1 ||
        [src depth] != 1 || [src arrayLength] != 2) return 200;
    unsigned pixels[13*9];
    const Size widths[] = {13,6,3,1}, heights[] = {9,4,2,1};
    for (Size m = 0; m < 4; ++m) {
        Size w = widths[m], h = heights[m];
        Region r = {{0,0,0},{w,h,1}};
        for (Size s = 0; s < 3; ++s) {
            for (Size i = 0; i < w*h; ++i) pixels[i] = 0x11220000 + s*1024 + m*128 + i;
            [dst replaceRegion:r mipmapLevel:m slice:s withBytes:pixels bytesPerRow:w*4 bytesPerImage:w*h*4];
            if (s < 2) {
                for (Size i = 0; i < w*h; ++i) pixels[i] = 0x33440000 + s*1024 + m*128 + i;
                [src replaceRegion:r mipmapLevel:m slice:s withBytes:pixels bytesPerRow:w*4 bytesPerImage:w*h*4];
            }
        }
    }
    id buf = [dev newBufferWithLength:256 options:0];
    unsigned *p = [buf contents];
    for (unsigned i = 0; i < 64; ++i) p[i] = 0xf0000000 + i;
    id q = [dev newCommandQueue];
    id cmd = [q commandBuffer];
    id blit = [cmd blitCommandEncoder];
    if (![blit respondsToSelector:sel_registerName("copyFromTexture:toTexture:")] ||
        ![blit respondsToSelector:sel_registerName(
           "copyFromTexture:sourceSlice:sourceLevel:toTexture:destinationSlice:destinationLevel:sliceCount:levelCount:")])
        return 192;
    [blit copyFromBuffer:buf sourceOffset:0 sourceBytesPerRow:32 sourceBytesPerImage:128
              sourceSize:(Grid){6,4,1} toTexture:src destinationSlice:1
        destinationLevel:1 destinationOrigin:(Grid){0,0,0} options:0];
    [blit copyFromTexture:src toTexture:temp];
    [blit copyFromTexture:temp sourceSlice:0 sourceLevel:0 toTexture:dst
        destinationSlice:1 destinationLevel:1 sliceCount:2 levelCount:3];
    [blit copyFromTexture:dst sourceSlice:2 sourceLevel:1 sourceOrigin:(Grid){0,0,0} sourceSize:(Grid){6,4,1}
                 toBuffer:buf destinationOffset:128 destinationBytesPerRow:32 destinationBytesPerImage:128 options:0];
    [blit synchronizeResource:dst];
    [blit endEncoding];
    [src release];
    [temp release];
    [cmd commit];
    [cmd waitUntilCompleted];
    if ([cmd status] != 4) return 193;
    for (unsigned i = 0; i < 64; ++i)
        if (p[i] != 0xf0000000 + ((i >= 32 && i%8 < 6) ? i-32 : i)) return 194;
    for (Size m = 0; m < 4; ++m) {
        Size w = widths[m], h = heights[m];
        for (Size s = 0; s < 3; ++s) {
            [dst getBytes:pixels bytesPerRow:w*4 bytesPerImage:w*h*4
               fromRegion:(Region){{0,0,0},{w,h,1}} mipmapLevel:m slice:s];
            for (Size i = 0; i < w*h; ++i) {
                unsigned expected = 0x11220000 + s*1024 + m*128 + i;
                if (s && m) expected = 0x33440000 + (s-1)*1024 + m*128 + i;
                if (m == 1 && s == 2) expected = 0xf0000000 + i/w*8 + i%w;
                if (pixels[i] != expected) return 195;
            }
        }
    }
    [dst release];
    [buf release];
    [q release];
    return 0;
}

static int managed_planes(id dev) {
    id desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:70 width:13 height:9 mipmapped:1];
    [desc setStorageMode:1];
    [desc setTextureType:3];
    [desc setArrayLength:2];
    id tex = [dev newTextureWithDescriptor:desc];
    if (!tex || [tex buffer] || [tex storageMode] != 1 || [tex resourceOptions] != 16) return 181;
    id sub = [tex newTextureViewWithPixelFormat:70 textureType:3 levels:(Range){1,2} slices:(Range){0,2}];
    id leaf = [sub newTextureViewWithPixelFormat:70 textureType:2 levels:(Range){0,1} slices:(Range){1,1}];
    [sub release];
    if (!leaf || [leaf storageMode] != 1) return 182;
    id src = [dev newBufferWithLength:512 options:0];
    unsigned *p = [src contents];
    for (unsigned i = 0; i < 128; ++i) p[i] = 1000*(i/32+1) + i%32;
    Region r = {{0,0,0},{6,4,1}};
    for (Size slice = 0; slice < 2; ++slice)
        [tex replaceRegion:r mipmapLevel:1 slice:slice withBytes:p bytesPerRow:32 bytesPerImage:128];
    if (!check_plane(leaf, 0, 0, 1000)) return 183;
    id q = [dev newCommandQueue];
    id cmd = [q commandBuffer];
    id blit = [cmd blitCommandEncoder];
    if (![blit respondsToSelector:sel_registerName("synchronizeTexture:slice:level:")]) return 184;
    plane_copy(blit, src, 128, tex, 0);
    plane_copy(blit, src, 256, tex, 1);
    [blit synchronizeTexture:leaf slice:0 level:0];
    plane_copy(blit, src, 384, tex, 1);
    [blit endEncoding];
    [cmd commit];
    [cmd waitUntilCompleted];
    if ([cmd status] != 4 || !check_plane(tex, 1, 0, 1000) || !check_plane(tex, 1, 1, 3000))
        return 185;
    cmd = [q commandBuffer];
    blit = [cmd blitCommandEncoder];
    [blit synchronizeResource:tex];
    [blit endEncoding];
    [cmd commit];
    [cmd waitUntilCompleted];
    if ([cmd status] != 4 || !check_plane(tex, 1, 0, 2000) || !check_plane(leaf, 0, 0, 4000))
        return 186;
    // Release the guest handles before commit. Only the recorded resources
    // and the chain of parent views should keep the native image alive.
    cmd = [q commandBuffer];
    blit = [cmd blitCommandEncoder];
    plane_copy(blit, src, 0, tex, 1);
    [blit synchronizeResource:leaf];
    [blit endEncoding];
    [tex release];
    [src release];
    [cmd commit];
    [cmd waitUntilCompleted];
    if ([cmd status] != 4 || !check_plane(leaf, 0, 0, 1000)) return 187;
    [leaf release];
    [q release];
    return 0;
}

static int managed_alias(id dev) {
    // RGBA8Uint with a shared request over a managed allocation. This case
    // requires explicit storage inheritance in the host launcher.
    const Size w = 1024, h = 512, pitch = w*4, length = h*pitch;
    id buf = [dev newBufferWithLength:length options:16];
    id desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:73 width:w height:h mipmapped:0];
    [desc setUsage:3];
    [desc setResourceOptions:0];
    id view = [buf newTextureWithDescriptor:desc offset:0 bytesPerRow:pitch];
    if (!view || [view buffer] != buf || [view storageMode] != 1 || [view resourceOptions] != 16 ||
        [desc resourceOptions] || [view bufferOffset] || [view bufferBytesPerRow] != pitch) return 71;
    id lib = [dev newLibraryWithSource:str(
        "#include <metal_stdlib>\nusing namespace metal;\n"
        "kernel void stamp(texture2d<uint, access::write> image [[texture(0)]], "
        "uint2 p [[thread_position_in_grid]]) { "
        "image.write(uint4(p.x&255u, p.y&255u, (p.x^p.y)&255u, 255u), p); }\n") options:0 error:0];
    if (!lib) return 72;
    id fn = [lib newFunctionWithName:str("stamp")];
    id pso = [dev newComputePipelineStateWithFunction:fn error:0];
    if (!pso) return 73;
    id queue = [dev newCommandQueue];
    id cmd = [queue commandBuffer];
    id enc = [cmd computeCommandEncoder];
    [enc setComputePipelineState:pso];
    [enc setTexture:view atIndex:0];
    [enc dispatchThreadgroups:(Grid){w/8,h/8,1} threadsPerThreadgroup:(Grid){8,8,1}];
    [enc endEncoding];
    id blit = [cmd blitCommandEncoder];
    [blit synchronizeResource:view];
    [blit endEncoding];
    [view release];
    [cmd commit];
    [cmd waitUntilCompleted];
    const unsigned *data = [buf contents];
    for (unsigned y = 0; y < h; ++y) {
        for (unsigned x = 0; x < w; ++x) {
            unsigned expected = (x&255u) | ((y&255u)<<8) | (((x^y)&255u)<<16) | 0xff000000u;
            if (data[y*w+x] != expected) return 74;
        }
    }
    [buf release];
    [queue release];
    [pso release];
    [fn release];
    [lib release];
    return 0;
}

static int linear_compute(id dev) {
    // R32Uint with independent guest and buffer strides, both with padding.
    const Size pitch = 512, offset = 512, length = 5120;
    Size alignment = [dev minimumLinearTextureAlignmentForPixelFormat:53];
    if (!alignment || pitch % alignment) return 61;
    id lib = [dev newLibraryWithSource:str(
        "#include <metal_stdlib>\nusing namespace metal;\n"
        "kernel void shift(texture2d<uint, access::read> src [[texture(0)]], "
        "texture2d<uint, access::write> dst [[texture(1)]], uint2 p [[thread_position_in_grid]]) { "
        "dst.write(uint4(src.read(p).x * 3u + 7u), p); }\n") options:0 error:0];
    if (!lib) return 62;
    id fn = [lib newFunctionWithName:str("shift")];
    id pso = [dev newComputePipelineStateWithFunction:fn error:0];
    if (!pso) return 63;
    id q = [dev newCommandQueue];
    id a = [dev newBufferWithLength:length options:17];
    id b = [dev newBufferWithLength:length options:16];
    id desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:53 width:8 height:8 mipmapped:0];
    [desc setUsage:1];
    [desc setResourceOptions:[a resourceOptions]];
    if ([desc cpuCacheMode] != 1 || [desc storageMode] != 1) return 64;
    id src = [a newTextureWithDescriptor:desc offset:offset bytesPerRow:pitch];
    [desc setUsage:2];
    [desc setResourceOptions:[b resourceOptions]];
    id dst = [b newTextureWithDescriptor:desc offset:offset bytesPerRow:pitch];
    if (!src || !dst || [src buffer] != a || [src bufferOffset] != offset || [dst bufferBytesPerRow] != pitch ||
        [src resourceOptions] != 17 || [dst resourceOptions] != 16 || [dst cpuCacheMode]) return 65;
    [a release]; // The linear texture must keep the buffer alive.
    unsigned *mapped = [[src buffer] contents], *out = [b contents];
    for (Size i = 0; i < length/4; ++i) out[i] = 0xccccccccu;
    [b didModifyRange:(Range){0, length}];
    unsigned values[8][10];
    for (unsigned y = 0; y < 8; ++y) {
        for (unsigned x = 0; x < 10; ++x) values[y][x] = y*100+x;
    }
    Region area = {{0,0,0}, {8,8,1}};
    [src replaceRegion:area mipmapLevel:0 slice:0 withBytes:values bytesPerRow:40 bytesPerImage:0];
    for (unsigned i = 0; i < 64; ++i) {
        if (mapped[(offset + (i/8)*pitch)/4 + i%8] != values[i/8][i%8]) return 66;
    }
    id cmd = [q commandBuffer];
    id enc = [cmd computeCommandEncoder];
    [enc setComputePipelineState:pso];
    id images[] = {src, dst};
    [enc useResources:images count:2 usage:3];
    [enc setTextures:images withRange:(Range){0,2}];
    [enc dispatchThreadgroups:(Grid){1,1,1} threadsPerThreadgroup:(Grid){8,8,1}];
    [enc endEncoding];
    [src release]; // Deferred until commit, including the CPU uploads.
    [cmd commit];
    [cmd waitUntilCompleted];
    if (out[offset/4] != 0xccccccccu) return 67;
    cmd = [q commandBuffer];
    id blit = [cmd blitCommandEncoder];
    // The texture does not own the buffer prefix, row gaps or suffix.
    [blit fillBuffer:b range:(Range){0, offset} value:0x22];
    [blit fillBuffer:b range:(Range){offset+32, pitch-32} value:0x33];
    [blit fillBuffer:b range:(Range){length-pitch, pitch} value:0x44];
    [blit synchronizeTexture:dst slice:0 level:0];
    [blit endEncoding];
    [cmd commit];
    [cmd waitUntilCompleted];
    for (Size i = 0; i < length/4; ++i) {
        Size x = i%(pitch/4), y = i/(pitch/4);
        unsigned expected = (x < 8 && y >= 1 && y <= 8) ? values[y-1][x]*3+7 : 0xccccccccu;
        if (out[i] != expected) return 68;
    }
    [dst getBytes:values bytesPerRow:40 bytesPerImage:320 fromRegion:area mipmapLevel:0 slice:0];
    for (unsigned y = 0; y < 8; ++y) {
        for (unsigned x = 0; x < 10; ++x) {
            unsigned v = y*100+x;
            if (values[y][x] != (x < 8 ? v*3+7 : v)) return 69;
        }
    }
    // A subsequent explicit buffer synchronization exposes the other writes.
    cmd = [q commandBuffer];
    blit = [cmd blitCommandEncoder];
    [blit synchronizeResource:b];
    [blit endEncoding];
    [cmd commit];
    [cmd waitUntilCompleted];
    if (out[0] != 0x22222222u || out[offset/4+8] != 0x33333333u ||
        out[length/4-1] != 0x44444444u) return 70;
    [dst release];
    [b release];
    [q release];
    [pso release];
    [fn release];
    [lib release];
    return 0;
}

static int indirect_compute(id dev, id pso) {
    if (![pso supportIndirectCommandBuffers]) return 41;
    id queue = [dev newCommandQueue];
    id table = [MTLIndirectCommandBufferDescriptor new];
    [table setCommandTypes:32 | 64];
    [table setInheritPipelineState:0];
    [table setInheritBuffers:0];
    [table setMaxKernelBufferBindCount:1];
    id icb = [dev newIndirectCommandBufferWithDescriptor:table maxCommandCount:5 options:0];
    if (!icb) return 42;
    id a = [dev newBufferWithLength:16384 options:16];
    id b = [dev newBufferWithLength:16384 options:16];
    unsigned *first = [a contents], *second = [b contents];
    for (unsigned i = 0; i < 4096; ++i) {
        first[i] = i;
        second[i] = 2*i;
    }
    [a didModifyRange:(Range){0, 16384}];
    [b didModifyRange:(Range){0, 16384}];
    for (Size i = 0; i < 5; ++i) {
        id slot = [icb indirectComputeCommandAtIndex:i];
        [slot setComputePipelineState:pso];
        [slot setKernelBuffer:b offset:0 atIndex:0];
        if (i == 3) {
            [slot setBarrier];
            [slot concurrentDispatchThreads:(Grid){4096,1,1} threadsPerThreadgroup:(Grid){64,1,1}];
        } else {
            [slot concurrentDispatchThreadgroups:(Grid){64,1,1} threadsPerThreadgroup:(Grid){64,1,1}];
        }
    }
    [icb resetWithRange:(Range){2,1}];
    id cmd = [queue commandBuffer];
    id enc = [cmd computeCommandEncoder];
    [enc setComputePipelineState:pso];
    [enc setBuffer:a offset:0 atIndex:0];
    [enc useResource:b usage:3];
    [enc executeCommandsInBuffer:icb withRange:(Range){1,3}];
    [enc dispatchThreadgroups:(Grid){64,1,1} threadsPerThreadgroup:(Grid){64,1,1}];
    [enc endEncoding];
    id blit = [cmd blitCommandEncoder];
    [blit synchronizeResource:a];
    [blit synchronizeResource:b];
    [blit endEncoding];
    [icb release];
    [cmd commit];
    [cmd waitUntilCompleted];
    for (unsigned i = 0; i < 4096; ++i) {
        if (first[i] != 3*i+17 || second[i] != 18*i+68) return 43;
    }
    [table setInheritPipelineState:1];
    [table setInheritBuffers:1];
    icb = [dev newIndirectCommandBufferWithDescriptor:table maxCommandCount:1 options:0];
    id slot = [icb indirectComputeCommandAtIndex:0];
    [slot concurrentDispatchThreadgroups:(Grid){64,1,1} threadsPerThreadgroup:(Grid){64,1,1}];
    cmd = [queue commandBuffer];
    enc = [cmd computeCommandEncoder];
    [enc setComputePipelineState:pso];
    [enc setBuffer:a offset:0 atIndex:0];
    [enc executeCommandsInBuffer:icb withRange:(Range){0,1}];
    [enc endEncoding];
    blit = [cmd blitCommandEncoder];
    [blit synchronizeResource:a];
    [blit endEncoding];
    [cmd commit];
    [cmd waitUntilCompleted];
    for (unsigned i = 0; i < 4096; ++i) if (first[i] != 9*i+68) return 44;
    [a release];
    [b release];
    [icb release];
    [table release];
    [queue release];
    return 0;
}

static int check_bundle(void) {
    id process = [NSProcessInfo processInfo];
    id args = [process arguments], env = [process environment];
    if ([args count] != 2 || [[args objectAtIndex:1] UTF8String][1] != 'B') return 34;
    if ([process processIdentifier] <= 0 || ![env objectForKey:str("HOME")]
        || [env objectForKey:str("CONGEAL_PRIVATE_TEST")]) return 35;
    id bundle = [NSBundle mainBundle], manager = [NSFileManager defaultManager];
    signed char folder = 0;
    if (![manager fileExistsAtPath:[bundle resourcePath] isDirectory:&folder] || !folder) return 36;
    id name = str("probe"), ext = str("bin");
    id path = [bundle pathForResource:name ofType:ext];
    id url = [bundle URLForResource:name withExtension:ext];
    if (!path || !url || ![manager fileExistsAtPath:path isDirectory:&folder] || folder) return 37;
    id data = [NSData dataWithContentsOfURL:url];
    id second = [manager contentsAtPath:path];
    if ([data length] != 4 || [second length] != 4) return 38;
    if ([data bytes][0] != 0 || [data bytes][3] != 17 || [second bytes][2] != 5) return 39;
    if ([manager contentsAtPath:str("/etc/hosts")] ||
        [bundle pathForResource:str("../Info") ofType:str("plist")]) return 40;
    return 0;
}

static int offline_client(void) {
    id url = [NSURL URLWithString:str("https://invalid.invalid/")];
    id request = [NSMutableURLRequest requestWithURL:url];
    if (!request) return 30;
    [request setHTTPMethod:str("POST")];
    id mime = [NSString stringWithFormat:str("%@/%s"), str("text"), "plain"];
    [request addValue:mime forHTTPHeaderField:str("Content-Type")];
    [request setHTTPBody:[NSData dataWithBytes:"Test" length:4]];
    id error = 0, response = url;
    id data = [NSURLConnection sendSynchronousRequest:request returningResponse:&response error:&error];
    if (data || response || !error || [error code] != -1009) return 31;
    const char *domain = [[error domain] UTF8String];
    const char expected[] = "NSURLErrorDomain";
    if (!domain || ![[error localizedDescription] UTF8String]) return 32;
    for (Size i = 0; i < sizeof(expected); ++i) if (expected[i] != domain[i]) return 33;
    return 0;
}

static id memory_library(id dev, id file, int transfer, id *error) {
    id source = [NSData dataWithContentsOfURL:file];
    Size n = [source length];
    if (n < 32) return 0;
    unsigned char *bytes = malloc(n);
    __builtin_memcpy(bytes, [source bytes], n);
    id queue = dispatch_get_global_queue(0, 0);
    if (!queue) return 0;
    DataDestructor cleanup = transfer ? _dispatch_data_destructor_free : 0;
    id blob = dispatch_data_create(bytes, n, queue, cleanup);
    if (!transfer) {
        bytes[0] = 0;
        free(bytes);
    }
    if (dispatch_data_get_size(blob) != n) return 0;
    Size split = n / 2;
    id first = dispatch_data_create_subrange(blob, 0, split);
    id second = dispatch_data_create_subrange(blob, split, n);
    dispatch_release(blob);
    const void *ptr = 0;
    Size length = 0;
    id mapped = dispatch_data_create_map(first, &ptr, &length);
    dispatch_release(first);
    if (length != split || !ptr || *(const char *)ptr != 'M' || (transfer && ptr != bytes)) return 0;
    id whole = dispatch_data_create_concat(mapped, second);
    dispatch_retain(whole);
    dispatch_release(whole);
    dispatch_release(second);
    if (transfer && malloc_size(bytes) != n) return 0;
    dispatch_release(mapped);
    if (transfer && malloc_size(bytes) != 0) return 0;
    if (dispatch_data_get_size(whole) != n) return 0;
    id library = [dev newLibraryWithData:whole error:error];
    dispatch_release(whole);
    return library;
}

// Both handlers capture a strong object. Dropping the buffer before commit
// must dispose the captures and encoded resources without invoking either.
static int limited_queue(id queue, id serial) {
    id started = dispatch_semaphore_create(0);
    id acquired = dispatch_semaphore_create(0);
    __block int valid = 0;
    @autoreleasepool {
        id abandoned = [queue commandBuffer];
        if (![abandoned retainedReferences]) return 214;
        dispatch_async(serial, ^{
            dispatch_semaphore_signal(started);
            id next = [queue commandBufferWithUnretainedReferences];
            if ([next commandQueue] == queue && ![next retainedReferences]) ++valid;
            dispatch_semaphore_signal(acquired);
        });
        if (dispatch_semaphore_wait(started, dispatch_time(0, 2000000000l)) ||
            !dispatch_semaphore_wait(acquired, dispatch_time(0, 2000000))) return 215;
    }
    // Dropping the first command should return capacity to the waiting
    // worker. Its own autorelease pool drops the second, also uncommitted.
    if (dispatch_semaphore_wait(acquired, dispatch_time(0, 2000000000l))) return 216;
    dispatch_sync(serial, ^{});
    dispatch_release(started);
    dispatch_release(acquired);
    return valid == 1 ? 0 : 217;
}

static int abandoned_command(id dev) {
    id captured = [dev newBufferWithLength:64 options:0];
    if (!captured || [captured retainCount] != 1) return 122;
    @autoreleasepool {
        id queue = [dev newCommandQueue];
        id cmd = [queue commandBuffer];
        [queue release];
        if ([cmd commandQueue] != queue || [[cmd commandQueue] device] != dev ||
                [cmd device] != dev || ![cmd retainedReferences]) return 123;
        [cmd addScheduledHandler:^(id done) {
            if ([done device] == [captured device]) ++completions;
        }];
        [cmd addCompletedHandler:^(id done) {
            if ([done device] == [captured device]) ++completions;
        }];
        id enc = [cmd computeCommandEncoder];
        if ([enc device] != dev) return 124;
        id label = str("discarded encoder");
        [enc setLabel:label];
        if ([enc label] != label) return 128;
        [enc setBuffer:captured offset:0 atIndex:0];
        [enc endEncoding];
        if ([captured retainCount] != 4) return 125;
    }
    if (completions || [captured retainCount] != 1) return 126;
    [captured release];
    return 0;
}

static int file_libraries(id dev) {
    int abandoned = abandoned_command(dev);
    if (abandoned) return abandoned;
    SEL fromData = sel_registerName("newLibraryWithData:error:");
    SEL dynamic = sel_registerName("newDynamicLibrary:error:");
    if (![dev respondsToSelector:fromData] || !objc_opt_respondsToSelector(dev, fromData) ||
            [dev respondsToSelector:dynamic] || objc_opt_respondsToSelector(dev, dynamic) ||
            objc_opt_respondsToSelector(0, fromData) || [dev respondsToSelector:0] ||
            ![dev respondsToSelector:@selector(supportsRaytracing)] || [dev supportsRaytracing])
        return 119;
    id main = [NSBundle mainBundle], error = 0;
    if (!main || [NSBundle bundleWithURL:[main bundleURL]] != main) return 101;
    id missing = [dev newLibraryWithFile:str("no-such.metallib") error:&error];
    if (missing || [error code] != 6 || ![[error domain] isEqualToString:str("MTLLibraryErrorDomain")]) return 102;
    id invalid = [main URLForResource:str("probe") withExtension:str("bin")];
    if (!invalid || [dev newLibraryWithURL:invalid error:&error] || [error code] != 1) return 103;
    id url = [main URLForResource:str("Shaders") withExtension:str("bundle")];
    id nested = [NSBundle bundleWithURL:url];
    id again = [NSBundle bundleWithPath:[nested bundlePath]];
    if (!nested || !again || ![[nested resourcePath] isEqualToString:[again resourcePath]]) return 104;
    id path = [main pathForResource:str("default") ofType:str("metallib")];
    id file = [nested URLForResource:str("default") withExtension:str("metallib")];
    if (!path || !file || [NSBundle bundleWithPath:str("/tmp/nonexistent.bundle")]) return 105;
    id empty = [NSBundle bundleWithURL:[main URLForResource:str("Empty") withExtension:str("bundle")]];
    if (!empty || [empty pathForResource:str("default") ofType:str("metallib")]
            || [dev newDefaultLibraryWithBundle:empty error:&error] || [error code] != 6) return 115;
    if ([dev newDefaultLibraryWithBundle:0 error:&error] || [error code] != 6) return 116;
    id emptyData = (id)&_dispatch_data_empty;
    if (dispatch_data_get_size(emptyData) != 0 ||
            [dev newLibraryWithData:emptyData error:&error] || [error code] != 1) return 117;
    id shortData = dispatch_data_create("MTLB", 4, 0, 0);
    if ([dev newLibraryWithData:shortData error:&error] || [error code] != 1) return 118;
    dispatch_release(shortData);
    id queue = [dev newCommandQueue];
    for (unsigned i = 0; i < 7; ++i) {
        @autoreleasepool {
            error = 0;
            id lib = i == 0 ? [dev newDefaultLibrary] :
                     i == 1 ? [dev newDefaultLibraryWithBundle:main error:&error] :
                     i == 2 ? [dev newLibraryWithFile:path error:&error] :
                     i == 3 ? [dev newDefaultLibraryWithBundle:nested error:&error] :
                     i == 4 ? [dev newLibraryWithURL:file error:&error] :
                              memory_library(dev, file, i == 6, &error);
            if (!lib || error || [lib device] != dev) return 106;
            if (![lib respondsToSelector:@selector(functionNames)] ||
                    !objc_opt_respondsToSelector(lib, @selector(newFunctionWithName:)) ||
                    [lib respondsToSelector:fromData]) return 120;
            id names = [lib functionNames];
            if ([names count] != 3 || [lib newFunctionWithName:str("unavailable")]
                    || [lib newFunctionWithName:0]) return 107;
            if ([lib newFunctionWithName:str("unavailable") constantValues:0 error:&error]
                    || [error code] != 5) return 108;
            unsigned stages = 0;
            id kernel = 0;
            for (Size n = 0; n < [names count]; ++n) {
                id name = [names objectAtIndex:n];
                id fn = [lib newFunctionWithName:name];
                Size ty = [fn functionType];
                if (!fn || [fn device] != dev || ty < 1 || ty > 3) return 109;
                stages |= 1u << ty;
                if ([name isEqualToString:str("commands")] && ty == 3) kernel = fn;
                else [fn release];
            }
            [lib release];
            if (stages != 14 || !kernel) return 110;
            id pipeline = [dev newComputePipelineStateWithFunction:kernel error:0];
            [kernel release];
            if (!pipeline) return 111;
            id out = [dev newBufferWithLength:64 options:16];
            unsigned *words = [out contents];
            for (unsigned k = 0; k < 16; ++k) words[k] = 0xababababu;
            [out didModifyRange:(Range){0,64}];
            id cmd = [queue commandBuffer];
            id marker = str("shader pass");
            [cmd pushDebugGroup:marker];
            id enc = [cmd computeCommandEncoder];
            if (![pipeline respondsToSelector:@selector(threadExecutionWidth)] ||
                    ![out respondsToSelector:@selector(contents)] ||
                    ![cmd respondsToSelector:@selector(blitCommandEncoder)] ||
                    ![enc respondsToSelector:@selector(dispatchThreadgroups:threadsPerThreadgroup:)] ||
                    [enc respondsToSelector:sel_registerName("setRenderPipelineState:")])
                return 121;
            [enc pushDebugGroup:marker];
            [enc pushDebugGroup:marker];
            [enc insertDebugSignpost:marker];
            [enc setComputePipelineState:pipeline];
            [enc setBuffer:out offset:0 atIndex:0];
            [enc dispatchThreadgroups:(Grid){1,1,1} threadsPerThreadgroup:(Grid){1,1,1}];
            [enc popDebugGroup];
            [enc popDebugGroup];
            [enc endEncoding];
            id blit = [cmd blitCommandEncoder];
            [blit pushDebugGroup:marker];
            [blit insertDebugSignpost:marker];
            [blit synchronizeResource:out];
            [blit popDebugGroup];
            [blit endEncoding];
            [cmd popDebugGroup];
            [cmd commit]; [cmd waitUntilCompleted];
            if ([blit device] != dev || [enc device] != dev ||
                    [cmd commandQueue] != queue || [queue device] != dev) return 127;
            if ([cmd status] != 4 || words[0] != (i < 3 ? 230u : 300u) || words[12] != 500000) return 112;
            [out release]; [pipeline release];
        }
    }
    [queue release];
    return 0;
}

static int large_guest_memory(void) {
    const Size size = (512ul << 20) + 16384;
    volatile unsigned char *bytes = malloc(size);
    if (!bytes || (Size)bytes % 16384 || malloc_size((const void *)bytes) < size) return 51;
    bytes[0] = 31;
    bytes[size-1] = 93;
    // The harness sets a 513 MiB budget. A failed realloc must leave the
    // previous pages and their contents live until free.
    *__error() = 0;
    if (realloc((void *)bytes, size*2) || *__error() != 12) return 52;
    if (bytes[0] != 31 || bytes[size-1] != 93) return 53;
    free((void *)bytes);
    void *aligned = 0;
    if (posix_memalign(&aligned, 65536, size) || !aligned || (Size)aligned % 65536) return 54;
    free(aligned);
    return 0;
}

int main(int argc, const char **argv) {
    if (argc != 2 || argv[1][0] != 'T') return 10;
    if (argv[1][1] == 'L') return large_guest_memory();
    @autoreleasepool {
        int status = argv[1][1] == 'B' ? check_bundle() : 0;
        if (status) return status;
        status = offline_client();
        if (status) return status;
        id dev = MTLCreateSystemDefaultDevice();
        if (argv[1][1] == 'F') return file_libraries(dev);
        if (argv[1][1] == 'D') return descriptor_compute(dev);
        if (argv[1][1] == 'V') return drawable_colors(dev);
        if (argv[1][1] == 'P') return callback_compute(dev);
        if (argv[1][1] == 'J') return render_reflection(dev);
        if (argv[1][1] == 'Q') return queue_compute(dev);
        if (argv[1][1] == 'O') return once_compute(dev);
        if (argv[1][1] == 'Y') return apply_compute(dev);
        if (argv[1][1] == 'A') return managed_alias(dev);
        if (argv[1][1] == 'Z') return managed_planes(dev);
        if (argv[1][1] == 'K') return mip_copies(dev);
        if (argv[1][1] == 'U') return raster_states(dev);
        if (argv[1][1] == '4') return multisample(dev);
        if (argv[1][1] == 'G') return threadgroups(dev);
        if (argv[1][1] == 'R') return reduction_order(dev);
        if (argv[1][1] == 'M') return macros(dev);
        if (argv[1][1] == 'X') return linear_compute(dev);
        if (argv[1][1] == 'W') return concurrent_compute(dev);
        id error = 0;
        id lib = [dev newLibraryWithSource:str(
            "using namespace metal;\n"
            "constant uint k [[function_constant(0)]];\n"
            "kernel void adjust(device uint *a [[buffer(0)]], uint i [[thread_position_in_grid]]) { "
            "a[i] = a[i]*3u + k; }\n") options:0 error:&error];
        if (!lib || error) return 11;
        if (argv[1][1] == 'C') return reuse_pipelines(dev, lib);
        id fn = [lib newFunctionWithName:str("adjust")];
        if ([fn functionType] != 3 || [[fn functionConstantsDictionary] count] != 1) return 12;
        id values = [MTLFunctionConstantValues new];
        unsigned k = 17;
        [values setConstantValue:&k type:33 withName:str("k")];
        id special = [lib newFunctionWithName:str("adjust") constantValues:values error:&error];
        if (!special || error) return 13;
        id desc = [MTLComputePipelineDescriptor new];
        [desc setComputeFunction:special];
        if (argv[1][1] == 'I') [desc setSupportIndirectCommandBuffers:1];
        id info = 0;
        id pso = [dev newComputePipelineStateWithDescriptor:desc options:1 reflection:&info error:&error];
        if (!pso || error || [[info bindings] count] != 1) return 14;
        id binding = [[info bindings] objectAtIndex:0];
        if ([binding index] != 0 || [binding access] != 1) return 15;
        if (argv[1][1] == 'I') return indirect_compute(dev, pso);

        void *mem;
        if (posix_memalign(&mem, 16384, 16384)) return 20;
        unsigned *a = mem;
        for (unsigned i = 0; i < 4096; ++i) a[i] = i;
        id buffer = [dev newBufferWithBytesNoCopy:a length:16384 options:16
                                      deallocator:^(void *ptr, Size n) {
            if (ptr == a && n == 16384 && a[0] == 131) ++callbacks;
        }];
        if (!buffer || [buffer contents] != mem || [buffer storageMode] != 1) return 21;
        a[0] = 7;
        [buffer didModifyRange:(Range){0, 16384}];
        int limited = argv[1][1] == 'N';
        id queue = limited ? [dev newCommandQueueWithMaxCommandBufferCount:1] : [dev newCommandQueue];
        id event = argv[1][1] == 'E' ? [dev newEvent] : 0;
        id shared = argv[1][1] == 'H' ? [dev newSharedEvent] : 0;
        id fence = argv[1][1] == 'S' ? [dev newFence] : 0;
        if (argv[1][1] == 'S') {
            if (!fence || [fence device] != dev || ![dev respondsToSelector:@selector(newFence)])
                return 201;
            id label = str("private label");
            [fence setLabel:label];
            if ([fence label] != label) return 202;
        }
        const Size target = (1UL << 33) + 9;
        if (argv[1][1] == 'E' && (!event || [event device] != dev)) return 27;
        id cmd, listener = 0, serial = 0;
        __block unsigned acquired = 0;
        if (limited) {
            if (!queue || ![dev respondsToSelector:@selector(newCommandQueueWithMaxCommandBufferCount:)] ||
                ![queue respondsToSelector:@selector(commandBufferWithDescriptor:)] ||
                ![queue respondsToSelector:@selector(commandBufferWithUnretainedReferences)]) return 218;
            serial = dispatch_queue_create("queue capacity", 0);
            int result = limited_queue(queue, serial);
            if (result) return result;
            id config = [MTLCommandBufferDescriptor new];
            if (![config retainedReferences] || [config errorOptions]) return 219;
            [config setRetainedReferences:0];
            [config setErrorOptions:0];
            cmd = [queue commandBufferWithDescriptor:config];
            [config setRetainedReferences:1];
            [config release];
            if (!cmd || [cmd retainedReferences] || [cmd errorOptions]) return 220;
            dispatch_async(serial, ^{
                id pending = [queue commandBuffer];
                if ([pending retainedReferences] && [pending commandQueue] == queue) ++acquired;
            });
            usleep(2000);
            if (acquired) return 221;
        } else cmd = [queue commandBuffer];
        __block unsigned notices = 0;
        if (argv[1][1] == 'H') {
            if (!shared || [shared device] != dev || [shared signaledValue] ||
                ![dev respondsToSelector:@selector(newSharedEvent)] ||
                ![shared respondsToSelector:@selector(waitUntilSignaledValue:timeoutMS:)] ||
                ![shared respondsToSelector:@selector(notifyListener:atValue:block:)]) return 205;
            if ([shared waitUntilSignaledValue:1 timeoutMS:0] ||
                [shared waitUntilSignaledValue:1 timeoutMS:1]) return 206;
            [shared setSignaledValue:target-2];
            [shared setSignaledValue:1];
            if ([shared signaledValue] != target-2 ||
                ![shared waitUntilSignaledValue:target-2 timeoutMS:0]) return 207;
            serial = dispatch_queue_create("local listener", 0);
            listener = [[MTLSharedEventListener alloc] initWithDispatchQueue:serial];
            if ([listener dispatchQueue] != serial) return 208;
            Size caller = pthread_self();
            [shared notifyListener:listener atValue:1 block:^(id source, Size value) {
                if (source == shared && value == target-2 && pthread_self() != caller) ++notices;
            }];
            dispatch_sync(serial, ^{});
            if (notices != 1) return 209;
            id cancelled = [dev newSharedEvent];
            [cancelled notifyListener:listener atValue:1 block:^(id source, Size value) {
                if (source && value) notices = 99;
            }];
            [cancelled release];
            [shared notifyListener:listener atValue:target block:^(id source, Size value) {
                if (source == shared && [source signaledValue] == target &&
                    value == target && a[0] == 38 && notices == 1) ++notices;
                [source setSignaledValue:target+1];
            }];
            [listener release];
            [cmd encodeWaitForEvent:shared value:target-2];
        }
        double before = CACurrentMediaTime();
        if ([cmd kernelStartTime] != 0 || [cmd kernelEndTime] != 0 ||
            [cmd GPUStartTime] != 0 || [cmd GPUEndTime] != 0) return 28;
        id enc = [cmd computeCommandEncoder];
        [enc setComputePipelineState:pso];
        [enc setBuffer:buffer offset:0 atIndex:0];
        [enc dispatchThreadgroups:(Grid){64,1,1} threadsPerThreadgroup:(Grid){64,1,1}];
        if (fence) {
            if (![enc respondsToSelector:@selector(updateFence:)] ||
                [enc respondsToSelector:@selector(waitForFence:beforeStages:)]) return 203;
            [enc updateFence:fence];
        }
        [enc endEncoding];
        if (event) {
            [cmd encodeSignalEvent:event value:target];
            [cmd encodeWaitForEvent:event value:target];
        }
        id blit = [cmd blitCommandEncoder];
        if (fence) {
            if (![blit respondsToSelector:@selector(waitForFence:)]) return 204;
            [blit waitForFence:fence];
        }
        [blit synchronizeResource:buffer];
        if (fence) [blit updateFence:fence];
        [blit endEncoding];
        if (shared) [cmd encodeSignalEvent:shared value:target];
        if (limited && ([buffer retainCount] != 1 || [pso retainCount] != 1)) return 222;
        [cmd commit];
        [cmd waitUntilScheduled];
        [cmd waitUntilCompleted];
        if (!timed(cmd, before)) return 29;
        if (a[0] != 38 || callbacks != 0) return 22;
        if (limited) {
            dispatch_sync(serial, ^{});
            dispatch_release(serial);
            if (acquired != 1 || [buffer retainCount] != 1) return 223;
        }
        if (shared) {
            if (![shared waitUntilSignaledValue:target+1 timeoutMS:5000] || notices != 2) return 210;
            dispatch_async(serial, ^{
                usleep(10000);
                [shared setSignaledValue:target+2];
            });
            if (![shared waitUntilSignaledValue:target+2 timeoutMS:5000] ||
                [shared waitUntilSignaledValue:target+3 timeoutMS:1]) return 211;
            dispatch_sync(serial, ^{});
            dispatch_release(serial);
            listener = [MTLSharedEventListener new];
            if (![listener dispatchQueue]) return 212;
            [shared notifyListener:listener atValue:target+3 block:^(id source, Size value) {
                if ([source signaledValue] == target+4 && value == target+4 && a[0] == 131) ++notices;
            }];
        }
        for (unsigned i = 1; i < 4096; ++i) if (a[i] != 3*i+17) return 24;

        // Modify one CPU range after encoding. The second submit should
        // upload only these four bytes before the dispatch.
        if (event || fence || shared) {
            [queue release];
            queue = [dev newCommandQueue];
        }
        cmd = limited ? [queue commandBufferWithUnretainedReferences] : [queue commandBuffer];
        if (limited && [cmd retainedReferences]) return 224;
        if (event) {
            [cmd encodeSignalEvent:event value:target-1];
            [cmd encodeWaitForEvent:event value:target];
            [event release]; // The pending command retains the event.
        }
        enc = [cmd computeCommandEncoder];
        if (fence) {
            [enc waitForFence:fence];
            [fence release]; // Last guest reference. The second command owns the wait.
        }
        [enc setComputePipelineState:pso];
        [enc setBuffer:buffer offset:0 atIndex:0];
        [enc dispatchThreadgroups:(Grid){64,1,1} threadsPerThreadgroup:(Grid){64,1,1}];
        [enc endEncoding];
        blit = [cmd blitCommandEncoder];
        [blit synchronizeResource:buffer];
        [blit endEncoding];
        if (shared) {
            [cmd encodeSignalEvent:shared value:target+4];
            [shared release]; // Command owns the event until the notification takes it.
        }
        [cmd addCompletedHandler:^(id done) {
            if ([done status] == 4 && timed(done, before) && a[0] == 131 && a[1] == 32) ++completions;
        }];
        a[1] = 5;
        [buffer didModifyRange:(Range){4,4}];
        [cmd commit];
        [cmd waitUntilCompleted];
        if (completions != 1 || a[0] != 131 || a[1] != 32) return 25;
        if (shared) {
            dispatch_sync([listener dispatchQueue], ^{});
            [listener release];
            if (notices != 3) return 213;
        }
        for (unsigned i = 2; i < 4096; ++i) if (a[i] != 9*i+68) return 26;
        [buffer release];
        if (callbacks != 1 || a[0] != 131) return 23;
        free(mem);
        [queue release];
        [desc release];
        [special release];
        [values release];
        [fn release];
        [lib release];
    }
    puts("PASS ARM64 Metal: offline, 2 x 4096 values, partial upload, reflection, specialization, completion, deallocator");
    return 0;
}
