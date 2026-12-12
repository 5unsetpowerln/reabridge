#pragma once

#include <memory>
#include <string>

namespace reabridge {

class MainThread;

// Serves the Reaper interface over Cap'n Proto RPC on a thread of its own.
class RpcServer {
  public:
    // Starts listening on address (such as "127.0.0.1:47800"), running REAPER's
    // API on main_thread. Throws if it cannot listen. main_thread must outlive
    // the server.
    RpcServer(const std::string &address, MainThread &main_thread);
    // Stops the server thread and closes every connection.
    ~RpcServer();

    RpcServer(const RpcServer &) = delete;
    RpcServer &operator=(const RpcServer &) = delete;

  private:
    struct Thread;
    std::unique_ptr<Thread> thread_;
};

} // namespace reabridge
