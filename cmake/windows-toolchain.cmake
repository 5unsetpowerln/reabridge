# Builds the plug-in for REAPER for Windows on Linux, with clang-cl and the headers and libraries
# of MSVC and the Windows SDK as laid out by `xwin splat`. Both are looked for under .dev/:
# llvm/ is a release of LLVM for Linux, and xwin/sdk/ what `xwin splat --output .dev/xwin/sdk` makes.
set(CMAKE_SYSTEM_NAME Windows)
set(CMAKE_SYSTEM_PROCESSOR AMD64)

set(DEV_DIR ${CMAKE_CURRENT_LIST_DIR}/../.dev)
set(LLVM_BIN ${DEV_DIR}/llvm/bin)
set(WINDOWS_SDK ${DEV_DIR}/xwin/sdk)

set(CMAKE_C_COMPILER ${LLVM_BIN}/clang-cl)
set(CMAKE_CXX_COMPILER ${LLVM_BIN}/clang-cl)
set(CMAKE_LINKER ${LLVM_BIN}/lld-link)
set(CMAKE_AR ${LLVM_BIN}/llvm-lib)
set(CMAKE_RC_COMPILER ${LLVM_BIN}/llvm-rc)
set(CMAKE_MT ${LLVM_BIN}/llvm-mt)
set(CMAKE_C_COMPILER_TARGET x86_64-pc-windows-msvc)
set(CMAKE_CXX_COMPILER_TARGET x86_64-pc-windows-msvc)

# xwin has no debug runtime. The static one leaves nothing for the user to install.
set(CMAKE_MSVC_RUNTIME_LIBRARY MultiThreaded)
set(CMAKE_TRY_COMPILE_CONFIGURATION Release)

foreach(dir crt/include sdk/include/ucrt sdk/include/um sdk/include/shared)
  string(APPEND CMAKE_C_FLAGS_INIT " /imsvc ${WINDOWS_SDK}/${dir}")
  string(APPEND CMAKE_CXX_FLAGS_INIT " /imsvc ${WINDOWS_SDK}/${dir}")
endforeach()
foreach(type EXE SHARED MODULE)
  foreach(dir crt/lib sdk/lib/um sdk/lib/ucrt)
    string(APPEND CMAKE_${type}_LINKER_FLAGS_INIT " /libpath:${WINDOWS_SDK}/${dir}/x86_64")
  endforeach()
endforeach()
