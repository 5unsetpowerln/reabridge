#!/usr/bin/env python3
"""Generates the RPC interface of REAPER's API from the REAPER SDK's reaper_plugin_functions.h.

  generate.py schema --header H --schema S         rewrites the schema S
  generate.py server --header H --schema S --out F  writes the C++ server to F, after checking that
                                                     S is what `schema` would write

The schema is committed: it is the contract with clients, and it remembers the ordinal of every
method, which must never change. A function is generated only when the direction and the type of all
of its parameters can be told from the header; the others are listed by `schema`.
"""

import argparse
import importlib.util
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("naming", ROOT / "python/src/reabridge/naming.py")
naming = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(naming)

FILE_ID = "@0xf7372c50e9f58777"

# C type -> (Cap'n Proto type, C++ type)
SCALARS = {
    "int": ("Int32", "int"),
    "unsigned int": ("UInt32", "unsigned int"),
    "bool": ("Bool", "bool"),
    "double": ("Float64", "double"),
    "float": ("Float32", "float"),
    "INT64": ("Int64", "INT64"),
    "size_t": ("UInt64", "size_t"),
}
# C pointer type -> Cap'n Proto interface. A handle is an ObjectRef (src/object_ref.hpp), looked up before every use.
HANDLES = {
    "ReaProject*": "ReaProject",
    "MediaTrack*": "MediaTrack",
    "MediaItem*": "MediaItem",
    "MediaItem_Take*": "MediaItemTake",
    "TrackEnvelope*": "TrackEnvelope",
    "PCM_source*": "PcmSource",
    "AudioAccessor*": "AudioAccessor",
    "ProjectMarker*": "ProjectMarker",
    "HWND": "MidiEditor",  # only in the MIDIEditor_ functions; other windows are not served
    "KbdSectionInfo*": "ActionSection",
}
# Functions that create an object the caller has to destroy -> the function that does. The handle destroys it
# when the client lets go of it, or calls that function. The object is tied to the first handle it was made from.
CREATES = {
    "CreateTakeAudioAccessor": "DestroyAudioAccessor",
    "CreateTrackAudioAccessor": "DestroyAudioAccessor",
    "PCM_Source_CreateFromFile": "PCM_Source_Destroy",
    "PCM_Source_CreateFromFileEx": "PCM_Source_Destroy",
    "PCM_Source_CreateFromType": "PCM_Source_Destroy",
}
# Functions that change who destroys an object -> the function of src/object_ref.hpp that calls them and keeps track.
# It takes the references in place of the pointers.
CHANGES_OWNER = {
    "SetMediaItemTake_Source": "set_take_source",
}
# What the declarations leave out, as their descriptions in the header tell it.
# Arrays REAPER fills: (function, parameter) -> how many elements, in terms of the function's other parameters.
ARRAYS = {
    # Two or three blocks of samples, the third one when want_extra_type is given.
    ("GetMediaItemTake_Peaks", "buf"): "numchannels * numsamplesperchannel * (want_extra_type ? 3 : 2)",
    ("PCM_Source_GetPeaks", "buf"): "numchannels * numsamplesperchannel * (want_extra_type ? 3 : 2)",
    ("GetAudioAccessorSamples", "samplebuffer"): "numchannels * numsamplesperchannel",
}
MAX_ARRAY = 4 * 1024 * 1024  # elements
OPTIONAL_STRUCTS = {"Int32": "OptionalInt32", "UInt32": "OptionalUInt32", "Bool": "OptionalBool", "Float64": "OptionalFloat64"}
TEXT_BUFFER = 65536
BIG_TEXT_BUFFER = 64 * 1024 * 1024  # as P-6 of SPEC.md promises

DECLARATION = re.compile(
    r"^REAPERAPI_DEF //=+\n// (?P<name>\w+)\n(?P<doc>(?://.*\n)*)\n\s*(?P<ret>[\w\s\*]+?)\s*"
    r"\(\s*\*\s*REAPERAPI_FUNCNAME\((?P=name)\)\)\((?P<params>[^;]*)\);",
    re.M,
)


