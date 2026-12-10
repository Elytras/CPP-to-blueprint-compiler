#!/usr/bin/env python3
"""usage: genueapi.py <SDK dir> <output dir> [--game <Content dir>]... [--gaps <file>] [--like <UeApi dir>]
       e.g. C:/Dumper-7/<version>-FSD/SDK/SDK  BpMods/UeApi  --game D:/DRGExtract/FSD-WindowsNoEditor/FSD/Content

--like names the UeApi this one replaces, by default the output folder's own where it holds one: a name's casing, the
order of a class's methods and a parameter's Dumper-7 tail, which vary from dump to dump of one build, are taken from it
(like_reference). Generate into an empty folder with no --like for a UeApi spelled as this dump has it.

The C++ of the mods beside the output (every .cpp/.h under its parent folder, UeApi copies left out) is the source of
the packages they cook (UE_MOD_PACKAGE): the output takes no class, interface base or type from those, and prints them.
A scratch output under a folder holding an old mod loses that mod's interfaces from the game's classes.

--gaps writes what the dump has and the output leaves out (members, functions, structs AssetGen cannot take), one JSON
row each with the type in the way, and prints a summary of it (write_gaps).

--game reads the game's cooked Blueprints for what the dump does not carry: each game Blueprint class's tail
(UeClassTail) and the subobjects under its CDO (UeDefaultSubobjects), the native interfaces a native class
implements (its C++ bases after the first, see native_interfaces), which subobject a component member points at where the types
cannot tell (map_subobjects), and the form of an enum only a local or a container element shows (scan_game).
Blueprint classes' implemented interfaces become C++ bases, and imported Blueprint interface declarations carry
their interface marker, from the cooked class metadata too. A game Blueprint's enum and struct take their cooked
names and defaults from it (game_enum_types, game_structs). --game may repeat: the game's Content first, then the
Content folders of the installed mod paks, extracted, for the mods' own types the dump holds; a later one's package
wins where two have it.

A dump Dumper-7's fork took with PreloadAssets=1 has an SDK.unity beside its SDK folder: every file it generated in
one, which genueapi reads instead of the files (open_unity), and a game section holding what --game reads, off the
live objects (game_section). Without --game, that section stands in for it, and no extract of the build is needed;
--game, where given, wins, and the two must give the same UeApi.

The output's Version.json, written last, says which genueapi wrote it (GENUEAPI_VERSION), whether it had --game, and
the engine and project the dump is of (dump_identity);
the compiler refuses a UeApi older than it needs, and a class deriving from a game Blueprint against one without
--game.

The SDK dir must sit in its Dumper-7 dump, two levels under GObjects-Dump-WithProperties.txt (see read_real_fields);
a copy elsewhere (DrgMods/SDK/SDK) has no object dump beside it."""
import collections
import functools
import io
import json
import os
import re
import shutil
import struct
import sys

DECL = re.compile(r"^\t(static\s+)?([A-Za-z_][\w:<>,\s\*&]*?)\s+(\w+)\((.*)\)(\s*const)?;\s*$")
# A class line this fails to match is not skipped: it silently donates its body to the class above.
CLASS = re.compile(r"^class\s+(?:\w+\([^)]*\)\s+)?((?:\w+::)?\w+)(?:\s+final)?"
                   r"(?:\s*:\s*public\s+((?:\w+::)?\w+))?\s*$")
# "// Class /Script/Engine.Actor", "// BlueprintGeneratedClass /Game/Where/Foo.Foo_C"; the full
# /Game path is only present when the dump was taken with Dumper-7's FullAssetPaths=1.
CLASS_COMMENT = re.compile(r"^// (\w+)\s+([\w/\.\-]+)\.(\w+)\s*$")
PTR = re.compile(r"^(?:const\s+)?class\s+((?:\w+::)?\w+)\s*\*$")
TPL = re.compile(r"^(?:const\s+)?(TSubclassOf|TSoftObjectPtr|TSoftClassPtr|TScriptInterface)<class\s+((?:\w+::)?\w+)>\s*&?$")
# A sparse delegate's second argument is its name as a string, which a C++ template cannot take; it is dropped.
DELEGATE = re.compile(r'^(?:const\s+)?(TDelegate|TMulticastInlineDelegate|TMulticastSparseDelegate)'
                      r'<([\w\s\*&]+?)\((.*)\)(?:,\s*"\w+")?>\s*&?$')


CLASS_WORD = re.compile(r"class\s+((?:\w+::)?\w+)")
CONTAINER = re.compile(r"^(?:const\s+)?(TArray|TSet|TMap)<(.*)>\s*&?$")

# Version.json, written last: {"genueapi": GENUEAPI_VERSION, "game": whether --game was given}. The compiler refuses a
# UeApi stamped lower than the version it needs (UeApiVersion in Cpp.cpp), or not at all: a UeApi older than what the
# compiler reads compiles without a word wrong (one made before UeDefaultSubobjects orders a game Blueprint's child
# after none of its parent's subobjects). Bump both together whenever the compiler starts relying on something new
# genueapi writes. "game": false (no --game) is a UeApi with no game Blueprint's UeDefaultSubobjects or tail, which
# would be the same silent case: the compiler refuses a class deriving from a game Blueprint against it.
# 1: UeDefaultSubobjects with the nested ones, __UeSubobject markers joined through the game's Blueprints.
# 2: "game".
# 3: <D>__UeDispatcher on each native dispatcher, NotCallable.json, and main's TEnum spellings of native enum fields.
# 4: UeTemplateSubobjects, the objects instanced under a game Blueprint's component templates.
# 5: UeIchRecords, the inherited components a game Blueprint has a template of its own for.
# 6: a game Blueprint's functions marked UE_PROTECTED / UE_PRIVATE / UE_BLUEPRINT_PURE / UE_BLUEPRINT_CALLABLE, and left out of Events.json;
#    no NotCallable.json. The compiler still takes 5: it reads an older Events.json's game rows where they are.
# 7: a game Blueprint class is UE-prefixed without _C (bp_name), Foo_C an alias of it. The compiler still takes 6.
# 8: a native class's interfaces are its C++ bases after the first, not UeNativeInterfaces; more of them, from game
#    Blueprints' calls on self. The compiler still takes 7: there a member call to an interface function does not compile.
# 9: a value type's method may be overloads from two libraries, its __UeForward their statics joined by ';' (FString's
#    Split). The compiler still takes 8: there the method forwards to the one static the marker names.
GENUEAPI_VERSION = 9

# Every dump file genueapi reads, read once: by its path (sdk_key) -> its text, or its undecoded bytes from the dump's
# SDK.unity (open_unity). The passes each read the same headers again (parse_header, read_enum_forms, ...), and on a
# cold disk opening 7,000 files six times each was most of a run.
SDK_FILES = {}
SDK_DIRS = {}       # sdk_key(folder) -> the file names SDK.unity holds in it, as Dumper-7 spelled them


def sdk_key(path):
    return os.path.normcase(os.path.abspath(path))


def open_unity(dump_dir):
    """Indexes <dump>/SDK.unity, if the dump has one: Dumper-7's fork writes every file it generates into it, each after a
    `//@file <size> <path under the dump>` line, and its game section as the file `@game` (JSON, see game_section).
    Returns that section, or None without a unity dump or a game section in it."""
    path = os.path.join(dump_dir, "SDK.unity")
    if not os.path.exists(path):
        return None
    with open(path, "rb") as f:
        blob = f.read()
    at, game = 0, None
    while at < len(blob):
        end = blob.index(b"\n", at)
        mark, size, name = blob[at:end].split(b" ", 2)
        if mark != b"//@file":
            sys.exit("%s: no //@file line at byte %d" % (path, at))
        body, name = blob[end + 1:end + 1 + int(size)], name.decode("utf-8")
        if name == "@game":
            game = json.loads(body)
        else:
            full = os.path.join(dump_dir, name)
            SDK_FILES[sdk_key(full)] = body
            SDK_DIRS.setdefault(sdk_key(os.path.dirname(full)), []).append(os.path.basename(full))
        at = end + 1 + int(size)
    return game


def sdk_text(path):
    """A dump file's text, as io.open(path, encoding="utf-8", errors="replace").read() gives it, read once."""
    key = sdk_key(path)
    text = SDK_FILES.get(key)
    if text is None:
        with io.open(path, encoding="utf-8", errors="replace") as source:
            text = source.read()
    elif isinstance(text, bytes):
        text = text.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")   # universal newlines
    SDK_FILES[key] = text
    return text


def sdk_lines(path):
    """sdk_text's lines with their ends, as iterating the open file gives them (str.splitlines splits on more)."""
    return io.StringIO(sdk_text(path))


def sdk_names(sdk_dir):
    """The files in the SDK folder, sorted."""
    return sorted(SDK_DIRS.get(sdk_key(sdk_dir)) or os.listdir(sdk_dir))


def dump_identity(sdk_dir):
    """The engine ("4.27", "5.6") and project ("FSD", "RogueCore") of a Dumper-7 dump, from the name Dumper-7 gives its
    folder, <engine>.<patch>-<CL>+<branch>-<Project> (C:/Dumper-7/5.6.1-158178+main-RogueCore/SDK/SDK). The compiler
    lays packages out for that engine (DESIGN.md S40) and bpbuild stages them under that project. ponytail: a dump
    renamed or copied elsewhere reads as DRG's 4.27, which is what every UeApi was before S40. A suffix after the
    project (Dumper-7's own `_OLD`, a hand-made `_vanilla`) is not part of it."""
    m = re.match(r"(\d+)\.(\d+)\.\d+-\d+\+[^-]+-([A-Za-z0-9]+)", os.path.basename(os.path.dirname(os.path.dirname(
        os.path.abspath(sdk_dir)))))
    return ("%s.%s" % (m.group(1), m.group(2)), m.group(3)) if m else ("4.27", "FSD")


def class_refs(t):
    """Every class a spelling names: `class X*`, `TWrapper<class X>`, `TArray<class X*>`, ..."""
    return CLASS_WORD.findall(t)


def split_args(text):
    return [a.strip() for a in split_params(text)]
FIELD = re.compile(r"^\t([A-Za-z_][\w:<>,\*& ()\"]*?)\s+([A-Za-z_]\w*)\s*(:\s*\d+)?(?:\[0x([0-9A-Fa-f]+)\])?;\s*//")
WEAK = re.compile(r"^TWeakObjectPtr<class\s+(\w+)>$")     # a native struct's weak member, of a native class
NO_STRUCT_LITERAL = ("TDelegate<", "TMulticast", "TScriptInterface<")    # EX_StructConst has no zero for these
# The engine's C++ constructor where it takes the members in another order than the reflected one (FColor's are B, G,
# R, A in memory). The stub takes them the C++ way, and AssetGen puts each argument on the member its parameter names.
CTOR_PARAMS = {"FColor": ("uint8 R", "uint8 G", "uint8 B", "uint8 A = 255")}
# The engine's converting constructors a value needs: a Niagara variable's handle is made from the type definition it
# names, which is what the cook writes for it (AssetGen reads the argument as the handle's value).
# A wildcard struct parameter (SetStructurePropertyByName's) takes any struct, which AssetGen passes as it is.
CTOR_EXTRA = {"FNiagaraTypeDefinitionHandle": "FNiagaraTypeDefinitionHandle(const struct FNiagaraTypeDefinition &) {}",
              "FGenericStruct": "template <class T> FGenericStruct(const T &) {}",
              # UE's own order and Make Transform's: AssetGen makes either with UKismetMathLibrary::MakeTransform.
              "FTransform": "FTransform(const FRotator &Rotation, const FVector &Translation) {}\n"
                            "    FTransform(const FRotator &Rotation, const FVector &Translation, const FVector &Scale3D) {}\n"
                            "    FTransform(const FVector &Location, const FRotator &Rotation, const FVector &Scale) {}"}
INCLUDE = re.compile(r'^#include\s+"(\w+)_classes\.hpp"')

SCALARS = {
    "void":   "void",
    "bool":   "bool",
    "float":  "float",
    "double": "double",
    "int":    "int",
    "int8":   "int8",
    "int16":  "int16",
    "int32":  "int",
    "int64":  "int64",
    "uint8":  "uint8",
    "uint16": "uint16",
    "uint32": "uint32",
    "uint64": "uint64",
}

KINDS = ("enum", "struct", "name", "container", "other")
# Everything the dump has that this UeApi leaves out, for --gaps: (what, owner, name, the type in the way, why). owner is
# a Klass or Struct (its path is known only after parse_header), or a name.
GAPS = []


def classify(t):
    if t.startswith("struct ") or t.startswith("const struct "):
        return "struct"
    if t.startswith(("TArray<", "TMap<", "TSet<", "const TArray<", "const TMap<", "const TSet<")):
        return "container"
    if re.match(r"^(?:const\s+)?E[A-Z]\w*&?$", t):
        return "enum"
    return "other"


TEXT_TYPES = {
    "class FString":         "FString",
    "const class FString&":  "FString",
    "const class FString &": "FString",
    "class FName":           "FName",
    "const class FName&":    "FName",
    "const class FName &":   "FName",
    "FName":                 "FName",
    "const FName&":          "FName",
    "const FName &":         "FName",
    "class FText":           "FText",
    "const class FText&":    "FText",
    "const class FText &":   "FText",
    "FText":                 "FText",
    "const FText&":          "FText",
    "const FText &":         "FText",
}


STRUCTS = {}     # cpp name -> Struct, filled by parse_structs before any class header is mapped
ENUMS = {}       # cpp name -> Enum
GAME_STRUCT_NAMES = {}   # Dumper-7's name of a game struct -> its own, where they differ (game_structs)
DECLARED = set()         # /Game paths of the enums and structs our mods' C++ declares (main)
# Dumper-7 qualifies an enum or struct whose name another one takes (`BoolArray_0::FBoolArray`, `Engine::EModuleType`).
# Ours, by the user's rule: a native one keeps the plain name, `EModuleType`; a game Blueprint's goes in its /Game
# path's namespace, as a game Blueprint class sharing a name does (`Game::_ElytrasMods::_Shared::FBoolArray`).
QUALIFIED = {}           # Dumper-7's qualified spelling -> ours
OUT_PTR = re.compile(r"^((?:struct\s+)?[A-Za-z_][\w<>, \*:]*?)\s*\*$")     # Dumper-7 spells a non-object out-parm as T*
STRUCT_REF = re.compile(r"^(?:const\s+)?struct\s+((?:\w+::)?F\w+)\s*&?$")
ENUM_REF = re.compile(r"^(?:const\s+)?(?:TEnumAsByte<)?((?:\w+::)?E\w+)>?\s*&?$")


def enum_ref(t):
    """The enum t names as its whole type, by our spelling of it (QUALIFIED), else None."""
    m = ENUM_REF.match(t)
    return QUALIFIED.get(m.group(1), m.group(1)) if m else None


def type_words(t, prefix):
    """The structs (prefix F) or enums (E) a mapped type names anywhere in it, a namespaced one whole."""
    return re.findall(r"(?<![\w:])(?:\w+::)*%s\w+" % prefix, t)


def path_namespace(path):
    """`Game::A::B` for the package /Game/A/B/Name: the namespace a game Blueprint's type takes when its name is shared.
    None where a folder is no C++ identifier, or the path is outside /Game, since the compiler reads the path back off
    the namespace (Cpp.cpp PathIn)."""
    parts = path.strip("/").split("/")[:-1]
    if parts[:1] != ["Game"] or not all(re.match(r"^[A-Za-z_]\w*$", p) for p in parts):
        return None
    return "::".join(parts)


def namespaced(cpp, body):
    """body's lines, inside the namespace of the qualified name cpp, if it has one."""
    if "::" not in cpp:
        return body
    ns = cpp.rsplit("::", 1)[0].split("::")
    return ["namespace " + " { namespace ".join(ns) + " {"] + body + ["}" * len(ns) + "   // namespace " + "::".join(ns)]


def rooted(t):
    """t with each namespaced enum or struct written from the root, `::Game::...`: inside a Blueprint's own namespace
    a bare `Game::` can find an inner one (main's `written`)."""
    return re.sub(r"(?<![\w:])(Game::(?:\w+::)*\w+)",
                  lambda m: "::" + m.group(1) if m.group(1) in ENUMS or m.group(1) in STRUCTS else m.group(1), t)


def map_type(raw):
    """The C++ spelling to emit, or a KINDS reason when AssetGen cannot compile such a value."""
    t = " ".join(raw.split())
    # Dumper-7's parameter spellings (CppGenerator.cpp GenerateFunctionInHeader): `T&` is a ReferenceParm, the callee
    # writing through it (`TArray<FString>& Errors`), whatever T is; `const T&` a by-value in-parm of a move type;
    # `T*` on a non-object an OutParm. The reference stays a reference - AssetGen passes such an argument by address.
    if t.endswith("&") and not t.startswith("const "):
        inner = map_type(t[:-1].rstrip())
        return inner if inner in KINDS or inner == "void" else inner + "&"
    base = t[6:] if t.startswith("const ") else t          # `const int32&`: a by-value scalar to the caller
    base = base[:-1].rstrip() if base.endswith("&") else base
    if base in SCALARS:
        return SCALARS[base]
    if base in TEXT_TYPES:
        return TEXT_TYPES[base]
    m = PTR.match(t)
    if m and "class " + m.group(1) in TEXT_TYPES:     # `class FString* Out`: text is no UObject, so Dumper-7 means an out-parm
        return TEXT_TYPES["class " + m.group(1)] + "&"
    # `const class UMeshComponent*& Mesh`: a ConstParm ReferenceParm object. C++ binds no `X*` to `const X*&`, so it is
    # written `X* const&`, which AssetGen reads as the same const reference (a script callee steps an out parm with no
    # result buffer, so the argument must stay a place, not become a value)
    if not m and t.startswith("const ") and t.endswith("&") and PTR.match(base):
        return "class %s* const&" % PTR.match(base).group(1)
    if m:
        return "class %s*" % m.group(1)
    m = TPL.match(t)
    if m:
        return "%s<class %s>" % (m.group(1), m.group(2))
    m = DELEGATE.match(t)
    if m:
        ret, params = map_type(m.group(2)), parse_params(m.group(3))
        if ret in KINDS or isinstance(params, str):
            return "other"
        return "%s<%s(%s)>" % (m.group(1), ret, ", ".join("%s %s" % p for p in params))
    m = CONTAINER.match(t)
    if m:
        args = [map_type(a) for a in split_args(m.group(2))]
        if any(a in KINDS or a == "void" or a.endswith("&") for a in args) or len(args) != (2 if m.group(1) == "TMap" else 1):
            return "container"
        return "%s<%s>" % (m.group(1), ", ".join(args))
    m = OUT_PTR.match(t)
    if m:
        inner = map_type(m.group(1))
        return "other" if inner == "void" else inner if inner in KINDS else inner + "&"
    m = STRUCT_REF.match(t)
    name = QUALIFIED.get(m.group(1), m.group(1)) if m else None
    if m and GAME_STRUCT_NAMES.get(name, name) in STRUCTS:
        return GAME_STRUCT_NAMES.get(name, name)
    if enum_ref(t) in ENUMS:
        return enum_ref(t)
    return classify(t)


class Struct(object):
    def __init__(self, cpp, base, path, ue_name, size):
        self.cpp, self.base, self.path, self.ue_name, self.size = cpp, base, path, ue_name, size
        self.raw_fields = []     # (raw type, name, CPF_Transient) in offset order, own fields only
        self.fields = []         # (mapped type, name), base first, filled by resolve_structs
        self.link = []           # the names EX_StructConst writes, in PropertyLink order: see resolve_structs
        self.complete = False    # every reflected field is emitted, so a constructor over all of them exists
        self.pkg = path[len("/Script/"):]
        self.is_game = False     # a game Blueprint's struct (UserDefinedStruct), Game/<cpp>.h: see game_structs
        self.real = {}           # a game struct's member -> its engine name, `MinAmount_13_06D0...`
        self.inits = {}          # a game struct's member -> its default instance's value, where that is not the zero


class Enum(object):
    def __init__(self, cpp, pkg, underlying):
        self.cpp, self.pkg, self.underlying = cpp, pkg, underlying
        self.values = []
        self.form = None         # "EnumClass" / "TEnumAsByte" off its properties (read_enum_forms), None if none says
        self.path = None         # a game Blueprint's enum (UserDefinedEnum): its /Game package, Game/<cpp>.h (game_enum_types)
        self.cooked = {}         # and enumerator -> its cooked name (NewEnumeratorN), where that is not the C++ one


ENUM_COMMENT = re.compile(r"^// Enum (\S+)\.(\w+)\s*$")
BP_ENUM_COMMENT = re.compile(r"^// UserDefinedEnum (\S+)\.(\w+)\s*$")
BP_ENUMS = set()     # the C++ names of the game's Blueprint enums (UserDefinedEnum), filled by parse_structs
# cpp name (Dumper-7's) -> Enum of each, its pkg the comment's package: the short name, or with Dumper-7's
# bFullAssetPaths the /Game path. game_enum_types keeps some.
GAME_ENUMS = {}
GAME_ENUM_PATHS = {}     # (package short name, object name) -> [/Game package paths] of each UserDefinedEnum, off the object dump
ENUM_DECL = re.compile(r"^enum class ((?:\w+::)*\w+) : (\w+)\s*$")
ENUM_VALUE = re.compile(r"^\t(\w+)\s*=\s*(-?\d+),?\s*$")
STRUCT_COMMENT = re.compile(r"^// ScriptStruct (\S+)\.(\w+)\s*$")
GAME_STRUCT_COMMENT = re.compile(r"^// UserDefinedStruct (/Game/\S+)\.(\w+)\s*$")
STRUCT_SIZE = re.compile(r"^// 0x([0-9A-Fa-f]+) \(0x([0-9A-Fa-f]+) - 0x([0-9A-Fa-f]+)\)")
# Dumper-7 writes alignas(N) when the struct's MinAlignment is more than its members give (FQuat, FPlane).
STRUCT_DECL = re.compile(r"^struct (?:alignas\((0x[0-9A-Fa-f]+)\)\s+)?((?:\w+::)?\w+)(?:\s+final)?(?:\s*:\s*public\s+(\w+))?\s*$")
TRANSIENT = re.compile(r"[(,]\s*Transient\s*[,)]")     # CPF_Transient, not DuplicateTransient / TextExportTransient


