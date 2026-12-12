// Win32 host for the Swift PongMetal renderer. Only presentation uses GDI.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <mmsystem.h>
#include "PongHost.h"
#include "../aa.hpp"
#include <algorithm>
#include <chrono>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <thread>

using namespace mng;
namespace fs = std::filesystem;
using Clock = std::chrono::steady_clock;
constexpr unsigned W = 800, H = 600, Pitch = W * 4, Bytes = Pitch * H;
static std::ofstream logFile;
static fs::path out;
static bool audit = false, mute = false;
static HWND window;
static unsigned held = 0, pressed = 0;
static int filter = 2;
static std::wstring title;
static unsigned sounds[3] = {};
static std::vector<char> tones[3];
static void check(bool v, const std::string &why) {
    if (!v)
        throw std::runtime_error(why);
}
static void updateTitle() {
    const wchar_t *names[] = {L"Original", L"FXAA", L"SMAA High"};
    auto s = title + L"   |   RTX 4060   ·   F: " + names[filter] + (mute ? L"   ·   Muted" : L"");
    SetWindowTextW(window, s.c_str());
}
void host_title(const char *text) {
    wchar_t buf[256]{};
    MultiByteToWideChar(CP_UTF8, 0, text, -1, buf, 256);
    title = buf;
    updateTitle();
}
static std::vector<char> tone(double hz, int duration) {
    int n = 22050 * duration / 1000;
    std::vector<char> data(44 + n * 2);
    auto put = [&](int i, unsigned v, int bytes = 4) { std::memcpy(&data[i], &v, bytes); };
    std::memcpy(data.data(), "RIFF    WAVEfmt ", 16);
    put(4, 36 + n * 2);
    put(16, 16);
    put(20, 1, 2);
    put(22, 1, 2);
    put(24, 22050);
    put(28, 44100);
    put(32, 2, 2);
    put(34, 16, 2);
    std::memcpy(&data[36], "data", 4);
    put(40, n * 2);
    for (int i = 0; i < n; ++i) {
        double volume = std::min(1., i / 80.) * (n - i) / n;
        put(44 + 2 * i, int(4000 * volume * std::sin(6.283185307 * hz * i / 22050)), 2);
    }
    return data;
}
void host_tone(int32_t event) {
    if (event < 0 || event > 2)
        return;
    ++sounds[event];
    if (!audit && !mute)
        PlaySoundA(tones[event].data(), nullptr, SND_ASYNC | SND_MEMORY | SND_NODEFAULT);
}