class Unsupported(Exception):
    pass


@dataclass
class Param:
    """One parameter of the schema method or of its results, made from one or two C parameters."""

    # in, in_text, in_data, in_guid, in_handle, in_optional, out, out_text, out_cstr, out_data, out_array, inout, inout_text
    kind: str
    c_name: str
    name: str
    capnp_type: str
    cxx_type: str = ""
    handle: str = ""  # C type of a handle, such as "MediaTrack*"
    nullable: bool = False
    buffer: int = 0
    sized: bool = True  # whether the C function takes the buffer's size after it
    count: str = ""  # of an out_array, in terms of C parameters


@dataclass
class Function:
    name: str
    doc: list
    ret: str
    params: list = field(default_factory=list)  # Param, in C order
    ret_kind: str = "void"  # void, scalar, text, handle
    ret_capnp: str = ""
    ret_cxx: str = ""

    @property
    def method(self):
        return naming.method_name(self.name)

    def inputs(self):
        return [p for p in self.params if p.kind.startswith(("in", "inout"))]

    def outputs(self):
        return [p for p in self.params if p.kind.startswith(("out", "inout"))]


def split_params(text):
    text = text.strip()
    if text in ("", "void"):
        return []
    out = []
    for part in text.split(","):
        match = re.fullmatch(r"\s*(.*?)\s*(\w+)\s*", part)
        if not match:
            raise Unsupported(f"cannot parse parameter {part.strip()!r}")
        out.append((re.sub(r"\s+", " ", match[1]).replace(" *", "*"), match[2]))
    return out


