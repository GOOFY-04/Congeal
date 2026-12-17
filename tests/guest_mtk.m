// Freestanding arm64 macOS application. No Apple SDK headers are required.
typedef unsigned long UInt;
typedef struct { double x, y, width, height; } Rect;
typedef struct { double width, height; } Size;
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
@end
@interface MTKView : NSObject
- (id)initWithFrame:(Rect)frame device:(id)device;
- (void)setDelegate:(id)delegate;
- (void)setPaused:(signed char)value;
- (void)setColorPixelFormat:(UInt)format;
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
@end
@interface NSObject (Commands)
- (id)newCommandQueue;
- (id)commandBuffer;
- (id)colorAttachments;
- (id)objectAtIndexedSubscript:(UInt)index;
- (void)setClearColor:(Color)color;
- (id)renderCommandEncoderWithDescriptor:(id)pass;
- (void)endEncoding;
- (void)presentDrawable:(id)drawable;
- (void)commit;
- (void)waitUntilCompleted;
- (UInt)status;
@end

static id window, queue, view;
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
    id pass = [view currentRenderPassDescriptor];
    Color color = frames ? (Color){.25, .5, .75, 1} : (Color){1, .25, 0, 1};
    [[[pass colorAttachments] objectAtIndexedSubscript:0] setClearColor:color];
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
