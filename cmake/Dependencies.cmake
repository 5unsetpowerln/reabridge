include(FetchContent)

set(REAPER_SDK_COMMIT 61cc0d4ada1e4d8438186ed8ba5e5f9d72b148b9) # sdk updates 7.86
set(WDL_COMMIT 7e9c721bfc2a0bd0a439f9dac60bdd2c66612b41)

FetchContent_Declare(reaper_sdk
  URL https://github.com/justinfrankel/reaper-sdk/archive/${REAPER_SDK_COMMIT}.tar.gz
)
FetchContent_MakeAvailable(reaper_sdk)

FetchContent_Declare(wdl
  URL https://github.com/justinfrankel/WDL/archive/${WDL_COMMIT}.tar.gz
  SOURCE_SUBDIR do-not-add-subdirectory
)
FetchContent_MakeAvailable(wdl)

set(REAPER_SDK_INCLUDE_DIR ${reaper_sdk_SOURCE_DIR}/sdk)
# reaper_plugin.h includes "../WDL/swell/swell.h", which resolves against this directory.
set(WDL_INCLUDE_DIR ${wdl_SOURCE_DIR}/WDL)
set(SWELL_DIR ${wdl_SOURCE_DIR}/WDL/swell)

set(CAPNPROTO_VERSION 1.6.1)
set(BUILD_TESTING OFF CACHE BOOL "" FORCE)
set(WITH_OPENSSL OFF CACHE STRING "" FORCE)
set(WITH_ZLIB OFF CACHE STRING "" FORCE)
FetchContent_Declare(capnproto
  URL https://github.com/capnproto/capnproto/archive/refs/tags/v${CAPNPROTO_VERSION}.tar.gz
  SOURCE_SUBDIR c++
  EXCLUDE_FROM_ALL
)
FetchContent_MakeAvailable(capnproto)
set(CAPNP_SCHEMA_INCLUDE_DIR ${capnproto_SOURCE_DIR}/c++/src)
