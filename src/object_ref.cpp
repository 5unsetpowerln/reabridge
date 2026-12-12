#include "object_ref.hpp"

#include <functional>
#include <string_view>
#include <utility>

#include <kj/debug.h>

namespace reabridge {
namespace {

using namespace std::string_view_literals;

std::string guid_of(std::string_view type, void *pointer) {
    char guid[64] = "";
    if (type == "MediaTrack*"sv)
        GetSetMediaTrackInfo_String(static_cast<MediaTrack *>(pointer), "GUID",
                                    guid, false);
    else if (type == "MediaItem*"sv)
        GetSetMediaItemInfo_String(static_cast<MediaItem *>(pointer), "GUID",
                                   guid, false);
    else if (type == "MediaItem_Take*"sv)
        GetSetMediaItemTakeInfo_String(static_cast<MediaItem_Take *>(pointer),
                                       "GUID", guid, false);
    else if (type == "TrackEnvelope*"sv)
        GetSetEnvelopeInfo_String(static_cast<TrackEnvelope *>(pointer), "GUID",
                                  guid, false);
    return guid;
}

// Calls visit with every object of type in project until it returns true.
void visit_objects(ReaProject *project, std::string_view type,
                   const std::function<bool(void *)> &visit) {
    auto each_take = [&](const std::function<bool(MediaItem_Take *)> &f) {
        for (int i = 0; i < CountMediaItems(project); ++i) {
            MediaItem *item = GetMediaItem(project, i);
            for (int t = 0; t < CountTakes(item); ++t) {
                MediaItem_Take *take = GetTake(item, t);
                if (take && f(take)) // an empty take is null
                    return true;
            }
        }
        return false;
    };
    auto each_track = [&](const std::function<bool(MediaTrack *)> &f) {
        if (f(GetMasterTrack(project)))
            return true;
        for (int i = 0; i < CountTracks(project); ++i)
            if (f(GetTrack(project, i)))
                return true;
        return false;
    };

    if (type == "MediaTrack*"sv) {
        each_track(visit);
    } else if (type == "MediaItem*"sv) {
        for (int i = 0; i < CountMediaItems(project); ++i)
            if (visit(GetMediaItem(project, i)))
                return;
    } else if (type == "MediaItem_Take*"sv) {
        each_take(visit);
    } else if (type == "TrackEnvelope*"sv) {
        bool found = each_track([&](MediaTrack *track) {
            for (int i = 0; i < CountTrackEnvelopes(track); ++i)
                if (visit(GetTrackEnvelope(track, i)))
                    return true;
            return false;
        });
        if (found)
            return;
        each_take([&](MediaItem_Take *take) {
            for (int i = 0; i < CountTakeEnvelopes(take); ++i)
                if (visit(GetTakeEnvelope(take, i)))
                    return true;
            return false;
        });
    }
}

} // namespace

void ObjectRef::bind(void *pointer) {
    pointer_ = pointer;
    if (type_ == "ReaProject*"sv) {
        project_ = static_cast<ReaProject *>(pointer);
        return;
    }
    project_ = nullptr;
    for (int i = 0; ReaProject *project = EnumProjects(i, nullptr, 0); ++i) {
        if (ValidatePtr2(project, pointer, type_)) {
            project_ = project;
            guid_ = guid_of(type_, pointer);
            return;
        }
    }
}

ObjectRef::~ObjectRef() {
    if (owns() && pointer_)
        destroy_(pointer_);
}

void ObjectRef::own(void *pointer, Destroy destroy,
                    std::shared_ptr<ObjectRef> parent) {
    pointer_ = pointer;
    destroy_ = destroy;
    parent_ = std::move(parent);
    parent_pointer_ = parent_ ? parent_->get() : nullptr;
}

void ObjectRef::destroy() {
    KJ_REQUIRE(owns(), "REAPER destroys this object itself", type_);
    KJ_REQUIRE(pointer_, "the object was destroyed already", type_);
    destroy_(std::exchange(pointer_, nullptr));
}

void *ObjectRef::get() {
    if (owns()) {
        KJ_REQUIRE(pointer_, "the object was destroyed", type_);
        KJ_REQUIRE(!parent_ || parent_->get() == parent_pointer_,
                   "what the object was made from is not what it was", type_);
        return pointer_;
    }
    KJ_REQUIRE(pointer_, "the call that was to return this object found none",
               type_);
    // ValidatePtr2 ignores its first argument when asked about a project.
    KJ_REQUIRE(project_ && ValidatePtr2(nullptr, project_, "ReaProject*"),
               "the object no longer exists, nor its project", type_);
    if (type_ == "ReaProject*"sv)
        return pointer_;
    if (ValidatePtr2(project_, pointer_, type_) &&
        guid_of(type_, pointer_) == guid_)
        return pointer_;

    void *found = nullptr;
    if (!guid_.empty())
        visit_objects(project_, type_, [&](void *candidate) {
            if (guid_of(type_, candidate) != guid_)
                return false;
            found = candidate;
            return true;
        });
    KJ_REQUIRE(found, "the object no longer exists", type_);
    return pointer_ = found;
}

std::shared_ptr<ObjectRef> make_object_ref(const char *type, const Post &post) {
    return {new ObjectRef(type), [post](ObjectRef *ref) {
                if (ref->owns())
                    post([ref] { delete ref; });
                else
                    delete ref;
            }};
}

void *address_of(const std::shared_ptr<ObjectRef> &ref, bool nullable) {
    if (ref)
        return ref->get();
    KJ_REQUIRE(nullable, "a handle is required");
    return nullptr;
}

} // namespace reabridge
