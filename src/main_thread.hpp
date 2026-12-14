#pragma once

#include <deque>
#include <functional>
#include <memory>
#include <mutex>
#include <type_traits>
#include <vector>

#include <kj/async.h>

#include "caller.hpp"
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

    // Queues job and wakes the main thread. Callable from any thread. Jobs
    // still queued in the end are dropped.
    void post(std::function<void()> job);

    // Calls poll now and then, until it returns true. Callable on the main
    // thread only. What still polls in the end is dropped.
    void poll(std::function<bool()> poll);

    // Runs f on the main thread and resolves, in the calling thread's event
    // loop, with what f returns or rejects with what it throws.
    template <typename F>
    auto run(F f) -> kj::Promise<std::invoke_result_t<F>> {
        return run_in(*take_turn(), std::move(f));
    }

    // A turn whose call is a job of its own.
    std::shared_ptr<Caller::Turn> take_turn();

  private:
    static INT_PTR CALLBACK window_proc(HWND window, UINT message,
                                        WPARAM wparam, LPARAM lparam);
    void drain();
    void run_polls();

    HWND window_ = nullptr;
    std::mutex mutex_;
    std::deque<std::function<void()>> jobs_;
    bool stopped_ = false;
    std::vector<std::function<bool()>> polls_; // used on the main thread only
};

} // namespace reabridge