def parse_structs(path, pkg):
    """Collects every native enum and ScriptStruct of one *_structs.hpp into ENUMS / STRUCTS."""
    text = sdk_text(path)
    pending, size, cur_struct, cur_enum = None, 0, None, None
    for line in text.splitlines():
        m = ENUM_COMMENT.match(line)
        if m:
            pending = ("enum", m.group(1), m.group(2))
            continue
        m = BP_ENUM_COMMENT.match(line)
        if m:
            pending = ("bpenum", m.group(1), m.group(2))
            continue
        m = STRUCT_COMMENT.match(line)
        if m:
            pending = ("struct", m.group(1), m.group(2))
            continue
        m = GAME_STRUCT_COMMENT.match(line)
        if m:
            pending = ("gstruct", m.group(1), m.group(2))
            continue
        m = STRUCT_SIZE.match(line)
        if m:
            size = int(m.group(2), 16)
            continue
        m = ENUM_DECL.match(line)
        if m:
            cur_struct, cur_enum = None, None
            # With bFullAssetPaths a native's comment says /Script/Engine, where it said Engine.
            if pending and pending[0] == "enum" and ("/" not in pending[1] or pending[1].startswith("/Script/")):
                cpp = m.group(1).rsplit("::", 1)[-1]
                # ponytail: a native qualified because a Blueprint enum shares its name keeps the plain one; two natives
                # of one name (none in the FSD dump) would want their package's namespace, and the second is left out.
                # So is one whose Blueprint twin our mods declare (EEE's EModuleType). AssetGen takes a mod enum named
                # like an engine one either way, warning only where an enumerator FName collides.
                if cpp not in ENUMS and not (cpp != m.group(1) and any(p.endswith("/" + cpp) for p in DECLARED)):
                    if cpp != m.group(1):
                        QUALIFIED[m.group(1)] = cpp
                    cur_enum = ENUMS[cpp] = Enum(cpp, pkg, m.group(2))
                    cur_enum.ue_name = pending[2]     # `TextureGroup`, where Dumper-7 says ETextureGroup
            elif pending and pending[0] == "bpenum":
                BP_ENUMS.add(m.group(1))
                cur_enum = GAME_ENUMS[m.group(1)] = Enum(m.group(1), pending[1], m.group(2))
                cur_enum.ue_name = pending[2]
            pending = None
            continue
        m = STRUCT_DECL.match(line)
        if m:
            cur_struct, cur_enum = None, None
            cpp, leaf = m.group(2), m.group(2).rsplit("::", 1)[-1]
            # A game struct whose name another takes goes in its path's namespace; a native one (none in the FSD dump)
            # is left out.
            if pending and pending[0] == "gstruct" and cpp != leaf:
                ns = path_namespace(pending[1])
                if ns:
                    QUALIFIED[cpp] = ns + "::" + leaf
                cpp = QUALIFIED.get(cpp)
            if cpp and pending and (pending[0] == "struct" and pending[1].startswith("/Script/") and cpp == leaf
                                    or pending[0] == "gstruct"):
                cur_struct = STRUCTS[cpp] = Struct(cpp, m.group(3) or "", pending[1], pending[2], size)
                cur_struct.explicit_align = int(m.group(1), 16) if m.group(1) else 1
                if pending[0] == "gstruct":
                    cur_struct.is_game, cur_struct.pkg = True, "Game/" + leaf
            pending = None
            continue
        if line.startswith("};"):
            cur_struct, cur_enum = None, None
            continue
        if cur_enum is not None:
            m = ENUM_VALUE.match(line)
            if m:
                cur_enum.values.append((m.group(1), int(m.group(2))))
        elif cur_struct is not None and "//" in line:
            m = FIELD.match(line)
            # A member Dumper-7 adds by hand (UE5's FInstancedStruct: ScriptStruct, uint8* StructMemory) is no FProperty,
            # so neither a field EX_StructConst writes nor one a stub can declare (`uint8*` reads as an out-parm).
            # ponytail: a struct's C array member (FExpressionInput Inputs[0x3]) stays out, as before genueapi read them;
            # a class's is declared (parse_field), and a struct's would need its constructor and literals to take one.
            if m and not m.group(4) and not m.group(2).startswith(("Pad_", "BitPad_")) and "NOT AUTO-GENERATED PROPERTY" not in line:
                # The flag comment, `(Edit, Transient, ...)`, or a bitfield's `(BitIndex: .., PropSize: .. (flags))`.
                transient = bool(TRANSIENT.search(line[line.index("//"):]))
                cur_struct.raw_fields.append(("bool" if m.group(3) else m.group(1), m.group(2), transient))


def game_structs(own, content):
    """Keeps a game Blueprint's struct (UserDefinedStruct) where AssetGen can import it as it is: every member mapped,
    each joined to its engine name (`MinAmount_13_06D0...`) off the object dump, in order, and its default instance -
    which a cooked value's tags are against, and which the header says as initializers - read off the game's package
    (--game) and of kinds an initializer can say. Drops the rest, and then each struct holding a dropped one."""
    import invariants
    import struct
    dropped = []
    for st in [s for s in STRUCTS.values() if s.is_game]:
        names = [n for _, ns in sorted(REAL_FIELDS.get(st.path + "." + st.ue_name, {}).items()) for n in ns]
        why = "ours" if st.path.startswith(own) or st.path in DECLARED else "no --game" if not content else None
        if not why and not (st.complete and len(names) == len(st.raw_fields) == len(st.fields)
                            and all(is_spelling_of(n, r) for (_, n), r in zip(st.fields, names))):
            why = "members"
        if not why:
            st.real = dict((n, r) for (_, n), r in zip(st.fields, names))
            defaults = struct_defaults(content, st.path.split(".")[0])
            if isinstance(defaults, str):
                why = defaults
            else:
                by_real = dict((r, n) for n, r in st.real.items())
                types = dict((n, t) for t, n in st.fields)
                for t in defaults:
                    n, v = by_real.get(t["name"]), bytes(t["value"])
                    if t["type"] == "BoolProperty":
                        if t["bool"]:
                            st.inits[n] = "true"
                    elif not any(v):
                        continue
                    elif t["type"] == "IntProperty":
                        st.inits[n] = str(struct.unpack("<i", v)[0])
                    elif t["type"] == "FloatProperty":
                        st.inits[n] = repr(struct.unpack("<f", v)[0]) + "f"
                    elif t["type"] == "DoubleProperty":     # a UE5 Blueprint's real (none on 4.27)
                        st.inits[n] = repr(struct.unpack("<d", v)[0])
                    elif t["type"] == "ByteProperty" and t.get("enum") == "None" and types.get(n) == "uint8":
                        st.inits[n] = str(v[0])
                    else:
                        # ponytail: the scalars only; a struct, text, soft path, enum or array default drops the struct
                        why = "a %s default" % t["type"]
                        break
        if why:
            dropped.append((st.cpp, why))
            if why != "ours": GAPS.append(("game struct", st, "", "", why))
            del STRUCTS[st.cpp]
    while True:
        held = [st for st in STRUCTS.values() if st.is_game and any(d not in STRUCTS for d in
                [w for t, _ in st.fields for w in type_words(t, "F") if w != st.cpp and w not in CONV_STRUCTS])]
        if not held:
            break
        for st in held:
            dropped.append((st.cpp, "holds a dropped one"))
            GAPS.append(("game struct", st, "", "", "holds a dropped one"))
            del STRUCTS[st.cpp]
    # Dumper-7 puts F on every struct's name, one that has it already too (FEventSpawnEntry is FFEventSpawnEntry):
    # a game struct is named by prefixed(), unless that is another struct's name. Every spelling of it follows.
    for st in [s for s in STRUCTS.values() if s.is_game]:
        ns = st.cpp.rsplit("::", 1)[0] + "::" if "::" in st.cpp else ""
        name = ns + prefixed("F", st.ue_name)
        if name != st.cpp and name not in STRUCTS:
            GAME_STRUCT_NAMES[st.cpp] = name
    if GAME_STRUCT_NAMES:
        word = re.compile(r"(?<![\w:])(%s)\b" % "|".join(map(re.escape, GAME_STRUCT_NAMES)))
        respell = lambda t: word.sub(lambda m: GAME_STRUCT_NAMES[m.group(1)], t)
        for st in list(STRUCTS.values()):
            if st.cpp in GAME_STRUCT_NAMES:
                del STRUCTS[st.cpp]
                st.cpp = GAME_STRUCT_NAMES[st.cpp]
                st.pkg = "Game/" + st.cpp.rsplit("::", 1)[-1]
                STRUCTS[st.cpp] = st
            st.base = respell(st.base)
            st.fields = [(respell(t), n) for t, n in st.fields]
            st.raw_fields = [(respell(t), n, tr) for t, n, tr in st.raw_fields]
    kept = sum(1 for st in STRUCTS.values() if st.is_game)
    print("  game structs: %d kept, %d left out (%s)" % (kept, len(dropped), ", ".join(
        "%s %d" % (w, c) for w, c in collections.Counter(w for _, w in dropped).most_common())))


def struct_defaults(content, path):
    """The default instance's tags of the UserDefinedStruct in the game's package at path, off the extract (--game) or
    the unity dump's game section (a dict); or why there are none: "no package", "unversioned defaults"."""
    if isinstance(content, dict):
        row = content["user_structs"].get(path)
        return "no package" if row is None else "unversioned defaults" if row["status"] else [
            dict(name=n, type=t, value=bytes.fromhex(v), bool=b, enum=e) for n, t, v, b, e in row["defaults"]]
    import invariants
    base = game_package(content, path)
    p = invariants.Package(base) if base else None
    ex = [i for i in range(len(p.exports)) if p.class_of(i + 1) == "UserDefinedStruct"] if p else []
    if not ex:
        return "no package"
    st = p.struct(ex[0])
    if st.defaults is not None:
        return st.defaults
    # An unversioned package's default instance (RogueCore's): values in the struct's property order, decoded against
    # its own package's properties and the usmap's native structs (unversioned.py), else left out.
    if UNVERSIONED is None:
        return "unversioned defaults"
    import unversioned
    try:
        return unversioned.rows(UNVERSIONED.struct_defaults(p, ex[0], st.defaults_at))
    except unversioned.Undecodable:
        return "unversioned defaults"


UNVERSIONED = None      # an unversioned.Decoder over the dump's usmap, for a UE5 game's own packages (main, --game)


def unversioned_decoder(usmap, content):
    """(the Decoder for UNVERSIONED or None, what main prints) for the dump's usmap and the game's extracted Content.
    None where there is no usmap, it does not read (a zstd one needs Python 3.14), or the extract is known to be of
    another build: a usmap of another build can read cleanly under the wrong names (unversioned.build_check), and a
    wrong component-member join is worse than none. An extract with no build stamp is read, with a warning."""
    import unversioned
    if not usmap:
        return None, "no usmap beside the dump, so no CDO values or struct defaults"
    same, why = unversioned.build_check(content, usmap)
    if same is False:
        return None, ("NOT READ: %s. A usmap of another build can name values wrongly: re-extract (pak.py extract) "
                      "or re-dump so the two are of one build. No CDO values or struct defaults" % why)
    try:
        dec = unversioned.Decoder(unversioned.Usmap(usmap))
    except (ImportError, ValueError, OSError) as e:
        return None, ("%s unreadable (%s; a zstd usmap needs Python 3.14), so no CDO values or struct defaults"
                      % (usmap, e))
    if same is None:
        return dec, ("%s. WARNING: %s, so whether it is the usmap's build is unknown, and a usmap of another build can "
                     "name values wrongly" % (usmap, why))
    return dec, "%s (%s, as the extract)" % (usmap, why)


def object_tags(p, i):
    """Export i's tags (Package.tags); for an unversioned package (RogueCore's own) its values decoded against the
    dump's usmap, as the same rows (unversioned.rows), or None where they cannot be read: no usmap, or a value the
    decoder does not know (a struct with a native serializer it has no entry for)."""
    if not p.unversioned_props:
        return p.tags(i)
    if UNVERSIONED is None:
        return None
    import unversioned
    try:
        return unversioned.rows(UNVERSIONED.checked(p, i))
    except unversioned.Undecodable:
        return None


def game_package(content, path):
    """The file base of the /Game package at path under the content roots (each --game), else None. A later root wins,
    as a mod pak mounted after the game's own replaces its asset."""
    for root in reversed(content or []):
        base = os.path.join(root, path[len("/Game/"):])
        if os.path.exists(base + ".uasset"):
            return base
    return None


def cooked_enum_names(content, path):
    """{value: cooked enumerator name, `NewEnumerator0`} of the UserDefinedEnum in the game's package at path, under
    the content roots (--game), the closing _MAX among them; None when there is no such package."""
    if isinstance(content, dict):          # the unity dump's game section
        rows = content["user_enums"].get(path)
        return None if rows is None else dict((v, n) for v, n in rows)
    import invariants
    base = game_package(content, path)
    p = invariants.Package(base) if base else None
    ex = [i for i in range(len(p.exports)) if p.class_of(i + 1) == "UserDefinedEnum"] if p else []
    if not ex:
        return None
    # UEnum::Serialize after the tags: an object-GUID flag, then int32 count x (FName, int64) (Enum.cpp 33-90). An
    # unversioned package (RogueCore's) has no tag list, and a header counting values (the UserDescribedNames map) leaves
    # no known start: the one from which a count and that many `Enum::Name` FNames read is it.
    blob, tags = p.blob(ex[0]), p.tags(ex[0])

    def read(at):
        r = invariants.Rd(blob, at)
        if r.i32():
            r.o += 16
        out = {}
        for _ in range(r.i32()):
            full = p._name(r)
            if "::" not in full and tags.end is None:
                raise ValueError("no enumerator")
            out[r.i64()] = full.split("::")[-1]
        return out
    if tags.end is not None:
        return read(tags.end)
    for at in range(tags.header_end, len(blob) - 12):
        if blob[at:at + 4] == bytes(4):
            try:
                found = read(at)
            except (ValueError, IndexError, struct.error):
                continue
            if found:
                return found
    return None


def game_enum_types(own, content):
    """Gives a game Blueprint's enum (UserDefinedEnum) a C++ type, Game/<cpp>.h, where AssetGen can import it as another
    mod's UE_ENUM_IN enum: its /Game package off the object dump (the `// UserDefinedEnum` comment names only the
    package's short name), and its cooked enumerator names off that package (--game), joined to the dump's by value -
    Dumper-7's fork writes the display names, so `Closed` is cooked NewEnumerator0 (EnumManager.cpp BlueprintEnumNames).
    Into ENUMS, so map_type takes every member, parameter and dispatcher of one; the rest stay out, as before.
    One whose name another enum takes, which Dumper-7 qualifies (`ELogLevel_0::ELogLevel`), goes in its path's
    namespace (path_namespace). Its path is known only where the comment gives it (bFullAssetPaths) or the short name
    is its alone: Dumper-7's `_0` follows no package order."""
    dropped = []
    # Names that differ only in case (CD2's EJSONType, EMM's EJsonType) Dumper-7 leaves apart, but their headers are one
    # file on Windows: each goes in its path's namespace as a shared name does, and all in the header of the first.
    spellings = {}
    for en in GAME_ENUMS.values():
        leaf = en.cpp.rsplit("::", 1)[-1]
        spellings.setdefault(leaf.lower(), set()).add(leaf)
    for en in sorted(GAME_ENUMS.values(), key=lambda e: e.cpp):
        paths = [en.pkg] if en.pkg.startswith("/") else GAME_ENUM_PATHS.get((en.pkg, en.ue_name), [])
        path = paths[0] if len(paths) == 1 else None
        values = en.values
        dumped, leaf = en.cpp, en.cpp.rsplit("::", 1)[-1]
        twins = spellings[leaf.lower()]
        ns = path_namespace(path) if path and (dumped != leaf or len(twins) > 1) else None
        cpp = ns + "::" + leaf if ns else dumped
        # UE_ENUM_IN names the owner, the folder: the package must be named as the enum is.
        why = "no /Game path" if not paths else "shared name" if not path \
            else "package name" if path.rsplit("/", 1)[-1] != en.ue_name \
            else "ours" if (path + "/").startswith(own) or path in DECLARED else "path" if dumped != leaf and not ns \
            else "no --game" if not content \
            else "name taken" if cpp in ENUMS or cpp in STRUCTS \
            else "%s underlying" % en.underlying if en.underlying != "uint8" else None
        if not why:
            by_value = cooked_enum_names(content, path)
            # The sentinel the engine adds is named off the enum's prefix (Minehead_State's is Minehead_MAX): the dump
            # writes it as the last, largest value, and the header leaves it out as UE_ENUM's would.
            top = max(by_value) if by_value else None
            values = [(n, v) for n, v in en.values if not (v == top and n == by_value[top])]
            # Each of the dump's other values once, and the cooked _MAX beside them.
            if by_value is None:
                why = "no package"
            elif not values or len(by_value) != len(values) + 1 or any(v not in by_value for _, v in values):
                why = "entries"
            else:
                en.cooked = dict((n, by_value[v]) for n, v in values if by_value[v] != n)
        if why:
            dropped.append(why)
            if why != "ours":
                GAPS.append(("game enum", en, "", "", why))
            continue
        if cpp != dumped:
            QUALIFIED[dumped] = cpp
        en.cpp, en.values, en.path, en.pkg = cpp, values, path, "Game/" + min(twins)
        ENUMS[cpp] = en
    kept = sum(1 for e in ENUMS.values() if e.path)
    print("  game enums: %d kept, %d left out (%s)" % (kept, len(dropped), ", ".join(
        "%s %d" % (w, c) for w, c in collections.Counter(dropped).most_common())))


def resolve_structs():
    """Second pass: map field types now that every struct and enum name is known. `fields` are C++'s order, the super's
    members first, which the stub's constructor takes; `link` is what EX_StructConst writes: UStruct::Link fills
    PropertyLink from TFieldIterator(this), the struct's own properties and then each super's (Class.cpp 944-982), and
    execStructConst skips a Transient one (ScriptCore.cpp 3376-3405)."""
    done = set()

    def resolve(st):
        if st.cpp in done:
            return
        done.add(st.cpp)
        base = STRUCTS.get(st.base)
        if base:
            resolve(base)
        own, link, complete = [], [], base.complete if base else True
        for raw, name, transient in st.raw_fields:
            mapped = map_type(raw)
            weak = WEAK.match(raw.strip())
            if weak:
                # Read like an object (Types.h's TWeakObjectPtr), as a Break node does. No literal: EX_StructConst would
                # write an object into the weak pointer's bytes.
                own.append(("TWeakObjectPtr<class %s>" % weak.group(1), name))
                complete = False
                continue
            if mapped in KINDS or mapped == "void" or any(s in mapped for s in NO_STRUCT_LITERAL):
                complete = False
                GAPS.append(("struct member", st, name, raw, mapped if mapped in KINDS else
                             "other" if mapped == "void" else "no struct literal"))
                continue
            own.append((mapped, name))
            if not transient:
                link.append(name)
        st.fields = (base.fields if base else []) + own
        st.link = link + (base.link if base else [])
        st.complete = complete and bool(st.fields)

    for st in list(STRUCTS.values()):
        resolve(st)


ALIGN_BY_NAME = {"bool": 1, "uint8": 1, "int8": 1, "char": 1, "int16": 2, "uint16": 2, "wchar_t": 2,
                 "int32": 4, "uint32": 4, "float": 4, "FName": 4, "TWeakObjectPtr": 4, "TLazyObjectPtr": 4,
                 "int64": 8, "uint64": 8, "double": 8, "FString": 8, "FText": 8, "TArray": 8, "TSet": 8, "TMap": 8,
                 "TSoftObjectPtr": 8, "TSoftClassPtr": 8, "TSubclassOf": 8, "TScriptInterface": 8, "TDelegate": 8,
                 "TMulticastInlineDelegate": 8, "TMulticastSparseDelegate": 8, "TFieldPath": 8, "FScriptDelegate": 8}
_ALIGN = {}


def struct_align(st):
    """The struct's alignment as C++ lays out the dump: its largest member's (recursively), raised to an
    explicit alignas. A member type this cannot read counts as 8, the most a dumped type needs short of alignas."""
    if st.cpp in _ALIGN:
        return _ALIGN[st.cpp]
    _ALIGN[st.cpp] = 8                       # a cycle through a pointer cannot recurse; pointers are 8 anyway
    align = getattr(st, "explicit_align", 1)
    if st.base in STRUCTS:
        align = max(align, struct_align(STRUCTS[st.base]))
    for raw, _, _ in st.raw_fields:
        t = re.sub(r"^(const|struct|class|enum)\s+", "", raw.strip())
        if t.endswith("*") or t.endswith("&"):
            a = 8
        else:
            head = re.match(r"\w+", t)
            head = head.group(0) if head else t
            if head in ALIGN_BY_NAME:
                a = ALIGN_BY_NAME[head]
            elif head in STRUCTS:
                a = struct_align(STRUCTS[head])
            elif head in ENUMS:
                a = ALIGN_BY_NAME.get(ENUMS[head].underlying, 8)
            else:
                a = 8
        align = max(align, a)
    _ALIGN[st.cpp] = align
    return align


def struct_deps(st):
    """Struct names this one must be declared after."""
    out = [st.base] if st.base in STRUCTS else []
    for t, _ in st.fields:
        for word in type_words(t, "F"):          # the struct itself, or a container's element / key / value
            if word in STRUCTS and word != st.cpp:
                out.append(word)
    return out


def game_enum_words(t):
    """The game Blueprint enums type t names, anywhere in it."""
    return [w for w in type_words(t, "E") if w in ENUMS and ENUMS[w].path]


def beside(pkg, target):
    """target's header as pkg's header spells it: relative to its own folder ("../UeMeta" from Game/X), so a
    header resolves with no include path at all - an editor's IntelliSense has none."""
    return os.path.relpath(target, os.path.dirname(pkg) or ".").replace(os.sep, "/")


