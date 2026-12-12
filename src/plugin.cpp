#include <cstdio>

#include "reaper_plugin.h"

#define REAPERAPI_IMPLEMENT
#define REAPERAPI_MINIMAL
#define REAPERAPI_WANT_GetAppVersion
#include "reaper_plugin_functions.h"

extern "C" REAPER_PLUGIN_DLL_EXPORT int REAPER_PLUGIN_ENTRYPOINT(REAPER_PLUGIN_HINSTANCE, reaper_plugin_info_t* rec)
{
  if (!rec) {
    std::fprintf(stderr, "reabridge: unloaded\n");
    return 0;
  }
  if (rec->caller_version != REAPER_PLUGIN_VERSION || REAPERAPI_LoadAPI(rec->GetFunc) != 0) {
    std::fprintf(stderr, "reabridge: incompatible REAPER plug-in API\n");
    return 0;
  }
  std::fprintf(stderr, "reabridge: loaded into REAPER %s\n", GetAppVersion());
  return 1;
}
