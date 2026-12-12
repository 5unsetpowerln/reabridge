#pragma once

#include <capnp/capability.h>
#include <kj/async.h>
#include <kj/debug.h>

namespace reabridge {

// Hands out REAPER's objects (tracks, items and so on) as capabilities, and
// turns the capabilities a client passes back into the pointers they were made
// from. Used on the RPC thread only.
template <typename Interface> class HandleSet {
  public:
    typename Interface::Client wrap(void *pointer) {
        return set_.add(kj::heap<Server>(pointer));
    }

    // Resolves to the pointer behind client, or to nullptr when there is no
    // client.
    kj::Promise<void *> resolve(kj::Maybe<typename Interface::Client> client) {
        KJ_IF_MAYBE (c, client) {
            return set_.getLocalServer(*c).then(
                [](kj::Maybe<typename Interface::Server &> server) -> void * {
                    KJ_IF_MAYBE (s, server) {
                        return static_cast<Server &>(*s).pointer;
                    }
                    KJ_FAIL_REQUIRE("the handle was not made by this server");
                });
        }
        return static_cast<void *>(nullptr);
    }

  private:
    class Server final : public Interface::Server {
      public:
        explicit Server(void *p) : pointer(p) {}
        void *const pointer;
    };

    capnp::CapabilityServerSet<Interface> set_;
};

// Throws unless pointer is a live object of type ("MediaTrack*" and so on) in
// an open project. Call on the main thread.
void check_handle(void *pointer, const char *type, bool nullable);

} // namespace reabridge
