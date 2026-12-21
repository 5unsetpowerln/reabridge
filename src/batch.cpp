#include "batch.hpp"

#include <cstdio>
#include <deque>

#include "caller.hpp"
#include "main_thread.hpp"

namespace reabridge {
namespace {

// Calls in the order they arrived. Filled on the RPC thread, then run on the
// main thread once nothing is added any more.
struct Recording {
    struct Step {
        const char *function;
        bool expects; // an answer, rather than only to succeed
        Job job;      // empty when the call could not be prepared
    };

    std::deque<Step> checks;
    std::deque<Step> calls;
    std::deque<Step> cleanup;
    std::deque<Step> recovery;

    bool closed = false;
    int unprepared = 0; // calls that took a turn and have not used it
    kj::Maybe<kj::Own<kj::PromiseFulfiller<void>>> prepared;

    // Resolves once every recorded call is prepared. No call can be added
    // after this.
    kj::Promise<void> close() {
        KJ_REQUIRE(!closed, "the batch was already run");
        closed = true;
        if (unprepared == 0)
            return kj::READY_NOW;
        auto paf = kj::newPromiseAndFulfiller<void>();
        prepared = kj::mv(paf.fulfiller);
        return kj::mv(paf.promise);
    }

    void run();

    // For a batch that is deferred. Runs it unless an expected answer is still
    // missing, and returns whether it is done with.
    bool try_run();

  private:
    void run_calls();
};

kj::Maybe<kj::Exception> run_step(Recording::Step &step) {
    if (!step.job)
        return KJ_EXCEPTION(FAILED, "a call of the batch had a bad argument",
                            step.function);
    auto failure = step.job(nullptr);
    KJ_IF_MAYBE (e, failure) {
        e->setDescription(kj::str(step.function, ": ", e->getDescription()));
    }
    return failure;
}

void skip_all(std::deque<Recording::Step> &steps, const char *why) {
    for (auto &step : steps)
        if (step.job)
            step.job(KJ_EXCEPTION(FAILED, why));
}

// Runs steps until one fails, and skips the others.
kj::Maybe<kj::Exception> run_until_failure(std::deque<Recording::Step> &steps) {
    kj::Maybe<kj::Exception> failure;
    for (auto &step : steps) {
        if (failure == nullptr)
            failure = run_step(step);
        else if (step.job)
            step.job(KJ_EXCEPTION(FAILED, "skipped, as an earlier call of the "
                                          "batch failed"));
    }
    return failure;
}

void Recording::run() {
    auto unmet = run_until_failure(checks);
    KJ_IF_MAYBE (e, unmet) {
        for (auto *steps : {&calls, &cleanup, &recovery})
            skip_all(*steps, "skipped, as a check of the batch failed");
        kj::throwFatalException(kj::mv(*e));
    }
    run_calls();
}

bool Recording::try_run() {
    for (auto &step : checks)
        if (run_step(step) != nullptr)
            return !step.expects || !step.job; // trying again cannot help
    try {
        run_calls();
    } catch (const kj::Exception &e) {
        std::fprintf(stderr, "reabridge: a deferred batch failed: %s\n",
                     e.getDescription().cStr());
    }
    return true;
}

void Recording::run_calls() {
    auto failure = run_until_failure(calls);
    auto run_all = [&](std::deque<Step> &steps) {
        for (auto &step : steps) {
            auto failed = run_step(step);
            if (failure == nullptr)
                failure = kj::mv(failed);
        }
    };
    run_all(cleanup);
    if (failure == nullptr) {
        skip_all(recovery, "not run, as the batch succeeded");
        return;
    }
    run_all(recovery);
    KJ_IF_MAYBE (e, failure) {
        kj::throwFatalException(kj::mv(*e));
    }
}

class RecordingCaller final : public Caller {
  public:
    RecordingCaller(std::shared_ptr<Recording> recording,
                    std::deque<Recording::Step> Recording::*steps,
                    Expectation expectation)
        : recording_(std::move(recording)), steps_(steps),
          expectation_(std::move(expectation)) {}

    std::shared_ptr<Turn> take_turn(const char *function) override {
        KJ_REQUIRE(!recording_->closed, "the batch was already run", function);
        auto &steps = (*recording_).*steps_;
        steps.push_back({function, expectation_.text.has_value(), {}});
        ++recording_->unprepared;
        return std::make_shared<RecordedTurn>(recording_, steps.back());
    }

    Expectation expectation() const override { return expectation_; }