def emit_struct(st, conv_names, methods, spell, field=rooted):
    """field spells a game struct's member type: main passes its `rewrite`, which maps Dumper-7's `class UFoo_C` to
    the emitted Blueprint class, as a class member's type is."""
    body = ["struct %s%s" % (st.cpp, (" : public %s" % st.base) if st.base in STRUCTS else ""), "{"]
    if st.is_game:
        body[0] = "struct " + st.cpp.rsplit("::", 1)[-1]
        body.append('    UE_GAME_STRUCT("%s", "%s");' % (st.path, st.ue_name))
        body += ["    %s %s%s;" % (field(t), n, " = " + st.inits[n] if n in st.inits else "") for t, n in st.fields]
        body += hidden(['static constexpr const char* %s__UeName = "%s";' % (n, st.real[n]) for _, n in st.fields])
        body.append("};")
        return "\n".join(namespaced(st.cpp, body))
    base = STRUCTS.get(st.base)
    own = st.fields[len(base.fields):] if base else st.fields
    for t, n in own:
        body.append("    %s %s;" % (t, n))
    # C++20: any declared constructor, `= default` included, makes a struct no aggregate, and `{ .Time = 0.5f }`
    # needs one. So a struct gets a default constructor only where its other constructors would take it away.
    if st.complete or st.cpp in conv_names:
        body.append("")
        body.append("    %s() = default;" % st.cpp)
    if st.complete:
        params = CTOR_PARAMS.get(st.cpp) or ["%s %s" % (t, n) for t, n in st.fields]
        body.append("    %s(%s) {}" % (st.cpp, ", ".join(params)))
    if st.cpp in CTOR_EXTRA:
        body.append("    " + CTOR_EXTRA[st.cpp])
    if st.cpp in conv_names:
        body.append("    UE_CONV_%s" % st.cpp)
    lines, marks = method_lines(methods, spell)
    if lines:
        body += [""] + lines
    body += hidden(marks)
    body.append("};")
    return "\n".join(body)


def emit_enum(en):
    width = max([len(n) for n, _ in en.values] + [1])
    leaf = en.cpp.rsplit("::", 1)[-1]
    body = ["enum class %s : %s" % (leaf, en.underlying), "{"]
    body += ["    %-*s = %d," % (width, n, v) for n, v in en.values]
    body.append("};")
    if en.path:
        # A game Blueprint's enum is imported as another mod's would be: its owner, its object name, its cooked names.
        # A namespaced one's path is its namespace's (Cpp.cpp PathIn reads a `Game::` name as the path).
        body.append('UE_ENUM_IN(%s, "%s");' % (leaf, en.path.rsplit("/", 1)[0]))
        if en.ue_name != leaf:
            body.append('static constexpr const char* %s__UeName = "%s";' % (leaf, en.ue_name))
        if en.cooked:
            body.append('static constexpr const char* %s__UeEnumNames = "%s";'
                        % (leaf, "|".join("%s=%s" % (n, en.cooked[n]) for n, _ in en.values if n in en.cooked)))
    return "\n".join(namespaced(en.cpp, body))


OPS = {"Add": "+", "Subtract": "-", "Multiply": "*", "Divide": "/", "EqualEqual": "==", "NotEqual": "!=",
       "Less": "<", "Greater": ">", "LessEqual": "<=", "GreaterEqual": ">="}
OP_FN = re.compile(r"^(%s)_(\w+)$" % "|".join(OPS))


def operator_extra(params):
    return [single(t, 0.0001 if "Tolerance" in n else 0.0) if t in ("float", "double") else (False if t == "bool" else 0)
            for t, n in params]


def operators(classes):
    """(op, lhs, rhs) -> (ret, package, class, fn, extra) for every Kismet <Op>_<A><B> over a struct or a soft pointer
    (EqualEqual_SoftObjectReference: any two compare, by path)."""
    found = {}
    for k in sorted(classes, key=lambda k: (k.path != "/Script/Engine", k.path, k.cpp)):
        if k.is_bp:
            continue
        for is_static, ret, fname, params in k.funcs:
            m = OP_FN.match(fname)
            if not (m and is_static and len(params) >= 2):
                continue
            if UE5 and "float" in (params[0][0], params[1][0]):     # a native float operand (Multiply_LinearColorFloat)
                continue
            lhs, rhs = real(params[0][0]), real(params[1][0])
            if soft_template(conv_kind(lhs) or "") and conv_kind(lhs) == conv_kind(rhs):
                lhs, rhs = conv_kind(lhs), conv_kind(rhs)
            elif lhs not in STRUCTS and rhs not in STRUCTS and lhs not in CONV_STRUCTS:
                continue
            key, row = (OPS[m.group(1)], lhs, rhs), (ret, k.path, k.ue_name, fname, operator_extra(params[2:]),
                                                     ref_positions(k.ue_name, fname, params))
            # FString has both StrStr and StriStri; `==` on names/paths wants the case-insensitive one.
            if key not in found or ("_Stri" in fname and "_Stri" not in found[key][3]):
                found[key] = row
    return found


def write_operators(classes, out_dir):
    ops = operators(classes)
    by_pkg = {}
    for (op, lhs, rhs), (ret, pkg, cls, fn, extra, refs) in ops.items():
        tpl = soft_template(lhs)
        decl = ("template <class A, class B> inline %s operator%s(const %s<A>&, const %s<B>&) { return {}; }"
                % (ret, op, tpl, tpl)) if tpl else \
            "inline %s operator%s(const %s&, const %s&) { return {}; }" % (ret, op, lhs, rhs)
        by_pkg.setdefault(pkg[len("/Script/"):], []).append(decl)
    rows = []
    for (op, lhs, rhs), (ret, pkg, cls, fn, extra, refs) in sorted(ops.items()):
        args = ", ".join(("true" if a else "false") if isinstance(a, bool) else repr(a) for a in extra)
        rows.append('  {"op": "%s", "lhs": "%s", "rhs": "%s", "ret": "%s", "package": "%s", "class": "%s", "fn": "%s", "extra": [%s], "refs": %s}'
                    % (op, lhs, rhs, ret, pkg, cls, fn, args, json.dumps(refs)))
    write_out(os.path.join(out_dir, "Ops.json"), "utf-8", "[\n" + ",\n".join(rows) + "\n]\n")
    print("  operators: %d" % len(ops))
    return by_pkg


def write_types(out_dir):
    rows = ['{', '  "enums": {']
    # A game Blueprint's enum is not here: its header's UE_ENUM_IN says what the compiler needs (emit_enum).
    ens = sorted((e for e in ENUMS.values() if not e.path), key=lambda e: e.cpp)
    rows += ['    "%s": {"package": "/Script/%s", "name": "%s", "underlying": "%s", "first": "%s"%s}%s'
             % (e.cpp, e.pkg, e.ue_name, e.underlying, e.values[0][0] if e.values else "",
                ', "form": "%s"' % e.form if e.form else "", "," if i + 1 < len(ens) else "")
             for i, e in enumerate(ens)]
    rows += ['  },', '  "structs": {']
    sts = sorted((t for t in STRUCTS.values() if not t.is_game), key=lambda t: t.cpp)
    for i, st in enumerate(sts):
        fields = ", ".join('["%s", "%s"]' % (t, n) for t, n in st.fields)
        # A literal's member order where it is not `fields`': a struct with a super and members of its own, or one with
        # a Transient member. Only a complete struct takes a literal at all.
        link = ', "link": [%s]' % ", ".join('"%s"' % n for n in st.link) \
            if st.complete and st.link != [n for _, n in st.fields] else ""
        rows.append('    "%s": {"package": "%s", "name": "%s", "size": %d, "align": %d, "complete": %s, "fields": [%s]%s}%s'
                    % (st.cpp, st.path, st.ue_name, st.size, struct_align(st), "true" if st.complete else "false",
                       fields, link, "," if i + 1 < len(sts) else ""))
    gs = sorted((t for t in STRUCTS.values() if t.is_game), key=lambda t: t.cpp)
    rows += ['  },', '  "game_structs": {']
    rows += ['    "%s": {"package": "%s", "name": "%s", "fields": [%s]}%s'
             % (st.cpp, st.path, st.ue_name, ", ".join('["%s", "%s", "%s"]' % (t, n, st.real[n]) for t, n in st.fields),
                "," if i + 1 < len(gs) else "") for i, st in enumerate(gs)]
    rows += ['  }', '}']
    write_out(os.path.join(out_dir, "Types.json"), "utf-8", "\n".join(rows) + "\n")
    print("  types: %d enums (%d enum class, %d TEnumAsByte), %d structs (%d complete)"
          % (len(ENUMS), sum(1 for e in ENUMS.values() if e.form == "EnumClass"),
             sum(1 for e in ENUMS.values() if e.form == "TEnumAsByte"), len(STRUCTS), sum(1 for t in STRUCTS.values() if t.complete)))


def split_params(text):
    out, depth, start = [], 0, 0
    for i, c in enumerate(text):
        if c in "<(":
            depth += 1
        elif c in ">)":
            depth -= 1
        elif c == "," and depth == 0:
            out.append(text[start:i])
            start = i + 1
    if text[start:].strip():
        out.append(text[start:])
    return out


def first_unmapped(text):
    """The first parameter of `text` that parse_params cannot map, as Dumper-7 wrote it: what keeps a function out."""
    for raw in split_params(text):
        p = raw.strip()
        m = re.match(r"^(.*?)([A-Za-z_]\w*)$", p)
        if not m or map_type(m.group(1)) in KINDS + ("void",):
            return p
    return text


def parse_params(text):
    """[(type, name)], or a KINDS reason if any parameter is out of reach."""
    if not text.strip():
        return []
    out = []
    for raw in split_params(text):
        p = raw.strip()
        m = re.match(r"^(.*?)([A-Za-z_]\w*)$", p)
        if not m:
            return "other"
        mapped = map_type(m.group(1))
        if mapped in KINDS:
            return mapped
        if mapped == "void":
            return "other"
        out.append((mapped, m.group(2)))
    return out


# ---- forwarders ----------------------------------------------------------------------------------------------
# What UObject has in C++ but not as a UFunction. The header declares each as a method and names, in a marker the
# compiler reads (`X__UeForward`), the static library function that does it - the object goes first among its
# arguments, as the editor's node takes it on its target pin. Any object, `this` included.
UOBJECT_FORWARDS = (
    ("class UObject*", "GetOuter", "UObject_GetOuter"),       # a free inline function: the read below, no engine call
    ("class UClass*", "GetClass", "UGameplayStatics::GetObjectClass"),
    ("FString", "GetName", "UKismetSystemLibrary::GetObjectName"),
)

# A component's place under another, which a constructor gives it with USceneComponent::SetupAttachment: no UFunction
# either. In UE_DEFAULTS AssetGen reads it and calls nothing, the attachment being the SCS node's parent there. Anywhere
# else the call forwards to the inline below, which attaches at once as USceneComponent::OnRegister would have
# (SceneComponent.cpp 667-683: AttachToComponent with KeepRelativeTransform, which does not weld): a component a
# function reaches is registered, and the engine's own call then does nothing (it ensures !bRegistered, 1748-1765).
# class -> [(return, method, its parameters, what it forwards to)]: a free inline function, defined after the package's
# classes (FORWARD_DEFS), or a library static. UClass::IsChildOf is no UFunction either; Blueprint's Class Is Child Of
# node is UKismetMathLibrary::ClassIsChildOf.
CLASS_FORWARDS = {
    "USceneComponent": [("void", "SetupAttachment", "class USceneComponent* InParent, FName InSocketName = FName()",
                         "USceneComponent_SetupAttachment")],
    "UClass": [("bool", "IsChildOf", "class UClass* ParentClass", "UKismetMathLibrary::ClassIsChildOf")],
    "UObject": [("bool", "IsA", "class UClass* SomeBase", "UObject_IsA")],
}
# A free inline whose body needs another package's classes is defined in that package's header, not its class's: package
# of each such target. UObject_IsA calls Engine's statics, and CoreUObject.h cannot include Engine.h.
FORWARD_HOME = {"UObject_IsA": "Engine"}
FORWARD_DEFS = {
    "USceneComponent_SetupAttachment": [
        "inline void USceneComponent_SetupAttachment(class USceneComponent* Child, class USceneComponent* InParent,",
        "                                            FName InSocketName = FName())",
        "{",
        "    Child->K2_AttachToComponent(InParent, InSocketName, EAttachmentRule::KeepRelative, EAttachmentRule::KeepRelative,",
        "                                EAttachmentRule::KeepRelative, false);",
        "}"],
    # Obj->IsA(Class): what a Blueprint spells Get Class -> Class Is Child Of. Null-safe, as GetObjectClass is.
    "UObject_IsA": [
        "inline bool UObject_IsA(class UObject* Obj, class UClass* SomeBase)",
        "{",
        "    return UKismetMathLibrary::ClassIsChildOf(UGameplayStatics::GetObjectClass(Obj), SomeBase);",
        "}"],
}


def hidden(marks):
    """A class's markers, which only AssetGen reads, at its bottom in a private `struct UeMarkers`: IntelliSense lists
    none of them, and a mod class deriving it sees none."""
    return ["private:", "    struct UeMarkers", "    {"] + ["        " + m for m in marks] + ["    };"] if marks else []


# ---- struct methods ------------------------------------------------------------------------------------------
# The editor drags a struct's pin out to every library static that takes the struct first. Here each one is a const
# method of the struct, `AssetData.GetExportTextName()` for UAssetRegistryHelpers::GetExportTextName(AssetData), with a
# `<M>__UeForward` marker naming the static, which AssetGen calls with the struct first as it does UObject's
# (UOBJECT_FORWARDS). A one-parameter Conv_ is `To<Target>()`: `Path.ToSoftClassPtr()`, `Vec.ToString()`. The value
# types Types.h declares - FString, FName, FText and the soft pointers - get theirs through Methods_<T>.inc, which it
# includes. A comment above each names the static and its header, which IntelliSense shows on hover: the call needs
# that header. Two libraries' functions of one name are overloads when their parameter counts differ (FString's Split:
# UBlueprintPathsLibrary's three, UKismetStringLibrary's five), their marker the statics joined by ';' in declaration
# order. Of a pair with one count, which a call could not tell apart, /Script/Engine's is kept and then by package, as
# conversions() picks, except that UKismetStringLibrary's wins on FString; the clash is logged (CLASHES). Left out:
# operators (Ops.json), the container libraries (Containers.h), a function taking a world context or a latent one (the
# overloads that leave them out share the name), and a name the type already has.
TYPE_TAKEN = {"FString": {"Data", "Length", "Capacity"}, "FName": {"Val"}, "FText": {"Val"},
              "TSoftObjectPtr": {"Path"}, "TSoftClassPtr": {"Path"}}
CLASHES = []    # struct_methods' "<type>.<method>: <kept> kept, <other> left out", printed by write_type_methods
TO_NAMES = {"int": "Int", "int64": "Int64", "uint8": "Byte", "bool": "Bool", "float": "Float", "double": "Double"}
STRING_TEMPLATES = ("template <class T> struct TArray;", "template <class T> struct TSet;",
                    "template <class K, class V> struct TMap;", "template <class T> struct TSubclassOf;",
                    "template <class T> struct TSoftObjectPtr;", "template <class T> struct TSoftClassPtr;",
                    "template <class T> struct TScriptInterface;", "template <class E> struct TEnum;",
                    "template <class Sig> struct TDelegate;", "template <class Sig> struct TMulticastInlineDelegate;")


def to_name(ret):
    """`To<Target>` for a Conv_ returning ret: ToString, ToSoftClassPtr, ToVector, ToObject, ToInt."""
    t = re.sub(r"^const\s+|class\s+|[&*\s]+$", "", ret).split("<", 1)[0].strip()
    return "To" + TO_NAMES.get(t, t[1:] if len(t) > 1 and t[0] in "FTUAE" and t[1].isupper() else t)


def struct_methods(classes):
    """type -> {method: [(library class, its function, return type, the parameters after the value)], one per overload},
    keyed by the struct, FString / FName / FText, or the soft pointer template. Run after write_events, which fills
    NOT_CALLABLE and REAL_FUNCS. Fills CLASHES."""
    found = {}
    for k in sorted(classes, key=lambda k: (k.path != "/Script/Engine", k.path, k.cpp)):
        if k.is_bp or k.ue_name in CONTAINER_LIBS:
            continue
        for is_static, ret, fname, params in k.funcs:
            real = REAL_FUNCS.get((k.stem, k.cpp, fname)) or (None if REAL_FUNCS else fname)
            if not (is_static and params and real) or (k.ue_name, real) in NOT_CALLABLE or OP_FN.match(fname):
                continue
            s, rest = params[0][0], params[1:]
            s = s if s in STRUCTS or s in CONV_STRUCTS else s.split("<", 1)[0]
            if s not in STRUCTS and s not in TYPE_TAKEN:
                continue
            name = fname
            if CONV.match(fname):
                if rest or fname in CONV_SKIP or ret == "void":
                    continue
                name = to_name(ret)
            if any(t in ("struct FLatentActionInfo", "FLatentActionInfo") or t.startswith("TMulticastSparseDelegate")
                   or (t == "class UObject*" and n.startswith("WorldContext")) for t, n in rest):
                continue
            mine = found.setdefault(s, {})
            taken = TYPE_TAKEN[s] if s in TYPE_TAKEN else set(n for _, n in STRUCTS[s].fields)
            if name in taken or name == s:
                continue
            refs = REF_PARMS.get((k.ue_name, real), ())
            this = (k, fname, ret, [(const_ref(t) if n in refs else t, n) for t, n in rest])
            same = next((i for i, o in enumerate(mine.setdefault(name, [])) if len(o[3]) == len(rest)), None)
            if same is None:
                mine[name].append(this)
                continue
            kept, dropped = mine[name][same], this
            if s == "FString" and k.cpp == "UKismetStringLibrary" and kept[0].cpp != k.cpp:
                kept, dropped = this, kept
                mine[name][same] = this
            CLASHES.append("%s.%s: %s::%s kept, %s::%s left out" % (s, name, kept[0].cpp, kept[1], dropped[0].cpp, dropped[1]))
    return found


def method_lines(methods, spell):
    """The declarations of a type's methods (struct_methods), each under a comment naming where it comes from, and
    their markers for hidden()."""
    lines, marks = [], []
    for name in sorted(methods):
        for k, fname, ret, rest in methods[name]:
            lines.append("    // %s::%s (%s.h)" % (k.cpp, fname, k.header))
            lines.append("    %s %s(%s) const;" % (spell(ret), name, ", ".join("%s %s" % (spell(t), n) for t, n in rest)))
        marks.append('static constexpr const char* %s__UeForward = "%s";' % (
            name, ";".join("%s::%s" % (k.cpp, fname) for k, fname, _, _ in methods[name])))
    return lines, marks


def method_types(methods):
    """Every type a struct's methods name, for the forward declarations their header needs."""
    return [t for overloads in methods.values() for _, _, ret, rest in overloads for t in [ret] + [t for t, _ in rest]]


def forward_decls(types, pkg=None):
    """`struct F;` for each struct the types name, and `enum class E : uint8;` for each enum pkg does not define: a
    method's types may come from a package that includes this one, or be a struct pkg defines further down (FVector's
    MakeBox returns an FBox). pkg's own enums come before its structs."""
    words = set(w for t in types for w in re.findall(r"[A-Za-z_]\w*", t))
    return (["struct %s;" % w for w in sorted(words) if w in STRUCTS]
            + ["enum class %s : %s;" % (w, ENUMS[w].underlying) for w in sorted(words) if w in ENUMS and ENUMS[w].pkg != pkg])


def write_type_methods(methods, spell, out_dir):
    """Methods.h, the forward declarations Types.h needs ahead of its value types, and Methods_<T>.inc, the methods
    Types.h includes at the bottom of each (FString, FName, FText, TSoftObjectPtr, TSoftClassPtr)."""
    types = []
    for s in sorted(TYPE_TAKEN):
        lines, marks = method_lines(methods.get(s, {}), spell)
        types += method_types(methods.get(s, {}))
        write_out(os.path.join(out_dir, "Methods_%s.inc" % s), "utf-8-sig",
            "\n".join(["/* %s's methods, generated by AssetGen/tools/genueapi.py. Do not edit. Types.h includes this"
                       " at the bottom of %s. */" % (s, s)] + lines + hidden(marks)) + "\n")
    refs = sorted(set(c for t in types for c in class_refs(t)))
    out = ["#pragma once",
           "/* What the methods of Types.h's value types (Methods_<T>.inc) name, declared ahead of them.",
           "   Generated by AssetGen/tools/genueapi.py. Do not edit. */"]
    out += list(STRING_TEMPLATES) + ["class %s;" % c for c in refs] + forward_decls(types)
    write_out(os.path.join(out_dir, "Methods.h"), "utf-8-sig", "\n".join(out) + "\n")
    print("  value-type methods: %d on %d types; %s" % (
        sum(len(m) for m in methods.values()), sum(1 for m in methods.values() if m),
        ", ".join("%s %d" % (s, len(methods.get(s, {}))) for s in sorted(TYPE_TAKEN))))
    for c in CLASHES:
        print("  method clash: " + c)


# ---- subsystem getters ---------------------------------------------------------------------------------------
# The editor's Get <X> node (K2Node_GetSubsystem, K2Node_GetEngineSubsystem ...) is a call to the
# USubsystemBlueprintLibrary getter for X's kind with X as its class, the result pin retyped to X: no cast node. A class
# under a kind gets the same as `static X* Get(...)`, one overload per getter of its kind, taking the getter's other
# parameters. A context object is `WorldContextObject = nullptr`, which AssetGen makes the caller's self, the node's
# hidden pin. The kinds are the library's own - a getter is a static returning K* that takes TSubclassOf<K> - so an
# engine with another (UE5's GetAudioEngineSubsystem) needs nothing here.
def subsystem_kinds(by_name):
    """kind class -> [(getter, its parameters, the TSubclassOf's index among them)]"""
    lib = by_name.get("USubsystemBlueprintLibrary")
    kinds = {}
    for is_static, ret, fname, params in lib.funcs if lib else ():
        m = PTR.match(ret)
        cls = [i for i, (t, _) in enumerate(params) if m and t == "TSubclassOf<class %s>" % m.group(1)]
        if is_static and len(cls) == 1:
            kinds.setdefault(m.group(1), []).append((fname, params, cls[0]))
    return kinds


