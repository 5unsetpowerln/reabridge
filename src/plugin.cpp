#include <cstdio>
#include <cstdlib>
#include <exception>
#include <memory>

#include <kj/exception.h>

#include "reaper_plugin.h"

#define REAPERAPI_IMPLEMENT
#define REAPERAPI_MINIMAL
#define REAPERAPI_WANT_GetAppVersion
#include "reaper_plugin_functions.h"

#include "rpc_server.hpp"

namespace {

constexpr const char* default_address = "127.0.0.1:47800";

std::unique_ptr<reabridge::RpcServer> server;

const char* listen_address()
{
  const char* address = std::getenv("REABRIDGE_LISTEN");
  return address && *address ? address : default_address;
}

} // namespace

extern "C" REAPER_PLUGIN_DLL_EXPORT int REAPER_PLUGIN_ENTRYPOINT(REAPER_PLUGIN_HINSTANCE, reaper_plugin_info_t* rec)
{
  if (!rec) {
    server.reset();
    std::fprintf(stderr, "reabridge: unloaded\n");
    return 0;
  }
  if (rec->caller_version != REAPER_PLUGIN_VERSION || REAPERAPI_LoadAPI(rec->GetFunc) != 0) {
    std::fprintf(stderr, "reabridge: incompatible REAPER plug-in API\n");
    return 0;
  }
  const char* address = listen_address();
  try {
    server = std::make_unique<reabridge::RpcServer>(address);
  } catch (const kj::Exception& e) {
    std::fprintf(stderr, "reabridge: cannot listen on %s: %s\n", address, e.getDescription().cStr());
    return 0;
  } catch (const std::exception& e) {
    std::fprintf(stderr, "reabridge: cannot listen on %s: %s\n", address, e.what());
    return 0;
  }
  std::fprintf(stderr, "reabridge: loaded into REAPER %s, listening on %s\n", GetAppVersion(), address);
  return 1;
}
