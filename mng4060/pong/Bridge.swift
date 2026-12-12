// Single-view Swift Metal interface for this sample. All encoding stays on the Win32 UI thread.
import Foundation
import PongHost

enum MTLPixelFormat { case bgra8Unorm }
enum MTLVertexFormat { case float2, float4 }
enum MTLPrimitiveType { case triangle }
enum MTLResourceOptions { case storageModeShared }
struct MTLVertexAttributeDescriptor {
    var format: MTLVertexFormat?
    var offset = 0, bufferIndex = 0
}
struct MTLVertexBufferLayoutDescriptor { var stride = 0 }
final class MTLVertexDescriptor {
    var attributes = [MTLVertexAttributeDescriptor(), MTLVertexAttributeDescriptor()]
    var layouts = [MTLVertexBufferLayoutDescriptor()]
}
struct MTLLibrary {
    let source: String
    func makeFunction(name: String) -> MTLFunction? { MTLFunction(source: source, name: name) }
}
struct MTLFunction { let source: String, name: String }
struct MTLColorAttachment { var pixelFormat: MTLPixelFormat? }
final class MTLRenderPipelineDescriptor {
    var vertexFunction: MTLFunction?, fragmentFunction: MTLFunction?
    var colorAttachments = [MTLColorAttachment()]
    var vertexDescriptor: MTLVertexDescriptor?
}
struct MTLRenderPipelineState {}
struct MTLBuffer {
    let address: UnsafeMutableRawPointer
    func contents() -> UnsafeMutableRawPointer { address }
}
enum BridgeError: Error { case invalidPipeline }
struct MTLDevice {
    func makeCommandQueue() -> MTLCommandQueue? { MTLCommandQueue() }
    func makeLibrary(source: String, options: Void?) throws -> MTLLibrary { MTLLibrary(source: source) }
    func makeRenderPipelineState(descriptor d: MTLRenderPipelineDescriptor) throws -> MTLRenderPipelineState {
        guard let v = d.vertexFunction, let f = d.fragmentFunction, v.source == f.source,
              d.colorAttachments[0].pixelFormat == .bgra8Unorm, let vd = d.vertexDescriptor,
              vd.attributes[0].format == .float2, vd.attributes[1].format == .float4,
              vd.attributes.allSatisfy({ $0.bufferIndex == 0 }),
              host_pipeline(v.source, v.name, f.name, Int32(vd.attributes[0].offset),
                            Int32(vd.attributes[1].offset), Int32(vd.layouts[0].stride)) != 0
        else { throw BridgeError.invalidPipeline }
        return MTLRenderPipelineState()
    }
    func makeBuffer(length: Int, options: MTLResourceOptions) -> MTLBuffer? {
        host_vertices(Int32(length)).map { MTLBuffer(address: $0) }
    }
}
struct MTLCommandQueue {
    func makeCommandBuffer() -> MTLCommandBuffer? { MTLCommandBuffer() }
}
struct MTLRenderCommandEncoder {
    var binding = Binding()
    final class Binding { var offset: Int?; var pipelineSet = false }
    func setRenderPipelineState(_ state: MTLRenderPipelineState) { binding.pipelineSet = true }
    func setVertexBuffer(_ buffer: MTLBuffer, offset: Int, index: Int) {
        precondition(index == 0)
        binding.offset = offset
    }
    func drawPrimitives(type: MTLPrimitiveType, vertexStart: Int, vertexCount: Int) {
        precondition(binding.pipelineSet)
        host_draw(Int32(vertexStart), Int32(vertexCount), Int32(binding.offset!))
    }
    func endEncoding() { binding.pipelineSet = false }
}
struct MTLCommandBuffer {
    let view = Presentation()
    final class Presentation { var requested = false }
    func makeRenderCommandEncoder(descriptor: MTLRenderPassDescriptor) -> MTLRenderCommandEncoder? {
        host_begin()
        return MTLRenderCommandEncoder()
    }
    func present(_ drawable: Drawable) { view.requested = true }
    func commit() {
        precondition(view.requested)
        host_commit()
    }
}
struct MTLRenderPassDescriptor {}
struct Drawable {}
struct MTKView {
    var currentRenderPassDescriptor: MTLRenderPassDescriptor? { MTLRenderPassDescriptor() }
    var currentDrawable: Drawable? { Drawable() }
}
protocol MTKViewDelegate {
    func draw(in view: MTKView)
    func mtkView(_ view: MTKView, drawableSizeWillChange size: CGSize)
}
struct AudioManager {
    func playWall() { host_tone(0) }
    func playPaddle() { host_tone(1) }
    func playScore() { host_tone(2) }
}

private let game = GameState()
private var renderer: Renderer?
@_cdecl("pong_init") public func pongInit() -> Int32 {
    guard let r = try? Renderer(device: MTLDevice(), pixelFormat: .bgra8Unorm) else { return 0 }
    r.gameState = game
    r.onTitleChange = { host_title($0) }
    renderer = r
    return 1
}

@_cdecl("pong_tick") public func pongTick(_ keys: UInt32, _ stats: UnsafeMutablePointer<Float>) {
    if (keys & 4) != 0 { game.pressSpace() }
    game.upPressed = keys & 1 != 0
    game.downPressed = keys & 2 != 0
    renderer!.draw(in: MTKView())
    stats[0] = game.playerY
    stats[1] = game.aiY
    stats[2] = game.ballX
    stats[3] = game.ballY
    stats[4] = Float(game.playerScore)
    stats[5] = Float(game.aiScore)
    switch game.phase {
    case .waiting: stats[6] = 0
    case .playing: stats[6] = 1
    case .scored: stats[6] = 2
    case .over: stats[6] = 3
    }
}