  private:
    class RecordedTurn final : public Turn {
      public:
        // A deque keeps its elements in place while others are added.
        RecordedTurn(std::shared_ptr<Recording> recording,
                     Recording::Step &step)
            : recording_(std::move(recording)), step_(step) {}
        ~RecordedTurn() override { use(); }

        void run(Job job) override {
            step_.job = std::move(job);
            use();
        }

      private:
        void use() {
            if (!recording_)
                return;
            auto recording = std::move(recording_);
            recording_ = nullptr;
            if (--recording->unprepared == 0)
                KJ_IF_MAYBE (f, recording->prepared) {
                    (*f)->fulfill();
                }
        }

        std::shared_ptr<Recording> recording_;
        Recording::Step &step_;
    };

    std::shared_ptr<Recording> recording_;
    std::deque<Recording::Step> Recording::*steps_;
    Expectation expectation_;
};

// Runs its batch on the main thread once it is let go of, by its client or by
// the end of the connection.
class GuardServer final : public rpc::Guard::Server {
  public:
    GuardServer(MainThread &main_thread, std::shared_ptr<Recording> recording)
        : main_thread_(main_thread), recording_(std::move(recording)) {}

    ~GuardServer() {
        // Dropped when REAPER quits, as the server goes before the main thread.
        main_thread_.post([recording = std::move(recording_)] {
            recording->try_run();
        });
    }

  private:
    MainThread &main_thread_;
    std::shared_ptr<Recording> recording_;
};

class BatchServer final : public rpc::Batch::Server {
  public:
    BatchServer(MainThread &main_thread, std::shared_ptr<HandleSets> handles)
        : main_thread_(main_thread), handles_(std::move(handles)) {}

  protected:
    kj::Promise<void> calls(CallsContext context) override {
        auto results = context.getResults();
        results.setCheck(record(&Recording::checks, {}));
        results.setAttempt(record(&Recording::calls, {}));
        results.setRequire(record(&Recording::calls, {.success = true}));
        results.setCleanup(record(&Recording::cleanup, {}));
        results.setRecovery(record(&Recording::recovery, {}));
        return kj::READY_NOW;
    }

    kj::Promise<void> expect(ExpectContext context) override {
        auto params = context.getParams();
        std::optional<std::string> text;
        if (params.hasText())
            text = std::string(params.getText());
        context.getResults().setReaper(
            record(&Recording::checks, {.text = std::move(text)}));
        return kj::READY_NOW;
    }

    kj::Promise<void> run(RunContext) override {
        return recording_->close().then(
            [&main_thread = main_thread_, recording = recording_] {
                return main_thread
                    .run([recording] {
                        recording->run();
                        return true;
                    })
                    .ignoreResult();
            });
    }

    kj::Promise<void> guard(GuardContext context) override {
        return recording_->close()
            .then([&main_thread = main_thread_, recording = recording_] {
                return main_thread.run([recording] {
                    for (auto *steps :
                         {&recording->checks, &recording->calls,
                          &recording->cleanup, &recording->recovery})
                        skip_all(*steps, "the batch runs when its guard is let go");
                    return true;
                });
            })
            .then([context, &main_thread = main_thread_,
                   recording = recording_](bool) mutable {
                context.getResults().setGuard(
                    kj::heap<GuardServer>(main_thread, recording));
            });
    }

    kj::Promise<void> defer(DeferContext) override {
        return recording_->close().then(
            [&main_thread = main_thread_, recording = recording_] {
                return main_thread
                    .run([&main_thread, recording] {
                        for (auto *steps :
                             {&recording->checks, &recording->calls,
                              &recording->cleanup, &recording->recovery})
                            skip_all(*steps, "the batch was deferred");
                        if (!recording->try_run())
                            main_thread.poll(
                                [recording] { return recording->try_run(); });
                        return true;
                    })
                    .ignoreResult();
            });
    }

  private:
    rpc::Reaper::Client record(std::deque<Recording::Step> Recording::*steps,
                               Expectation expectation) {
        return make_reaper_server(
            std::make_unique<RecordingCaller>(recording_, steps,
                                              std::move(expectation)),
            handles_);
    }

    MainThread &main_thread_;
    std::shared_ptr<HandleSets> handles_;
    std::shared_ptr<Recording> recording_ = std::make_shared<Recording>();
};

} // namespace

kj::Own<rpc::Batch::Server>
make_batch_server(MainThread &main_thread,
                  std::shared_ptr<HandleSets> handles) {
    return kj::heap<BatchServer>(main_thread, std::move(handles));
}

} // namespace reabridge
