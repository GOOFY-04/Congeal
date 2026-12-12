#define NOMINMAX
#define WIN32_LEAN_AND_MEAN
#define PEBBLE_LIVE
#include <windows.h>
#include "terrain.cpp"
#include "swift/lab.h"
#include <chrono>

static unique_ptr<Scene> scene;
static HWND window;
static bool walking,closed,dragging;
static int frames,dx,dy,wheel;
static POINT prevPos;
static vector<uint32_t> initial;
static double drawTime,uploadTime;
static unsigned long long uploaded;
static bool checkWindow;
static bool closeTest;
static auto stamp(){return chrono::steady_clock::now();}
static double elapsed(auto t){return chrono::duration<double>(stamp()-t).count();}
static void present(HDC dc){
    if(!scene)return;
    BITMAPINFO bmi{};auto& h=bmi.bmiHeader;
    h.biSize=sizeof h;h.biWidth=W;h.biHeight=-H;h.biPlanes=1;h.biBitCount=32;h.biCompression=BI_RGB;
    RECT bounds{};GetClientRect(window,&bounds);
    StretchDIBits(dc,0,0,bounds.right,bounds.bottom,0,0,W,H,scene->pixels.data(),&bmi,DIB_RGB_COLORS,SRCCOPY);
    auto x=bounds.right/2,y=bounds.bottom/2;
    RECT a{x-6,y,x+7,y+1},b{x,y-6,x+1,y+7};
    InvertRect(dc,&a);InvertRect(dc,&b);
}
static LRESULT CALLBACK proc(HWND w,UINT msg,WPARAM wp,LPARAM lp){
    switch(msg){
        case WM_PAINT:{
            PAINTSTRUCT ps;HDC dc=BeginPaint(w,&ps);
            if(window)present(dc);
            EndPaint(w,&ps);return 0;
        }
        case WM_CLOSE:closed=true;return 0;
        case WM_KEYDOWN:if(wp==VK_ESCAPE){closed=true;return 0;}break;
        case WM_KILLFOCUS:dragging=false;dx=dy=wheel=0;break;
        case WM_MOUSEMOVE:{
            POINT p{(short)LOWORD(lp),(short)HIWORD(lp)};
            if(dragging&&(wp&MK_RBUTTON)){dx+=p.x-prevPos.x;dy+=p.y-prevPos.y;}
            dragging=(wp&MK_RBUTTON)!=0;prevPos=p;return 0;
        }
        case WM_RBUTTONUP:dragging=false;return 0;
        case WM_MOUSEWHEEL:wheel-=GET_WHEEL_DELTA_WPARAM(wp)/WHEEL_DELTA;return 0;
    }
    return DefWindowProcW(w,msg,wp,lp);
}
#define LAB_CATCH catch(const exception& e){cerr<<"FAIL "<<e.what()<<endl;return 0;}
extern "C" __declspec(dllexport) int lab_start(int scripted)try{
    walking=scripted!=0;scene=make_unique<Scene>();
    checkWindow=walking&&getenv("PEBBLE_WINDOW_TEST");
    closeTest=!walking&&getenv("PEBBLE_CLOSE_TEST");
    if(walking&&!checkWindow)return 1;
    WNDCLASSW wc{};wc.lpfnWndProc=proc;wc.hInstance=GetModuleHandleW(nullptr);
    wc.lpszClassName=L"PebbleGameCoreLab";wc.hCursor=LoadCursor(nullptr,IDC_ARROW);
    need(RegisterClassW(&wc),"register window");
    window=CreateWindowW(wc.lpszClassName,L"PebbleCore  |  RTX 4060 Vulkan  |  WASD  •  RMB drag  •  Space  •  Esc",
        WS_OVERLAPPEDWINDOW,CW_USEDEFAULT,CW_USEDEFAULT,W,H,nullptr,nullptr,wc.hInstance,nullptr);
    need(window!=nullptr,"create window");
    ShowWindow(window,(checkWindow||closeTest)?SW_SHOWNOACTIVATE:SW_SHOW);return 1;
}LAB_CATCH
extern "C" __declspec(dllexport) int lab_input(int* out){
    if(walking&&!checkWindow)return 1;
    MSG msg;
    while(PeekMessageW(&msg,nullptr,0,0,PM_REMOVE)){TranslateMessage(&msg);DispatchMessageW(&msg);}
    if(closed)return 0;
    if(closeTest)return 1;
    if(GetForegroundWindow()!=window)return 1;
    int keys[]={'W','A','S','D',VK_SPACE,VK_SHIFT,VK_CONTROL,VK_LBUTTON,VK_MBUTTON,'F'};
    for(unsigned i=0;i<10;i++)if(GetKeyState(keys[i])&0x8000)out[0]|=1<<i;
    out[1]=dx;out[2]=dy;out[3]=wheel;dx=dy=wheel=0;
    return 1;
}
extern "C" __declspec(dllexport) int lab_mesh(const void* ptr,int n)try{
    need(n>=4&&n<=256*1024*1024,"bad mesh length");
    auto data=static_cast<const uint8_t*>(ptr);
    auto t=stamp();scene->upload(vector<uint8_t>(data,data+n));
    uploadTime+=elapsed(t);uploaded+=n;return 1;
}LAB_CATCH
extern "C" __declspec(dllexport) int lab_draw(const float* camera)try{
    auto t=stamp();
    scene->frame(camera[3],camera[4],0,false,camera);
    drawTime+=elapsed(t);
    if(walking){
        if(!frames)initial=scene->pixels;
        if(frames==0||frames==24||frames==47){
            ofstream("out/walk"+to_string(frames)+".bgra",ios::binary).write((char*)scene->pixels.data(),W*H*4);
            cout<<"frame="<<frames<<" pose="<<camera[0]<<","<<camera[1]<<","<<camera[2]<<" yaw="<<camera[3]<<" pitch="<<camera[4]<<endl;
        }
    }
    if(window){
        auto dc=GetDC(window);present(dc);ReleaseDC(window,dc);
    }
    frames++;
    if(closeTest&&frames==10)PostMessageW(window,WM_CLOSE,0,0);
    return 1;
}LAB_CATCH
extern "C" __declspec(dllexport) int lab_end()try{
    if(walking){
        unsigned changed=0;
        for(size_t i=0;i<initial.size();i++)changed+=initial[i]!=scene->pixels[i];
        cout<<"changed pixels during walk="<<changed<<endl;
        need(frames==48&&changed>50000,"walk did not change");
    }
    if(window){DestroyWindow(window);window=nullptr;cout<<"Windows presentation closed"<<endl;}
    cout<<"GPU submit + wait + readback seconds="<<drawTime<<" mesh upload seconds="<<uploadTime<<" bytes="<<uploaded<<endl;
    scene.reset();return 1;
}LAB_CATCH
