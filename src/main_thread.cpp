#include "main_thread.hpp"

#include <stdexcept>
#include <utility>

namespace reabridge {
namespace {

constexpr UINT wake_message = WM_USER + 0x52b;
constexpr UINT poll_interval = 100; // milliseconds

class PostingTurn final : public Caller::Turn {
  public:
    explicit PostingTurn(MainThread &main_thread) : main_thread_(main_thread) {}
    void run(Job job) override {
        main_thread_.post([job = std::move(job)] { job(nullptr); });
    }

  private:
    MainThread &main_thread_;
};

} // namespace

MainThread::MainThread(REAPER_PLUGIN_HINSTANCE instance, HWND main_window) {
    // A window that is never shown; posting a message to it gets drain() called
    // from REAPER's message loop.
#ifdef _WIN32
    alignas(DWORD) static constexpr struct {
        DLGTEMPLATE dialog{.style = WS_POPUP};
        WORD menu = 0, window_class = 0, title = 0;
    } empty;
    window_ = CreateDialogIndirectParam(instance, &empty.dialog, main_window,
                                        window_proc, 0);
#else
    // SWELL makes an empty dialog when there is no template.
    window_ = CreateDialogParam(instance, nullptr, main_window, window_proc, 0);
#endif
    if (!window_)
        throw std::runtime_error("cannot create a window for its messages");
}

MainThread::~MainThread() {
    DestroyWindow(window_);
    std::deque<std::function<void()>> dropped;
    {
        std::lock_guard lock(mutex_);
        stopped_ = true;
        dropped.swap(jobs_);
    }
    polls_.clear();
    // What these held may post another job while they are destroyed here.
}

void MainThread::post(std::function<void()> job) {
    bool was_empty;
    {
        std::lock_guard lock(mutex_);
        if (stopped_)
            return;
        was_empty = jobs_.empty();
        jobs_.push_back(std::move(job));
    }
    // One wake-up drains every job queued until then.
    if (was_empty)
        PostMessage(window_, wake_message, 0, reinterpret_cast<LPARAM>(this));
}

std::shared_ptr<Caller::Turn> MainThread::take_turn() {
    return std::make_shared<PostingTurn>(*this);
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

void MainThread::poll(std::function<bool()> poll) {
    polls_.push_back(std::move(poll));
    SetTimer(window_, reinterpret_cast<UINT_PTR>(this), poll_interval, nullptr);
}

void MainThread::run_polls() {
    // A poll may open a window that waits for the user, and messages are
    // handled meanwhile. Without the timer, no other round begins within this.
    KillTimer(window_, reinterpret_cast<UINT_PTR>(this));
    auto polls = std::exchange(polls_, {});
    for (auto &each : polls)
        if (!each())
            poll(std::move(each));
}

INT_PTR CALLBACK MainThread::window_proc(HWND, UINT message, WPARAM wparam,
                                         LPARAM lparam) {
    if (message == WM_TIMER) { // set by poll()
        reinterpret_cast<MainThread *>(wparam)->run_polls();
        return 1;
    }
    if (message != wake_message)
        return 0;
    reinterpret_cast<MainThread *>(lparam)->drain();
    return 1;
}

} // namespace reabridge
