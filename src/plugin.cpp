#include <cstdio>
#include <cstdlib>
#include <exception>
#include <memory>

#include <kj/exception.h>

#define REAPERAPI_IMPLEMENT
#include "reaper_api.hpp"

#include "main_thread.hpp"
#include "rpc_server.hpp"

namespace {

constexpr const char *default_address = "127.0.0.1:47800";

std::unique_ptr<reabridge::MainThread> main_thread;
std::unique_ptr<reabridge::RpcServer> server;

const char *listen_address() {
    const char *address = std::getenv("REABRIDGE_LISTEN");
    return address && *address ? address : default_address;
}

} // namespace

extern "C" REAPER_PLUGIN_DLL_EXPORT int
REAPER_PLUGIN_ENTRYPOINT(REAPER_PLUGIN_HINSTANCE instance,
                         reaper_plugin_info_t *rec) {
    if (!rec) {
        // The server goes first, so that no job is queued for the main thread
        // once it is gone.
        server.reset();
        main_thread.reset();
        std::fprintf(stderr, "reabridge: unloaded\n");
        return 0;
    }
    // Functions this REAPER lacks stay null, and calling them over RPC fails;
    // the bridge itself needs these.
    REAPERAPI_LoadAPI(rec->GetFunc);
    if (rec->caller_version != REAPER_PLUGIN_VERSION || !GetAppVersion ||
        !GetMainHwnd || !EnumProjects || !ValidatePtr2) {
        std::fprintf(stderr, "reabridge: incompatible REAPER plug-in API\n");
        return 0;
    }
    const char *address = listen_address();
    try {
        main_thread =
            std::make_unique<reabridge::MainThread>(instance, GetMainHwnd());
        server = std::make_unique<reabridge::RpcServer>(address, *main_thread);
    } catch (const kj::Exception &e) {
        std::fprintf(stderr, "reabridge: cannot start on %s: %s\n", address,
                     e.getDescription().cStr());
    } catch (const std::exception &e) {
        std::fprintf(stderr, "reabridge: cannot start on %s: %s\n", address,
                     e.what());
    }
    if (!server) {
        main_thread.reset();
        return 0;
    }
    std::fprintf(stderr, "reabridge: loaded into REAPER %s, listening on %s\n",
                 GetAppVersion(), address);
    return 1;
}