def subsystem_get(k, by_name, kinds, rewrite):
    """X::Get: its declarations in the class, and its definitions, which go after the package's classes (Engine.h can
    declare USubsystemBlueprintLibrary after a subsystem of its own). None for a kind itself, or where a Get would hide
    a UFunction of that name."""
    kind, names = by_name.get(k.base), set(f for _, _, f, _ in k.funcs)
    while kind and kind.cpp not in kinds:
        names.update(f for _, _, f, _ in kind.funcs)
        kind = by_name.get(kind.base)
    if not kind or "Get" in names:
        return [], []
    # A Blueprint's whole path only where the definition starts, at global scope: inside `namespace Game::Game::X` (or
    # after `X::Get(`, in X's scope) `Game::` names the inner Game. There X is X's own name.
    me = k.name
    decls, defs = [], []
    for getter, params, cls in kinds[kind.cpp]:
        own, args = [], []
        for i, (t, n) in enumerate(params):
            if i == cls:
                args.append("%s::StaticClass()" % me)
                continue
            n = "WorldContextObject" if t == "class UObject*" else n
            own.append("%s %s" % (rewrite(t), n))
            args.append(n)
        default = " = nullptr" if own and own[-1].endswith(" WorldContextObject") else ""
        decls.append("    static %s* Get(%s%s);" % (me, ", ".join(own), default))
        defs.append("inline %s* %s::Get(%s) { return (%s*)USubsystemBlueprintLibrary::%s(%s); }"
                    % (k.emit, k.emit, ", ".join(own), me, getter, ", ".join(args)))
    return decls, defs


