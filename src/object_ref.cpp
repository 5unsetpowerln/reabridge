#include "object_ref.hpp"

#include <functional>
#include <string_view>
#include <utility>

#include <kj/debug.h>

namespace reabridge {
namespace {

using namespace std::string_view_literals;

std::string guid_of(ReaProject *project, std::string_view type, void *pointer) {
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
    else if (type == "ProjectMarker*"sv)
        GetSetRegionOrMarkerInfo_String(project,
                                        static_cast<ProjectMarker *>(pointer),
                                        "GUID", guid, false);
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
    } else if (type == "PCM_source*"sv) {
        each_take([&](MediaItem_Take *take) {
            PCM_source *source = GetMediaItemTake_Source(take);
            for (; source; source = GetMediaSourceParent(source))
                if (visit(source))
                    return true;
            return false;
        });
    } else if (type == "ProjectMarker*"sv) {
        for (int i = 0; i < GetNumRegionsOrMarkers(project); ++i)
            if (visit(GetRegionOrMarker(project, i, "")))
                return;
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

// Whether objects of type are REAPER's own rather than a project's.
bool is_global(std::string_view type) {
    return type == "ReaProject*"sv || type == "HWND"sv ||
           type == "KbdSectionInfo*"sv;
}

// Whether pointer is an object of type in project, or anywhere for an object
// that is not a project's.
bool exists(ReaProject *project, std::string_view type, void *pointer) {
    if (type == "HWND"sv) // of a MIDI editor, the only windows served
        return MIDIEditor_GetMode(static_cast<HWND>(pointer)) != -1;
    if (type == "KbdSectionInfo*"sv)
        return true; // REAPER keeps these for as long as it runs
    // ValidatePtr2 goes on accepting a source it has seen after the source was
    // replaced and destroyed, and does not know markers.
    if (type != "PCM_source*"sv && type != "ProjectMarker*"sv)
        return ValidatePtr2(project, pointer, type.data());
    bool found = false;
    visit_objects(project, type,
                  [&](void *object) { return found = object == pointer; });
    return found;
}

// The project that has the object of type at pointer, or null.
ReaProject *project_of(std::string_view type, void *pointer) {
    for (int i = 0; ReaProject *project = EnumProjects(i, nullptr, 0); ++i)
        if (exists(project, type, pointer))
            return project;
    return nullptr;
}

} // namespace

void ObjectRef::bind(void *pointer) {
    pointer_ = pointer;
    project_ = nullptr;
    guid_.clear();
    if (!pointer || is_global(type_))
        return;
    project_ = project_of(type_, pointer);
    if (project_)
        guid_ = guid_of(project_, type_, pointer);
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

void ObjectRef::release() {
    destroy_ = nullptr;
    parent_ = nullptr;
    bind(pointer_);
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
    if (is_global(type_)) {
        KJ_REQUIRE(exists(nullptr, type_, pointer_),
                   "the object no longer exists", type_);
        return pointer_;
    }
    KJ_REQUIRE(project_ && ValidatePtr2(nullptr, project_, "ReaProject*"),
               "the object no longer exists, nor its project", type_);
    if (exists(project_, type_, pointer_) &&
        guid_of(project_, type_, pointer_) == guid_)
        return pointer_;

    void *found = nullptr;
    if (!guid_.empty())
        visit_objects(project_, type_, [&](void *candidate) {
            if (guid_of(project_, type_, candidate) != guid_)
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

bool set_take_source(ObjectRef &take_ref, ObjectRef &source_ref) {
    auto *take = static_cast<MediaItem_Take *>(take_ref.get());
    auto *source = static_cast<PCM_source *>(source_ref.get());
    PCM_source *replaced = GetMediaItemTake_Source(take);
    if (!SetMediaItemTake_Source(take, source))
        return false;
    // REAPER gives the take a copy of a source that a project uses already.
    if (source_ref.owns() && GetMediaItemTake_Source(take) == source)
        source_ref.release();
    if (replaced && !project_of("PCM_source*", replaced))
        PCM_Source_Destroy(replaced);
    return true;
}

void *address_of(const std::shared_ptr<ObjectRef> &ref, bool nullable) {
    if (ref)
        return ref->get();
    KJ_REQUIRE(nullable, "a handle is required");
    return nullptr;
}

} // namespace reabridge
