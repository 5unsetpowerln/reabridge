#include <cstdio>
#include <cstdlib>
#include <exception>
#include <utility>

#include <kj/exception.h>

#define REAPERAPI_IMPLEMENT
#include "reaper_api.hpp"

#include "main_thread.hpp"
#include "rpc_server.hpp"

namespace {

// Every network interface, without authentication: whoever reaches the port
// controls REAPER. The environment variable REABRIDGE_LISTEN gives another.
constexpr const char *default_address = "0.0.0.0:47800";

struct Bridge {
    explicit Bridge(REAPER_PLUGIN_HINSTANCE instance, const char *address)
        : main_thread(instance, GetMainHwnd()), server(address, main_thread) {}

    // The server goes first, so that no job is queued for the main thread once
    // it is gone.
    reabridge::MainThread main_thread;
    reabridge::RpcServer server;
};

// Not destroyed with the other statics: by then Windows has ended the server's
// thread, and waiting for it would keep REAPER from quitting.
Bridge *bridge = nullptr;

void stop() {
    if (!bridge)
        return;
    delete std::exchange(bridge, nullptr);
    std::fprintf(stderr, "reabridge: stopped\n");
}

const char *listen_address() {
    const char *address = std::getenv("REABRIDGE_LISTEN");
    return address && *address ? address : default_address;
}

} // namespace

extern "C" REAPER_PLUGIN_DLL_EXPORT int
REAPER_PLUGIN_ENTRYPOINT(REAPER_PLUGIN_HINSTANCE instance,
                         reaper_plugin_info_t *rec) {
    if (!rec) {
        stop();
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
        bridge = new Bridge(instance, address);
    } catch (const kj::Exception &e) {
        std::fprintf(stderr, "reabridge: cannot start on %s: %s\n", address,
                     e.getDescription().cStr());
    } catch (const std::exception &e) {
        std::fprintf(stderr, "reabridge: cannot start on %s: %s\n", address,
                     e.what());
    }
    if (!bridge)
        return 0;
    rec->Register("atexit", reinterpret_cast<void *>(stop));
    std::fprintf(stderr, "reabridge: loaded into REAPER %s, listening on %s\n",
                 GetAppVersion(), address);
    return 1;
}
