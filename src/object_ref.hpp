#pragma once

#include <functional>
#include <memory>
#include <string>

#include "reaper_api.hpp"

namespace reabridge {

// Refers to one of REAPER's objects by its identity, not only by its address.
//
// REAPER frees and recreates objects when they are deleted, undone and redone,
// and reuses their addresses for other objects, so a live pointer need not be
// the object it was. The GUID REAPER gives an object stays, so it decides which
// object is meant. Objects that are no part of a project have no GUID; those
// belong to the reference, which destroys them. Use on the main thread only,
// except for make_object_ref.
class ObjectRef {
  public:
    using Destroy = void (*)(void *);

    // type is the C type, such as "MediaTrack*". Refers to nothing until bound.
    explicit ObjectRef(const char *type) : type_(type) {}
    ~ObjectRef();

    ObjectRef(const ObjectRef &) = delete;
    ObjectRef &operator=(const ObjectRef &) = delete;

    // Refers to the object at pointer from now on, or to nothing if it is null.
    void bind(void *pointer);

    // Refers to the object at pointer, which was just created, and destroys it
    // in the end. It reads from what parent refers to, so it is of no use any
    // more when that is gone or recreated elsewhere.
    void own(void *pointer, Destroy destroy, std::shared_ptr<ObjectRef> parent);

    // Destroys an owned object now.
    void destroy();

    // Leaves the owned object to the project it has become a part of.
    void release();

    bool owns() const { return destroy_ != nullptr; }

    // The present address of the object. Throws when it no longer exists, or
    // when nothing was bound.
    void *get();

  private:
    const char *type_;
    ReaProject *project_ = nullptr;
    void *pointer_ = nullptr;
    std::string guid_; // empty if REAPER gives the object none

    Destroy destroy_ = nullptr; // null unless the object is owned
    std::shared_ptr<ObjectRef> parent_;
    void *parent_pointer_ = nullptr;
};

// Runs a function on REAPER's main thread some time later.
using Post = std::function<void(std::function<void()>)>;

// Makes a reference that can be released on any thread: an owned object is
// destroyed on the main thread.
std::shared_ptr<ObjectRef> make_object_ref(const char *type, const Post &post);

// SetMediaItemTake_Source, which gives an owned source to the take, and leaves
// the one it replaces to its caller, here to be destroyed.
bool set_take_source(ObjectRef &take, ObjectRef &source);

// The address to pass to REAPER for a parameter given ref, where a missing one
// is a null pointer if the parameter allows it.
void *address_of(const std::shared_ptr<ObjectRef> &ref, bool nullable);

} // namespace reabridge
