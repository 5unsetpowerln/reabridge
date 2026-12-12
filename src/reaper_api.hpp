#pragma once

// Declares the REAPER API functions the plug-in uses. Exactly one source file defines
// REAPERAPI_IMPLEMENT before including this, to own the function pointers.
#include "reaper_plugin.h"

#define REAPERAPI_MINIMAL
#define REAPERAPI_WANT_GetAppVersion
#define REAPERAPI_WANT_GetMainHwnd
#include "reaper_plugin_functions.h"
