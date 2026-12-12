#pragma once

// Declares every function of REAPER's API. src/plugin.cpp defines
// REAPERAPI_IMPLEMENT before including this, to own the function pointers. A
// function missing from the running REAPER is null.
#include "reaper_plugin.h"
#include "reaper_plugin_functions.h"
