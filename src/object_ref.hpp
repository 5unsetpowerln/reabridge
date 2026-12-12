#pragma once

#include <memory>
#include <string>

#include "reaper_api.hpp"

namespace reabridge {

// Refers to one of REAPER's objects by its identity, not only by its address.
//
// REAPER frees and recreates objects when they are deleted, undone and redone,
// and reuses their addresses for other objects, so a live pointer need not be
// the object it was. The GUID REAPER gives an object stays, so it decides which
// object is meant. Use on the main thread only, except for construction.
class ObjectRef {
  public:
    // type is the C type, such as "MediaTrack*". Refers to nothing until bound.
    explicit ObjectRef(const char *type) : type_(type) {}

    // Refers to the object at pointer from now on.
    void bind(void *pointer);

    // The present address of the object. Throws when it no longer exists, or
    // when nothing was bound.
    void *get();

  private:
    const char *type_;
    ReaProject *project_ = nullptr;
    void *pointer_ = nullptr;
    std::string guid_; // empty for a project or a source, which have none
};

// The address to pass to REAPER for a parameter given ref, where a missing one
// is a null pointer if the parameter allows it.
void *address_of(const std::shared_ptr<ObjectRef> &ref, bool nullable);

} // namespace reabridge