# ---- engine names --------------------------------------------------------------------------------------------
# Dumper-7 respells what C++ cannot say. A member that collides with an inherited one gets a tail (a Blueprint
# class's `Name` is `Name_0`, the SDK's UObject having a Name; `UberGraphFrame_<Class>`), a character C++ has no use
# for becomes `_` (`Audio Flying` -> `Audio_Flying`), a leading digit becomes a word (`3P_MugScale` ->
# `ThreeP_MugScale`). The engine knows a property or a function by its own name only, and a real name may end in
# `_<digits>` too (`Tier_1`, `Banner_16_9`), so no rule can undo the respelling. A header says the real name beside
# the member it differs for:
#     static constexpr const char* Name_0__UeName = "Name";
# and AssetGen cooks through it. Members: the dump's GObjects-Dump-WithProperties.txt lists every class with its
# properties, offset first. Functions: <Pkg>_functions.cpp names the real one above each wrapper.
DUMP_PROPERTY = re.compile(r"^\[([0-9A-Fa-f]{8})\] \{0x[0-9A-Fa-f]+\}     (\S+) (.*)$")     # test first: an object line matches too
DUMP_OBJECT = re.compile(r"^\[[0-9A-Fa-f]{8}\] \{0x[0-9A-Fa-f]+\} (\S+) (.*)$")
FIELD_OFFSET = re.compile(r"^\s*0x([0-9A-Fa-f]+)\(0x[0-9A-Fa-f]+\)\(")
REAL_FIELDS = {}     # "<class path>.<class name>" -> {offset: [property names, in the dump's order]}
REAL_FUNCS = {}      # (SDK file stem, Dumper-7's class spelling, its function spelling) -> the engine's function name
# "<class path>.<class name>", lowered -> [(subobject name, its class's name)] on that class's CDO. Lowered: the CDO's
# name is an FName of its own, Default__FlareGun under a class Dumper-7 spelled Flaregun in one dump of CL-169161.
SUBOBJECTS = {}
SIGNATURES = {}      # a delegate signature function's path -> [(field class, name)] of its parameters, in the dump's order
DUMP_SUBOBJECT = re.compile(r"^(/Script/[^.]+)\.Default__([^.:]+)\.([^.:]+)$")
NUMBER_WORDS = ("Zero", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine")


def read_real_fields(sdk_dir):
    path = os.path.join(sdk_dir, "..", "..", "GObjects-Dump-WithProperties.txt")
    if sdk_key(path) not in SDK_FILES and not os.path.exists(path):
        # Without it every respelled member (UFSDSaveGame's Index_0) cooks by its C++ name, which the engine does not
        # know: its default and its reads are lost in game, silently. So no UeApi rather than that one.
        sys.exit("no %s: run genueapi on the SDK inside its Dumper-7 dump, not a copy of it" % os.path.normpath(path))
    cur, owner, sig = None, None, None
    for line in sdk_lines(path):
        if not line.startswith("["):
            continue
        m = DUMP_PROPERTY.match(line)
        if m:
            if cur is not None:
                cur.setdefault(int(m.group(1), 16), []).append(m.group(3).rstrip("\r\n"))
            if owner and m.group(2) in ("EnumProperty", "ByteProperty"):
                ENUM_PROPS.setdefault((owner, int(m.group(1), 16)), []).append((m.group(3).rstrip("\r\n"), m.group(2)))
            if sig is not None:
                sig.append((m.group(2), m.group(3).rstrip("\r\n")))
            continue
        m = DUMP_OBJECT.match(line)
        owner = m.group(2).rstrip("\r\n") if m else None
        if m and m.group(1) == "UserDefinedEnum":
            package, name = owner.rsplit(".", 1)
            GAME_ENUM_PATHS.setdefault((package.rsplit("/", 1)[-1], name), []).append(package)
        cur = REAL_FIELDS.setdefault(owner, {}) if m and (m.group(1).endswith("Class") or m.group(1) == "UserDefinedStruct") \
            else None
        sig = SIGNATURES.setdefault(owner, []) if m and m.group(1) in ("DelegateFunction", "SparseDelegateFunction") else None
        sub = DUMP_SUBOBJECT.match(m.group(2).rstrip("\r\n")) if m else None
        if sub:
            SUBOBJECTS.setdefault((sub.group(1) + "." + sub.group(2)).lower(), []).append((sub.group(3), m.group(1)))


# ---- enum forms
# The editor makes a pin of an enum an EnumProperty over a ByteProperty when the UEnum's CppForm is EnumClass, and a
# ByteProperty naming the enum otherwise (KismetCompilerMisc.cpp 1071-1094). The dump does not write CppForm, but UHT
# reflects a member or parameter of an `enum class` type as an FEnumProperty and a TEnumAsByte<> one as an FByteProperty,
# and the object dump names each property's field class while the SDK headers name its enum. The join is on (owner,
# offset), as REAL_FIELDS' is, with the name its control: Dumper-7 respells a member (Bosco.UsePlayerActivatedAbillity's
# parameter `Index` is the header's `Index_0`, and so are 185 members of a native enum on the FSD dump), and a join on
# the name lost those, and with them EAbilityIndex's only property. So joined, every enum's properties come out one
# kind: on the FSD 4.27 dump 842 enum classes and 354 TEnumAsByte enums, none both, and the 198 native enums any
# property of the game's own cooked Blueprints is of (variables, parameters, locals) are the kind the dump says, bar
# one the dump has no property of (2026-10-01). An enum no member or parameter in the headers is of has no form there
# (249 of 1445). 7 of those are a native delegate's parameter, which the dump lists under the delegate's signature
# function and no header names (delegate_enum_kinds), and 3 a container's element, whose field class the dump does not
# give: scan_game reads two off the game (a Blueprint local, a data asset's tags); ESteamVRInputStringBits stays
# without. AssetGen keeps an enum with no form a ByteProperty.
ENUM_PROPS = {}      # (owner path, offset) -> [(property name, "EnumProperty" / "ByteProperty")], off the object dump
ENUM_OWNER = re.compile(r"^// \w+ (/.*?)\s*$")     # "// Class /Script/Engine.Actor", "// Function /Game/A.B_C.Do It"
ENUM_MEMBER = re.compile(r"^\t(?:const\s+)?((?:\w+::)?E\w+)\s*&?\s+(\w+)(?:\[\w+\])?;\s+// 0x([0-9A-Fa-f]+)\(")
DELEGATE_PARAMS = re.compile(r"(?:TDelegate|TMulticastInlineDelegate|TMulticastSparseDelegate)<[^()<>]*\(([^()]*)\)")
# The field class each spelling of a delegate's parameter can be, where one alone fits: the control on the join below.
FIELD_OF_PREFIX = (("TArray<", "ArrayProperty"), ("TSet<", "SetProperty"), ("TMap<", "MapProperty"),
                   ("struct ", "StructProperty"), ("TSubclassOf<", "ClassProperty"), ("TSoftObjectPtr<", "SoftObjectProperty"),
                   ("TSoftClassPtr<", "SoftClassProperty"), ("TWeakObjectPtr<", "WeakObjectProperty"),
                   ("TScriptInterface<", "InterfaceProperty"), ("TDelegate<", "DelegateProperty"))
FIELD_OF_TYPE = {"bool": "BoolProperty", "float": "FloatProperty", "double": "DoubleProperty", "int8": "Int8Property",
                 "int16": "Int16Property", "int32": "IntProperty", "int64": "Int64Property", "uint8": "ByteProperty",
                 "uint16": "UInt16Property", "uint32": "UInt32Property", "uint64": "UInt64Property",
                 "class FString": "StrProperty", "class FName": "NameProperty", "class FText": "TextProperty"}


def field_fits(ctype, field):
    """Whether a parameter the SDK spells ctype can be a property of the dump's field class `field`."""
    if enum_ref(ctype.strip()) in ENUMS:
        return field in ("EnumProperty", "ByteProperty")
    t = re.sub(r"\s*&$", "", re.sub(r"^const\s+", "", ctype.strip()))
    for prefix, want in FIELD_OF_PREFIX:
        if t.startswith(prefix):
            return field == want
    if t in FIELD_OF_TYPE:
        return field == FIELD_OF_TYPE[t]
    return field in ("ObjectProperty", "ClassProperty") if t.endswith("*") else True


def delegate_enum_kinds(signatures):
    """{enum: {"EnumProperty" / "ByteProperty"}} off the native delegates' parameters, from {(owner path, ((type, name),
    ...))}: each delegate the headers spell, as its signature (`TMulticastInlineDelegate<void(ETemperatureSeverityType
    Severity)>`), and the class, struct or function that spells it. No header names the signature function, so the join
    to the dump's (SIGNATURES) is on the parameters themselves: a signature whose parameters are those names in that
    order, each of a field class its spelling can be - the InAppPurchase proxies' OnSuccess take (PurchaseStatus,
    InAppPurchaseReceipts) in two signatures, one with a struct and a ByteProperty, the other with an array and an
    EnumProperty, and the types tell them apart. Looked for first under the owner (a class's own delegate types), then in
    its package, then anywhere (UQuartzClockHandle's take Engine's OnQuartzCommandEvent). Where those found disagree on a
    parameter's field class, the join cannot tell which is meant, and that parameter shows nothing."""
    kinds = {}
    params_of = dict((path, [x for x in sig if x[1] != "ReturnValue"]) for path, sig in SIGNATURES.items())
    for owner, params in signatures:
        scope = owner.rsplit(".", 1)[0] if owner.count(".") > 1 else owner      # a function's class
        found = []
        for near in (lambda p: p.startswith(owner + ".") or p.startswith(scope + "."),
                     lambda p: p.startswith(owner.split(".")[0] + "."), lambda p: True):
            found = [sig for path, sig in params_of.items() if near(path) and len(sig) == len(params) and
                     all(is_spelling_of(n, real) and field_fits(t, field) for (t, n), (field, real) in zip(params, sig))]
            if found:
                break
        for at, (t, _) in enumerate(params):
            e = enum_ref(t.strip())
            seen = set(sig[at][0] for sig in found)
            if e in ENUMS and len(seen) == 1:
                kinds.setdefault(e, set()).update(seen)
    return kinds


def read_enum_forms(sdk_dir, game_forms):
    """Sets each Enum's form from its properties: the object dump's (ENUM_PROPS, joined to the member the SDK headers
    declare), then for an enum no member shows, the native delegates' parameters (delegate_enum_kinds), then game_forms
    ({enum path: {"EnumProperty" / "ByteProperty"}}, what the game's cooked packages hold, scan_game), the editor's own
    choice and so the one kept where they disagree. Properties our own mods have in a dump taken with them loaded are
    AssetGen's, and do not count."""
    seen, signatures = {}, set()
    for name in [f for f in sdk_names(sdk_dir) if f.endswith(("_classes.hpp", "_structs.hpp", "_parameters.hpp"))]:
        owner = None
        for line in sdk_lines(os.path.join(sdk_dir, name)):
            if line.startswith("// "):
                m = ENUM_OWNER.match(line)
                owner = m.group(1) if m else owner
                continue
            if line.startswith("};"):
                owner = None
                continue
            if owner and owner.startswith("/Game/_ElytrasMods/"):
                continue
            for d in DELEGATE_PARAMS.finditer(line):
                params = tuple((p.group(1).strip(), p.group(2)) for p in
                               (re.match(r"^(.*?)\s*\b([A-Za-z_]\w*)$", a) for a in split_args(d.group(1))) if p)
                if any(enum_ref(t) in ENUMS for t, _ in params):
                    signatures.add((owner or "", params))
            m = ENUM_MEMBER.match(line) if owner else None
            e = QUALIFIED.get(m.group(1), m.group(1)) if m else None
            if e not in ENUMS:
                continue
            # Dumper-7's own UObject members (Object.Flags) are no property, and have none at their offset.
            props = ENUM_PROPS.get((owner, int(m.group(3), 16)), ())
            kind = next((k for real, k in props if is_spelling_of(m.group(2), real)), None)
            if kind:
                seen.setdefault(e, set()).add(kind)
    added, agree, differ = 0, 0, []
    for cpp, kinds in sorted(delegate_enum_kinds(signatures).items()):
        if kinds and cpp not in seen:
            seen[cpp], added = set(kinds), added + 1
        elif kinds and seen[cpp] != kinds:
            differ.append(cpp)
        elif kinds:
            agree += 1
    print("  enum forms off native delegates' parameters: %d new, %d as their members'%s" % (
        added, agree, "; NOT the members' kind, check the join: " + ", ".join(differ) if differ else ""))
    by_path = dict(("/Script/%s.%s" % (e.pkg, e.ue_name), e) for e in ENUMS.values())
    for path, kinds in game_forms.items():
        e = by_path.get(path)
        if e is not None and seen.get(e.cpp, kinds) != kinds:
            print("  enum %s: the dump's properties are %s, the game's Blueprints' %s; kept the game's"
                  % (e.cpp, "/".join(sorted(seen[e.cpp])), "/".join(sorted(kinds))))
        if e is not None:
            seen[e.cpp] = set(kinds)
    for cpp, kinds in seen.items():
        if len(kinds) == 1:
            ENUMS[cpp].form = "EnumClass" if kinds == {"EnumProperty"} else "TEnumAsByte"
        else:
            print("  enum %s: both EnumProperty and ByteProperty properties, its form left unknown" % cpp)


# A native reads a const reference parameter (ConstParm + ReferenceParm) by address: P_GET_PROPERTY_REF takes
# Stack.MostRecentPropertyAddress whenever the argument left one, and a nested call leaves the address of whatever
# ITS arguments read last (`Conv_TextToString(Conv_Int64ToText(Big))` read the int64 as an FText and crashed DRG). So
# such a parameter stays `const T&` in the header, and AssetGen gives a computed argument a local of its own first.
# Dumper-7 spells a by-value move type `const T&` too; only the flag comment in <Pkg>_parameters.hpp tells them apart.
PARAM_FUNC = re.compile(r"^// Function (\S+)\.(\w+)\.(.+)$")
PARAM_LINE = re.compile(r"^\t(.+?)\s+(\w+)(?:\[\w+\])?;\s+// 0x\w+\(0x\w+\)\((.*)\)\s*$")
REF_PARMS = {}       # (class, engine function name) -> {parameter spellings that are const references}
# Before calling a native, the editor empties each TArray parameter that is CPF_OutParm and none of ReferenceParm /
# ConstParm / ReturnParm, "in case the native function doesn't clear them before filling" (KismetCompilerVMBackend.cpp
# 1152-1174), and a native such as GenericSet_ToArray relies on it, appending (BlueprintSetLibrary.cpp 53-70). UeApi
# spells that array `T&`, as it does a UPARAM(ref) one the native reads (AssetRegistry's RunAssetsThroughFilter):
# only the flags tell them apart, so OutArrays.json names them.
OUT_ARRAYS = {}      # (package leaf, class, engine function name) -> [index among the parameters, return left out]
# A const reference parameter is CPF_OutParm, and the VM steps an out parameter's argument with no result buffer where
# it does not call the function (UObject::SkipFunction, ScriptCore.cpp 764: an authority-only call on a client, a
# cosmetic one on a dedicated server, an absorbed RPC) and into a script callee (ProcessScriptFunction): a constant or
# an InstanceDelegate there writes through null. const_ref keeps a delegate's and an object's spelling by value, so
# ValueRefs.json names those parameters, and AssetGen gives such an argument a local of its own first.
VALUE_REFS = {}      # (package leaf, class, engine function name) -> [index among the parameters, return left out]


def read_ref_parms(sdk_dir):
    for name in sdk_names(sdk_dir):
        if not name.endswith("_parameters.hpp"):
            continue
        cur, at = None, 0
        for line in sdk_lines(os.path.join(sdk_dir, name)):
            line = line.rstrip("\r\n")
            m = PARAM_FUNC.match(line)
            if m:
                cur, at = (m.group(1).rsplit("/", 1)[-1], m.group(2), m.group(3).rstrip()), 0
                continue
            if line.startswith("};"):
                cur = None
                continue
            p = PARAM_LINE.match(line) if cur else None
            if p:
                flags = p.group(3).split(", ")
                if "ReferenceParm" in flags and "ConstParm" in flags and "ReturnParm" not in flags:
                    REF_PARMS.setdefault(cur[1:], set()).add(p.group(2))
                if "Parm" not in flags or "ReturnParm" in flags:
                    continue                            # Dumper-7's padding, or the return value
                if "ReferenceParm" in flags and "ConstParm" in flags and const_ref(p.group(1)) == p.group(1):
                    VALUE_REFS.setdefault(cur, []).append(at)
                if p.group(1).startswith("TArray<") and "OutParm" in flags \
                        and not ("ReferenceParm" in flags or "ConstParm" in flags):
                    OUT_ARRAYS.setdefault(cur, []).append(at)
                at += 1


def const_ref(t):
    """The spelling of a const reference parameter of mapped type t. An object pointer and a delegate stay as they are:
    neither is a place a call's value could be read from in its stead. A class, soft or interface reference is: IDA shows
    execConv_ClassToSoftClassReference and execConv_SoftClassReferenceToString reading Stack.MostRecentPropertyAddress."""
    if t.endswith(("&", "*")) or t.startswith(("TDelegate<", "TMulticast")):
        return t
    return "const %s&" % t


def ref_positions(cls, fn, params):
    refs = REF_PARMS.get((cls, fn), ())
    return [i for i, (t, n) in enumerate(params) if n in refs and const_ref(t) != t]


def dumper_spelling(real):
    """MakeNameValid (Dumper-7 UnrealTypes.cpp), then the fork's strip of a Blueprint field's `_<n>_<guid>` tail."""
    if real and real[0] in "0123456789":
        real = NUMBER_WORDS[int(real[0])] + real[1:]
    valid = "".join(c if ("a" + c).isidentifier() else "_" for c in real)
    return re.sub(r"_\d+_[0-9A-Fa-f]{32}$", "", {"bool": "Bool", "NULL": "NULLL"}.get(valid, valid))


def is_spelling_of(fname, real):
    """Whether fname is how Dumper-7 spells the engine's member name real: dumper_spelling's, or that with the `_<n>`
    it adds to a name that clashes (`Index` -> `Index_0`). The control of every join on an offset."""
    stem = dumper_spelling(real)
    return fname == stem or fname.startswith(stem + "_")


def real_field(k, fname):
    """The engine's name of member `fname` of k, or None where it is the C++ spelling (or cannot be told)."""
    at = k.offsets.get(fname)
    names = REAL_FIELDS.get(k.path + "." + k.ue_name, {}).get(at[0] if at else -1, [])
    real = names[at[1]] if at and at[1] < len(names) else None
    if not real or real == fname:
        return None
    # The offset is the join; this is its control. A name the respelling rules do not explain means the SDK and the
    # object dump are not of one run, and then no name is better than a wrong one.
    if not is_spelling_of(fname, real):
        UNEXPLAINED.append("%s.%s <- %s" % (k.ue_name, fname, real))
        return None
    return real


UNEXPLAINED = []


def map_subobjects(classes, by_name):
    """k.subobjects: each component member of native class k, its own or inherited -> "<name> <class path>" of the
    default subobject it points at on k's CDO. A native parent's component is overridden by an export of exactly that
    name and class (FLinkerLoad::CreateExport), which the member names neither of: ACharacter's CapsuleComponent is
    Default__Character.CollisionCylinder, and APlayerCharacter's CharMoveComp is a PlayerMovementComponent. The dump
    has no values, so a member is joined to the one subobject whose class is a kind of its type; one that two fit
    (AActor's RootComponent) is left out unless one of them has its name, or is the one the class declaring the member
    joins it to on its own CDO, or is the one the game's Blueprints whose parent is k name on their default objects
    (GAME_MEMBER_SUBOBJECTS, scan_game): ABomber's GooSoundComponent, which WingSound fits too, is GooAudioComponent,
    as ENE_Bomber_C's tag of it says. Over every such Blueprint those tags agree with each join made the other ways
    (1,204 on the FSD 4.27 dump, 2026-10-01). A subclass cannot rename a default subobject its parent's constructor
    made, only swap its class or drop it (FObjectInitializer::SetDefaultSubobjectClass / DoNotCreateDefaultSubobject, by
    that name), so APlayerCharacter's Mesh, which its FPMesh fits too, is still ACharacter's CharacterMesh0, as the
    game's own BP_PlayerCharacter nodes attached to it say. That would only mislead for a member a subclass points
    elsewhere, which ACharacter's, private, cannot be."""
    native = dict((k.ue_name, k) for k in classes if not k.is_bp)

    def isa(k, cpp):
        while k is not None and k.cpp != cpp:
            k = by_name.get(k.base)
        return k is not None

    def depth(k):
        n = 0
        while k is not None:
            k, n = by_name.get(k.base), n + 1
        return n

    # Parents first, so the class that declares a member has its own mapping when a subclass needs it.
    for k in sorted(classes, key=depth):
        k.subobjects = {}
        subs = [] if k.is_bp else [(n, native[c]) for n, c in SUBOBJECTS.get((k.path + "." + k.ue_name).lower(), ()) if c in native]
        o = k
        while subs and o is not None:
            for ftype, fname in o.fields:
                t = re.match(r"(?:class)?(\w+)\*$", ftype.replace(" ", ""))
                if not t or fname in k.subobjects:
                    continue
                fits = [(n, c) for n, c in subs if isa(c, t.group(1))]
                if len(fits) > 1:
                    real = real_field(o, fname) or fname
                    named = [(n, c) for n, c in fits if n == real]
                    held = getattr(o, "subobjects", {}).get(fname) if o is not k else None
                    shown = set(s.lower() for s in GAME_MEMBER_SUBOBJECTS.get((k.path + "." + k.ue_name, real.lower()), ()))
                    fits = named or [(n, c) for n, c in fits if held and n == held.rsplit(" ", 1)[0]] \
                        or [(n, c) for n, c in fits if n.lower() in shown]
                if len(fits) == 1:
                    k.subobjects[fname] = "%s %s.%s" % (fits[0][0], fits[0][1].path, fits[0][1].ue_name)
            o = by_name.get(o.base)


def c_literal(s):
    return s.replace("\\", "\\\\").replace('"', '\\"')


def parse_field(cur, m, skipped):
    raw, fname, bits = m.group(1), m.group(2), m.group(3)
    if fname.startswith(("Pad_", "BitPad_")):
        return
    flags = m.string[m.end():]
    # The SDK's own view of UObject / UStruct / UClass (Index, Class, Name, Outer ...): no FProperty stands behind
    # one, so bytecode cannot name it.
    if "NOT AUTO-GENERATED PROPERTY" in flags:
        return
    off = FIELD_OFFSET.match(flags)
    if off:
        # Bitfield bools share a byte: the ordinal among the members at one offset tells them apart.
        at = int(off.group(1), 16)
        cur.offsets[fname] = (at, sum(1 for o, _ in cur.offsets.values() if o == at))
    mapped = "bool" if bits else map_type(raw)
    weak = WEAK.match(raw.strip())
    if weak:
        # Read like an object (Types.h's TWeakObjectPtr), as a struct's weak member is: execInstanceVariable hands the
        # object out through CopyCompleteValueToScriptVM, as EX_StructMemberContext does. AssetGen refuses a write.
        mapped = "TWeakObjectPtr<class %s>" % weak.group(1)
    if mapped in KINDS or mapped == "void":
        skipped[mapped if mapped in KINDS else "other"] += 1
        GAPS.append(("member", cur, fname, raw, mapped if mapped in KINDS else "other"))
        return
    cur.fields.append((mapped, fname))
    if m.group(4):
        cur.dims[fname] = int(m.group(4), 16)
    # BlueprintReadOnly: the stub declares it UE_READONLY (`mutable`), so a child's UE_DEFAULTS may still set it.
    if re.search(r"\bBlueprintReadOnly\b", flags):
        cur.readonly.add(fname)
    # Dumper-7's flag comment: `Net` marks a replicated property; our fork appends `RepNotifyFunc=<Function>` (the
    # engine's name, which may hold a space) and, for a Blueprint component variable, `ScsNode=<guid>`.
    if re.search(r"\bNet\b", flags):
        notify = re.search(r"RepNotifyFunc=(.+?)(?:, ScsNode=|\)\s*$)", flags)
        cur.replicated[fname] = notify.group(1) if notify else ""
    node = re.search(r"ScsNode=([0-9a-f]{32})", flags)
    if node:
        cur.scs_nodes[fname] = node.group(1)
    # A native dispatcher's BlueprintAssignable / BlueprintCallable: the editor's Bind / Add / Remove / Clear nodes need
    # the first, its Call node the second (K2Node_MCDelegate.cpp 36-46, 453-462). Of FSD's 1046 native dispatchers 41 are
    # callable and 17 not assignable; every Blueprint's dispatcher is both, so a Blueprint class needs no mark.
    if not cur.is_bp and mapped.startswith(("TMulticastInlineDelegate<", "TMulticastSparseDelegate<")):
        cur.dispatchers[fname] = " ".join(f for f in ("Assignable", "Callable") if re.search(r"\bBlueprint%s\b" % f, flags))


class Klass(object):
    """`cpp` / `base` are Dumper-7's (possibly namespace-qualified) spellings and only join keys;
    `path` + `ue_name` are what UE_CLASS carries; `emit` / `header` are filled once all are known."""

    def __init__(self, cpp, base, path, ue_name, is_bp):
        self.cpp, self.base, self.path, self.ue_name = cpp, base, path, ue_name
        self.is_bp = is_bp
        self.ns = ""
        self.name = cpp           # the C++ name the header declares: bp_name for a game Blueprint
        self.emit = ""
        self.header = ""
        self.funcs = []
        self.const_funcs = set()
        self.raw_funcs = []      # (return, name, params) as Dumper-7 spelled them, before any mapping
        self.fields = []
        self.readonly = set()    # the fields Dumper-7 flags BlueprintReadOnly
        self.dims = {}           # a C array member (`ParamModes[0x3]`) -> its length; a tag per element
        self.replicated = {}     # field -> its RepNotify function, "" when none (or the dump predates the name)
        self.offsets = {}        # field -> (offset, ordinal among the members at that offset): the join to REAL_FIELDS
        self.scs_nodes = {}      # component variable -> its SCS node's VariableGuid, 32 hex digits
        self.dispatchers = {}    # a native class's dispatcher -> "Assignable Callable", what of the two it is
        self.stem = ""           # the SDK file it came from: <stem>_classes.hpp pairs with <stem>_functions.cpp


def prefixed(prefix, name):
    """name with UE's prefix letter: kept where it has it already, the letter followed by a capital (FModListEntry,
    IHubPlugin), added otherwise (FloatArray -> FFloatArray, Fire -> FFire)."""
    return name if len(name) > 1 and name[0] == prefix and name[1].isupper() else prefix + name


def bp_name(k):
    """A game Blueprint class's C++ name: the asset's name, without the cooked class's `_C`, under the prefix Dumper-7
    gives the class (A an actor, I an interface, U any other object). UE_CLASS still names the cooked class."""
    stem = k.ue_name[:-2] if k.ue_name.endswith("_C") else k.ue_name
    return prefixed(k.cpp.split("::")[-1][0], stem)


def parse_header(path):
    text = sdk_text(path)
    classes, cur, pending = [], None, None
    skipped = dict((k, 0) for k in KINDS)
    includes = []
    for line in text.splitlines():
        m = INCLUDE.match(line)
        if m:
            includes.append(m.group(1))
        m = CLASS_COMMENT.match(line)
        if m:
            pending = m.groups()
            continue
        m = CLASS.match(line)
        if m:
            cur = None
            if pending:
                kind, path, ue_name = pending
                is_bp = kind.endswith("BlueprintGeneratedClass")
                if is_bp or kind == "Class":
                    cur = Klass(m.group(1), m.group(2) or "", path, ue_name, is_bp)
                    classes.append(cur)
            pending = None
            continue
        if cur is None:
            continue
        if "//" in line:
            m = FIELD.match(line)
            if m:
                parse_field(cur, m, skipped)
            continue
        m = DECL.match(line)
        if not m:
            continue
        cur.raw_funcs.append((m.group(2), m.group(3), m.group(4)))
        ret_raw, params_raw = m.group(2), m.group(4)
        if m.group(1):
            # ponytail: a static's Blueprint enum is passed as the byte the VM passes (a function library's static has no
            # override to carry the property's Enum to), even where game_enum_types gave the enum a C++ type, so the
            # mods written against the byte keep compiling. Typing it would need TEnum<E> to take a uint8.
            as_byte = lambda t: re.sub(r"\b(?:\w+::)*E\w+\b",
                                       lambda e: "uint8" if e.group(0) in BP_ENUMS else e.group(0), t)
            ret_raw, params_raw = as_byte(ret_raw), as_byte(params_raw)
        ret = map_type(ret_raw)
        params = parse_params(params_raw)
        if ret in KINDS or isinstance(params, str):
            skipped[ret if ret in KINDS else params] += 1
            bad = ret_raw if ret in KINDS else first_unmapped(params_raw)
            GAPS.append(("function", cur, m.group(3), bad, ret if ret in KINDS else params))
            continue
        cur.funcs.append((bool(m.group(1)), ret, m.group(3), params))
        if m.group(5):
            cur.const_funcs.add(m.group(3))
    return classes, skipped, includes


CONV = re.compile(r"^Conv_(\w+)To(\w+)$")
CONV_SCALARS = ("FString", "FName", "FText", "int", "int64", "float", "double", "bool", "uint8", "class UObject*")
# S40: a UE5 dump's Blueprint real is a double (LWC), which the compiler names "float", the type a mod writes; set by
# main from the dump's engine. A native `float` parameter stays float, and its constant a F32 (EX_FloatConst).
UE5 = False


class F32(float):
    """A constant for a native `float` parameter of a UE5 function, written {"float": v}: the compiler's plain number
    there is a double."""
    def __repr__(self):
        return '{"float": %r}' % float(self)
    __str__ = __repr__


def real(t):
    """The compiler's name for scalar spelling t: a UE5 double is its "float"."""
    return "float" if UE5 and t == "double" else t


def single(t, v):
    """Constant v for a parameter spelled t, marked F32 where UE5 keeps it a 4-byte float."""
    return F32(v) if UE5 and t == "float" else v
# Conv_RotatorToVector: a rotator is not implicitly a direction. Conv_Int64ToString: only Modio has it;
# the compiler goes through Conv_Int64ToText + Conv_TextToString instead.
# The filters below leave out the rest of 4.27's Conv_s, each for a reason: Conv_FloatToText's RoundingMode has no default
# (float reaches FText through FString); Conv_StringToVector / Rotator / Vector2D / Color parse into an out-parameter
# and a validity flag; Conv_InterfaceToObject is `I.GetObject()`, EX_InterfaceToObjCast with no call; an enum is its
# integer already (Conv_HandKeypointToInt32); Conv_MatineeCameraShake is a downcast, Cast<>'s.
CONV_SKIP = ("Conv_RotatorToVector", "Conv_Int64ToString")
# A soft reference converts to and from what it points at whatever its class, as Kismet's Conv_s take the widest: Conv.json
# and Ops.json name it by its template over UObject, the compiler's SoftKey. A class reference is an object there.
SOFT = {"TSoftObjectPtr": "TSoftObjectPtr<UObject>", "TSoftClassPtr": "TSoftClassPtr<UObject>"}


def conv_kind(t):
    """The name Conv.json gives a Conv_'s value or result of mapped type t, as the compiler's Canon names a value's
    type; None where AssetGen converts no such value."""
    if UE5 and t == "float":    # a native 4-byte float, no Blueprint real: the compiler casts it where it meets one
        return None
    if t in CONV_SCALARS or t in STRUCTS:
        return real(t)
    if t.startswith("TSubclassOf<"):
        return "class UObject*"
    tpl = t.split("<", 1)[0]
    return SOFT[tpl] if tpl in SOFT and t != tpl else None


def soft_template(kind):
    """The template a soft key names ("TSoftObjectPtr<UObject>" -> "TSoftObjectPtr"), else None."""
    tpl = kind.split("<", 1)[0]
    return tpl if SOFT.get(tpl) == kind else None


# Formatting parameters after the value take these (the engine's defaults, but no digit grouping); a Conv_ with any
# other extra parameter is skipped.
CONV_DEFAULTS = {"bAlwaysSign": False, "bUseGrouping": False,
                 "MinimumIntegralDigits": 1, "MaximumIntegralDigits": 324,
                 "InUseSRGB": True, "Z": 0.0, "bForceSignDisplay": False}
CONV_STRUCTS = ("FString", "FName", "FText")


def conversions(classes):
    """(from, to) -> (package, class, fn, extra args), preferring /Script/Engine, then direct over via-string."""
    found = {}
    for k in sorted(classes, key=lambda k: (k.path != "/Script/Engine", k.path, k.cpp)):
        if k.is_bp:
            continue
        for is_static, ret, fname, params in k.funcs:
            m = CONV.match(fname)
            if not (m and is_static and params):
                continue
            src, dst = conv_kind(params[0][0]), conv_kind(ret)
            if not src or not dst or src == dst or fname in CONV_SKIP:
                continue
            if any(n not in CONV_DEFAULTS for _, n in params[1:]):
                continue
            extra = [single(t, CONV_DEFAULTS[n]) for t, n in params[1:]]
            found.setdefault((src, dst), (k.path, k.ue_name, fname, extra, ref_positions(k.ue_name, fname, params)))
    return found


def conv_members(t, src, dst):
    """What template or struct t declares for the conversion src -> dst: its converting constructor when t is dst, its
    explicit operator when t is src and dst a scalar. A soft pointer's own class parameter is T, as Types.h names it."""
    tpl, from_tpl = soft_template(dst), soft_template(src)
    if dst == t:
        name = tpl or t
        if src == "class UObject*" and tpl == "TSoftObjectPtr":
            return ["%s(T *) {}" % name]
        if src == "class UObject*" and tpl == "TSoftClassPtr":
            return ["%s(class UClass *) {}" % name, "template <class U> %s(const TSubclassOf<U> &) {}" % name]
        if from_tpl:
            return ["template <class U> %s(const %s<U> &) {}" % (name, from_tpl)]
        return ["%s(%s) {}" % (name, ("const %s&" % src) if (src in CONV_STRUCTS or src in STRUCTS) else src)]
    if src == t and dst not in CONV_STRUCTS and dst not in STRUCTS:
        if from_tpl and dst == "class UObject*":
            # Explicit, as UE's own Get(): the object if it is loaded, else null, which an implicit one would hide.
            return ["explicit operator %s *() const { return {}; }" % ("T" if from_tpl == "TSoftObjectPtr" else "class UClass")]
        if not from_tpl:     # a soft reference's path read as a number means nothing
            return ["explicit operator %s() const { return {}; }" % dst]
    return []


def write_conversions(classes, out_dir):
    direct = conversions(classes)
    table = ['[']
    for (src, dst), (pkg, cls, fn, extra, refs) in sorted(direct.items()):
        args = ", ".join(("true" if a else "false") if isinstance(a, bool) else str(a) for a in extra)
        table.append('  {"from": "%s", "to": "%s", "package": "%s", "class": "%s", "fn": "%s", "extra": [%s], "refs": %s},'
                     % (src, dst, pkg, cls, fn, args, json.dumps(refs)))
    table[-1] = table[-1].rstrip(",")
    table.append(']')
    write_out(os.path.join(out_dir, "Conv.json"), "utf-8", "\n".join(table) + "\n")

    reachable = set(direct)
    for (a, b) in direct:       # two steps through FString or FText, as the compiler's ConvertArg tries them
        if b in ("FString", "FText"):
            reachable.update((a, d) for (s, d) in direct if s == b and d != a)
    softs = sorted(set(k for pair in reachable for k in pair if soft_template(k)))
    targets = tuple(CONV_STRUCTS) + tuple(sorted(set(t for (_, t) in reachable if t in STRUCTS))) + tuple(softs)
    out = ["#pragma once",
           "/* Every Kismet Conv_XToY, generated by AssetGen/tools/genueapi.py. Do not edit.",
           "   A struct or soft pointer converts from anything a Conv_ reaches (directly or via FString)",
           "   with a constructor, and to a scalar or an object with an explicit operator: `int(Str)`,",
           "   `(AItem *)Soft`. */",
           "class UObject;", "class UClass;",
           "template <class T> struct TSubclassOf;"]
    out += ["template <class T> struct %s;" % soft_template(k) for k in softs] + [""]
    out += ["struct %s;" % t for t in sorted(set(t for pair in reachable for t in pair if t in STRUCTS))]
    for t in targets:
        members = [m for (src, dst) in sorted(reachable) for m in conv_members(t, src, dst)]
        if members:
            out.append("#define UE_CONV_%s \\\n%s" % (soft_template(t) or t, " \\\n".join("    " + m for m in members)))
            out.append("")
    write_out(os.path.join(out_dir, "Conv.h"), "utf-8-sig", "\n".join(out))
    print("  conversions: %d direct, %d reachable" % (len(direct), len(reachable)))
    return set(t for t in targets if t in STRUCTS)


# Kismet's container libraries take wildcards, which Dumper-7 spells as int32. Each <Prefix>X is emitted
# as method X of the template its first parameter names, not as a static of the library:
# Array_Add(const TArray<int32>& TargetArray, const int32& NewItem) is TArray<T>::Add(const T& NewItem).
# AssetGen compiles `Items.Add(X)` back to Array_Add(Items, X).
CONTAINER_LIBS = {"KismetArrayLibrary":  ("Array_", "TArray"),
                  "BlueprintSetLibrary": ("Set_", "TSet"),
                  "BlueprintMapLibrary": ("Map_", "TMap")}
FUNC_FLAGS = re.compile(r"^// Function \w+\.(\w+)\.(\w+)\n// \(([^)]*)\)", re.M)


def is_container_method(k, fname):
    lib = CONTAINER_LIBS.get(k.ue_name)
    return bool(lib) and not k.is_bp and fname.startswith(lib[0])


def wildcard_param(raw, name, tpl):
    """A container-library parameter in template terms, or None if it is not a wildcard: any int32
    passed by reference is one, except the real `int32* OutIndex` of Array_Random."""
    t = " ".join(raw.split())
    out = t.endswith("*")
    if not (out or t.endswith("&")) or "int32" not in t or name.endswith("Index"):
        return None
    core = re.sub(r"^const\s+", "", t)[:-1].rstrip()
    elem = ("K" if "Key" in name else "V") if tpl == "TMap" else "T"
    core = core.replace("TMap<int32, int32>", "TMap<K, V>").replace("int32", elem)
    return core + "&" if out else "const %s&" % core


FUNC_BITS = {"Final": 0x1, "RequiredAPI": 0x2, "BlueprintAuthorityOnly": 0x4, "BlueprintCosmetic": 0x8, "Net": 0x40,
             "NetReliable": 0x80, "NetRequest": 0x100, "Exec": 0x200, "Native": 0x400, "Event": 0x800,
             "NetResponse": 0x1000, "Static": 0x2000, "NetMulticast": 0x4000, "UbergraphFunction": 0x8000,
             "MulticastDelegate": 0x10000, "Public": 0x20000, "Private": 0x40000, "Protected": 0x80000,
             "Delegate": 0x100000, "NetServer": 0x200000, "HasOutParams": 0x400000, "HasDefaults": 0x800000,
             "NetClient": 0x1000000, "DLLImport": 0x2000000, "BlueprintCallable": 0x4000000,
             "BlueprintEvent": 0x8000000, "BlueprintPure": 0x10000000, "EditorOnly": 0x20000000,
             "Const": 0x40000000, "NetValidate": 0x80000000}


# BlueprintPure in the dump but not a function of its arguments: two calls must stay two calls, and a discarded one
# may still move a random stream or build an object.
IMPURE_PURE = re.compile(r"Random|Now$|Today$|Create|Construct|Spawn|^New|^Make.*Object|Seed")
PURE = set()     # (class, function) of every BlueprintPure function, filled by write_events
NATIVE = set()   # (package leaf, class, function) of every FUNC_Native function, filled by write_events
MARKS = {}       # (class, function) -> "UE_SERVER UE_RELIABLE " and the like, filled by write_events
NOT_CALLABLE = set()   # (class, function) of every function neither BlueprintCallable nor a BlueprintEvent, filled by write_events
ACCESS = {}      # (class, function) -> "UE_PROTECTED " or "UE_PRIVATE " of a game Blueprint's function, filled by write_events
BP_CALLABLE = set()         # (class, function) of each BlueprintCallable game Blueprint function, filled by write_events
UNCALLABLE_EVENTS = set()   # names of native BlueprintEvents the engine does not mark BlueprintCallable, filled by write_events
MARK_OF = (("NetServer", "UE_SERVER"), ("NetClient", "UE_CLIENT"), ("NetMulticast", "UE_MULTICAST"),
           ("NetReliable", "UE_RELIABLE"), ("BlueprintAuthorityOnly", "UE_AUTHORITY_ONLY"), ("BlueprintCosmetic", "UE_COSMETIC"))


def write_events(sdk_dir, out_dir):
    """Events.json: "Package.Class.Function" -> EFunctionFlags of every native BlueprintEvent, the functions a
    Blueprint overrides or implements. The compiler copies part of these onto the override (KismetCompiler.cpp).
    A game Blueprint's function has no row: every one is a BlueprintEvent, and its header marks what else an override
    takes (ACCESS, PURE, MARKS, `const`), which the compiler reads instead. Also collects PURE and NOT_CALLABLE."""
    rows = []
    for name in [f for f in sdk_names(sdk_dir) if f.endswith("_functions.cpp")]:
        text = sdk_text(os.path.join(sdk_dir, name))
        stem = name[: -len("_functions.cpp")]
        # "// Function Pkg.Class.Real Name", its flags, an optional parameter block, then the wrapper Dumper-7 spelled.
        # The real name is everything after the second dot: it may hold spaces, and dots of its own.
        for m in re.finditer(r"^// Function ([^.\n]+)\.([^.\n]+)\.([^\n]+)\n// \(([^)]*)\)\n(?:(?://[^\n]*)?\n)*"
                             r"[^\n(]*?((?:\w+::)*\w+)::(\w+)\(", text, re.M):
            pkg, cls, real, names = m.group(1), m.group(2), m.group(3).rstrip(), m.group(4).split(", ")
            REAL_FUNCS[(stem, m.group(5), m.group(6))] = real
            if "Native" in names:
                NATIVE.add((pkg, cls, real))
            if "BlueprintPure" in names:
                PURE.add((cls, real))
            marks = "".join(mark + " " for flag, mark in MARK_OF if flag in names)
            if marks:
                MARKS[(cls, real)] = marks
            if cls.endswith("_C"):
                ACCESS[(cls, real)] = ("UE_PROTECTED " if "Protected" in names else
                                       "UE_PRIVATE " if "Private" in names else "")
                if "BlueprintCallable" in names:
                    BP_CALLABLE.add((cls, real))
            elif "BlueprintEvent" in names:
                if "BlueprintCallable" not in names:
                    UNCALLABLE_EVENTS.add(real)
                rows.append('  %s: %d' % (json.dumps("%s.%s.%s" % (pkg, cls, real)), sum(FUNC_BITS[n] for n in names)))
            if "BlueprintEvent" not in names and "BlueprintCallable" not in names:
                NOT_CALLABLE.add((cls, real))
    write_out(os.path.join(out_dir, "Events.json"), "utf-8", "{\n" + ",\n".join(rows) + "\n}\n")
    stale = os.path.join(out_dir, "NotCallable.json")     # genueapi 5's; nothing reads it now
    if os.path.exists(stale):
        os.remove(stale)
    print("  native events: %d, game Blueprint functions marked: %d" % (len(rows), len(ACCESS)))


def write_out_arrays(out_dir):
    """OutArrays.json: "Package.Class.Function" -> the parameter indices (the return value not counted) of each native
    function's out arrays, which the compiler empties just before the call as the editor does (see OUT_ARRAYS). Only a
    FUNC_Native function: the editor leaves a script callee's alone. Run after write_events, which collects NATIVE."""
    keys = sorted(k for k in OUT_ARRAYS if k in NATIVE)
    rows = ['  %s: %s' % (json.dumps("%s.%s.%s" % k), json.dumps(OUT_ARRAYS[k])) for k in keys]
    write_out(os.path.join(out_dir, "OutArrays.json"), "utf-8", "{\n" + ",\n".join(rows) + "\n}\n")
    print("  native out arrays: %d functions" % len(rows))


def write_value_refs(out_dir):
    """ValueRefs.json: "Package.Class.Function" -> the parameter indices (the return value not counted) of each const
    reference parameter the header spells by value, a delegate or an object (see VALUE_REFS). Every function, native
    or a game Blueprint's: AssetGen reads it for a script callee and for a native the VM may skip."""
    rows = ['  %s: %s' % (json.dumps("%s.%s.%s" % k), json.dumps(VALUE_REFS[k])) for k in sorted(VALUE_REFS)]
    write_out(os.path.join(out_dir, "ValueRefs.json"), "utf-8", "{\n" + ",\n".join(rows) + "\n}\n")
    print("  const reference parameters spelled by value: %d functions" % len(rows))


SCRIPT_INHERIT = 0x4AA1364E         # CLASS_ScriptInherit, ObjectMacros.h:249-259
RF_ARCHETYPE_OBJECT, RF_DEFAULT_SUBOBJECT, RF_INHERITABLE_COMPONENT_TEMPLATE = 0x20, 0x40000, 0x400000
GAME_SUBOBJECTS = {}                # game Blueprint class path -> ["<class path> <name>"] under its CDO (scan_game)
GAME_ICH_RECORDS = {}               # game Blueprint class path -> [<Var>]: its InheritableComponentHandler's templates (scan_game)
GAME_TEMPLATE_SUBOBJECTS = {}       # game Blueprint class path -> ["<class path> <Var>_GEN_VARIABLE:<name>"] (scan_game)
GAME_MEMBER_SUBOBJECTS = {}         # (native class path, member's engine name lowered) -> {subobject names} (scan_game)
GAME_INTERFACES = {}                # Blueprint class path -> directly implemented interface paths (scan_game)
GAME_INTERFACE_TYPES = set()        # Blueprint classes flagged CLASS_Interface (scan_game)
GAME_FUNCTIONS = {}                 # Blueprint class path -> the names of its own functions and events (scan_game)
OBJECT_PATH = "/Script/CoreUObject.Object"
DEFAULT_TAIL = (0, OBJECT_PATH, "Engine")   # UObject's: Object.h:57-60


def game_section(game, container_members, ue="4.27"):
    """scan_game off the unity dump's game section (Dumper-7's UnityGenerator.cpp), which holds the same facts read off
    the live objects: the same maps filled, the same return. A default subobject the class's constructor destroyed
    stays under the CDO in memory, dead, and the cook leaves it out: every FSD AI controller's PathFollowingComponent
    (AFSDAIController's constructor calls DestroyComponent on it, FSD 0x141621D10). Its internal flags (subobject_info's
    third element) say so: PendingKill in 4.27, Garbage in 5.x, where 1 << 29 is RefCounted (ObjectMacros.h)."""
    dead = 1 << 29 if ue.startswith("4.") else 1 << 21
    classes, enums = {}, dict((path, set(kinds)) for path, kinds in game["enum_props"].items())
    for path, (flags, within, config, sup, interfaces) in game["classes"].items():
        GAME_INTERFACES[path] = interfaces
        if flags & 0x4000:
            GAME_INTERFACE_TYPES.add(path)
        classes[path] = (flags & SCRIPT_INHERIT, within, config, sup)
        info = game.get("subobject_info", {}).get(path) or [[]] * len(game["subobjects"][path])
        GAME_SUBOBJECTS[path] = [n for n, i in zip(game["subobjects"][path], info) if not (i[2:] and i[2] & dead)]
        GAME_ICH_RECORDS[path] = game["ich"][path]
        GAME_TEMPLATE_SUBOBJECTS[path] = game["templates"][path]
    for sup, member, name in game["member_subobjects"]:
        GAME_MEMBER_SUBOBJECTS.setdefault((sup, member), set()).add(name)
    for owner, names in game["functions"].items():
        GAME_FUNCTIONS.setdefault(owner, set()).update(names)
    for cls, member, slot, kind in game["containers"]:
        for enum, at in container_members.get(cls, {}).get(member, ()):
            if at == slot:
                enums.setdefault(enum, set()).add(kind)
    overrides, self_calls = set(map(tuple, game["overrides"])), set(map(tuple, game["self_calls"]))
    print("  game Blueprints off the unity dump: %d classes, %d native-super functions, %d native enums held, %d component "
          "members named" % (len(classes), len(overrides), len(enums), len(GAME_MEMBER_SUBOBJECTS)))
    if game["unread"]:
        print("  game functions whose bytecode could not be read, their calls left out: %d, e.g. %s"
              % (len(game["unread"]), "; ".join(game["unread"][:3])))
    return classes, overrides, enums, self_calls


def settle_subobjects(sdk_dir, respell):
    """The three subobject lists in one order and one spelling, whichever route filled them. Order: the cook's export
    order is lost in a running game (each linker is deleted after load), so both routes sort, case-insensitively.
    Spelling: a package's name map keeps its own case of a name, the running game one per name for every package; the
    unity dump can only have the second, so the cooked route (respell) takes it from the dump's object list."""
    spell = {}
    if respell:
        for line in sdk_lines(os.path.join(sdk_dir, "..", "..", "GObjects-Dump-WithProperties.txt")):
            m = DUMP_OBJECT.match(line)
            for t in m.group(2).rstrip("\r\n").split(".") if m else ():
                spell.setdefault(t.lower(), t)
    word = re.compile(r"[^.:]+")     # a name may hold a space (`Terrain scanner Mesh`)

    def respelled(s):
        return word.sub(lambda m: spell.get(m.group(0).lower(), m.group(0)), s) if spell else s
    for lists, tail in ((GAME_SUBOBJECTS, ""), (GAME_TEMPLATE_SUBOBJECTS, ""), (GAME_ICH_RECORDS, "_GEN_VARIABLE")):
        for path, names in lists.items():
            # "<class path> <name>", or the ICH's bare `<Var>`, respelled as the `<Var>_GEN_VARIABLE` it names
            names = [" ".join(map(respelled, n.split(" ", 1))) if not tail else respelled(n + tail)[:len(n)]
                     for n in names]
            lists[path] = sorted(names, key=lambda n: (n.lower(), n))


def scan_game(content, container_members):
    """What the game's cooked Blueprints show that the dump does not: {class path: (its ScriptInherit ClassFlags,
    ClassWithin, ClassConfigName, super path)}, and each (class path, interface path) where a function of the class
    has a native interface's function as its super. An implementation of an interface of the class's own list has no
    super (measured on BP_SentryGun_MoveMarker), so such a pair is an interface a native ancestor implements. Also
    {native enum path: {"EnumProperty" / "ByteProperty"}}, how the Blueprints' properties of each enum are reflected -
    variables, parameters and locals, the editor's own choice of the two (read_enum_forms) - and how the native
    objects' tags of the container members container_members names hold their elements (container_enum_members).
    And each (class path, function name) a function of the class calls by name on self (native_interfaces).
    Fills the GAME_* metadata maps, including the class's own implemented interfaces."""
    import invariants
    import struct
    classes, overrides, enums, unread, self_calls = {}, set(), {}, [], set()

    def enum_kinds(p, prop):
        idx = prop.enum if prop.type == "EnumProperty" else prop.ref if prop.type == "ByteProperty" else 0
        path = p.path(idx) if idx else None
        if path and path.startswith("/Script/"):
            enums.setdefault(path, set()).add(prop.type)
        for s in prop.subs:
            enum_kinds(p, s)

    def under(p, x, cdo):
        up = x["outer"]
        while 0 < up <= len(p.exports) and up != cdo:
            up = p.exports[up - 1]["outer"]
        return up == cdo

    def template_of(p, k, cls):
        """The export right under the class that export k sits under."""
        while p.exports[k - 1]["outer"] != cls:
            k = p.exports[k - 1]["outer"]
        return k

    def name_path(p, k, cdo):
        x = p.exports[k - 1]
        return x["name"] if x["outer"] == cdo else name_path(p, x["outer"], cdo) + ":" + x["name"]

    for base in invariants.packages(content):
        p = invariants.Package(base)
        for i, e in enumerate(p.exports):
            kind = p.class_of(i + 1)
            if kind.endswith("GeneratedClass"):
                st = p.struct(i)
                if st is not None and hasattr(st, "class_flags"):
                    GAME_INTERFACES[p.path(i + 1)] = [p.path(interface) for interface, _, _ in st.interfaces]
                    if st.class_flags & 0x4000:
                        GAME_INTERFACE_TYPES.add(p.path(i + 1))
                    classes[p.path(i + 1)] = (st.class_flags & SCRIPT_INHERIT, p.path(st.within) if st.within else OBJECT_PATH,
                                              st.config, p.path(e["super"]))
                    # Not the native class's list from the dump: the cook leaves some out (an AI controller's
                    # PathFollowingComponent), and an import of one it left out would not resolve. Every object under
                    # the CDO that is a default subobject or an archetype, at any depth, as the cook orders them
                    # before a child class (SavePackage.cpp 4013-4040): Damage:BreakIceBonus_0, an object instanced in
                    # WPN_Pickaxe's Damage, is copied into a child's Damage too.
                    GAME_SUBOBJECTS[p.path(i + 1)] = [
                        "%s %s" % (p.path(x["cls"]), name_path(p, k + 1, st.cdo)) for k, x in enumerate(p.exports)
                        if x["flags"] & (RF_DEFAULT_SUBOBJECT | RF_ARCHETYPE_OBJECT) and under(p, x, st.cdo)]
                    # And every object instanced under one of its component templates, `<Var>_GEN_VARIABLE` under the
                    # class (its own SCS nodes' and its overrides of inherited ones): a child's object of the same name
                    # and class there is archetyped on it (UObjectArchetype.cpp 64-83), ProjectileAttack_GEN_VARIABLE:
                    # NormalProjectileAttack_0 in ENE_ShootingPlant_C.
                    # Each inherited component it has a record of its own for: the template the ICH makes is the
                    # class's `<Var>_GEN_VARIABLE`, flagged RF_InheritableComponentTemplate (Blueprint
                    # InheritableComponentHandler.cpp, CreateOverridenComponentTemplate). A child's template of that
                    # component is archetyped on it, not on the owner's (UObjectArchetype.cpp 83-108).
                    GAME_ICH_RECORDS[p.path(i + 1)] = [
                        x["name"][:-len("_GEN_VARIABLE")] for x in p.exports
                        if x["outer"] == i + 1 and x["flags"] & RF_INHERITABLE_COMPONENT_TEMPLATE
                        and x["name"].endswith("_GEN_VARIABLE")]
                    GAME_TEMPLATE_SUBOBJECTS[p.path(i + 1)] = [
                        "%s %s" % (p.path(x["cls"]), name_path(p, k + 1, i + 1)) for k, x in enumerate(p.exports)
                        if x["flags"] & RF_ARCHETYPE_OBJECT and x["outer"] != i + 1 and under(p, x, i + 1)
                        and p.exports[template_of(p, k + 1, i + 1) - 1]["name"].endswith("_GEN_VARIABLE")]
                    for prop in st.props:
                        enum_kinds(p, prop)
                    # A Blueprint's default object holds a tag for each component member, naming the default subobject
                    # it points at: the join map_subobjects cannot make by type where two subobjects fit.
                    sup = p.path(e["super"]) if e["super"] < 0 else ""
                    if sup.startswith("/Script/") and 0 < st.cdo <= len(p.exports):
                        tags = object_tags(p, st.cdo - 1)
                        if tags is None:
                            unread.append(p.path(st.cdo))
                        for t in tags or ():
                            v = struct.unpack_from("<i", t["value"])[0] if t["type"] == "ObjectProperty" and t["size"] == 4 else 0
                            o = p.obj(v)
                            if v > 0 and o["outer"] == st.cdo and o["flags"] & RF_DEFAULT_SUBOBJECT \
                                    or v < 0 and o["outer"] < 0 and p.obj(o["outer"])["name"].startswith("Default__"):
                                GAME_MEMBER_SUBOBJECTS.setdefault((sup, t["name"].lower()), set()).add(o["name"])
            elif kind in invariants.Package.FUNCTION_CLASSES:
                if kind == "Function" and e["super"] < 0:
                    sup = p.path(e["super"])
                    if sup.startswith("/Script/") and ":" in sup:
                        overrides.add((p.path(e["outer"]), sup.split(":")[0]))
                try:
                    st = p.struct(i)
                except Exception:
                    unread.append(p.path(i + 1))
                    continue
                for prop in st.props if st is not None else ():
                    enum_kinds(p, prop)
                # Its calls by name on self (EX_VirtualFunction outside any context): native_interfaces' second source.
                GAME_FUNCTIONS.setdefault(p.path(e["outer"]), set()).add(e["name"])
                try:
                    for s in p.script(i):
                        for n, mine in s.on_self():
                            if mine and n.op == 0x1B and n.ops:
                                self_calls.add((p.path(e["outer"]), n.ops[0][1]))
                except Exception:
                    unread.append(p.path(i + 1))
            elif e["cls"] < 0 and p.path(e["cls"]) in container_members:
                # A native object's tag of a TArray / TSet / TMap member names its element's field class, which the
                # dump does not: GD_TreasureSettings' CrateTreasureTypes holds EnumProperty elements.
                members = container_members[p.path(e["cls"])]
                try:
                    tags = p.tags(i)
                except Exception:
                    unread.append(p.path(i + 1))
                    continue
                for t in tags:
                    for enum, slot in members.get(t["name"], ()):
                        if t.get(slot) in ("EnumProperty", "ByteProperty"):
                            enums.setdefault(enum, set()).add(t[slot])
    print("  game Blueprints scanned: %d classes, %d native-super functions, %d native enums held, %d component members "
          "named" % (len(classes), len(overrides), len(enums), len(GAME_MEMBER_SUBOBJECTS)))
    if unread:
        print("  game objects whose properties could not be read, left out: %d, e.g. %s" % (len(unread), "; ".join(unread[:3])))
    return classes, overrides, enums, self_calls


def container_enum_members(classes, by_name):
    """{native class path: {member's engine name: [(enum path, tag slot)]}}: each TArray / TSet / TMap member of an enum,
    the class's own or inherited, and which of its tag's type names is the enum's field class there ("inner": an
    array's or set's element, a map's key; "value_type": a map's value; Package.tags). Neither the object dump nor the
    usmap says whether such an element is an EnumProperty or a TEnumAsByte ByteProperty (Dumper-7's MappingGenerator.cpp
    writes the latter as an EnumProperty over a byte); a cooked tag does (scan_game)."""
    out = {}
    for k in classes:
        if k.is_bp:
            continue
        members, o = {}, k
        while o is not None:
            for ftype, fname in o.fields:
                t = ftype.replace(" ", "")
                m = re.match(r"^(?:TArray|TSet)<(\w+)>$", t)
                slots = [(m.group(1), "inner")] if m else []
                m = re.match(r"^TMap<(\w+),(\w+)>$", t)
                slots += [(m.group(1), "inner"), (m.group(2), "value_type")] if m else []
                for e, slot in slots:
                    if e in ENUMS:
                        members.setdefault(real_field(o, fname) or fname, []).append(
                            ("/Script/%s.%s" % (ENUMS[e].pkg, ENUMS[e].ue_name), slot))
            o = by_name.get(o.base) if o.base else None
        if members:
            out[k.path + "." + k.ue_name] = members
    return out


def class_tails(classes, by_name, game):
    """{class: "<ScriptInherit ClassFlags> <ClassWithin> <ClassConfigName>"}, what a Blueprint child copies
    (KismetCompiler.cpp:320-321, 2450-2453), for each class whose tail is not its parent's: AssetGen takes the nearest
    one up the chain. A native class's comes from the class_tail invariant rule's tables - what every game Blueprint
    child of the class carries, and the UCLASS specifiers of UE 4.27 - with UHT's inheritance (native_tail there): the
    super's bits but the four a specifier clears, and the Within and config name of the nearest class that states
    them. A game Blueprint's is read off its package (scan_game); one the game content lacks has its parent's."""
    from invariant_rules.class_tail import NATIVE_TAILS, SOURCE_TAILS, UHT_CLEARABLE
    memo = {}

    def tail(k):
        if k is None:
            return DEFAULT_TAIL
        if k.cpp not in memo:
            path = k.path + "." + k.ue_name
            if k.is_bp:
                memo[k.cpp] = game[path][:3] if path in game else tail(by_name.get(k.base))
            else:
                bits, within, config, c = 0, None, None, k
                while c is not None:
                    p = c.path + "." + c.ue_name
                    rows = [r for r in (NATIVE_TAILS.get(p), SOURCE_TAILS.get(p)) if r]
                    for r in rows:
                        bits |= r[0] if c is k else r[0] & ~UHT_CLEARABLE
                    if rows and within is None:
                        within, config = rows[0][1], rows[0][2]
                    c = by_name.get(c.base) if c.base else None
                memo[k.cpp] = (bits, within or OBJECT_PATH, config or "Engine")
        return memo[k.cpp]

    out = {}
    for k in classes:
        t = tail(k)
        if t != tail(by_name.get(k.base) if k.base else None):
            out[k.cpp] = "0x%08x %s %s" % t
    print("  class tails: %d classes" % len(out))
    return out


def native_interfaces(classes, by_name, game, overrides, self_calls=()):
    """{native class: [interface C++ names]}: for each game Blueprint function whose super is a native interface's
    function, the interface goes on the Blueprint's nearest native ancestor, unless one of its ancestors has it. The
    dump lists no class's interfaces; the Kismet compiler finds such a super through the parent's Interfaces
    (UClass::FindFunctionByName, Class.cpp:5281-5323).
    A call by name on self (self_calls) to a function only one native interface declares says the same: the editor
    calls an interface function the class implements as one of its own (EX_VirtualFunction QueueMontage in
    ENE_SpiderBase_Large), unless an interface of a Blueprint's own list has it, or a class up its chain has a function
    of that name (BP_BurrowAttackComponent's own ShowDamageEffects event is not ITargetable's). Only a function some
    Blueprint calls so is seen: an interface none does stays unlisted."""
    by_path = dict((k.path + "." + k.ue_name, k) for k in classes)
    native = [k for k in classes if not k.is_bp and not k.base and k.cpp.startswith("I")]
    declaring = {}
    for i in native:
        for f in set(f for _, _, f, _ in i.funcs):
            declaring.setdefault(f, []).append(i)

    def native_of(cls, iface_path=None, fname=None):
        """cls's nearest native ancestor's path, or None where a Blueprint on the way lists iface_path or has a
        function fname."""
        for _ in range(64):
            if cls is None or cls.startswith("/Script/"):
                return cls
            if iface_path in GAME_INTERFACES.get(cls, ()) or fname in GAME_FUNCTIONS.get(cls, ()):
                return None
            cls = game.get(cls, (0, 0, 0, None))[3]
        return None

    pairs = [(native_of(cls), by_path.get(iface)) for cls, iface in overrides]
    for cls, fname in self_calls:
        if len(declaring.get(fname, ())) != 1:
            continue
        i = declaring[fname][0]
        k = by_path.get(native_of(cls, i.path + "." + i.ue_name, fname))
        up = k
        while up is not None and fname not in set(f for _, _, f, _ in up.funcs):
            up = by_name.get(up.base) if up.base else None
        if k is not None and up is None:
            pairs.append((k.path + "." + k.ue_name, i))
    found = {}
    for cls, i in pairs:
        if i and not i.is_bp and not i.base and i.cpp.startswith("I") and cls in by_path:
            found.setdefault(by_path[cls].cpp, set()).add(i.cpp)
    out = {}
    for cpp, ifaces in found.items():
        up, inherited = by_name[cpp].base, set()
        while up:
            inherited |= found.get(up, set())
            up = by_name[up].base if up in by_name else None
        if ifaces - inherited:
            out[cpp] = sorted(ifaces - inherited)
    print("  native interfaces: %d classes" % len(out))
    return out


def blueprint_interfaces(classes, by_name, implemented):
    """Join cooked Blueprint interface paths to SDK declarations for C++ base lists. Paths
    distinguish interfaces with identical leaf names; inherited contracts stay on the parent."""
    by_path = {}
    for cls in classes:
        path = cls.path + "." + cls.ue_name
        if path not in by_path or (not cls.is_bp and not cls.base and cls.cpp.startswith("I")):
            by_path[path] = cls
    out = {}
    for cls in classes:
        if not cls.is_bp:
            continue
        inherited, parent = set(), by_name.get(cls.base)
        while parent is not None:
            inherited.update(implemented.get(parent.path + "." + parent.ue_name, ()))
            parent = by_name.get(parent.base)
        bases = []
        for path in implemented.get(cls.path + "." + cls.ue_name, ()):
            if path in inherited:
                continue
            interface = by_path.get(path)
            if interface is None:
                GAPS.append(("interface", cls, "", path, "no interface declaration in the SDK"))
                continue
            if interface.cpp not in bases:
                bases.append(interface.cpp)
        if bases:
            out[cls.cpp] = bases
    print("  Blueprint interfaces: %d classes" % len(out))
    return out


def write_containers(classes, sdk_dir, out_dir):
    """Containers.h: one UE_CONTAINER_<Template> macro of method declarations per library.
    A method is const when its function is BlueprintPure, or reads the container into an out parameter: Keys / Values
    / ToArray / the set operations are BlueprintCallable in 4.27 but leave it alone, and a const function calls them."""
    reads = {"Map_Keys", "Map_Values", "Set_ToArray", "Set_Union", "Set_Difference", "Set_Intersection"}
    text = sdk_text(os.path.join(sdk_dir, "Engine_functions.cpp"))
    flags = dict(((m.group(1), m.group(2)), m.group(3)) for m in FUNC_FLAGS.finditer(text))
    macros, structs, count = [], set(), 0
    for k in classes:
        if k.is_bp or k.ue_name not in CONTAINER_LIBS:
            continue
        prefix, tpl = CONTAINER_LIBS[k.ue_name]
        members = []
        for raw_ret, fname, raw_params in k.raw_funcs:
            if not fname.startswith(prefix):
                continue
            params = [re.match(r"^(.*?)([A-Za-z_]\w*)$", p.strip()).groups() for p in split_params(raw_params)]
            if not params or tpl not in params[0][0]:
                continue
            ret = map_type(raw_ret)
            args = [(wildcard_param(t, n, tpl) or map_type(t), n) for t, n in params[1:]]
            if ret in KINDS or any(t in KINDS or t == "void" for t, _ in args):
                print("  container method held back: %s" % fname)
                continue
            structs.update(w for t, _ in args for w in re.findall(r"\bF\w+", t) if w in STRUCTS)
            members.append("    %s %s(%s)%s;" % (ret, fname[len(prefix):], ", ".join("%s %s" % a for a in args),
                                                 " const" if fname in reads or "BlueprintPure" in flags.get((k.ue_name, fname), "")
                                                 else ""))
        count += len(members)
        macros.append("#define UE_CONTAINER_%s \\\n%s\n" % (tpl, " \\\n".join(members)))
    out = ["#pragma once",
           "/* Kismet's Array_ / Set_ / Map_ functions as methods of TArray / TSet / TMap, generated by",
           "   AssetGen/tools/genueapi.py. Do not edit. */"]
    out += ["struct %s;" % s for s in sorted(structs)] + [""] + macros
    write_out(os.path.join(out_dir, "Containers.h"), "utf-8-sig", "\n".join(out))
    print("  container methods: %d" % count)


def main():
    args = sys.argv[1:]
    game_dir = gaps_file = like = None
    if "--like" in args:
        at = args.index("--like")
        like = args[at + 1] if at + 1 < len(args) else sys.exit("--like needs a UeApi folder")
        del args[at:at + 2]
    if "--gaps" in args:
        at = args.index("--gaps")
        gaps_file = args[at + 1] if at + 1 < len(args) else sys.exit("--gaps needs a file")
        del args[at:at + 2]
    # --game may repeat: the game's Content, then extracted mod paks' (a mod's own types are in a dump taken with it).
    while "--game" in args:
        at = args.index("--game")
        if at + 1 >= len(args):
            sys.exit(__doc__.strip().splitlines()[-1])
        game_dir = (game_dir or []) + [args[at + 1]]
        del args[at:at + 2]
    if len(args) < 2:
        sys.exit(__doc__.strip().splitlines()[-1])
    import invariants
    invariants.GAME_CONTENT[:] = game_dir or []      # where Package.resolve finds a mod pak's /Game import
    sdk_dir, out_dir = args[0], args[1]
    # Read before this run writes over it (like_reference).
    like = like or (out_dir if os.path.exists(os.path.join(out_dir, "Version.json")) else None)
    if like and not os.path.exists(os.path.join(like, "Version.json")):
        sys.exit("--like %s: no UeApi there (no Version.json)" % like)
    reference = read_tree(like) if like else None
    global UE5, UNVERSIONED
    UE5 = dump_identity(sdk_dir)[0] != "4.27"
    if UE5 and game_dir:
        # A UE5 game's own packages hold unversioned properties: read against the dump's usmap (unversioned.py)
        import unversioned
        UNVERSIONED, why = unversioned_decoder(unversioned.find_usmap(sdk_dir), game_dir[0])
        print("  unversioned values: %s" % why)

    # The enums and structs a mod's own C++ declares in its package's namespace (EEE's Game::_ElytrasMods::EEE_lib::
    # EModuleType): an extracted mod pak (--game) holds their packages too, and a second definition would clash.
    # Before the dump is read, where a native enum Dumper-7 qualified for one of these stays out (parse_structs).
    # That is every source under the output's parent folder (BpMods/, or the SDK repo with its Extensions/), so a
    # scratch output's parent must hold no stale mod: each package found is printed. A UeApi copy is not walked.
    mod_dir, cooked_here = os.path.dirname(os.path.abspath(out_dir)), ()
    for d, subs, files in os.walk(mod_dir):
        subs[:] = [s for s in subs if s not in ("UeAssets", "build") and not s.startswith(("UeApi", "."))
                   and not os.path.exists(os.path.join(d, s, "Version.json"))]
        for f in [f for f in files if f.endswith((".cpp", ".h"))]:
            text = io.open(os.path.join(d, f), encoding="utf-8-sig").read()
            cooked_here += tuple(m + "/" for m in re.findall(r'UE_MOD_PACKAGE\("([^"]+)"', text))
            for ns in re.findall(r"namespace (Game(?:::\w+)+)\s*\{", text):
                for name in re.findall(r"\b(?:enum class|struct) ([EF]\w+)", text):
                    for n in (name, name[1:]):
                        DECLARED.add("/" + ns.replace("::", "/") + "/" + n)
    if cooked_here:
        print("  mod packages beside the output, their C++ the source (%s): %s"
              % (mod_dir, ", ".join(sorted(set(m.rstrip("/") for m in cooked_here)))))

    # The dump's files are read off its SDK.unity where it has one. What the game's Blueprints hold is read off the
    # extract (--game), else off the unity dump's game section: --game is the fallback, and the check of the section
    # (both routes must write the same UeApi).
    game_src = open_unity(os.path.join(sdk_dir, "..", ".."))
    game_src = game_dir or game_src
    for name in [f for f in sdk_names(sdk_dir) if f.endswith("_structs.hpp")]:
        parse_structs(os.path.join(sdk_dir, name), name[: -len("_structs.hpp")])
    read_real_fields(sdk_dir)
    # The packages the mods next to UeApi cook (UE_MOD_PACKAGE), not the rest of /Game/_ElytrasMods.
    own = ("/Game/_ElytrasMods/_NestedContainerStructs/",) + tuple(sorted(set(
        m + "/" for f in (os.listdir(mod_dir) if os.path.isdir(mod_dir) else ()) if f.endswith((".cpp", ".h"))
        for m in re.findall(r'UE_MOD_PACKAGE\("([^"]+)"', io.open(os.path.join(mod_dir, f), encoding="utf-8-sig").read()))))
    # Before the struct members are mapped: a game struct may hold a game enum.
    game_enum_types(own, game_src)
    resolve_structs()

    headers = [f for f in sdk_names(sdk_dir) if f.endswith("_classes.hpp")]
    classes, totals, pathless = [], dict((k, 0) for k in KINDS), 0
    game_structs(own, game_src)
    read_ref_parms(sdk_dir)
    for name in headers:
        found, skipped, _ = parse_header(os.path.join(sdk_dir, name))
        if not found:
            continue
        for k in found:
            k.stem = name[: -len("_classes.hpp")]
            if not k.is_bp:
                k.path = "/Script/" + name[: -len("_classes.hpp")]
        # Our own cooked mods (ReadProperty, the tests) show up in a dump taken with them loaded; their C++ is the source.
        found = [k for k in found if not k.path.startswith(own)]
        keep = [k for k in found if not k.is_bp or k.path.startswith("/")]
        pathless += len(found) - len(keep)
        GAPS.extend(("class", k, "", "", "no /Game path in the dump") for k in found if k not in keep)
        classes.extend(keep)
        for k in KINDS:
            totals[k] += skipped[k]

    # A Blueprint is namespaced by its /Game path, never by Dumper-7's per-dump InitCave_N suffix.
    def namespace_of(path):
        parts = []
        for seg in path.strip("/").split("/")[:-1]:
            seg = re.sub(r"\W", "_", seg)
            parts.append("_" + seg if seg[:1].isdigit() else seg)
        return "::".join(parts)

    for k in classes:
        k.ns = namespace_of(k.path) if k.is_bp else ""
        k.name = bp_name(k) if k.is_bp else k.cpp
    # A Blueprint may take a native class's name (/Game/_Mods/X/Actor_C is _Mods::X::AActor): its namespace keeps them
    # apart. Inside that namespace the native is written rooted, `::AActor` (written()).
    natives = set(k.cpp for k in classes if not k.is_bp)
    bp_names = set(k.name for k in classes if k.is_bp)
    shadows = {}
    for k in classes:
        if k.is_bp and k.name in natives:
            shadows.setdefault(k.name, []).append(k.ns)
    clash = collections.Counter((k.ns, k.name) for k in classes if k.is_bp)
    if any(c > 1 for c in clash.values()):
        sys.exit("two Blueprints of one folder take one C++ name: %s"
                 % ", ".join("%s::%s" % key for key, c in clash.items() if c > 1))
    for k in classes:
        # Rooted: a /Game/Game Blueprint opens Game::Game, inside which a bare `Game::X` finds that inner Game.
        k.emit = ("::" + k.ns + "::" + k.name) if k.ns else k.name
        k.header = ("Game/" + k.name) if k.is_bp else k.path[len("/Script/"):]
    name_count = collections.Counter(k.name for k in classes if k.is_bp)
    unique = set(n for n, c in name_count.items() if c == 1 and n not in natives)
    # The spelling before genueapi 7, `Foo_C`, stays an alias of each Blueprint class for the sources written with it.
    old_count = collections.Counter(k.ue_name for k in classes if k.is_bp)
    old_unique = set(n for n, c in old_count.items() if c == 1 and n not in natives and n not in bp_names)

    by_name = dict((k.cpp, k) for k in classes)
    scan = functools.partial(game_section, ue=dump_identity(sdk_dir)[0]) if isinstance(game_src, dict) else scan_game
    game, overrides, game_enums, self_calls = scan(game_src, container_enum_members(classes, by_name)) if game_src \
        else ({}, set(), {}, set())
    settle_subobjects(sdk_dir, game_src and scan is scan_game)
    map_subobjects(classes, by_name)
    read_enum_forms(sdk_dir, game_enums)
    for k in classes:
        k.default_subobjects = GAME_SUBOBJECTS.get(k.path + "." + k.ue_name, []) if k.is_bp else []
        k.template_subobjects = GAME_TEMPLATE_SUBOBJECTS.get(k.path + "." + k.ue_name, []) if k.is_bp else []
        k.ich_records = GAME_ICH_RECORDS.get(k.path + "." + k.ue_name, []) if k.is_bp else []
    tails = class_tails(classes, by_name, game)
    ifaces = native_interfaces(classes, by_name, game, overrides, self_calls)
    # Not one a mod of ours cooks (ModHubApi's IHubMod, which an extracted mod pak shows CD2 implementing): its C++ is
    # that mod's header, and a base from UeApi's copy would clash with it in any mod including both.
    bp_ifaces = blueprint_interfaces(classes, by_name, dict(
        (k, [i for i in v if not (i + "/").startswith(cooked_here)]) for k, v in GAME_INTERFACES.items()))
    # A native class's are its C++ bases too, so a mod calls `GetTargetCenterMass()` on a spider as a member.
    bp_ifaces.update(ifaces)
    ordered, seen = [], set()

    def place(k):
        if k.cpp in seen:
            return True
        seen.add(k.cpp)
        if k.base:
            base = by_name.get(k.base)
            if base is None or not place(base):
                seen.discard(k.cpp)
                return False
        for interface in bp_ifaces.get(k.cpp, ()):
            if not place(by_name[interface]):
                seen.discard(k.cpp)
                return False
        ordered.append(k)
        return True

    sys.setrecursionlimit(10000)
    for k in classes:
        place(k)

    by_pkg = {}
    for k in ordered:
        by_pkg.setdefault(k.header, []).append(k)

    for st in STRUCTS.values():
        by_pkg.setdefault(st.pkg, [])
    for en in ENUMS.values():
        by_pkg.setdefault(en.pkg, [])

    deps = {}
    for pkg, members in by_pkg.items():
        deps[pkg] = set(by_name[k.base].header for k in members
                        if k.base and by_name[k.base].header != pkg)
        deps[pkg].update(by_name[interface].header for k in members
                         for interface in bp_ifaces.get(k.cpp, ()) if by_name[interface].header != pkg)
    for st in STRUCTS.values():
        deps[st.pkg].update(STRUCTS[d].pkg for d in struct_deps(st) if STRUCTS[d].pkg != st.pkg)
        deps[st.pkg].update(ENUMS[t].pkg for t, _ in st.fields if t in ENUMS and ENUMS[t].pkg != st.pkg)
        deps[st.pkg].update(ENUMS[w].pkg for t, _ in st.fields for w in game_enum_words(t))
    for k in ordered:
        for t in [t for _, r, _, ps in k.funcs for t in [r] + [pt for pt, _ in ps]] + [t for t, _ in k.fields]:
            # A game enum in a container or a dispatcher's signature (`TMulticastInlineDelegate<void(EDroppodDoorState)>`).
            deps[k.header].update(ENUMS[w].pkg for w in game_enum_words(t))
            for w in type_words(t, "F"):
                if w != t and w in STRUCTS and STRUCTS[w].is_game:
                    deps[k.header].add(STRUCTS[w].pkg)
            if t in STRUCTS and STRUCTS[t].pkg != k.header:
                deps[k.header].add(STRUCTS[t].pkg)
            elif t in ENUMS and ENUMS[t].pkg != k.header:
                deps[k.header].add(ENUMS[t].pkg)

    colour = dict((pkg, 0) for pkg in by_pkg)

    def acyclic(pkg, trail):
        colour[pkg] = 1
        for dep in deps[pkg]:
            if colour[dep] == 1:
                sys.exit("base-class cycle between packages: %s" % " -> ".join(trail + [dep]))
            if colour[dep] == 0:
                acyclic(dep, trail + [dep])
        colour[pkg] = 2

    for pkg in by_pkg:
        if colour[pkg] == 0:
            acyclic(pkg, [pkg])

    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    # The stamp goes last: a run that stops halfway leaves none, and the compiler refuses the half-written UeApi.
    if os.path.exists(os.path.join(out_dir, "Version.json")):
        os.remove(os.path.join(out_dir, "Version.json"))

    conv_structs = write_conversions(ordered, out_dir)
    write_containers(ordered, sdk_dir, out_dir)
    write_events(sdk_dir, out_dir)
    write_out_arrays(out_dir)
    write_value_refs(out_dir)
    ops_by_pkg = write_operators(ordered, out_dir)
    write_types(out_dir)

    def written(target, me):
        """target's spelling in me's namespace: rooted where a Blueprint there or above takes the native's name."""
        if me and me.ns and any(me.ns == s or me.ns.startswith(s + "::") for s in shadows.get(target.cpp, ())):
            return "::" + target.cpp
        return target.emit

    def rewrite(ctype, short=None, me=None):
        def one(m):
            target = by_name.get(m.group(1))
            if target and target.ns and (target is me or (short or {}).get(target.name) == target.emit):
                return target.name                  # a Blueprint class's own name, or a `using` the class opens with
            return "class %s" % written(target, me) if target else m.group(0)
        return rooted(CLASS_WORD.sub(one, ctype))

    def named(ctype):
        """An enum field, return value or by-value parameter as TEnum<E> (Types.h): still E to AssetGen, plus
        .Name() / .String(), and an E argument converts. An E& out-parm stays E: an E variable cannot bind to a
        TEnum<E>& (the conversion makes a temporary)."""
        return "TEnum<%s>" % ctype if ctype in ENUMS else ctype

    def spell(ctype):
        return rewrite(named(ctype))

    methods = struct_methods(ordered)
    write_type_methods(methods, spell, out_dir)

    def short_names(k):
        """A Blueprint class is named by its whole /Game path, which makes a signature unreadable. A class opens
        with `using Leaf = Game::...::Leaf;` for each one its members name, where the leaf is free: one target
        only, and not a member's name. Class scope, so nothing leaks into a namespace other headers share, and a
        mod class deriving this one inherits the names."""
        found = {}
        for ctype in [f for f, _ in k.fields] + [x for _, ret, _, params in k.funcs for x in [ret] + [q for q, _ in params]]:
            for c in class_refs(ctype):
                target = by_name.get(c)
                if target and target.ns and target is not k:
                    found.setdefault(target.name, set()).add(target.emit)
        # A native class's name too: `class AActor*` in the class cannot then mean the alias.
        taken = set(n for _, n in k.fields) | set(f for _, _, f, _ in k.funcs) | {k.name, k.cpp} | natives
        return dict((leaf, next(iter(e))) for leaf, e in found.items() if len(e) == 1 and leaf not in taken)

    # `namespace A { namespace B {`, not C++17's `namespace A::B {`: an editor parsing at an older standard (a Visual
    # Studio project's default) takes the short form for an error and then knows none of the classes.
    def ns_begin(ns):
        return "namespace " + " { namespace ".join(ns.split("::")) + " {"

    def ns_end(ns):
        return "}" * (ns.count("::") + 1) + "   // namespace " + ns

    funcs, fields, aliased, renamed, not_ufunctions, const_refs, getters = 0, 0, 0, 0, [], 0, 0
    kinds = subsystem_kinds(by_name)
    for pkg, members in sorted(by_pkg.items()):
        body, referenced, get_defs, forward_defs, typed = [], set(), [], [], []
        defined = set(k.cpp for k in members)
        ns_open = None
        for en in sorted((e for e in ENUMS.values() if e.pkg == pkg), key=lambda e: e.cpp):
            body.append(emit_enum(en) + "\n")
        placed = set()

        def place_struct(st):
            if st.cpp in placed:
                return
            placed.add(st.cpp)
            for d in struct_deps(st):
                if STRUCTS[d].pkg == pkg:
                    place_struct(STRUCTS[d])
            mine = methods.get(st.cpp, {})
            typed.extend(method_types(mine))
            if st.is_game:
                referenced.update(c for t, _ in st.fields for c in class_refs(t))   # forward-declared below
            body.append(emit_struct(st, conv_structs, mine, spell, rewrite) + "\n")

        for st in sorted((t for t in STRUCTS.values() if t.pkg == pkg), key=lambda t: t.cpp):
            place_struct(st)
        for k in members:
            if k.ns != ns_open:
                if ns_open:
                    body.append(ns_end(ns_open) + "\n")
                if k.ns:
                    body.append(ns_begin(k.ns) + "\n")
                ns_open = k.ns
            base = written(by_name[k.base], k) if k.base else ""
            bases = ([base] if base else []) + [by_name[interface].emit for interface in bp_ifaces.get(k.cpp, ())]
            inherits = " : " + ", ".join("public " + name for name in bases) if bases else ""
            if k.cpp == "UObject":
                body.append("/* Obj->GetOuter() is OuterPrivate read straight off the object - UObject on UE 4.27 x64: vtable 0x0, ObjectFlags")
                body.append("   0x8, InternalIndex 0xC, ClassPrivate 0x10, NamePrivate 0x18, OuterPrivate 0x20 (the dump's Basic.hpp says so) -")
                body.append("   through the read intrinsics: one ArrayGetByRef, no engine call. As in C++, Obj must not be null (a read at")
                body.append("   0x20 is a crash). UKismetSystemLibrary::GetOuterObject is the engine call it replaces, null-safe, if that")
                body.append("   bites. */")
                body.append("int64 __AddrOf__(class UObject *Ref);")
                body.append("class UObject *__ReadObject__(int64 Addr);")
                body.append("inline class UObject *UObject_GetOuter(class UObject *Obj) { return __ReadObject__(__AddrOf__(Obj) + 0x20); }\n")
            body.append("class %s%s\n{\npublic:\n    UE_CLASS(\"%s\", \"%s\");"
                        % (k.name, inherits, k.path, k.ue_name))
            short = short_names(k)
            body += ["    using %s = %s;" % (leaf, short[leaf]) for leaf in sorted(short)]
            marks = []      # hidden() at the bottom
            if k.path + "." + k.ue_name in GAME_INTERFACE_TYPES:
                marks.append('static constexpr bool UeInterfaceMeta = true;')
            if k.cpp in tails:
                marks.append('static constexpr const char* UeClassTail = "%s";' % tails[k.cpp])
            if k.default_subobjects:
                # Every default subobject this game Blueprint's CDO exports, "<class path> <name>" joined by ';' (a
                # name can hold a space): a child is serialized after each.
                marks.append('static constexpr const char* UeDefaultSubobjects = "%s";'
                             % c_literal(";".join(k.default_subobjects)))
            if k.ich_records:
                # The inherited components it has a template of its own for, by node name, ';'.
                marks.append('static constexpr const char* UeIchRecords = "%s";' % c_literal(";".join(k.ich_records)))
            if k.template_subobjects:
                # The objects instanced under its component templates, "<class path> <Var>_GEN_VARIABLE:<name>", ';'.
                marks.append('static constexpr const char* UeTemplateSubobjects = "%s";'
                             % c_literal(";".join(k.template_subobjects)))
            names = set(f for _, _, f, _ in k.funcs)
            for ftype, fname in k.fields:
                if fname in names:
                    continue
                body.append("    %s%s %s%s;" % ("UE_READONLY " if fname in k.readonly else "", rewrite(named(ftype), short, k), fname,
                                             "[%d]" % k.dims[fname] if fname in k.dims else ""))
                real = real_field(k, fname)
                if real:
                    marks.append('static constexpr const char* %s__UeName = "%s";' % (fname, c_literal(real)))
                    renamed += 1
                if fname in k.scs_nodes:
                    # The key a child Blueprint overrides this component's template by (FComponentKey::AssociatedGuid).
                    marks.append('static constexpr const char* %s__UeScsNode = "%s";' % (fname, k.scs_nodes[fname]))
                if fname in k.replicated:
                    # What UE_REPLICATED_USING declares for a mod class: AssetGen wakes the actor before a set and
                    # calls the RepNotify function after it, as the editor's Set node does.
                    marks.append('static constexpr const char* %s__Replicated = "%s:";' % (fname, k.replicated[fname]))
                if fname in k.dispatchers:
                    # Which of the editor's dispatcher nodes take it: AssetGen refuses the others, as the editor does.
                    marks.append('static constexpr const char* %s__UeDispatcher = "%s";' % (fname, k.dispatchers[fname]))
                fields += 1
                referenced.update(class_refs(ftype))
            for fname in sorted(k.subobjects):
                # Which default subobject the member is, per class: a subclass can give it another class.
                marks.append('static constexpr const char* %s__UeSubobject = "%s";' % (fname, k.subobjects[fname]))
            for is_static, ret, fname, params in k.funcs:
                if is_container_method(k, fname):
                    continue
                # No "// Function" stands above it: one of the SDK's own helpers (IsA, GetFunction ...), not a UFunction.
                real_fn = REAL_FUNCS.get((k.stem, k.cpp, fname))
                if real_fn is None and REAL_FUNCS:
                    not_ufunctions.append("%s::%s" % (k.ue_name, fname))
                    continue
                real_fn = real_fn or fname
                # A Blueprint hides the world context pin and wires it to self; the overload without
                # it is how a mod does the same, and AssetGen fills the argument back in.
                variants = [params]
                wco = [p for p in params if p[0] == "class UObject*" and p[1].startswith("WorldContext")]
                if wco:
                    variants.append([p for p in params if p is not wco[0]])
                # A latent function's FLatentActionInfo is the compiler's to fill in (the ubergraph resume point),
                # so the overloads a mod calls leave it out; the full one stays as the UFunction's signature.
                variants = [(ret, v) for v in variants]
                latent = ("struct FLatentActionInfo", "FLatentActionInfo")
                if any(t in latent for t, _ in params):
                    variants += [(ret, [p for p in v if p[0] not in latent]) for _, v in variants]
                    # `auto Cls = LoadAssetClass(Soft)`: a latent function's one-parameter completion delegate is
                    # the compiler's too, and its parameter is what the call returns once it resumes.
                    dele = [p for p in params if p[0].startswith("TDelegate<void(") and p[0].endswith(")>")]
                    inner = dele[0][0][len("TDelegate<void("):-2] if len(dele) == 1 and ret == "void" else ""
                    if inner and "," not in inner and " " in inner:
                        variants += [(inner.rsplit(" ", 1)[0], [p for p in v if p is not dele[0]])
                                     for r, v in variants if r == "void" and not any(p[0] in latent for p in v)]
                # UE_PURE lets AssetGen drop a discarded call and reuse a repeated one; a function that answers through
                # a reference parameter (or returns void, so its answer can only be an out-parameter) is left unmarked.
                pure = (ret != "void" and (k.ue_name, real_fn) in PURE and not IMPURE_PURE.search(fname)
                        and not any(t.endswith("&") and not t.startswith("const ") for t, _ in params))
                refs = REF_PARMS.get((k.ue_name, real_fn), ())
                variants = [(r, [(const_ref(t) if n in refs else t, n) for t, n in v]) for r, v in variants]
                const_refs += sum(1 for t, n in params if n in refs and const_ref(t) != t)
                # A game Blueprint's function has no Events.json row: its marks say what an override takes.
                flags = MARKS.get((k.ue_name, real_fn), "")
                if k.is_bp:
                    flags += ACCESS.get((k.ue_name, real_fn), "")
                    if not pure and (k.ue_name, real_fn) in PURE:
                        flags += "UE_BLUEPRINT_PURE "
                    # An override takes its native event's flags, plus the BlueprintCallable the editor gives a function
                    # graph. Matched by name: the compiler reads the mark only on an override.
                    if (k.ue_name, real_fn) in BP_CALLABLE and real_fn in UNCALLABLE_EVENTS:
                        flags += "UE_BLUEPRINT_CALLABLE "
                # A game Blueprint's UFunction is virtual in its own signature, so a UE_PATCH replacement can say
                # `override`; the overloads after it are call sugar. A native class's stay plain: a polymorphic class
                # is no aggregate, and UE_ASSET_EDIT's `{.Field = v}` needs one.
                for i, (vret, plist) in enumerate(variants):
                    args = ", ".join("%s %s" % (rewrite(named(t), short, k), n) for t, n in plist)
                    body.append("    %s%s%s%s %s(%s)%s;" % (flags, "UE_PURE " if pure else "",
                                                             "static " if is_static else "virtual " if k.is_bp and not i else "",
                                                           rewrite(named(vret), short, k), fname, args,
                                                           " const" if fname in k.const_funcs else ""))
                if real_fn != fname:
                    marks.append('static constexpr const char* %s__UeName = "%s";' % (fname, c_literal(real_fn)))
                    renamed += 1
                funcs += 1
                for t in [ret] + [t for t, _ in params]:
                    referenced.update(class_refs(t))
            if k.cpp == "UObject":
                body.append("    /* C++ has these, the reflection does not: each is what the marker names - a Kismet library static or")
                body.append("       a free inline function - with this object as the first argument. Any object, not only this. */")
                for ret, name, target in UOBJECT_FORWARDS:
                    body.append("    %s %s();" % (ret, name))
                    marks.append('static constexpr const char* %s__UeForward = "%s";' % (name, target))
            if k.cpp == "AActor":
                body.append("    /* The editor's Get Component(s) by Class nodes: K2_GetComponentsByClass(T::StaticClass()) and")
                body.append("       GetComponentByClass(T::StaticClass()), their UActorComponent* taken as T* (every one is a T).")
                body.append("       AssetGen lowers them; no UFunction. */")
                body.append("    template <class T> TArray<T *> GetComponentsByClass() const;")
                body.append("    template <class T> T *GetComponentByClass() const;")
            for ret, name, params, target in CLASS_FORWARDS.get(k.cpp, ()):
                body.append("    %s %s(%s);" % (ret, name, params))
                marks.append('static constexpr const char* %s__UeForward = "%s";' % (name, target))
                if target not in FORWARD_HOME:
                    forward_defs += FORWARD_DEFS.get(target, [])
            decls, defs = subsystem_get(k, by_name, kinds, rewrite)
            body += decls
            get_defs += defs
            getters += bool(decls)
            body += hidden(marks)
            body.append("};\n")
            if k.is_bp and (k.ns, k.ue_name) not in clash:
                # Rooted: the compiler reads an alias's target as written, and a leaf two assets share names neither.
                body.append("using %s = %s;\n" % (k.ue_name, k.emit))
        if ns_open:
            body.append(ns_end(ns_open) + "\n")
        forward_defs += [line for target in sorted(FORWARD_HOME) if FORWARD_HOME[target] == pkg
                         for line in FORWARD_DEFS[target]]
        if get_defs:
            body += ["/* Each subsystem's Get: the USubsystemBlueprintLibrary getter for its kind, as the editor's Get node. */"]
            body += get_defs + [""]
        if forward_defs:
            body += ["/* What a method above forwards to (its __UeForward), the object first. */"] + forward_defs + [""]

        body += ops_by_pkg.get(pkg, [])

        # An ambiguous name gets no alias, so naming it bare fails to compile instead of resolving
        # to whichever asset was emitted last.
        for k in members:
            if k.ns and k.name in unique:
                body.append("using %s = %s;" % (k.name, k.emit))
                aliased += 1
            if k.ns and k.ue_name in old_unique:
                body.append("using %s = %s;" % (k.ue_name, k.emit))

        title = ("Blueprint struct " if any(s.pkg == pkg for s in STRUCTS.values())
                 else "Blueprint enum " if any(e.pkg == pkg for e in ENUMS.values())
                 else "Blueprint class ") + pkg[len("Game/"):] \
            if pkg.startswith("Game/") else "Package /Script/" + pkg
        out = ["#pragma once",
               "/*",
               "%s, generated by AssetGen/tools/genueapi.py. Do not edit." % title,
               "",
               "A member is here if and only if AssetGen can compile a use of it.",
               "*/",
               "#include \"%s.h\"" % beside(pkg, "UeMeta")]
        out += ["#include \"%s.h\"" % beside(pkg, d) for d in sorted(deps[pkg])]
        out += [""]
        referenced.update(c for t in typed for c in class_refs(t))
        if forward_decls(typed, pkg):
            out += forward_decls(typed, pkg) + [""]
        fwd = {}
        for c in sorted(referenced - defined):
            target = by_name.get(c)
            if target:
                fwd.setdefault(target.ns, []).append(target.name)
        for ns in sorted(fwd):
            decls = ["class %s;" % n for n in fwd[ns]]
            out += ["%s %s %s" % (ns_begin(ns), " ".join(decls), "}" * (ns.count("::") + 1))] if ns else decls
        if fwd:
            out += [""]
        out += body
        # A Blueprint interface an interface's function takes (`const TScriptInterface<IHubContext>&`): a mod overriding
        # the function needs its definition, which says its package, and a forward declaration does not. Only an
        # interface's: a class's would drag the interface into every mod that includes the class, next to a mod's own
        # copy of it (ModHubApi). Included at the bottom, after this header's own classes, since the two often take each
        # other (IHubMod and IHubContext): under #pragma once each file then ends with both defined, whichever is first.
        tail = sorted(set(by_name[c].header for k in members if k.path + "." + k.ue_name in GAME_INTERFACE_TYPES
                          for t in [t for _, r, _, ps in k.funcs for t in [r] + [p for p, _ in ps]]
                          for c in re.findall(r"TScriptInterface<class ((?:\w+::)?\w+)>", t)
                          if c in by_name and by_name[c].is_bp and by_name[c].header != pkg) - deps[pkg])
        if tail:
            out += ["/* The Blueprint interfaces its members take, defined: see genueapi.py. */"]
            out += ["#include \"%s.h\"" % beside(pkg, d) for d in tail]
        dest = os.path.join(out_dir, pkg + ".h")
        if not os.path.isdir(os.path.dirname(dest)):
            os.makedirs(os.path.dirname(dest))
        write_out(dest, "utf-8-sig", "\n".join(out))

    # Game/Foo_C.h, the header's name before genueapi 7, includes the one that declares Foo_C's class now.
    old_headers = {}
    for k in ordered:
        if k.is_bp and "Game/" + k.ue_name not in by_pkg:
            old_headers.setdefault(k.ue_name, set()).add(k.name)
    for old, news in old_headers.items():
        write_out(os.path.join(out_dir, "Game", old + ".h"), "utf-8-sig",
            "#pragma once\n/* %s, the spelling before genueapi 7. Generated by AssetGen/tools/genueapi.py. Do not edit. */\n%s"
            % (old, "".join('#include "%s.h"\n' % n for n in sorted(news))))

    reach =", ".join("%s %d" % (k, totals[k]) for k in KINDS if totals[k])
    umbrella = ["#pragma once",
                "/*",
                "UeApi.h - every UE class a Blueprint mod can address.",
                "",
                "Generated by AssetGen/tools/genueapi.py. Do not edit.",
                "",
                "A member is here if and only if AssetGen can compile a use of it, so clang",
                "accepting a mod source is the same statement as AssetGen being able to generate it.",
                "%d classes, %d functions, %d properties across %d headers."
                % (len(ordered), funcs, fields, len(by_pkg)),
                "",
                "Native packages only. A Blueprint class lives in a header of its own name under",
                "Game/, because there are thousands of them and a mod wants one: include",
                "\"Game/ABP_Foo.h\" and write ABP_Foo (UE's prefix, no _C), or its namespaced spelling",
                "if the name is one of the few that several assets or a native class share.",
                "The cooked BP_Foo_C, and Game/BP_Foo_C.h, still name it, for older sources.",
                "",
                "Including this pulls in all of them, which is convenient and slow: it costs clang a",
                "56 MB AST dump for a twenty-line mod. Prefer naming the two or three packages the",
                "mod actually uses.",
                "",
                "TODO: unimplemented value kinds held %d members back - %s." % (sum(totals.values()), reach),
                "*/"]
    umbrella += ["#include \"%s.h\"" % pkg for pkg in sorted(by_pkg) if not pkg.startswith("Game/")]
    write_out(os.path.join(out_dir, "UeApi.h"), "utf-8-sig", "\n".join(umbrella) + "\n")
    # The two hand-written headers include this folder's generated ones (Conv.h, Methods.h, ...) by relative path, so a
    # UeApi outside BpMods/UeApi (RC's, S40) gets its own copy, never a forwarder to DRG's.
    hand = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "BpMods", "UeApi")
    if os.path.normcase(os.path.realpath(hand)) != os.path.normcase(os.path.realpath(out_dir)):
        for name in ("UeMeta.h", "Types.h"):
            shutil.copyfile(os.path.join(hand, name), os.path.join(out_dir, name))
    # S40: UE5's real arithmetic is KismetMathLibrary's X_DoubleDouble, where the compiler names 4.27's X_FloatFloat; the
    # map is the dump's, so a name UE5 kept (Percent_FloatFloat) stays.
    math = dict(("%s_FloatFloat" % fn[:-len("_DoubleDouble")], fn) for k in classes
                if k.path == "/Script/Engine" and k.ue_name == "KismetMathLibrary"
                for is_static, _, fn, _ in k.funcs if is_static and fn.endswith("_DoubleDouble")) if UE5 else {}
    if reference is not None:
        print("  like %s: %d files respelled or reordered as it has them" % (like, like_reference(out_dir, reference)))
    io.open(os.path.join(out_dir, "Version.json"), "w", encoding="utf-8", newline="\n").write(
        '{"genueapi": %d, "game": %s, "ue": "%s", "project": "%s"%s}\n'
        % ((GENUEAPI_VERSION, "true" if game_src else "false") + dump_identity(sdk_dir)
           + ((', "math": ' + json.dumps(math, sort_keys=True)) if math else "",)))
    if not game_src:
        print("  no --game and no game section in an SDK.unity: no game Blueprint's interfaces, default subobjects or tail, so the compiler refuses a class deriving "
              "from one")

    bp = [k for k in ordered if k.is_bp]
    print("UeApi: %d classes, %d functions, %d properties, %d headers"
          % (len(ordered), funcs, fields, len(by_pkg)))
    print("  blueprint classes: %d, of which %d reachable unqualified" % (len(bp), aliased))
    print("  respelled by Dumper-7 and named back (__UeName): %d" % renamed)
    print("  const reference parameters, read by address (const T&): %d" % const_refs)
    print("  subsystems with a static Get (%s): %d" % (", ".join(sorted(kinds)) or "no USubsystemBlueprintLibrary", getters))
    if UNEXPLAINED:
        print("  NOT named back, the respelling rules do not explain them (is the object dump of the same run?): %d, e.g. %s"
              % (len(UNEXPLAINED), "; ".join(UNEXPLAINED[:5])))
    if not_ufunctions:
        print("  SDK helpers left out, no UFunction behind them: %d (%s ...)" % (len(not_ufunctions), ", ".join(not_ufunctions[:4])))
    print("  out of reach: " + reach)
    if pathless:
        print("  blueprint classes dropped for want of a /Game path: %d"
              " (re-dump with Dumper-7 FullAssetPaths=1)" % pathless)
    if gaps_file:
        write_gaps(gaps_file, own)