struct Backend {
    Ptr<Device> d = select4060(logFile);
    Ptr<CommandQueue> queue = take(d->newCommandQueue());
    AntiAlias aa{d.get()};
    Ptr<Texture> color, target;
    Ptr<Buffer> vertices, pixels;
    Ptr<RenderPipelineState> pso;
    CommandBuffer *cb = nullptr;
    RenderCommandEncoder *encoder = nullptr;
    std::string error;
    int stride = 0, capacity = 0;
    unsigned frames = 0, seen[3]{}, ops[3]{};
    Backend() {
        auto usage = TextureUsageRenderTarget | TextureUsageShaderRead;
        color = texture(d.get(), PixelFormatBGRA8Unorm, W, H, StorageModePrivate, usage);
        target = texture(d.get(), PixelFormatBGRA8Unorm, W, H, StorageModePrivate, usage);
        pixels = take(d->newBuffer(Bytes, ResourceStorageModeShared));
        logFile << "Selected GPU=" << d->name()->utf8String()
                << "   Metal -> ReverseMolten -> Vulkan   800x600 BGRA8" << std::endl;
    }
    void begin() {
        cb = queue->commandBuffer();
        auto pass = RenderPassDescriptor::renderPassDescriptor();
        auto a = pass->colorAttachments()->object(0);
        a->setTexture(color.get());
        a->setLoadAction(LoadActionClear);
        a->setClearColor({0, 0, 0, 1});
        a->setStoreAction(StoreActionStore);
        encoder = cb->renderCommandEncoder(pass);
        encoder->setViewport({0, 0, W, H, 0, 1});
    }
    void draw(int start, int count, int offset) {
        check(start >= 0 && count > 0 && offset >= 0 &&
                  offset + int64_t(stride) * (int64_t(start) + count) <= capacity,
              "invalid Swift vertex range");
        encoder->setRenderPipelineState(pso.get());
        encoder->setVertexBuffer(vertices.get(), offset, 0);
        encoder->drawPrimitives(PrimitiveTypeTriangle, start, count);
        encoder->endEncoding();
    }
    void commit() {
        if (filter)
            aa.render(cb, color.get(), target.get(), filter == 1 ? -1 : SMAA_HIGH);
        auto blit = cb->blitCommandEncoder();
        blit->copyFromTexture(filter ? target.get() : color.get(), 0, 0, {0, 0, 0}, {W, H, 1},
                              pixels.get(), 0, Pitch, Bytes);
        blit->endEncoding();
        auto count = cb->recordedCommandCount();
        cb->commit();
        cb->waitUntilCompleted();
        if (cb->status() != CommandBufferStatusCompleted) {
            auto e = cb->error();
            throw std::runtime_error(e ? e->localizedDescription()->utf8String()
                                       : "GPU submission failed");
        }
        if (!seen[filter])
            logFile << "mode=" << filter << " commands=" << count << " GPU completed" << std::endl;
        ++frames;
        ++seen[filter];
        ops[filter] = unsigned(count);
    }
};
static Backend *gpu;
template <class F> static void guarded(F f) {
    if (!gpu->error.empty())
        return;
    try {
        f();
    } catch (const std::exception &e) {
        gpu->error = e.what();
    }
}
int32_t host_pipeline(const char *src, const char *vs, const char *fsName, int pos, int rgba,
                      int stride) {
    guarded([&] {
        auto lib = compile(gpu->d.get(), src);
        auto vd = VertexDescriptor::vertexDescriptor();
        for (int i = 0; i < 2; ++i) {
            auto a = vd->attributes()->object(i);
            a->setFormat(i ? VertexFormatFloat4 : VertexFormatFloat2);
            a->setOffset(i ? rgba : pos);
            a->setBufferIndex(0);
        }
        vd->layouts()->object(0)->setStride(stride);
        gpu->stride = stride;
        gpu->pso = pipeline(gpu->d.get(), lib.get(), vs, fsName, PixelFormatBGRA8Unorm, vd);
        logFile << "MSL=" << vs << "/" << fsName << " stride=" << stride << " offsets=" << pos << ","
                << rgba << std::endl;
    });
    return gpu->error.empty();
}
void *host_vertices(int length) {
    guarded([&] {
        gpu->vertices = take(gpu->d->newBuffer(length, ResourceStorageModeShared));
        gpu->capacity = length;
    });
    return gpu->error.empty() ? gpu->vertices->contents() : nullptr;
}
void host_begin() {
    guarded([] { gpu->begin(); });
}
void host_draw(int start, int count, int offset) {
    guarded([&] { gpu->draw(start, count, offset); });
}
void host_commit() {
    guarded([] { gpu->commit(); });
}

