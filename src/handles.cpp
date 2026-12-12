#include "handles.hpp"

#include <cstring>

#include "reaper_api.hpp"

namespace reabridge {

void check_handle(void *pointer, const char *type, bool nullable) {
    if (!pointer) {
        KJ_REQUIRE(nullable, "a handle is required", type);
        return;
    }
    if (std::strcmp(type, "ReaProject*") == 0) {
        // ValidatePtr2 ignores the project argument when the pointer is itself
        // a project.
        KJ_REQUIRE(ValidatePtr2(nullptr, pointer, type),
                   "the project is no longer open");
        return;
    }
    for (int i = 0;; ++i) {
        ReaProject *project = EnumProjects(i, nullptr, 0);
        KJ_REQUIRE(project != nullptr, "the object no longer exists", type);
        if (ValidatePtr2(project, pointer, type))
            return;
    }
}

} // namespace reabridge
