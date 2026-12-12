@echo off
setlocal
if defined VSCMD_VER goto build
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if not exist "%VSWHERE%" exit /b 1
for /f "usebackq tokens=*" %%i in (`"%VSWHERE%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VS=%%i"
if not defined VS exit /b 1
call "%VS%\VC\Auxiliary\Build\vcvars64.bat" || exit /b 1
:build
cl /nologo /std:c++17 /EHsc /MD /O2 /W4 /Iinclude /c src\Metal.cpp /Fotarget\Metal-msvc.obj || exit /b 1
lib /nologo /MACHINE:X64 /DEF:target\reverse_molten.def /OUT:target\reverse_molten.lib || exit /b 1
copy /y target\reverse_molten.lib dist\lib\reverse_molten.lib >nul || exit /b 1
lib /nologo /MACHINE:X64 /OUT:dist\lib\ReverseMoltenCpp.lib target\Metal-msvc.obj || exit /b 1
if exist examples\Studio.cpp cl /nologo /std:c++17 /EHsc /MD /O2 /W4 /Iinclude examples\Studio.cpp /Fotarget\Studio.obj /Fedist\bin\Studio.exe /link /LIBPATH:dist\lib ReverseMoltenCpp.lib reverse_molten.lib || exit /b 1
exit /b 0
