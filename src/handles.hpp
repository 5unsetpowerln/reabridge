#pragma once

#include <memory>

#include <capnp/capability.h>
#include <kj/async.h>
#include <kj/debug.h>

#include "object_ref.hpp"

namespace reabridge {

// Hands out references to REAPER's objects (tracks, items and so on) as
// capabilities, and turns the capabilities a client passes back into the
// references they were made from. Used on the RPC thread only.
template <typename Interface> class HandleSet {
  public:
    using Ref = std::shared_ptr<ObjectRef>;

    typename Interface::Client wrap(Ref ref) {
        return set_.add(kj::heap<Server>(std::move(ref)));
    }

    // Resolves to the reference behind client, or to null when there is no
    // client.
    kj::Promise<Ref> resolve(kj::Maybe<typename Interface::Client> client) {
        KJ_IF_MAYBE (c, client) {
            return set_.getLocalServer(*c).then(
                [](kj::Maybe<typename Interface::Server &> server) -> Ref {
                    KJ_IF_MAYBE (s, server) {
                        return static_cast<Server &>(*s).ref;
                    }
                    KJ_FAIL_REQUIRE("the handle was not made by this server");
                });
        }
        return Ref();
    }

  private:
    class Server final : public Interface::Server {
      public:
        explicit Server(Ref r) : ref(std::move(r)) {}
        const Ref ref;
    };

    capnp::CapabilityServerSet<Interface> set_;
};

} // namespace reabridge