# ---- like the UeApi it replaces ----------------------------------------------------------------------------------
# FName ignores case, and Dumper-7 spells a name the way its name entry happened to be made first, which changes from
# run to run: two dumps of CL-169161 spelled AFlareGun / AFlaregun, Can_Use / Can_use, OverHeat / Overheat. Its order
# of a class's functions changes too, and so does the `_<Function>` tail it gives a parameter that collides with a member
# (`DeltaSeconds_ReceiveTick` in one dump, `DeltaSeconds` in the other). Each would rename or shuffle a public SDK's API
# with no change in the game, so a run's last pass takes all three from the UeApi it replaces (--like, by default the
# output folder's own): regenerating changes only what changed in the game.
WORD = re.compile(r"\w+")
STRING = re.compile(r'"[^"\\\n]*(?:\\.[^"\\\n]*)*"')
METHOD = re.compile(r"^    (?!UE_(?:CLASS|STRUCT)\()[^=;{}\n]*?(\w+)\((.*)\)(?: const)?;$")


WRITTEN = {}     # each file this run wrote (write_out) -> (its encoding, its text)


def write_out(path, encoding, text):
    """Writes an output file, and keeps its text for like_reference: reading back ten thousand files just written costs
    a minute where an on-access scanner looks at each first."""
    WRITTEN[os.path.abspath(path)] = (encoding, text)
    io.open(path, "w", encoding=encoding, newline="\n").write(text)


