// Freestanding arm64 macOS application. No Apple SDK headers are required.
typedef unsigned long UInt;
typedef struct { double x, y, width, height; } Rect;
typedef struct { double width, height; } Size;
typedef struct { double x, y; } Point;
typedef struct { double r, g, b, a; } Color;
extern id MTLCreateSystemDefaultDevice(void);

__attribute__((objc_root_class))
@interface NSObject
+ (id)alloc;
- (id)init;
- (void)release;
@end
@interface NSApplication : NSObject
+ (id)sharedApplication;
- (void)setDelegate:(id)delegate;
- (void)run;
@end
@interface NSWindow : NSObject
- (id)initWithContentRect:(Rect)frame styleMask:(UInt)mask backing:(UInt)backing defer:(signed char)defer;
- (void)setContentView:(id)view;
- (void)makeKeyAndOrderFront:(id)sender;
- (void)close;
@end
@interface NSEvent : NSObject
- (Point)locationInWindow;
- (UInt)type;
- (id)window;
- (UInt)keyCode;
- (double)scrollingDeltaY;
- (UInt)buttonNumber;
@end
static id window, queue, view;
static UInt events;
@interface MTKView : NSObject
- (id)initWithFrame:(Rect)frame device:(id)device;
- (void)setDelegate:(id)delegate;
- (void)setPaused:(signed char)value;
- (void)setColorPixelFormat:(UInt)format;
- (signed char)respondsToSelector:(SEL)selector;
- (void)setSampleCount:(UInt)n;
- (UInt)sampleCount;
- (void)setDepthStencilPixelFormat:(UInt)format;
- (void)setClearColor:(Color)color;
- (void)setClearDepth:(double)depth;
- (void)setClearStencil:(unsigned)stencil;
- (id)depthStencilTexture;
- (id)multisampleColorTexture;
- (void)releaseDrawables;
- (void)setDrawableSize:(Size)size;
- (id)currentRenderPassDescriptor;
- (id)currentDrawable;
@end
@interface ExampleView : MTKView
@end
@implementation ExampleView
- (id)initWithFrame:(Rect)frame device:(id)device {
    return [super initWithFrame:frame device:device];
}
- (void)mouseMoved:(NSEvent *)event {
    if (events++ != 0 || [event window] != window || [event type] != 5) __builtin_trap();
}
- (void)mouseDown:(NSEvent *)event {
    Point point = [event locationInWindow];
    if (events++ != 1 || [event type] != 1 || [event buttonNumber] ||
        point.x != 24 || point.y != 16) __builtin_trap();
}
- (void)mouseUp:(NSEvent *)event {
    if (events++ != 2 || [event type] != 2) __builtin_trap();
}
- (void)scrollWheel:(NSEvent *)event {
    if (events++ != 3 || [event type] != 22 || [event scrollingDeltaY] != 1) __builtin_trap();
}
- (void)keyDown:(NSEvent *)event {
    if (events++ != 4 || [event type] != 10 || [event keyCode] != 53) __builtin_trap();
}
- (void)keyUp:(NSEvent *)event {
    if (events++ != 5 || [event type] != 11 || [event keyCode] != 53) __builtin_trap();
}
@end
@interface NSObject (Commands)
- (id)newCommandQueue;
- (id)commandBuffer;
- (id)colorAttachments;
- (id)objectAtIndexedSubscript:(UInt)index;
- (id)texture;
- (id)resolveTexture;
- (id)depthAttachment;
- (id)stencilAttachment;
- (UInt)width;
- (UInt)loadAction;
- (UInt)storeAction;
- (double)clearDepth;
- (unsigned)clearStencil;
- (void)setClearColor:(Color)color;
- (id)renderCommandEncoderWithDescriptor:(id)pass;
- (void)endEncoding;
- (void)presentDrawable:(id)drawable;
- (void)commit;
- (void)waitUntilCompleted;
- (UInt)status;
@end

static UInt frames, changes;
static char mode;
static volatile UInt *canary;

