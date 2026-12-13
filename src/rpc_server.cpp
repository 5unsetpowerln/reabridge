#include "rpc_server.hpp"

#include <future>
#include <thread>

#include <capnp/rpc-twoparty.h>
#include <kj/async-io.h>
#include <kj/exception.h>

#include "batch.hpp"
#include "bridge.capnp.h"
#include "main_thread.hpp"
#include "reaper_server.hpp"

namespace reabridge {
namespace {

// Runs each call on its own, on the main thread.
class DirectCaller final : public Caller {
  public:
    explicit DirectCaller(MainThread &main_thread)
        : main_thread_(main_thread) {}
    std::shared_ptr<Turn> take_turn(const char *) override {
        return main_thread_.take_turn();
    }

  private:
    MainThread &main_thread_;
};

class BridgeServer final : public rpc::Bridge::Server {
  public:
    explicit BridgeServer(MainThread &main_thread)
        : main_thread_(main_thread),
          reaper_(make_reaper_server(
              std::make_unique<DirectCaller>(main_thread), handles_)) {}

  protected:
    kj::Promise<void> reaper(ReaperContext context) override {
        context.getResults().setReaper(reaper_);
        return kj::READY_NOW;
    }

    kj::Promise<void> batch(BatchContext context) override {
        context.getResults().setBatch(
            make_batch_server(main_thread_, handles_));
        return kj::READY_NOW;
    }

  private:
    MainThread &main_thread_;
    std::shared_ptr<HandleSets> handles_ =
        make_handle_sets([&main_thread = main_thread_](auto job) {
            main_thread.post(std::move(job));
        });
    rpc::Reaper::Client reaper_;
};

} // namespace

struct RpcServer::Thread {
    // Filled by the server thread once it listens, so that the destructor can
    // ask it to stop.
    const kj::Executor *executor = nullptr;
    kj::Own<kj::PromiseFulfiller<void>> stop;
    std::thread thread;
};

RpcServer::RpcServer(const std::string &address, MainThread &main_thread)
    : thread_(std::make_unique<Thread>()) {
    // What made listening fail. KJ's exceptions abort when the thread that
    // destroys them did not throw them, so a copy is passed on and not the one
    // that was caught.
    std::promise<kj::Maybe<kj::Exception>> listening;
    auto listened = listening.get_future();
    thread_->thread = std::thread([this, address, &main_thread,
                                   listening = std::move(listening)]() mutable {
        try {
            auto io = kj::setupAsyncIo();
            auto addr = io.provider->getNetwork().parseAddress(address).wait(
                io.waitScope);
            auto listener = addr->listen();
            capnp::TwoPartyServer server(kj::heap<BridgeServer>(main_thread));
            auto stopped = kj::newPromiseAndFulfiller<void>();
            thread_->executor = &kj::getCurrentThreadExecutor();
            thread_->stop = kj::mv(stopped.fulfiller);
            listening.set_value(nullptr);
            server.listen(*listener)
                .exclusiveJoin(kj::mv(stopped.promise))
                .wait(io.waitScope);
        } catch (...) {
            try {
                listening.set_value(kj::getCaughtExceptionAsKj());
            } catch (const std::future_error &) {
                // The failure happened after listening started; the destructor
                // is already stopping.
            }
        }
    });
    auto failure = listened.get();
    KJ_IF_MAYBE (e, failure) {
        thread_->thread.join();
        kj::throwFatalException(kj::mv(*e));
    }
}

RpcServer::~RpcServer() {
    thread_->executor->executeSync([this] { thread_->stop->fulfill(); });
    thread_->thread.join();
}

} // namespace reabridge