def read_tree(root):
    """{path under root, with /: its text}."""
    out = {}
    for d, _, files in os.walk(root):
        for f in files:
            p = os.path.join(d, f)
            with io.open(p, encoding="utf-8-sig") as f:
                out[os.path.relpath(p, root).replace("\\", "/")] = f.read()
    return out


def spellings(tree):
    """Each word of a tree's paths and code, lowered -> the spellings it has there. Not in string literals: an engine
    name there may be another FName with a casing of its own (an UeIchRecords' `mesh_front` is the template's
    mesh_front_GEN_VARIABLE, under a member Mesh_Front), and the engine compares it ignoring case anyway."""
    seen = {}
    for text in list(tree) + [STRING.sub('""', t) for t in tree.values()]:
        for w in set(WORD.findall(text)):
            seen.setdefault(w.lower(), set()).add(w)
    return seen


def line_key(line):
    """What a line says once Dumper-7's run is taken out of it: string literals (engine names, FName-compared) lowered,
    and a method's parameters without the `_<Function>` tail."""
    m = METHOD.match(line.rstrip("\r\n"))
    if m:
        line = line[:m.start(2)] + re.sub(r"(?<=\w)_%s\b" % m.group(1), "", m.group(2)) + line[m.end(2):]
    return STRING.sub(lambda s: s.group(0).lower(), line)


