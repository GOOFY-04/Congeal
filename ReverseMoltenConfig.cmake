if(TARGET ReverseMolten::Metal)
    return()
endif()
if(NOT WIN32 OR NOT CMAKE_SIZEOF_VOID_P EQUAL 8)
    message(FATAL_ERROR "This SDK targets Windows x64")
endif()
set(_rm_root "${CMAKE_CURRENT_LIST_DIR}")
if(EXISTS "${_rm_root}/dist/bin/reverse_molten.dll")
    set(_rm_root "${_rm_root}/dist")
endif()
if(MSVC)
    set(_rm_cpp ReverseMoltenCpp.lib)
    set(_rm_implib reverse_molten.lib)
elseif(MINGW)
    set(_rm_cpp libReverseMoltenCpp.a)
    set(_rm_implib libreverse_molten.dll.a)
else()
    message(FATAL_ERROR "Select a supported C++ toolchain (MSVC or MinGW-w64)")
endif()
add_library(ReverseMolten::Runtime SHARED IMPORTED)
set_target_properties(ReverseMolten::Runtime PROPERTIES
    IMPORTED_LOCATION "${_rm_root}/bin/reverse_molten.dll"
    IMPORTED_IMPLIB "${_rm_root}/lib/${_rm_implib}")
add_library(ReverseMolten::Metal STATIC IMPORTED)
set_target_properties(ReverseMolten::Metal PROPERTIES
    IMPORTED_LOCATION "${_rm_root}/lib/${_rm_cpp}"
    INTERFACE_INCLUDE_DIRECTORIES "${_rm_root}/include"
    INTERFACE_COMPILE_FEATURES cxx_std_17
    INTERFACE_LINK_LIBRARIES ReverseMolten::Runtime)
unset(_rm_cpp)
unset(_rm_implib)
unset(_rm_root)