def classify(name, doc, ret, params_text):
    fn = Function(name=name, doc=doc, ret=re.sub(r"\s+", " ", ret).replace(" *", "*"))
    if fn.ret == "void":
        fn.ret_kind = "void"
    elif fn.ret in SCALARS:
        fn.ret_kind, (fn.ret_capnp, fn.ret_cxx) = "scalar", SCALARS[fn.ret]
    elif fn.ret in ("const char*", "GUID*"):
        fn.ret_kind, fn.ret_capnp = "text", "Text"
    elif fn.ret in HANDLES:
        fn.ret_kind, fn.ret_capnp, fn.ret_cxx = "handle", HANDLES[fn.ret], fn.ret
    else:
        raise Unsupported(f"returns {fn.ret}")

    c_params = split_params(params_text)
    if not name.startswith("MIDIEditor_") and "HWND" in (fn.ret, *(t for t, _ in c_params)):
        raise Unsupported("a window that is no MIDI editor")
    sizes = {n for t, n in c_params if t == "int" and n.endswith("_sz")}
    function = fn.name
    i = 0
    while i < len(c_params):
        ctype, cname = c_params[i]
        name = naming.field_name(cname)
        nxt = c_params[i + 1] if i + 1 < len(c_params) else None
        if ctype in SCALARS:
            if cname in sizes:
                raise Unsupported(f"size {cname} without its buffer")
            fn.params.append(Param("in", cname, name, *SCALARS[ctype]))
        elif ctype == "const char*" and nxt == ("int", cname + "_sz"):
            fn.params.append(Param("in_data", cname, name, "Data", nullable=cname.endswith("Optional")))
            i += 1
        elif ctype == "const char*":
            fn.params.append(Param("in_text", cname, name, "Text", nullable=cname.endswith("Optional")))
        elif ctype in HANDLES:
            # REAPER takes a null project as the current one; other handles are required.
            fn.params.append(Param("in_handle", cname, name, HANDLES[ctype], handle=ctype,
                                   nullable=ctype == "ReaProject*" or cname.endswith("Optional")))
        elif ctype == "const char**" and cname.endswith(("Out", "OutOptional")):
            # REAPER points the caller at a string it owns.
            fn.params.append(Param("out_cstr", cname, name, "Text"))
        elif ctype == "const GUID*":
            fn.params.append(Param("in_guid", cname, name, "Text"))
        elif (function, cname) in ARRAYS:
            capnp_type, cxx_type = SCALARS[ctype.rstrip("*")]
            fn.params.append(Param("out_array", cname, name, f"List({capnp_type})", cxx_type, count=ARRAYS[function, cname]))
        elif ctype == "char*" and nxt == ("int*", cname + "_sz"):
            # REAPER takes the size of the buffer, and answers how much of it is used. It may hold any bytes.
            fn.params.append(Param("out_data", cname, name, "Data", buffer=BIG_TEXT_BUFFER if "NeedBig" in cname else TEXT_BUFFER))
            i += 1
        elif ctype == "char*" and (need := re.search(r"Need(\d+)$", cname)):
            fn.params.append(Param("out_text", cname, name, "Text", buffer=int(need[1]), sized=False))
        elif ctype == "char*" and cname.endswith("NeedBig") and nxt != ("int", cname + "_sz"):
            # GetSet*Info_String: read into, or written from, a buffer REAPER takes to be large.
            fn.params.append(Param("inout_text", cname, name, "Text", buffer=BIG_TEXT_BUFFER, sized=False))
        elif ctype == "char*" and nxt == ("int", cname + "_sz"):
            buffer = BIG_TEXT_BUFFER if "NeedBig" in cname else TEXT_BUFFER
            kind = "inout_text" if "InOut" in cname else "out_text"
            fn.params.append(Param(kind, cname, name, "Text", buffer=buffer))
            i += 1
        elif ctype.rstrip("*").replace("const ", "") in SCALARS and ctype.endswith("*") and ctype.count("*") == 1:
            capnp_type, cxx_type = SCALARS[ctype.rstrip("*").replace("const ", "")]
            if cname.endswith(("InOut", "InOutOptional")) and not ctype.startswith("const"):
                fn.params.append(Param("inout", cname, name, capnp_type, cxx_type))
            elif cname.endswith(("Out", "OutOptional")) and not ctype.startswith("const"):
                fn.params.append(Param("out", cname, name, capnp_type, cxx_type))
            elif cname.endswith("InOptional") and capnp_type in OPTIONAL_STRUCTS:
                fn.params.append(Param("in_optional", cname, name, OPTIONAL_STRUCTS[capnp_type], cxx_type))
            else:
                raise Unsupported(f"cannot tell the direction of {ctype} {cname}")
        else:
            raise Unsupported(f"parameter {ctype} {cname}")
        i += 1

    results = (["result"] if fn.ret_kind != "void" else []) + [p.name for p in fn.outputs()]
    for names in ([p.name for p in fn.inputs()], results):
        bad = [n for n in names if not naming.is_schema_name(n)]
        if bad:
            raise Unsupported(f"no schema name for {bad}")
        if len(set(names)) != len(names):
            raise Unsupported(f"two parameters share a name in {names}")
    return fn


def parse(header):
    functions, skipped = [], []
    for m in DECLARATION.finditer(header.read_text()):
        doc = [line[2:].strip() for line in m["doc"].splitlines()]
        try:
            functions.append(classify(m["name"], [d for d in doc if d], m["ret"], m["params"]))
        except Unsupported as e:
            skipped.append((m["name"], str(e)))
    methods = [f.method for f in functions]
    duplicates = {m for m in methods if methods.count(m) > 1}
    if duplicates:
        sys.exit(f"functions map to the same method: {sorted(duplicates)}")
    return functions, skipped


def existing_ordinals(schema):
    if not schema.exists():
        return {}
    text = schema.read_text()
    body = text[text.index("interface Reaper {"):]
    return {m[1]: int(m[2]) for m in re.finditer(r"^  (?:# .*\n  )*(\w+) @(\d+) ", body, re.M)}