def blocks(text):
    """A header's lines split at each class or struct it defines: [(its `class X : public Y` line, or None for what
    comes before the first, [lines])]. A package header has hundreds, with the same `bool IsDead() const;` in many."""
    out = [(None, [])]
    for line in text.splitlines(True):
        if re.match(r"(?:class|struct) \w[^;]*$", line):
            out.append((line, []))
        out[-1][1].append(line)
    return out


def like_file(text, old):
    """text, in each class old has: each line old has but for line_key's differences as old has it, and the methods of
    each run of them in old's order (those old has, in the places they take in the run; a new one stays where it is)."""
    old_blocks = blocks(old)
    heads = collections.Counter(h for h, _ in old_blocks)
    old_blocks = dict((h, b) for h, b in old_blocks if heads[h] == 1)
    out = []
    for head, lines in blocks(text):
        was = old_blocks.get(head)
        if was is not None and was != lines:
            count = collections.Counter(map(line_key, was))
            by_key = dict((line_key(l), l) for l in was if count[line_key(l)] == 1)
            lines = [by_key.get(line_key(l), l) for l in lines]
            at = dict((l, i) for i, l in enumerate(was))
            i = 0
            while i < len(lines):
                j = i
                while j < len(lines) and METHOD.match(lines[j].rstrip("\r\n")):
                    j += 1
                slots = [n for n in range(i, j) if lines[n] in at]
                for n, l in zip(slots, sorted((lines[n] for n in slots), key=at.get)):
                    lines[n] = l
                i = max(j, i + 1)
        out += lines
    return "".join(out)


def like_reference(out_dir, ref):
    """Respells and reorders what the run wrote to out_dir (WRITTEN) as ref ({path: text}, read_tree of the UeApi it
    replaces) has it.
    A word takes ref's spelling everywhere, file names included, where each of the two spells it one way only: so a
    rename is a consistent one, and a word C++ or genueapi spells two ways (`Name()` and a member `name`) is left be.
    Returns how many files changed."""
    root = os.path.abspath(out_dir)
    new, encoding = {}, {}
    for p, (e, t) in WRITTEN.items():
        if p.startswith(root + os.sep):
            rel = os.path.relpath(p, root).replace("\\", "/")
            new[rel], encoding[rel] = t, e
    have, want = spellings(new), spellings(ref)
    respell = dict((next(iter(s)), next(iter(want[k]))) for k, s in have.items()
                   if len(s) == 1 and len(want.get(k, ())) == 1 and s != want[k])
    word = re.compile(r"\b(?:%s)\b" % "|".join(map(re.escape, sorted(respell, key=len, reverse=True)))) \
        if respell else None
    ref_path = dict((p.lower(), p) for p in ref)
    changed = 0
    for rel, text in new.items():
        to, done = rel, text
        if word:
            to, done = word.sub(lambda m: respell[m.group(0)], rel), word.sub(lambda m: respell[m.group(0)], text)
        old = ref.get(ref_path.get(to.lower()))
        if old is not None and old != done:
            done = like_file(done, old)
        if to == rel and done == text:
            continue
        if to != rel:
            os.makedirs(os.path.dirname(os.path.join(out_dir, to)), exist_ok=True)
            os.replace(os.path.join(out_dir, rel), os.path.join(out_dir, to))
        write_out(os.path.join(out_dir, to), encoding[rel], done)
        changed += 1
    return changed


def gap_shape(raw):
    """A left-out type with its names taken out, so that one kind of gap counts once: `TMap<class X*, struct F>`."""
    t = re.sub(r"\s+[A-Za-z_]\w*$", "", raw.strip()) if re.search(r"[\w>*&]\s+[A-Za-z_]\w*$", raw.strip()) else raw
    t = re.sub(r"\bconst\s+", "", t).replace("&", "").strip()
    t = re.sub(r"\bclass\s+(?:\w+::)*\w+", "class X", t)
    t = re.sub(r"\bstruct\s+(?:\w+::)*\w+", "struct F", t)
    t = re.sub(r"\b(?:\w+::)*E[A-Z]\w*", "E", t)
    t = re.sub(r'"\w+"', '"name"', t)
    return " ".join(t.split())


def write_gaps(path, own):
    """--gaps <file>: every member, function and struct the dump has that this UeApi leaves out, as JSON rows
    {what, owner, name, type, why, shape}, and a summary on stdout: per what and why, then the type shapes in the way,
    most first. A row's `type` is the piece AssetGen cannot take: the member's type, the function's return type or first
    such parameter."""
    def owner(o):
        p = getattr(o, "path", None)
        return (p + "." + o.ue_name) if p and getattr(o, "ue_name", None) else getattr(o, "cpp", o)
    rows = [dict(what=w, owner=owner(o), name=n, type=t, why=y, shape=gap_shape(t) if t else "")
            for w, o, n, t, y in GAPS if not str(getattr(o, "path", "")).startswith(own)]
    rows.sort(key=lambda r: (r["what"], r["owner"], r["name"]))
    io.open(path, "w", encoding="utf-8", newline="\n").write(json.dumps(rows, indent=1) + "\n")
    print("gaps: %d rows -> %s" % (len(rows), path))
    for (w, y), c in collections.Counter((r["what"], r["why"]) for r in rows).most_common():
        print("  %6d  %-14s %s" % (c, w, y))
    shapes = collections.Counter(r["shape"] for r in rows if r["shape"])
    print("  the types in the way, most first:")
    for s, c in shapes.most_common(60):
        ex = next(r for r in rows if r["shape"] == s)
        print("  %6d  %-60s e.g. %s %s::%s" % (c, s[:60], ex["what"], ex["owner"].rsplit(".", 1)[-1], ex["name"]))


if __name__ == "__main__":
    main()
