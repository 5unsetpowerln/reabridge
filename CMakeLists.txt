cmake_minimum_required(VERSION 3.25)
project(reabridge LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_VISIBILITY_PRESET hidden)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

include(cmake/Dependencies.cmake)
find_package(Python3 REQUIRED COMPONENTS Interpreter)

# The schema compiler runs on the machine that builds, so a build for another system takes the one
# that a build for this system (in CAPNP_TOOLS_DIR) made.
if(CMAKE_CROSSCOMPILING)
  set(CAPNP_TOOLS_DIR ${CMAKE_CURRENT_SOURCE_DIR}/build/_deps/capnproto-build/src/capnp
      CACHE PATH "Directory of the capnp and capnpc-c++ programs to run")
  set(CAPNP_TOOL ${CAPNP_TOOLS_DIR}/capnp)
  set(CAPNPC_CXX ${CAPNP_TOOLS_DIR}/capnpc-c++)
else()
  set(CAPNP_TOOL $<TARGET_FILE:capnp_tool>)
  set(CAPNPC_CXX $<TARGET_FILE:capnpc_cpp>)
endif()

set(GENERATED_DIR ${CMAKE_CURRENT_BINARY_DIR}/generated)
set(REAPER_SCHEMA ${CMAKE_CURRENT_SOURCE_DIR}/schema/reaper.capnp)
set(BRIDGE_SCHEMA ${CMAKE_CURRENT_SOURCE_DIR}/schema/bridge.capnp)
add_custom_command(
  OUTPUT ${GENERATED_DIR}/reaper.capnp.h ${GENERATED_DIR}/reaper.capnp.c++
         ${GENERATED_DIR}/bridge.capnp.h ${GENERATED_DIR}/bridge.capnp.c++
  COMMAND ${CMAKE_COMMAND} -E make_directory ${GENERATED_DIR}
  COMMAND ${CAPNP_TOOL} compile -I${CAPNP_SCHEMA_INCLUDE_DIR} --src-prefix=${CMAKE_CURRENT_SOURCE_DIR}/schema
          -o${CAPNPC_CXX}:${GENERATED_DIR} ${REAPER_SCHEMA} ${BRIDGE_SCHEMA}
  DEPENDS ${REAPER_SCHEMA} ${BRIDGE_SCHEMA} ${CAPNP_TOOL} ${CAPNPC_CXX}
)

set(REAPER_API_HEADER ${REAPER_SDK_INCLUDE_DIR}/reaper_plugin_functions.h)
add_custom_command(
  OUTPUT ${GENERATED_DIR}/reaper_server.cpp
  COMMAND ${CMAKE_COMMAND} -E make_directory ${GENERATED_DIR}
  COMMAND Python3::Interpreter ${CMAKE_CURRENT_SOURCE_DIR}/tools/generate.py server
          --header ${REAPER_API_HEADER} --schema ${REAPER_SCHEMA} --out ${GENERATED_DIR}/reaper_server.cpp
  DEPENDS tools/generate.py python/src/reabridge/naming.py ${REAPER_API_HEADER} ${REAPER_SCHEMA}
)

add_library(reaper_reabridge SHARED
  src/plugin.cpp
  src/batch.cpp
  src/main_thread.cpp
  src/object_ref.cpp
  src/rpc_server.cpp
  ${GENERATED_DIR}/reaper.capnp.c++
  ${GENERATED_DIR}/bridge.capnp.c++
  ${GENERATED_DIR}/reaper_server.cpp
)
# REAPER loads only extension plug-ins whose file name starts with "reaper_".
set_target_properties(reaper_reabridge PROPERTIES PREFIX "")
target_include_directories(reaper_reabridge PRIVATE ${REAPER_SDK_INCLUDE_DIR} ${WDL_INCLUDE_DIR} ${GENERATED_DIR} src)
target_link_libraries(reaper_reabridge PRIVATE CapnProto::capnp-rpc)
# windows.h and SWELL otherwise define min and max as macros, which break the C++ standard library.
target_compile_definitions(reaper_reabridge PRIVATE NOMINMAX)

if(NOT WIN32)
  # On Linux and macOS the SWELL functions are provided by REAPER and resolved at load time.
  target_compile_definitions(reaper_reabridge PRIVATE SWELL_PROVIDED_BY_APP)
  target_sources(reaper_reabridge PRIVATE ${SWELL_DIR}/swell-modstub-generic.cpp)
endif()