def render_schema(functions, ordinals):
    by_method = {f.method: f for f in functions}
    order = dict(ordinals)
    for f in functions:
        if f.method not in order:
            order[f.method] = len(order)
    lines = [
        f"{FILE_ID};",
        "# Generated by tools/generate.py from REAPER's reaper_plugin_functions.h. Do not edit it by hand:",
        "# run `mise run generate`. Ordinals are kept from the previous version of this file.",
        "",
        'using Cxx = import "/capnp/c++.capnp";',
        '$Cxx.namespace("reabridge::rpc");',
        "",
    ]
    lines += [f"interface {name} {{}}" for name in HANDLES.values()]
    lines.append("")
    lines += [f"struct {name} {{ value @0 :{t}; }}" for t, name in OPTIONAL_STRUCTS.items()]
    lines += ["", "interface Reaper {"]
    for method, ordinal in sorted(order.items(), key=lambda kv: kv[1]):
        f = by_method.get(method)
        if f is None:
            lines.append("  # Not in this version of REAPER's API.")
            lines.append(f"  {method} @{ordinal} () -> ();")
            continue
        for d in f.doc:
            lines.append(f"  # {d}".rstrip())
        params = ", ".join(f"{p.name} :{p.capnp_type}" for p in f.inputs())
        results = ([f"result :{f.ret_capnp}"] if f.ret_kind != "void" else []) + [f"{p.name} :{p.capnp_type}" for p in f.outputs()]
        lines.append(f"  {method} @{ordinal} ({params}) -> ({', '.join(results)});")
    lines.append("}")
    return "\n".join(lines) + "\n"


def cap(name):
    return name[:1].upper() + name[1:]


def render_server(functions):
    out = [
        "// Generated by tools/generate.py from REAPER's reaper_plugin_functions.h. Do not edit.",
        '#include "reaper_server.hpp"',
        "",
        "#include <optional>",
        "#include <string>",
        "#include <tuple>",
        "#include <vector>",
        "",
        '#include "caller.hpp"',
        '#include "handles.hpp"',
        '#include "object_ref.hpp"',
        '#include "reaper.capnp.h"',
        '#include "reaper_api.hpp"',
        "",
        "namespace reabridge {",
        "",
        "struct HandleSets {",
        "  Post post;",
        *(f"  HandleSet<rpc::{iface}> {handle_set(ctype)};" for ctype, iface in HANDLES.items()),
        "};",
        "",
        "std::shared_ptr<HandleSets> make_handle_sets(Post post)",
        "{",
        "  auto sets = std::make_shared<HandleSets>();",
        "  sets->post = std::move(post);",
        "  return sets;",
        "}",
        "",
        "namespace {",
        "",
        "class ReaperServer final : public rpc::Reaper::Server {",
        "public:",
        "  ReaperServer(std::unique_ptr<Caller> caller, std::shared_ptr<HandleSets> handles)",
        "      : caller_(std::move(caller)), handles_(std::move(handles)) {}",
        "",
        "protected:",
    ]
    for f in functions:
        out += render_method(f)
    out += [
        "private:",
        "  std::unique_ptr<Caller> caller_;",
        "  std::shared_ptr<HandleSets> handles_;",
        "};",
        "",
        "} // namespace",
        "",
        "kj::Own<rpc::Reaper::Server> make_reaper_server(std::unique_ptr<Caller> caller, std::shared_ptr<HandleSets> handles)",
        "{",
        "  return kj::heap<ReaperServer>(std::move(caller), std::move(handles));",
        "}",
        "",
        "} // namespace reabridge",
    ]
    return "\n".join(out) + "\n"


def handle_set(ctype):
    iface = HANDLES[ctype]
    return iface[:1].lower() + iface[1:]


def v(p):
    """The C++ local variable holding parameter p."""
    return "p_" + p.name


def written(p):
    """The C++ variable REAPER writes an output into: the parameter's own, or a buffer beside an input text."""
    return v(p) + "Buffer" if p.kind == "inout_text" else v(p)