static BITMAPINFO dib() {
    BITMAPINFO info{};
    auto &b = info.bmiHeader;
    b.biSize = sizeof b;
    b.biWidth = W;
    b.biHeight = -int(H);
    b.biPlanes = 1;
    b.biBitCount = 32;
    b.biCompression = BI_RGB;
    b.biSizeImage = Bytes;
    return info;
}
static void present(HDC dc) {
    if (!gpu || !gpu->frames)
        return;
    auto info = dib();
    SetDIBitsToDevice(dc, 0, 0, W, H, 0, 0, 0, H, gpu->pixels->contents(), &info, DIB_RGB_COLORS);
}
static void save(const char *name) {
    auto info = dib();
    BITMAPFILEHEADER header{};
    header.bfType = 0x4d42;
    header.bfOffBits = sizeof header + sizeof info.bmiHeader;
    header.bfSize = header.bfOffBits + Bytes;
    std::ofstream file(out / name, std::ios::binary);
    file.write((char *)&header, sizeof header)
        .write((char *)&info.bmiHeader, sizeof info.bmiHeader)
        .write((char *)gpu->pixels->contents(), Bytes);
    check(file.good(), "cannot save GPU frame");
}
static LRESULT CALLBACK wndProc(HWND h, UINT msg, WPARAM key, LPARAM l) {
    switch (msg) {
    case WM_DESTROY:
        PostQuitMessage(0);
        return 0;
    case WM_KILLFOCUS:
        held = pressed = 0;
        return 0;
    case WM_PAINT: {
        PAINTSTRUCT paint{};
        auto dc = BeginPaint(h, &paint);
        present(dc);
        EndPaint(h, &paint);
        return 0;
    }
    case WM_KEYUP:
    case WM_KEYDOWN: {
        bool down = msg == WM_KEYDOWN;
        unsigned bit = key == 'W' ? 1 : key == VK_UP ? 2 : key == 'S' ? 4 : key == VK_DOWN ? 8 : 0;
        if (down)
            held |= bit;
        else
            held &= ~bit;
        if (down && !(l & (1u << 30))) {
            if (key == VK_SPACE)
                pressed = 4;
            if (key == VK_ESCAPE)
                DestroyWindow(h);
            if (key == 'F') {
                filter = (filter + 1) % 3;
                updateTitle();
            }
            if (key == 'M') {
                mute = !mute;
                updateTitle();
            }
        }
        return 0;
    }
    }
    return DefWindowProcW(h, msg, key, l);
}
static void tick(float *stats) {
    auto pool = take(NS::AutoreleasePool::alloc()->init());
    auto before = gpu->frames;
    pong_tick(pressed | ((held & 3) ? 1 : 0) | ((held & 12) ? 2 : 0), stats);
    pressed = 0;
    check(gpu->error.empty(), gpu->error);
    check(gpu->frames == before + 1, "draw did not commit");
}
static void smoke() {
    auto key = [](WPARAM code, bool down) {
        SendMessageW(window, down ? WM_KEYDOWN : WM_KEYUP, code, 0);
    };
    auto tap = [&](WPARAM code) {
        key(code, true);
        key(code, false);
    };
    auto lit = [](int x, int y) {
        auto p = (unsigned char *)gpu->pixels->contents() + Pitch * y + 4 * x;
        return std::max({p[0], p[1], p[2]}) > 128;
    };
    float state[7]{};
    int scores = 0, moving = 0;
    Clock::time_point start;
    int warm = 0;
    for (int i = 0; i < 2800; ++i) {
        if (i == 1) {
            tap(VK_SPACE);
            key('W', true);
        }
        if (i == 13) {
            key('W', false);
            key(VK_DOWN, true);
        }
        if (i == 19) {
            key(VK_DOWN, false);
            key(VK_UP, true);
        }
        if (i == 42 || i == 84 || i == 126)
            tap('F');
        tick(state);
        int y = int(state[0] + 0.5f);
        if (!i) {
            save("waiting.bmp");
            check(state[6] == 0 && y == 300, "bad waiting state");
            // Same presentation path as WM_PAINT, checked on a memory DC without capturing the desktop.
            HDC dc = CreateCompatibleDC(nullptr);
            void *screen = nullptr;
            auto info = dib();
            auto bmp = CreateDIBSection(dc, &info, DIB_RGB_COLORS, &screen, nullptr, 0);
            check(dc && bmp && screen, "DIB section setup failed");
            auto old = SelectObject(dc, bmp);
            present(dc);
            GdiFlush();
            auto a = (unsigned *)screen, b = (unsigned *)gpu->pixels->contents();
            int changes = 0;
            for (unsigned p = 0; p < W * H; ++p)
                if ((a[p] ^ b[p]) & 0xffffff)
                    ++changes;
            SelectObject(dc, old);
            DeleteObject(bmp);
            DeleteDC(dc);
            check(!changes, "GDI pixels differ from Vulkan readback");
            logFile << "Win32 DIB presentation 480000 RGB pixels matched" << std::endl;
        }
        if (i == 12)
            check(y == 216, "W key movement failed");
        if (i == 18)
            check(y == 258, "Down key movement failed");
        if (i == 36)
            save("match.bmp");
        if (i == 60)
            save("original.bmp");
        if (i == 100)
            save("fxaa.bmp");
        if (i == 130) {
            start = Clock::now();
            warm = gpu->frames;
        }
        if (i < 4 || i % 100 == 0)
            logFile << "frame=" << i << " paddle=" << y << " ball=" << state[2] << "," << state[3]
                    << " phase=" << state[6] << std::endl;
        check(lit(38, y) && lit(760, int(state[1])) && !lit(120, 110),
              "GPU paddle/background mismatch at " + std::to_string(i));
        if (state[6] == 1 && state[2] > 6 && state[2] < 794) {
            check(lit(int(state[2]), int(state[3])), "GPU ball missing at " + std::to_string(i));
            ++moving;
        }
        if (state[4] + state[5] > scores) {
            ++scores;
            logFile << "point frame=" << i << " score=" << state[4] << "-" << state[5] << std::endl;
            if (scores == 1)
                save("score.bmp");
        }
        if (state[6] == 3)
            break;
    }
    check(state[6] == 3 && std::max(state[4], state[5]) == 7 && scores >= 7 && sounds[2] == scores,
          "match did not finish");
    double elapsed = std::chrono::duration<double>(Clock::now() - start).count();
    logFile << "Warm SMAA high incl. readback, no window pacing: " << (gpu->frames - warm)
            << " frames in " << elapsed << " s, " << elapsed * 1000 / (gpu->frames - warm) << " ms/frame"
            << std::endl;
    save("end.bmp");
    key(VK_UP, false);
    tap(VK_SPACE);
    tick(state);
    check(state[6] == 0 && state[4] + state[5] == 0, "game did not reset");
    tap(VK_SPACE);
    tick(state);
    check(state[6] == 1 && moving > 50, "restart failed");
    // Play six seconds at the UI target rate, including blit into a Win32 DIB.
    // Keep the audit window hidden, and let Windows collect per-process GPU samples.
    HDC dc = CreateCompatibleDC(nullptr);
    void *screen = nullptr;
    auto info = dib();
    auto bmp = CreateDIBSection(dc, &info, DIB_RGB_COLORS, &screen, nullptr, 0);
    check(dc && bmp && screen, "DIB setup failed");
    auto old = SelectObject(dc, bmp);
    logFile << "Paced test starting" << std::endl;
    timeBeginPeriod(1);
    start = Clock::now();
    int late = 0;
    for (int frame = 1; frame <= 360; ++frame) {
        key('S', state[3] > state[0] + 4);
        key('W', state[3] < state[0] - 4);
        tick(state);
        present(dc);
        GdiFlush();
        auto next = start + std::chrono::nanoseconds(16666667LL * frame);
        if (Clock::now() > next)
            ++late;
        std::this_thread::sleep_until(next);
    }
    elapsed = std::chrono::duration<double>(Clock::now() - start).count();
    timeEndPeriod(1);
    SelectObject(dc, old);
    DeleteObject(bmp);
    DeleteDC(dc);
    logFile << "Paced SMAA High + Win32 memory DC: 360 frames in " << elapsed << " s, " << 360 / elapsed
            << " fps, missed deadlines=" << late << std::endl;
    check(gpu->seen[0] && gpu->seen[1] && gpu->seen[2] && gpu->ops[2] > gpu->ops[1] &&
              gpu->ops[1] > gpu->ops[0],
          "post-processing not active");
    logFile << "PASS frames=" << gpu->frames << " ballChecks=" << moving << " scoreEvents=" << scores
            << " original=" << gpu->seen[0] << " FXAA=" << gpu->seen[1] << " SMAA=" << gpu->seen[2]
            << " restart=pass" << std::endl;
}
int main(int argc, char **argv) try {
    audit = argc > 1 && std::string(argv[1]) == "--audit";
    wchar_t exe[32768]{};
    GetModuleFileNameW(nullptr, exe, 32768);
    out = fs::path(exe).parent_path().parent_path() / L"output";
    fs::create_directories(out);
    logFile.open(out / (audit ? L"game-test.log" : L"play.log"));
    logFile << "pid=" << GetCurrentProcessId() << " audit=" << audit << std::endl;
    SetProcessDPIAware();
    WNDCLASSW wc{};
    wc.hInstance = GetModuleHandleW(nullptr);
    wc.lpszClassName = L"RM.PongMetal";
    wc.lpfnWndProc = wndProc;
    wc.hCursor = LoadCursor(nullptr, IDC_ARROW);
    wc.hbrBackground = (HBRUSH)GetStockObject(BLACK_BRUSH);
    check(RegisterClassW(&wc) != 0, "window registration failed");
    DWORD style = WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX;
    RECT r{0, 0, W, H};
    AdjustWindowRect(&r, style, FALSE);
    int w = r.right - r.left, h = r.bottom - r.top;
    window = CreateWindowW(
        wc.lpszClassName, L"PongMetal", style, (GetSystemMetrics(SM_CXSCREEN) - w) / 2,
        (GetSystemMetrics(SM_CYSCREEN) - h) / 2, w, h, nullptr, nullptr, wc.hInstance, nullptr);
    check(window != nullptr, "window creation failed");
    auto pool = take(NS::AutoreleasePool::alloc()->init());
    Backend backend;
    gpu = &backend;
    check(pong_init() != 0, gpu->error.empty() ? "Swift initialization failed" : gpu->error);
    if (audit) {
        smoke();
        return 0;
    }
    tones[0] = tone(400, 45);
    tones[1] = tone(640, 60);
    tones[2] = tone(240, 180);
    float stats[7]{};
    tick(stats);
    ShowWindow(window, SW_SHOW);
    UpdateWindow(window);
    timeBeginPeriod(1);
    auto next = Clock::now();
    int lastMode = filter;
    for (;;) {
        MSG msg;
        while (PeekMessageW(&msg, nullptr, 0, 0, PM_REMOVE)) {
            if (msg.message == WM_QUIT) {
                timeEndPeriod(1);
                PlaySoundA(nullptr, nullptr, 0);
                logFile << "Closed after " << gpu->frames << " frames" << std::endl;
                return 0;
            }
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        if (IsIconic(window) || ((stats[6] == 0 || stats[6] == 3) && !pressed && lastMode == filter)) {
            WaitMessage();
            next = Clock::now();
            continue;
        }
        tick(stats);
        HDC dc = GetDC(window);
        present(dc);
        ReleaseDC(window, dc);
        lastMode = filter;
        next += std::chrono::nanoseconds(16666667);
        std::this_thread::sleep_until(next);
        if (Clock::now() > next + std::chrono::milliseconds(50))
            next = Clock::now();
    }
} catch (const std::exception &e) {
    logFile << "ERROR " << e.what() << std::endl;
    if (!audit)
        MessageBoxA(nullptr, e.what(), "PongMetal", MB_ICONERROR);
    return 1;
}
