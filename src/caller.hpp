#pragma once

#include <algorithm>
#include <cstring>
#include <exception>
#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <type_traits>

#include <kj/async.h>
#include <kj/debug.h>

namespace reabridge {

// A call to REAPER, to be run on the main thread. Given a reason to skip
// it, it answers its client with that instead of running. Returns what made it
// fail, if anything. Only the first run answers the client.
using Job =
    std::function<kj::Maybe<kj::Exception>(kj::Maybe<const kj::Exception &>)>;

// Room for REAPER to write a text into, which may first hold one for it to
// read. It is not cleared, so a large one costs little beyond what is written.
class Buffer {
  public:
    explicit Buffer(std::size_t size, std::string_view text = {})
        : data_(new char[size + 1]), size_(size) {
        std::size_t kept = std::min(text.size(), size - 1);
        std::memcpy(data_.get(), text.data(), kept);
        data_[kept] = '\0';
        data_[size] = '\0'; // past what REAPER is told it may use
    }

    char *data() { return data_.get(); }
    std::size_t size() const { return size_; }
    const char *c_str() const { return data_.get(); }
    // The first n bytes, for REAPER functions that write any bytes.
    std::string first(std::size_t n) const {
        return std::string(data_.get(), std::min(n, size_));
    }

  private:
    std::unique_ptr<char[]> data_;
    std::size_t size_;
};

// What the calls on a Reaper capability must answer not to be errors.
struct Expectation {
    // REAPER must not report failure through the return value.
    bool success = false;
    // The first text answered must be this one, where nullopt stands for none.
    std::optional<std::optional<std::string>> text;

    template <typename T>
    void check_result(const char *function, const T &result) const {
        bool failed = false;
        if constexpr (std::is_same_v<T, bool>)
            failed = !result;
        else if constexpr (std::is_same_v<T, int>)
            failed = result < 0;
        else if constexpr (std::is_pointer_v<T>)
            failed = result == nullptr;
        KJ_REQUIRE(!(success && failed), "REAPER reported a failure", function);
    }

    void check_text(const char *function, const char *answered) const {
        if (!text)
            return;
        bool matches = answered ? *text == answered : !*text;
        KJ_REQUIRE(matches, "what was read earlier has changed", function);
    }
};

// Decides when the calls that arrive at a Reaper capability run. Used on the
// RPC thread.
class Caller {
  public:
    // The place of one call among the others, taken when the call arrives,
    // before its handles are resolved. Destroying it without having run
    // anything means the call could not be prepared.
    class Turn {
      public:
        virtual ~Turn() = default;
        virtual void run(Job job) = 0;
    };

    virtual ~Caller() = default;
    virtual std::shared_ptr<Turn> take_turn(const char *function) = 0;

    virtual Expectation expectation() const { return {}; }
};

// Runs f in turn, and resolves in the calling thread's event loop with what f
// returns or rejects with what it throws.
template <typename F>
auto run_in(Caller::Turn &turn, F f) -> kj::Promise<std::invoke_result_t<F>> {
    using Result = std::invoke_result_t<F>;
    auto paf = kj::newPromiseAndCrossThreadFulfiller<Result>();
    // std::function copies what it holds, and neither of these can be copied.
    auto fulfiller =
        std::make_shared<kj::Own<kj::CrossThreadPromiseFulfiller<Result>>>(
            kj::mv(paf.fulfiller));
    auto function = std::make_shared<F>(std::move(f));
    turn.run([function, fulfiller](kj::Maybe<const kj::Exception &> skipped)
                 -> kj::Maybe<kj::Exception> {
        KJ_IF_MAYBE (reason, skipped) {
            (*fulfiller)->reject(kj::cp(*reason));
            return nullptr;
        }
        auto fail = [&](kj::Exception e) -> kj::Maybe<kj::Exception> {
            (*fulfiller)->reject(kj::cp(e));
            return kj::mv(e);
        };
        try {
            F fresh = *function; // running it may use up what it holds
            (*fulfiller)->fulfill(fresh());
            return nullptr;
        } catch (const kj::Exception &e) {
            return fail(kj::cp(e));
        } catch (const std::exception &e) {
            return fail(KJ_EXCEPTION(FAILED, e.what()));
        }
    });
    return kj::mv(paf.promise);
}

} // namespace reabridge
