#pragma once

#include <memory>

#include "bridge.capnp.h"
#include "reaper_server.hpp"

namespace reabridge {

class MainThread;

kj::Own<rpc::Batch::Server>
make_batch_server(MainThread &main_thread, std::shared_ptr<HandleSets> handles);

} // namespace reabridge