@interface ExampleDelegate : NSObject
@end
@implementation ExampleDelegate
- (void)applicationDidFinishLaunching:(id)note {
    if (!note) __builtin_trap();
    const Rect bounds = {0, 0, 48, 32};
    window = [[NSWindow alloc] initWithContentRect:bounds styleMask:1 backing:2 defer:0];
    id gpu = MTLCreateSystemDefaultDevice();
    queue = [gpu newCommandQueue];
    view = mode == 'b' ? [[MTKView alloc] initWithFrame:bounds device:gpu]
                       : [[ExampleView alloc] initWithFrame:bounds device:gpu];
    [view setDelegate:self];
    if (mode == 'm') {
        if (![view respondsToSelector:@selector(setSampleCount:)] || [view sampleCount] != 1 ||
            [view multisampleColorTexture] || [view depthStencilTexture]) __builtin_trap();
        [view setSampleCount:4];
        [view setDepthStencilPixelFormat:260];
        [view setClearDepth:.375];
        [view setClearStencil:71];
    }
    if (mode == 'p') [view setPaused:1];
    [window setContentView:view];
    [window makeKeyAndOrderFront:self];
}
- (void)mtkView:(id)sender drawableSizeWillChange:(Size)size {
    if (sender != view || size.width != (changes ? 64 : 48) || size.height != 32 ||
        changes > 1 || changes != frames) __builtin_trap();
    ++changes;
}
- (void)drawInMTKView:(id)sender {
    if (sender != view || !changes || (frames && changes != 2) || *canary != 0x1962) __builtin_trap();
    if (mode == 'n') return;
    Color color = frames ? (Color){.25, .5, .75, 1} : (Color){1, .25, 0, 1};
    if (mode == 'm') {
        if (frames == 2) {
            [view releaseDrawables];
            [view setSampleCount:1];
            [view setDepthStencilPixelFormat:0];
        }
        [view setClearColor:color];
    }
    id pass = [view currentRenderPassDescriptor];
    id attachment = [[pass colorAttachments] objectAtIndexedSubscript:0];
    if (mode == 'm') {
        id ms = [view multisampleColorTexture], z = [view depthStencilTexture];
        id target = [[view currentDrawable] texture];
        if ([attachment loadAction] != 2 || [target sampleCount] != 1) __builtin_trap();
        if (frames < 2) {
            if (!ms || !z || [ms sampleCount] != 4 || [z sampleCount] != 4 ||
                [ms width] != (frames ? 64 : 48) || [attachment texture] != ms ||
                [attachment resolveTexture] != target || [attachment storeAction] != 2 ||
                [[pass depthAttachment] texture] != z || [[pass stencilAttachment] texture] != z ||
                [[pass depthAttachment] clearDepth] != .375 || [[pass stencilAttachment] clearStencil] != 71)
                __builtin_trap();
        } else if (ms || z || [attachment texture] != target || [attachment resolveTexture] ||
                   [attachment storeAction] != 1 || [[pass depthAttachment] texture] ||
                   [[pass stencilAttachment] texture]) __builtin_trap();
    } else {
        [attachment setClearColor:color];
    }
    id cmd = [queue commandBuffer];
    id enc = [cmd renderCommandEncoderWithDescriptor:pass];
    [enc endEncoding];
    [cmd presentDrawable:[view currentDrawable]];
    [cmd commit];
    [cmd waitUntilCompleted];
    if ([cmd status] != 4) __builtin_trap();
    if (!frames++) {
        [view setDrawableSize:(Size){64, 32}];
        [view setColorPixelFormat:81];
    } else if (mode == 'i') {
        if (events != 6) __builtin_trap();
        [window close];
    }
}
@end

int main(int argc, char **argv) {
    volatile UInt mark = 0x1962;
    canary = &mark;
    mode = argc > 1 ? argv[1][0] : 'a';
    id app = [NSApplication sharedApplication];
    id delegate = [[ExampleDelegate alloc] init];
    [app setDelegate:delegate];
    [app run];
    return 97;
}
