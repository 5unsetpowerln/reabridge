#pragma once

#include <memory>
#include <string>

namespace reabridge {

// Serves the Reaper interface over Cap'n Proto RPC on a thread of its own.
class RpcServer {
public:
  // Starts listening on address (such as "127.0.0.1:47800"). Throws if it cannot listen.
  explicit RpcServer(const std::string& address);
  // Stops the server thread and closes every connection.
  ~RpcServer();

  RpcServer(const RpcServer&) = delete;
  RpcServer& operator=(const RpcServer&) = delete;

private:
  struct Thread;
  std::unique_ptr<Thread> thread_;
};

} // namespace reabridge
