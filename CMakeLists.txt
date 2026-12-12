cmake_minimum_required(VERSION 3.25)
project(reabridge LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_VISIBILITY_PRESET hidden)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

include(cmake/Dependencies.cmake)

add_library(reaper_reabridge SHARED src/plugin.cpp)
# REAPER loads only extension plug-ins whose file name starts with "reaper_".
set_target_properties(reaper_reabridge PROPERTIES PREFIX "")
target_include_directories(reaper_reabridge PRIVATE ${REAPER_SDK_INCLUDE_DIR} ${WDL_INCLUDE_DIR})

if(NOT WIN32)
  # On Linux and macOS the SWELL functions are provided by REAPER and resolved at load time.
  target_compile_definitions(reaper_reabridge PRIVATE SWELL_PROVIDED_BY_APP)
  target_sources(reaper_reabridge PRIVATE ${SWELL_DIR}/swell-modstub-generic.cpp)
endif()
