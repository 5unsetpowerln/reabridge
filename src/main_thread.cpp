#include "main_thread.hpp"

namespace reabridge {
namespace {

constexpr UINT wake_message = WM_USER + 0x52b;

} // namespace

MainThread::MainThread(REAPER_PLUGIN_HINSTANCE instance, HWND main_window) {
    // A window that is never shown; posting a message to it gets drain() called
    // from REAPER's message loop.
    window_ = CreateDialogParam(instance, nullptr, main_window, window_proc, 0);
}

MainThread::~MainThread() { DestroyWindow(window_); }

void MainThread::post(std::function<void()> job) {
    bool was_empty;
    {
        std::lock_guard lock(mutex_);
        was_empty = jobs_.empty();
        jobs_.push_back(std::move(job));
    }
    // One wake-up drains every job queued until then.
    if (was_empty)
        PostMessage(window_, wake_message, 0, reinterpret_cast<LPARAM>(this));
}

void MainThread::drain() {
    std::deque<std::function<void()>> jobs;
    {
        std::lock_guard lock(mutex_);
        jobs.swap(jobs_);
    }
    for (auto &job : jobs)
        job();
}

INT_PTR CALLBACK MainThread::window_proc(HWND, UINT message, WPARAM,
                                         LPARAM lparam) {
    if (message != wake_message)
        return 0;
    reinterpret_cast<MainThread *>(lparam)->drain();
    return 1;
}

} // namespace reabridge
