#include "rpc_server.hpp"

#include <future>
#include <stdexcept>
#include <thread>

#include <capnp/rpc-twoparty.h>
#include <kj/async-io.h>

#include "main_thread.hpp"
#include "reaper.capnp.h"
#include "reaper_api.hpp"

namespace reabridge {
namespace {

class ReaperImpl final : public Reaper::Server {
public:
  explicit ReaperImpl(MainThread& main_thread) : main_thread_(main_thread) {}

protected:
  kj::Promise<void> ping(PingContext context) override
  {
    context.getResults().setMessage(context.getParams().getMessage());
    return kj::READY_NOW;
  }

  kj::Promise<void> getAppVersion(GetAppVersionContext context) override
  {
    return main_thread_.run([] { return std::string(GetAppVersion()); }).then([context](std::string version) mutable {
      context.getResults().setVersion(version);
    });
  }

private:
  MainThread& main_thread_;
};

} // namespace

struct RpcServer::Thread {
  // Filled by the server thread once it listens, so that the destructor can ask it to stop.
  const kj::Executor* executor = nullptr;
  kj::Own<kj::PromiseFulfiller<void>> stop;
  std::thread thread;
};

RpcServer::RpcServer(const std::string& address, MainThread& main_thread) : thread_(std::make_unique<Thread>())
{
  std::promise<void> listening;
  auto listened = listening.get_future();
  thread_->thread = std::thread([this, address, &main_thread, listening = std::move(listening)]() mutable {
    try {
      auto io = kj::setupAsyncIo();
      auto addr = io.provider->getNetwork().parseAddress(address).wait(io.waitScope);
      auto listener = addr->listen();
      capnp::TwoPartyServer server(kj::heap<ReaperImpl>(main_thread));
      auto stopped = kj::newPromiseAndFulfiller<void>();
      thread_->executor = &kj::getCurrentThreadExecutor();
      thread_->stop = kj::mv(stopped.fulfiller);
      listening.set_value();
      server.listen(*listener).exclusiveJoin(kj::mv(stopped.promise)).wait(io.waitScope);
    } catch (...) {
      try {
        listening.set_exception(std::current_exception());
      } catch (const std::future_error&) {
        // The failure happened after listening started; the destructor is already stopping.
      }
    }
  });
  try {
    listened.get();
  } catch (...) {
    thread_->thread.join();
    throw;
  }
}

RpcServer::~RpcServer()
{
  thread_->executor->executeSync([this] { thread_->stop->fulfill(); });
  thread_->thread.join();
}

} // namespace reabridge