def array_of(f, p):
    """Makes the array REAPER fills, refusing sizes that no call means."""
    known = {q.c_name: q for q in f.params if q.kind == "in"}
    factors = [known[n] for n in dict.fromkeys(re.findall(r"[A-Za-z_]\w*", p.count))]
    lines = [f'      KJ_REQUIRE({v(q)} >= 0 && {v(q)} <= {MAX_ARRAY}, "out of range", "{q.c_name}");' for q in factors]
    count = re.sub(r"[A-Za-z_]\w*", lambda m: f"int64_t{{{v(known[m[0]])}}}", p.count)
    lines.append(f"      const int64_t {v(p)}Count = {count};")
    lines.append(f'      KJ_REQUIRE({v(p)}Count <= {MAX_ARRAY}, "too much for one call", "{f.name}");')
    lines.append(f"      std::vector<{p.cxx_type}> {v(p)}({v(p)}Count);")
    return lines


def render_method(f):
    ctx = f"{cap(f.method)}Context"
    handles = [p for p in f.params if p.kind == "in_handle"]
    o = [f"  kj::Promise<void> {f.method}({ctx} context) override", "  {"]
    o.append(f'    if (!::{f.name}) KJ_UNIMPLEMENTED("{f.name} is not in this version of REAPER");')
    o.append("    auto params = context.getParams();")
    o.append(f'    auto turn = caller_->take_turn("{f.name}");')
    o.append("    auto expected = caller_->expectation();")
    if f.ret_kind == "handle":
        # Lets later calls use the handle before this one has run.
        o.append(f'    auto resultRef = make_object_ref("{f.ret}", handles_->post);')
        o.append(f"    rpc::{f.ret_capnp}::Client resultHandle = handles_->{handle_set(f.ret)}.wrap(resultRef);")
        o.append(f"    capnp::PipelineBuilder<rpc::Reaper::{cap(f.method)}Results> pipeline;")
        o.append("    pipeline.setResult(resultHandle);")
        o.append("    context.setPipeline(pipeline.build());")
    captures = []
    for p in f.params:
        getter = f"params.get{cap(p.name)}()"
        if p.kind in ("in", "inout"):
            o.append(f"    {p.cxx_type} {v(p)} = {getter};")
        elif p.kind == "in_text":
            if p.nullable:
                o.append(f"    std::optional<std::string> {v(p)};")
                o.append(f"    if (params.has{cap(p.name)}()) {v(p)} = std::string({getter});")
            else:
                o.append(f"    std::string {v(p)}({getter});")
        elif p.kind in ("inout_text", "in_guid"):
            o.append(f"    std::string {v(p)}({getter});")
        elif p.kind == "in_data":
            if p.nullable:
                o.append(f"    std::optional<std::string> {v(p)};")
                o.append(f"    if (params.has{cap(p.name)}()) {v(p)}.emplace({getter}.asChars().begin(), {getter}.size());")
            else:
                o.append(f"    std::string {v(p)}({getter}.asChars().begin(), {getter}.size());")
        elif p.kind == "in_optional":
            o.append(f"    std::optional<{p.cxx_type}> {v(p)};")
            o.append(f"    if (params.has{cap(p.name)}()) {v(p)} = {getter}.getValue();")
        else:
            continue
        captures.append(v(p))
    for p in handles:
        o.append(f"    auto {v(p)}Handle = handles_->{handle_set(p.handle)}.resolve(params.has{cap(p.name)}()")
        o.append(f"        ? kj::Maybe<rpc::{p.capnp_type}::Client>(params.get{cap(p.name)}()) : nullptr);")

    # The call itself, on the main thread.
    body = []
    for p in handles:
        body.append(f"      void* {v(p)} = address_of({v(p)}Ref, {str(p.nullable).lower()});")
    args = []
    for p in f.params:
        if p.kind == "in":
            args.append(v(p))
        elif p.kind == "in_text":
            args.append(f"{v(p)} ? {v(p)}->c_str() : nullptr" if p.nullable else f"{v(p)}.c_str()")
        elif p.kind == "in_handle":
            args.append(f"static_cast<{p.handle}>({v(p)})")
        elif p.kind == "in_optional":
            args.append(f"{v(p)} ? &*{v(p)} : nullptr")
        elif p.kind == "out":
            body.append(f"      {p.cxx_type} {v(p)}{{}};")
            args.append(f"&{v(p)}")
        elif p.kind == "inout":
            args.append(f"&{v(p)}")
        elif p.kind == "out_text":
            body.append(f"      Buffer {v(p)}({p.buffer});")
            args.append(f"{v(p)}.data()")
            if p.sized:
                args.append(f"static_cast<int>({v(p)}.size())")
        elif p.kind == "in_guid":
            body.append(f"      GUID {v(p)}Value{{}};")
            body.append(f"      ::stringToGuid({v(p)}.c_str(), &{v(p)}Value);")
            args.append(f"&{v(p)}Value")
        elif p.kind == "out_data":
            body.append(f"      Buffer {v(p)}({p.buffer});")
            body.append(f"      int {v(p)}Size = {p.buffer};")
            args.append(f"{v(p)}.data()")
            args.append(f"&{v(p)}Size")
        elif p.kind == "out_array":
            body += array_of(f, p)
            args.append(f"{v(p)}.data()")
        elif p.kind == "inout_text":
            body.append(f"      Buffer {written(p)}({p.buffer}, {v(p)});")
            args.append(f"{written(p)}.data()")
            if p.sized:
                args.append(f"static_cast<int>({written(p)}.size())")
        elif p.kind == "in_data" and p.nullable:
            args.append(f"{v(p)} ? {v(p)}->data() : nullptr")
            args.append(f"{v(p)} ? static_cast<int>({v(p)}->size()) : 0")
        elif p.kind == "in_data":
            args.append(f"{v(p)}.data()")
            args.append(f"static_cast<int>({v(p)}.size())")
        elif p.kind == "out_cstr":
            body.append(f"      const char* {v(p)} = nullptr;")
            args.append(f"&{v(p)}")
    call = f"::{f.name}({', '.join(args)})"
    if f.name in CHANGES_OWNER:
        call = f"{CHANGES_OWNER[f.name]}({', '.join(f'*{v(p)}Ref' if p.kind == 'in_handle' else a for p, a in zip(f.params, args, strict=True))})"
    returned = []
    if f.name in CREATES.values():
        # The handle owns the object, and calls the function itself.
        body.append(f"      {v(handles[0])}Ref->destroy();")
    elif f.ret_kind == "void":
        body.append(f"      {call};")
    elif f.ret_kind == "text":
        if f.ret == "GUID*":
            body.append(f"      const GUID* guid = {call};")
            body.append("      char buffer[64] = \"\";")
            body.append("      if (guid) ::guidToString(guid, buffer);")
            body.append("      const char* result = guid ? buffer : nullptr;")
        else:
            body.append(f"      const char* result = {call};")
        returned.append("result ? std::optional<std::string>(result) : std::nullopt")
    elif f.ret_kind == "handle":
        body.append(f"      void* result = {call};")
        if f.name in CREATES:
            destroy = f"[](void* p) {{ ::{CREATES[f.name]}(static_cast<{f.ret}>(p)); }}"
            parent = f"{v(handles[0])}Ref" if handles else "nullptr"
            body.append(f"      if (result) resultRef->own(result, {destroy}, {parent});")
        else:
            body.append("      resultRef->bind(result);")
        returned.append("result != nullptr")
    else:
        body.append(f"      {f.ret_cxx} result = {call};")
        returned.append("result")
    if f.ret_kind != "void":
        body.append(f'      expected.check_result("{f.name}", result);')
    texts = (["result"] if f.ret_kind == "text" else []) + [
        v(p) if p.kind == "out_cstr" else f"{written(p)}.c_str()" for p in f.outputs() if p.capnp_type == "Text"]
    body.append(f'      expected.check_text("{f.name}", {texts[0] if texts else "nullptr"});')
    for p in f.outputs():
        if p.kind == "out_cstr":
            returned.append(f"std::string({v(p)} ? {v(p)} : \"\")")
        elif p.kind == "out_data":
            # The size is left as it was when the function fails.
            returned.append(f"{v(p)}.first(result && {v(p)}Size > 0 ? {v(p)}Size : 0)")
        elif p.kind == "out_array":
            returned.append(f"kj::mv({v(p)})")
        else:
            returned.append(f"std::string({written(p)}.c_str())" if p.kind.endswith("text") else v(p))
    body.append(f"      return std::make_tuple({', '.join(returned)});")

    run_captures = ", ".join([f"{n} = kj::mv({n})" for n in captures] + [v(p) + "Ref" for p in handles]
                             + (["resultRef"] if f.ret_kind == "handle" else []))
    run_captures = ", ".join(filter(None, ["expected", run_captures]))
    run = [f"run_in(*turn, [{run_captures}]() mutable {{"] + body + ["    })"]

    # Writing the results, back on the server thread.
    write = []
    results = []
    if f.ret_kind != "void":
        results.append(("result", f.ret_kind, f.ret_capnp))
    for p in f.outputs():
        results.append((p.name, {"out_data": "data", "out_array": "array"}.get(p.kind, "text" if p.kind.endswith("text") else "scalar"), p.capnp_type))
    if results:
        write.append("      auto results = context.getResults();")
    for i, (name, kind, capnp_type) in enumerate(results):
        value = f"std::get<{i}>(out)"
        if kind == "text" and name == "result":
            write.append(f"      if ({value}) results.setResult(*{value});")
        elif kind == "handle":
            write.append(f"      if ({value}) results.setResult(resultHandle);")
        elif kind == "data":
            write.append(f"      results.set{cap(name)}(kj::StringPtr({value}.c_str(), {value}.size()).asBytes());")
        elif kind == "array":
            write.append(f"      auto {name} = results.init{cap(name)}({value}.size());")
            write.append(f"      for (kj::uint i = 0; i < {name}.size(); ++i) {name}.set(i, {value}[i]);")
        else:
            write.append(f"      results.set{cap(name)}({value});")

    result_ref = ["resultRef"] if f.ret_kind == "handle" else []
    result_handle = ["resultHandle"] if result_ref else []
    then = [f".then([{', '.join(['context'] + result_handle)}](auto out) mutable {{"] + write + ["    });"]
    if handles:
        o.append(f"    return kj::joinPromises(kj::arr({', '.join('kj::mv(' + v(p) + 'Handle)' for p in handles)}))")
        o.append(f"        .then([{', '.join(['turn', 'expected'] + captures + result_ref)}](kj::Array<std::shared_ptr<ObjectRef>> handles) mutable {{")
        for i, p in enumerate(handles):
            o.append(f"      auto {v(p)}Ref = kj::mv(handles[{i}]);")
        o.append("      return " + run[0])
        o += ["  " + line for line in run[1:-1]]
        o.append("      });")
        o.append("    })" + then[0])
    else:
        o.append("    return " + run[0])
        o += run[1:]
        o[-1] = o[-1] + then[0]
    o += then[1:]
    o += ["  }", ""]
    return o


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["schema", "server"])
    parser.add_argument("--header", type=Path, required=True)
    parser.add_argument("--schema", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    functions, skipped = parse(args.header)
    schema = render_schema(functions, existing_ordinals(args.schema))
    if args.mode == "schema":
        args.schema.write_text(schema)
        print(f"{len(functions)} functions generated, {len(skipped)} skipped:")
        for name, reason in skipped:
            print(f"  {name}: {reason}")
        return
    if not args.schema.exists() or args.schema.read_text() != schema:
        sys.exit(f"{args.schema} is not what the header generates; run `mise run generate` and commit it")
    args.out.write_text(render_server(functions))


if __name__ == "__main__":
    main()
