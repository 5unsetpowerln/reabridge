#pragma once

#include <deque>
#include <exception>
#include <functional>
#include <memory>
#include <mutex>
#include <type_traits>

#include <kj/async.h>
#include <kj/debug.h>

#include "reaper_plugin.h"

namespace reabridge {

// Runs functions on REAPER's main thread, where REAPER's API may be called, on
// behalf of other threads.
class MainThread {
  public:
    // Must be constructed and destroyed on the main thread.
    MainThread(REAPER_PLUGIN_HINSTANCE instance, HWND main_window);
    ~MainThread();

    MainThread(const MainThread &) = delete;
    MainThread &operator=(const MainThread &) = delete;

    // Queues job and wakes the main thread. Callable from any thread.
    void post(std::function<void()> job);

    // Runs f on the main thread and resolves, in the calling thread's event
    // loop, with what f returns or rejects with what it throws.
    template <typename F>
    auto run(F f) -> kj::Promise<std::invoke_result_t<F>> {
        using Result = std::invoke_result_t<F>;
        auto paf = kj::newPromiseAndCrossThreadFulfiller<Result>();
        post([f = std::move(f),
              fulfiller = std::make_shared<
                  kj::Own<kj::CrossThreadPromiseFulfiller<Result>>>(
                  kj::mv(paf.fulfiller))]() mutable {
            try {
                if constexpr (std::is_void_v<Result>) {
                    f();
                    (*fulfiller)->fulfill();
                } else {
                    (*fulfiller)->fulfill(f());
                }
            } catch (const kj::Exception &e) {
                (*fulfiller)->reject(kj::cp(e));
            } catch (const std::exception &e) {
                (*fulfiller)->reject(KJ_EXCEPTION(FAILED, e.what()));
            }
        });
        return kj::mv(paf.promise);
    }

  private:
    static INT_PTR CALLBACK window_proc(HWND window, UINT message,
                                        WPARAM wparam, LPARAM lparam);
    void drain();

    HWND window_ = nullptr;
    std::mutex mutex_;
    std::deque<std::function<void()>> jobs_;
};

} // namespace reabridge
