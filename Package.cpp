// Layout transcribed from UE4.27 PackageFileSummary.cpp / LinkerSave.cpp / UnrealNames.cpp, and the UE5.6 ones
// for EEngine::UE56 (DESIGN.md S40).
#include "Package.h"
#include "Script.h"

#include <algorithm>
#include <array>
#include <cerrno>
#include <cstdio>
#include <cstring>
#include <filesystem>

namespace Uasset
{
namespace
{
constexpr uint32 kPackageFileTag = 0x9E2A83C1;
constexpr int32 kLegacyFileVersion = -7;
constexpr int32 kLegacyFileVersionUE5 = -9;     // 5.6: FileVersionUE5, SavedHash, the -9 early-exit contract
constexpr uint32 kPkgFilterEditorOnly = 0x80000000;
constexpr int32 kImportEntrySize = 28;
constexpr int32 kExportEntrySize = 104;
/* Uncooked: FObjectImport grows an editor-only PackageName FName (VER_UE4_NON_OUTER_PACKAGE_IMPORT). */
constexpr int32 kUncookedImportEntrySize = 36;
/* 5.6 rows (ObjectResource.cpp): an import adds bImportOptional; an export drops its PackageGuid, adds
   bIsInheritedInstance and bGeneratePublicHash, and, in a tagged package, the script properties' start and end. */
constexpr int32 kImportEntrySizeUE5 = 32;
constexpr int32 kExportEntrySizeUE5 = 112;

/* Measured on a 4.27.2 editor-saved package. The editor refuses unversioned non-cooked content, and
   a missing custom version reads as "oldest", which silently flips serializers onto legacy branches -
   so the whole set is reproduced, not just the file version. */
constexpr int32 kUncookedFileVersionUE4 = 522;
constexpr int32 kUncookedLegacyUE3Version = 864;
struct FCustomVersionEntry
{
    uint32 Guid[4];
    int32 Version;
};
const FCustomVersionEntry kUncookedCustomVersions[] = {
    { { 0x29E575DD, 0xE0A34627, 0x9D10D276, 0x232CDCEA }, 17 },
    { { 0x375EC13C, 0x06E448FB, 0xB50084F0, 0x262A717E }, 4 },
    { { 0x601D1886, 0xAC644F84, 0xAA16D3DE, 0x0DEAC7D6 }, 47 },
    { { 0x9C54D522, 0xA8264FBE, 0x94210746, 0x61B482D0 }, 43 },
    { { 0xB0D832E4, 0x1F894F0D, 0xACCF7EB7, 0x36FD4AA2 }, 10 },
    { { 0xCFFC743F, 0x43B04480, 0x939114DF, 0x171D2073 }, 37 },
    { { 0xE4B068ED, 0xF49442E9, 0xA231DA0B, 0x2E46BB41 }, 40 },
};

/* Deprecated = CRCTable_DEPRECATED (MSB-first 0x04C11DB7, used by Strihash); Reflected = CRCTablesSB8[0] (used by StrCrc32). */
struct FCrcTables
{
    uint32 Deprecated[256]{};
    uint32 Reflected[256]{};

    FCrcTables()
    {
        for (uint32 I = 0; I < 256; ++I)
        {
            uint32 C = I << 24;
            for (int32 J = 0; J < 8; ++J) C = (C & 0x80000000u) ? ((C << 1) ^ 0x04C11DB7u) : (C << 1);
            Deprecated[I] = C;

            C = I;
            for (int32 J = 0; J < 8; ++J) C = (C & 1u) ? ((C >> 1) ^ 0xEDB88320u) : (C >> 1);
            Reflected[I] = C;
        }
    }
};
const FCrcTables& Crc()
{
    static const FCrcTables Tables;
    return Tables;
}

std::string GuidString(const uint32 (&G)[4])
{
    static const char* const Hex = "0123456789ABCDEF";
    std::string Out;
    for (uint32 V : G)
        for (int32 Shift = 28; Shift >= 0; Shift -= 4) Out.push_back(Hex[(V >> Shift) & 0xF]);
    return Out;
}

/* Positive length = ANSI, read back as Latin-1; anything non-ASCII goes out as UTF-16 with a negative length. */
void WriteFString(std::vector<uint8>& B, const std::string& S)
{
    const bool bWide = !IsAscii(S);
    const std::u16string W = bWide ? Utf8To16(S) : std::u16string();
    const int32 Len = bWide ? -int32(W.size() + 1) : int32(S.size()) + 1;
    const uint8* P = reinterpret_cast<const uint8*>(&Len);
    B.insert(B.end(), P, P + 4);
    if (!bWide)
    {
        B.insert(B.end(), S.begin(), S.end());
        B.push_back(0);
        return;
    }
    for (char16_t C : W) { B.push_back(uint8(C & 0xFF)); B.push_back(uint8(C >> 8)); }
    B.push_back(0);
    B.push_back(0);
}
}   // namespace

std::string CannotWrite(const std::string& Path)
{
    const int Errno = errno;
    std::error_code Ec;
    const std::string Full = std::filesystem::absolute(std::filesystem::u8path(Path), Ec).u8string();
    const std::string& Shown = Ec ? Path : Full;
    if (Shown.size() >= 260)        // MAX_PATH counts the terminator, so 259 characters is the longest that opens
        return "cannot write " + Shown + ": the path is " + std::to_string(Shown.size()) + " characters, past Windows' "
               "260-character limit (MAX_PATH, its terminator included); build in a shorter folder";
    return "cannot write " + Shown + ": " + std::strerror(Errno);
}

std::string Lower(const std::string& S)
{
    std::string R = S;
    for (char& C : R) if (C >= 'A' && C <= 'Z') C = char(C - 'A' + 'a');
    return R;
}

void SplitName(const std::string& S, std::string& OutBase, int32& OutNumber)
{
    OutBase = S;
    OutNumber = 0;

    const size_t Underscore = S.rfind('_');
    if (Underscore == std::string::npos || Underscore + 1 >= S.size()) return;

    const std::string Digits = S.substr(Underscore + 1);
    if (Digits.size() > 1 && Digits[0] == '0') return;       // leading zeros are part of the name
    if (Digits.size() > 10) return;                          // up to 10 digits, below MAX_int32 (UnrealNames.cpp 1938-1947)
    for (char C : Digits) if (C < '0' || C > '9') return;
    const long long Value = std::stoll(Digits);
    if (Value >= 2147483647) return;

    OutBase = S.substr(0, Underscore);
    OutNumber = int32(Value) + 1;                            // stored number is one-based
}

/* A non-ASCII string is stored (and so hashed) as WIDECHARs; the WIDECHAR Strihash takes both bytes of each. */
uint32 Strihash(const std::string& S)
{
    const bool bWide = !IsAscii(S);
    const std::u16string W = bWide ? Utf8To16(S) : std::u16string(S.begin(), S.end());
    uint32 Hash = 0;
    for (char16_t Ch : W)
    {
        const uint32 U = (Ch >= u'a' && Ch <= u'z') ? Ch - u'a' + u'A' : Ch;
        Hash = ((Hash >> 8) & 0x00FFFFFFu) ^ Crc().Deprecated[(Hash ^ U) & 0xFFu];
        if (bWide) Hash = ((Hash >> 8) & 0x00FFFFFFu) ^ Crc().Deprecated[(Hash ^ (U >> 8)) & 0xFFu];
    }
    return Hash;
}

uint32 StrCrc32(const std::string& S)
{
    uint32 C = 0xFFFFFFFFu;
    for (char16_t Ch : IsAscii(S) ? std::u16string(S.begin(), S.end()) : Utf8To16(S))
    {
        const uint32 W = Ch;   // hashes all four bytes of the widened TCHAR
        for (int32 Shift : { 0, 8, 16, 24 })
            C = (C >> 8) ^ Crc().Reflected[(C ^ ((W >> Shift) & 0xFFu)) & 0xFFu];
    }
    return C ^ 0xFFFFFFFFu;
}

/* ---- FArc ---- */

void FArc::Raw(const void* P, size_t N)
{
    const uint8* Bytes = static_cast<const uint8*>(P);
    B.insert(B.end(), Bytes, Bytes + N);
}

void FArc::Idx(FIndex V)
{
    const int32 Out = Pkg ? Pkg->Written(V).V : V.V;
    if (Pkg && Pkg->Recording && Out != 0) Pkg->Recording->push_back(Out);
    I32(Out);
}

void FArc::Str(const std::string& S) { WriteFString(B, S); }

void FArc::Name(const std::string& S, int32 Number)
{
    std::string Base;
    int32 Split = 0;
    SplitName(S, Base, Split);
    I32(Pkg->NameIndex(S));
    I32(Number ? Number : Split);
}

void FArc::Guid(const uint32 (&G)[4])
{
    for (uint32 V : G) U32(V);
}

/* 5.6 FPropertyTag (PropertyTag.cpp, PROPERTY_TAG_COMPLETE_TYPE_NAME): the type is an FPropertyTypeName, a pre-order
   list of (FName, int32 inner count) nodes, and a flags byte follows the size. The loader matches a struct or an
   enum by the name in the first parameter only (CanSerializeFromTypeName), so the package node AddPath would add
   after it is left out. ponytail: no struct guid node and no BinaryOrNative flag, which only the editor reads. An
   array of structs names its struct here too, since 5.6 has no inner tag (FArrayProperty::CanSerializeFromTypeName
   matches the inner type's parameter, else the loader skips the whole value): Tag takes it off StructArray. */
namespace
{
constexpr uint8 kTagHasArrayIndex = 0x01;
constexpr uint8 kTagBoolTrue = 0x10;

void TypeNode(FArc& Ar, const std::string& Name, int32 Inner)
{
    Ar.Name(Name);
    Ar.I32(Inner);
}
}   // namespace

void TagBool(FArc& Ar, const std::string& Name, bool Value)
{
    if (IsUE5())
    {
        Ar.Name(Name);
        TypeNode(Ar, "BoolProperty", 0);
        Ar.I32(0);                                // Size: the value is the flag
        Ar.U8(Value ? kTagBoolTrue : 0);
        return;
    }
    Ar.Name(Name);
    Ar.Name("BoolProperty");
    Ar.I32(0);                                    // Size
    Ar.I32(0);                                    // ArrayIndex
    Ar.U8(Value ? 1 : 0);                         // BoolVal
    Ar.U8(0);                                     // HasPropertyGuid
}

void StructArray(FArc& V, const std::string& Name, const std::string& StructName, int32 Count, const FArc& Elements)
{
    V.I32(Count);
    if (IsUE5())
    {
        V.ArrayStruct = StructName;
        V.Append(Elements);
        return;
    }
    V.Name(Name);
    V.Name("StructProperty");
    V.I32(int32(Elements.B.size()));
    V.I32(0);                       // ArrayIndex
    V.Name(StructName);
    for (int32 I = 0; I < 4; ++I) V.U32(0);      // StructGuid
    V.U8(0);                        // HasPropertyGuid
    V.Append(Elements);
}

/* The type a tag names is the property's GetID(), not its class: FObjectPropertyBase::GetID is ObjectProperty for
   a class or weak property too, and FSoftObjectProperty's is SoftObjectProperty for a soft class (4.27
   PropertyBaseObject.cpp, PropertySoftObjectPtr.cpp). A tag naming the class instead is skipped at load as a type
   mismatch, value and all. A container's inner types are GetID()s the same way. */
std::string TagId(const std::string& Type)
{
    if (Type == "ClassProperty" || Type == "WeakObjectProperty") return "ObjectProperty";
    if (Type == "SoftClassProperty") return "SoftObjectProperty";
    return Type;
}

void TagTree(FArc& Ar, const std::string& Name, const FTypeTree& Type,
             const std::function<void(FArc&)>& Value, int32 ArrayIndex)
{
    FArc Scratch(Ar.Owner());
    Value(Scratch);
    Ar.Name(Name);
    const std::function<void(const FTypeTree&)> Node = [&](const FTypeTree& T) {
        TypeNode(Ar, T.Name, int32(T.Kids.size()));
        for (const FTypeTree& Kid : T.Kids) Node(Kid);
    };
    Node(Type);
    Ar.I32(int32(Scratch.B.size()));
    Ar.U8(ArrayIndex ? kTagHasArrayIndex : 0);
    if (ArrayIndex) Ar.I32(ArrayIndex);
    Ar.Append(Scratch);
}

void Tag(FArc& Ar, const std::string& Name, const std::string& Type,
         const std::function<void(FArc&)>& Value, const std::string& StructName, int32 ArrayIndex)
{
    FArc Scratch(Ar.Owner());
    Value(Scratch);

    if (IsUE5())
    {
        const std::string Id = TagId(Type);
        FTypeTree Tree{ Id, {} };
        if (Type == "StructProperty" || ((Type == "ByteProperty" || Type == "EnumProperty") && !StructName.empty()
                                         && StructName != "None"))
            Tree.Kids.push_back({ StructName, {} });
        else if (Type == "ArrayProperty" || Type == "SetProperty")
        {
            Tree.Kids.push_back({ TagId(StructName), {} });
            if (StructName == "StructProperty" && !Scratch.ArrayStruct.empty())
                Tree.Kids.back().Kids.push_back({ Scratch.ArrayStruct, {} });
        }
        else if (Type == "MapProperty")
        {
            const size_t Comma = StructName.find(',');
            Tree.Kids.push_back({ TagId(StructName.substr(0, Comma)), {} });
            Tree.Kids.push_back({ TagId(StructName.substr(Comma + 1)), {} });
        }
        TagTree(Ar, Name, Tree, Value, ArrayIndex);
        return;
    }
    Ar.Name(Name);
    Ar.Name(TagId(Type));
    Ar.I32(int32(Scratch.B.size()));
    Ar.I32(ArrayIndex);                           // a static array's element: FloatCurves[2]
    if (Type == "StructProperty")
    {
        Ar.Name(StructName);
        for (int32 I = 0; I < 4; ++I) Ar.U32(0);  // StructGuid, zero for engine structs
    }
    else if (Type == "ByteProperty" || Type == "EnumProperty")
        Ar.Name(StructName.empty() ? "None" : StructName);          // EnumName
    else if (Type == "ArrayProperty" || Type == "SetProperty")
        Ar.Name(TagId(StructName));                                 // InnerType
    else if (Type == "MapProperty")
    {
        const size_t Comma = StructName.find(',');                  // "InnerType,ValueType"
        Ar.Name(TagId(StructName.substr(0, Comma)));
        Ar.Name(TagId(StructName.substr(Comma + 1)));
    }
    Ar.U8(0);                                     // HasPropertyGuid
    Ar.Append(Scratch);
}

EEngine GEngine = EEngine::UE427;

/* ---- FPackage ---- */

int32 FPackage::AddImport(const FImport& In)
{
    NameIndex(In.ClassPackage);
    NameIndex(In.ClassName);
    NameIndex(In.ObjectName);
    Imports.push_back(In);
    return int32(Imports.size()) - 1;
}

const FImport* FPackage::ImportAt(FIndex Idx) const
{
    if (Idx.V >= 0) return nullptr;
    const size_t Row = size_t(-Idx.V - 1);
    return Row < Imports.size() ? &Imports[Row] : nullptr;
}

int32 FPackage::AddExport(FExport&& In)
{
    NameIndex(In.ObjectName);
    Exports.push_back(std::move(In));
    return int32(Exports.size()) - 1;
}

/*
A package's own objects are exports, never imports of itself: the event-driven loader check()s that an import's package
is not the one being loaded (AsyncLoading.cpp 1988, 2077), and Shipping, which compiles that out, resolves such an
import back onto the export with arcs between the two. The compiler names its own class and functions the way it names
any other package's, through imports, so Save writes each import of an object this package exports as that export,
drops the import of the package itself they hang off, and closes up the rows it keeps. An import no export answers is
kept, outers and all. The rows in memory keep their numbering (WriteApi reads them after Save).
*/
/*
An import a Blueprint lowers for a value that is never written is dead weight in the table: AssetRef imports an asset the
moment a default names it, and a set's or map's delta then drops the elements the archetype already holds. A row marked
droppable is left out when no payload writes it (the pass runs each Serialize once more, counting), no export row or
dependency list names it, and no kept import hangs off it. Only marked rows can go, so nothing else changes.
*/
void FPackage::DropUnusedImports() const
{
    UnusedImports.assign(Imports.size(), false);
    if (std::none_of(Imports.begin(), Imports.end(), [](const FImport& I) { return I.bDroppable; })) return;
    std::vector<bool> Used(Imports.size(), false);
    const auto Mark = [&](int32 V) { if (V < 0 && size_t(-V - 1) < Used.size()) Used[size_t(-V - 1)] = true; };
    for (const FExport& E : Exports)
    {
        for (FIndex Ref : { E.ClassIndex, E.SuperIndex, E.TemplateIndex, E.OuterIndex }) Mark(Ref.V);
        for (const std::vector<int32>* List : { &E.SerBeforeSer, &E.CreateBeforeSer, &E.SerBeforeCreate, &E.CreateBeforeCreate })
            for (int32 V : *List) Mark(V);
    }
    CountingRefs = &Used;
    for (const FExport& E : Exports)
    {
        FArc Discard(const_cast<FPackage*>(this));
        E.Serialize(Discard);
    }
    CountingRefs = nullptr;
    /* A kept import keeps its outers; an outer may itself be droppable, so repeat until none more is kept. */
    for (bool bChanged = true; bChanged;)
    {
        bChanged = false;
        for (size_t I = 0; I < Imports.size(); ++I)
        {
            if (Imports[I].bDroppable && !Used[I]) continue;
            const int32 O = Imports[I].Outer.V;
            if (O < 0 && size_t(-O - 1) < Used.size() && !Used[size_t(-O - 1)]) { Used[size_t(-O - 1)] = true; bChanged = true; }
        }
    }
    for (size_t I = 0; I < Imports.size(); ++I) UnusedImports[I] = Imports[I].bDroppable && !Used[I];
}

void FPackage::FoldOwnImports() const
{
    constexpr int32 Kept = -1;
    std::vector<int32> Target(Imports.size(), Kept);
    /* A dropped row is written nowhere: 0 is the value no entry holds (a null index). */
    for (size_t I = 0; I < Imports.size(); ++I)
        if (I < UnusedImports.size() && UnusedImports[I]) Target[I] = 0;
    std::vector<bool> Done(Imports.size(), false);
    for (size_t I = 0; I < Imports.size(); ++I) Done[I] = Target[I] == 0;
    const std::string Own = Lower(PackageName);
    /* What import I is written as: 0 for this package, an export's FPackageIndex, or Kept. Outers come first. */
    std::function<int32(size_t)> Resolve = [&](size_t I) {
        if (Done[I]) return Target[I];
        Done[I] = true;
        const FImport& Im = Imports[I];
        if (Im.Outer.V == 0) return Target[I] = Lower(Im.ObjectName) == Own ? 0 : Kept;
        if (Im.Outer.V > 0 || size_t(-Im.Outer.V - 1) >= Imports.size()) return Target[I] = Kept;
        const int32 Outer = Resolve(size_t(-Im.Outer.V - 1));
        if (Outer == Kept) return Target[I] = Kept;
        for (size_t E = 0; E < Exports.size(); ++E)
            if (Exports[E].OuterIndex.V == Outer && Lower(Exports[E].ObjectName) == Lower(Im.ObjectName))
                return Target[I] = int32(E) + 1;
        return Target[I] = Kept;
    };
    for (size_t I = 0; I < Imports.size(); ++I) Resolve(I);
    /* A kept import keeps its outers too, so its chain still ends at a package. */
    for (size_t I = 0; I < Imports.size(); ++I)
        if (Target[I] == Kept)
            for (int32 O = Imports[I].Outer.V; O < 0 && size_t(-O - 1) < Imports.size(); O = Imports[size_t(-O - 1)].Outer.V)
                Target[size_t(-O - 1)] = Kept;
    ImportFold.assign(Imports.size(), 0);
    int32 Row = 0;
    for (size_t I = 0; I < Imports.size(); ++I) ImportFold[I] = Target[I] == Kept ? Imp(Row++).V : Target[I];
}

FIndex FPackage::Written(FIndex V) const
{
    if (RemapIndex) V = RemapIndex(V);
    if (CountingRefs && V.V < 0 && size_t(-V.V - 1) < CountingRefs->size()) (*CountingRefs)[size_t(-V.V - 1)] = true;
    if (V.V < 0 && size_t(-V.V - 1) < ImportFold.size()) V.V = ImportFold[size_t(-V.V - 1)];
    return V;
}

int32 FPackage::NameIndex(const std::string& S)
{
    // Only the base of a numbered name reaches the table.
    std::string Base;
    int32 Number = 0;
    SplitName(S, Base, Number);
    // FName("") is NAME_None in the engine, and no cooked package holds an empty name: one written here loads as a
    // name that is neither, so `== FName()` fails on it and EMM's asset manager skips the package. Every name the
    // package writes (a literal in code, a default, an array element) comes through here.
    if (Base.empty()) Base = "None";

    const std::string Key = Lower(Base);
    if (bAppendNames)
        if (auto Exact = ExactNames.find(Base); Exact != ExactNames.end()) return Exact->second;
    auto It = NameLookup.find(Key);
    if (It != NameLookup.end()) return It->second;
    if (bAppendNames)
    {
        NameLookup.emplace(Key, int32(Names.size()));
        ExactNames.emplace(Base, int32(Names.size()));
        Names.push_back(Base);
        return int32(Names.size()) - 1;
    }

    // Pass one returns 0 for everything; every FName is 8 bytes regardless, so sizes still line up.
    if (bNamesFinal) return 0;
    NameLookup.emplace(Key, 0);
    Names.push_back(Base);
    return 0;
}

void FPackage::SeedNames(const std::vector<std::string>& Existing)
{
    Names = Existing;
    NameLookup.clear();
    ExactNames.clear();
    for (int32 I = 0; I < int32(Names.size()); ++I)
    {
        NameLookup.emplace(Lower(Names[size_t(I)]), I);     // the first of a case pair
        ExactNames.emplace(Names[size_t(I)], I);
    }
    bNamesFinal = bAppendNames = true;
}

bool FPackage::Save(const std::string& OutBaseNoExt, std::string* Err) const
{
    auto Fail = [&](const char* Msg) { if (Err) *Err = Msg; return false; };

    FPackage* Self = const_cast<FPackage*>(this);
    Self->NameIndex(PackageName);

    DropUnusedImports();
    FoldOwnImports();
    struct FUnfold { std::vector<int32>& Fold; std::vector<bool>& Unused; ~FUnfold() { Fold.clear(); Unused.clear(); } } Unfold{ ImportFold, UnusedImports };
    const int32 NumImports = int32(std::count_if(ImportFold.begin(), ImportFold.end(), [](int32 V) { return V < 0; }));

    // Pass one: run every payload only to collect FNames.
    /* 5.6 writes one SerializationControlExtensions byte before every object's own tag list (Class.cpp,
       SerializeVersionedTaggedProperties, bIsUClass), and every export's payload starts with that list. */
    const bool bUE5 = IsUE5();
    for (const FExport& E : Exports)
    {
        FArc Discard(Self);
        if (bUE5) Discard.U8(0);
        E.Serialize(Discard);
    }

    /* The loader reads each name-map entry into a NAME_SIZE buffer, the NUL included (NameTypes.h 36), and stops at a
       longer one with "String is too long", misreading every later name (UnrealNames.cpp 2657-2672). */
    for (const std::string& N : Names)
    {
        const size_t Chars = std::count_if(N.begin(), N.end(), [](char C) { return (uint8(C) & 0xC0) != 0x80; });
        if (Chars >= 1024)
        {
            if (Err) *Err = "the name '" + N.substr(0, 32) + "...' is too long: " + std::to_string(Chars)
                          + " characters, where an FName holds at most 1023 (NAME_SIZE)";
            return false;
        }
    }

    // The name table is stored sorted case-insensitively; indices follow that order.
    std::sort(Self->Names.begin(), Self->Names.end(),
              [](const std::string& A, const std::string& B) { return Lower(A) < Lower(B); });
    Self->NameLookup.clear();
    for (int32 I = 0; I < int32(Names.size()); ++I) Self->NameLookup[Lower(Names[size_t(I)])] = I;
    Self->bNamesFinal = true;

    // Pass two: real bytes, and every object each payload names (Recording), for its preload dependencies below.
    std::vector<std::vector<uint8>> Payloads;
    std::vector<int64> PropsEnd;
    std::vector<std::vector<int32>> Named(Exports.size());
    Payloads.reserve(Exports.size());
    for (size_t I = 0; I < Exports.size(); ++I)
    {
        FArc Ar(Self);
        if (bUE5) Ar.U8(0);
        Self->Recording = &Named[I];
        Exports[I].Serialize(Ar);
        Self->Recording = nullptr;
        PropsEnd.push_back(Ar.PropsEnd);
        Payloads.push_back(std::move(Ar.B));
    }

    std::vector<uint8> NameTable;
    for (const std::string& S : Names)
    {
        WriteFString(NameTable, S);
        const uint16 H1 = uint16(Strihash(S) & 0xFFFF);
        const uint16 H2 = uint16(StrCrc32(S) & 0xFFFF);
        const uint8* P1 = reinterpret_cast<const uint8*>(&H1);
        const uint8* P2 = reinterpret_cast<const uint8*>(&H2);
        NameTable.insert(NameTable.end(), P1, P1 + 2);
        NameTable.insert(NameTable.end(), P2, P2 + 2);
    }

    FArc ImportTable(Self);
    for (size_t Row = 0; Row < Imports.size(); ++Row)
    {
        if (ImportFold[Row] >= 0) continue;         // written as this package's own export (FoldOwnImports)
        const FImport& I = Imports[Row];
        ImportTable.Name(I.ClassPackage);
        ImportTable.Name(I.ClassName);
        ImportTable.Idx(I.Outer);
        ImportTable.Name(I.ObjectName);
        if (bUncooked) ImportTable.Name("None");    // PackageName: only set for a package override
        if (bUE5) ImportTable.Bool(false);          // bImportOptional
    }
    const int32 ImportEntrySize = bUE5 ? kImportEntrySizeUE5 : bUncooked ? kUncookedImportEntrySize : kImportEntrySize;
    if (ImportTable.B.size() != size_t(ImportEntrySize) * size_t(NumImports))
        return Fail("import entry size drifted");

    /*
    EDL table: one flat run of FPackageIndex; each export row gives its first index plus four per-phase counts. What
    an export declares is completed here the way the cook completes it (SavePackage.cpp 3962-4140), so every export
    gets what the loader needs of it whichever writer built it:
    - serialize-before-create: its class and its archetype (3969-3972). The create step fetches both with
      bCheckSerialized, the archetype at serialize time for an export found in memory (AsyncLoading.cpp 2867, 3191).
    - create-before-create: its outer and its super (4070-4073), as BP_LiftPod's overrides list their native event.
    - serialize-before-serialize, on a class: the class and archetype of each default subobject of its CDO
      (UBlueprintGeneratedClass::GetPreloadDependencies, BlueprintGeneratedClass.cpp 1437-1446). The CDO the class makes
      while it is serialized (Class.cpp 4632-4634) builds each from that archetype as it stands.
    - create-before-serialize: every object its payload names, the DependsMap (4043-4068), bar a class's own CDO, which
      the class makes itself. The linker resolves each index as whatever is created by then, with no load and no check
      (AsyncLoading.cpp 3188; LinkerLoad.cpp 5397-5421): one not created yet reads back null.
    An entry another list already orders is left out (4104-4117), and so is anything in /Script/CoreUObject, which is
    compiled in and never waited on (3899, 3947). Every entry is the index as Idx writes it (Written), so an import
    folded onto an export is that export; the folded package itself is no dependency (check(!Dep.IsNull()),
    AsyncLoading.cpp 2459-2499), and an entry a list already has is dropped.
    */
    std::vector<bool> CoreImport(size_t(NumImports), false);   // by written import row: under /Script/CoreUObject
    for (size_t Row = 0; Row < Imports.size(); ++Row)
    {
        if (ImportFold[Row] >= 0) continue;
        const FImport* I = &Imports[Row];
        while (I && I->Outer.V < 0) I = ImportAt(I->Outer);
        if (I && I->Outer.V == 0 && I->ObjectName == "/Script/CoreUObject") CoreImport[size_t(-ImportFold[Row] - 1)] = true;
    }
    auto InCoreUObject = [&](int32 V) { return V < 0 && size_t(-V - 1) < CoreImport.size() && CoreImport[size_t(-V - 1)]; };
    auto Listed = [](const std::vector<int32>& List, int32 V) { return std::find(List.begin(), List.end(), V) != List.end(); };
    auto Put = [&](std::vector<int32>& Into, int32 V) {         // V as written
        if (V != 0 && !InCoreUObject(V) && !Listed(Into, V)) Into.push_back(V);
    };
    auto Add = [&](std::vector<int32>& Into, FIndex Ref) { Put(Into, Written(Ref).V); };
    std::vector<std::array<std::vector<int32>, 4>> Deps(Exports.size());   // serBeforeSer, createBeforeSer, serBeforeCreate, createBeforeCreate
    for (size_t I = 0; I < Exports.size(); ++I)
    {
        const FExport& E = Exports[I];
        const std::vector<int32>* const Declared[4] = { &E.SerBeforeSer, &E.CreateBeforeSer, &E.SerBeforeCreate, &E.CreateBeforeCreate };
        for (size_t Phase = 0; Phase < 4; ++Phase)
            for (int32 V : *Declared[Phase])
            {
                const int32 To = Written(FIndex{ V }).V;
                if (To != 0 && !Listed(Deps[I][Phase], To)) Deps[I][Phase].push_back(To);
            }

        // An export that declares nothing gets CreateBeforeCreate on the objects its own row references.
        if (E.SerBeforeSer.empty() && E.CreateBeforeSer.empty()
            && E.SerBeforeCreate.empty() && E.CreateBeforeCreate.empty())
        {
            for (FIndex Ref : { E.ClassIndex, E.SuperIndex, E.TemplateIndex, E.OuterIndex })
            {
                const int32 To = Written(Ref).V;
                if (To != 0 && !Listed(Deps[I][3], To)) Deps[I][3].push_back(To);
            }
        }
        else
        {
            for (FIndex Ref : { E.ClassIndex, E.TemplateIndex }) Add(Deps[I][2], Ref);
            for (FIndex Ref : { E.OuterIndex, E.SuperIndex }) Add(Deps[I][3], Ref);
        }
    }
    for (size_t I = 0; I < Exports.size(); ++I)
    {
        const FExport& E = Exports[I];
        const int32 Cdo = Written(E.OuterIndex).V;
        if (!(E.ObjectFlags & RF_DefaultSubObject) || Cdo <= 0 || !(Exports[size_t(Cdo - 1)].ObjectFlags & RF_ClassDefaultObject)) continue;
        const int32 Class = Written(Exports[size_t(Cdo - 1)].ClassIndex).V;
        if (Class > 0) for (FIndex Ref : { E.ClassIndex, E.TemplateIndex }) Add(Deps[size_t(Class - 1)][0], Ref);
    }
    for (size_t I = 0; I < Exports.size(); ++I)
    {
        std::vector<int32>& SerBeforeSer = Deps[I][0];
        std::vector<int32>& CreateBeforeSer = Deps[I][1];
        std::vector<int32>& SerBeforeCreate = Deps[I][2];
        std::vector<int32>& CreateBeforeCreate = Deps[I][3];
        for (int32 V : Named[I])
        {
            const bool bOwnCdo = V > 0 && (Exports[size_t(V - 1)].ObjectFlags & RF_ClassDefaultObject)
                                 && Written(Exports[size_t(V - 1)].ClassIndex).V == int32(I) + 1;
            if (V != int32(I) + 1 && !bOwnCdo) Put(CreateBeforeSer, V);
        }
        auto Drop = [&](std::vector<int32>& List, auto Redundant) {
            List.erase(std::remove_if(List.begin(), List.end(), [&](int32 V) { return InCoreUObject(V) || Redundant(V); }), List.end());
        };
        Drop(SerBeforeSer, [&](int32 V) { return Listed(SerBeforeCreate, V); });
        Drop(CreateBeforeSer, [&](int32 V) { return Listed(SerBeforeCreate, V) || Listed(SerBeforeSer, V) || Listed(CreateBeforeCreate, V); });
        Drop(SerBeforeCreate, [](int32) { return false; });
        Drop(CreateBeforeCreate, [](int32) { return false; });
    }

    FArc PreloadDeps(Self);
    std::vector<int32> FirstDep(Exports.size(), -1);
    for (size_t I = 0; I < Exports.size(); ++I)
    {
        size_t Count = 0;
        for (const std::vector<int32>& List : Deps[I]) Count += List.size();
        FirstDep[I] = Count ? int32(PreloadDeps.B.size() / 4) : -1;
        for (const std::vector<int32>& List : Deps[I])
            for (int32 V : List) PreloadDeps.I32(V);
    }
    if (bUncooked)
    {
        // The editor writes no EDL table; the count is -1, not 0, and every export row says -1 too.
        PreloadDeps.B.clear();
        for (size_t I = 0; I < Exports.size(); ++I) { FirstDep[I] = -1; for (std::vector<int32>& List : Deps[I]) List.clear(); }
    }
    const int32 PreloadCount = bUncooked ? -1 : int32(PreloadDeps.B.size() / 4);

    // The summary is written once with zero offsets to measure itself, then again for real.
    struct FOffsets
    {
        int32 TotalHeaderSize = 0, NameOff = 0, ExportOff = 0, ImportOff = 0;
        int32 DependsOff = 0, AssetRegistryOff = 0, PreloadOff = 0;
        int64 BulkDataStart = 0;
    } Off;

    /* 5.6's cooked summary (PackageFileSummary.cpp), every version field zero as RC's own packages have them. */
    auto WriteSummaryUE5 = [&](const FOffsets& O) {
        FArc S(Self);
        S.U32(kPackageFileTag);
        S.I32(kLegacyFileVersionUE5);
        S.I32(0);                                   // LegacyUE3Version
        S.I32(0);                                   // FileVersionUE4
        S.I32(0);                                   // FileVersionUE5
        S.I32(0);                                   // FileVersionLicenseeUE4
        for (int32 I = 0; I < 5; ++I) S.U32(I < 4 ? PkgGuid[I] : 0);   // SavedHash (FIoHash, 20 bytes): the guid, padded
        S.I32(O.TotalHeaderSize);
        S.I32(0);                                   // CustomVersion count
        S.Str(PackageName);                         // PackageName (FolderName in 4.27)
        S.U32(kPkgFilterEditorOnly | 0x200);        // PKG_Cooked too, as RC's packages carry it
        S.I32(int32(Names.size()));
        S.I32(O.NameOff);
        S.I32(0); S.I32(O.ImportOff);               // SoftObjectPaths: none, offset at the imports as RC's are
        S.I32(0); S.I32(0);                         // GatherableTextData count/offset
        S.I32(int32(Exports.size()));
        S.I32(O.ExportOff);
        S.I32(NumImports);
        S.I32(O.ImportOff);
        S.I32(0); S.I32(O.DependsOff);              // CellExports
        S.I32(0); S.I32(O.DependsOff);              // CellImports
        S.I32(0);                                   // MetaDataOffset
        S.I32(O.DependsOff);
        S.I32(0); S.I32(0);                         // SoftPackageReferences count/offset
        S.I32(0);                                   // SearchableNamesOffset
        S.I32(0);                                   // ThumbnailTableOffset
        S.I32(1);                                   // Generations count
        S.I32(int32(Exports.size()));
        S.I32(int32(Names.size()));
        for (int32 I = 0; I < 2; ++I) { S.U16(0); S.U16(0); S.U16(0); S.U32(0); S.I32(0); }   // the two engine versions
        S.U32(0);                                   // CompressionFlags
        S.I32(0);                                   // CompressedChunks
        S.U32(PackageSource);
        S.I32(0);                                   // AdditionalPackagesToCook
        S.I32(O.AssetRegistryOff);
        S.I64(O.BulkDataStart);
        S.I32(0);                                   // WorldTileInfoDataOffset
        S.I32(0);                                   // ChunkIDs
        S.I32(PreloadCount);
        S.I32(O.PreloadOff);
        S.I32(int32(Names.size()));                 // NamesReferencedFromExportDataCount
        S.I64(-1);                                  // PayloadTocOffset
        S.I32(-1);                                  // DataResourceOffset
        return S.B;
    };
    auto WriteSummary = [&](const FOffsets& O) {
        if (bUE5) return WriteSummaryUE5(O);
        FArc S(Self);
        S.U32(kPackageFileTag);
        S.I32(kLegacyFileVersion);
        S.I32(bUncooked ? kUncookedLegacyUE3Version : 0);
        S.I32(bUncooked ? kUncookedFileVersionUE4 : 0);
        S.I32(0);                                   // FileVersionLicenseeUE4
        if (bUncooked)
        {
            S.I32(int32(sizeof(kUncookedCustomVersions) / sizeof(kUncookedCustomVersions[0])));
            for (const FCustomVersionEntry& V : kUncookedCustomVersions) { S.Guid(V.Guid); S.I32(V.Version); }
        }
        else
            S.I32(0);                               // CustomVersion count
        S.I32(O.TotalHeaderSize);
        S.Str("None");                              // FolderName
        S.U32(bUncooked ? 0 : kPkgFilterEditorOnly);
        S.I32(int32(Names.size()));
        S.I32(O.NameOff);
        if (bUncooked) S.Str(GuidString(PkgGuid));       // editor-only, dropped by PKG_FilterEditorOnly
        S.I32(0); S.I32(0);                         // GatherableTextData count/offset
        S.I32(int32(Exports.size()));
        S.I32(O.ExportOff);
        S.I32(NumImports);
        S.I32(O.ImportOff);
        S.I32(O.DependsOff);
        S.I32(0); S.I32(0);                         // SoftPackageReferences count/offset
        S.I32(0);                                   // SearchableNamesOffset
        S.I32(0);                                   // ThumbnailTableOffset
        S.Guid(PkgGuid);
        if (bUncooked) S.Guid(PkgGuid);             // PersistentGuid, editor-only
        S.I32(1);                                   // Generations count
        S.I32(int32(Exports.size()));
        S.I32(int32(Names.size()));
        for (int32 I = 0; I < 2; ++I)               // SavedByEngineVersion, CompatibleWithEngineVersion
        {
            // A cooked package is unversioned throughout; the editor reads these and warns when a
            // package claims a newer engine than its own, so an uncooked one names 4.27.
            if (bUncooked)
            {
                S.U16(4); S.U16(27); S.U16(I == 0 ? 2 : 0);
                S.U32(I == 0 ? 18319896u : 17155196u);
                S.Str("++UE4+Release-4.27");
            }
            else { S.U16(0); S.U16(0); S.U16(0); S.U32(0); S.I32(0); }
        }
        S.U32(0);                                   // CompressionFlags
        S.I32(0);                                   // CompressedChunks
        S.U32(PackageSource);
        S.I32(0);                                   // AdditionalPackagesToCook
        S.I32(O.AssetRegistryOff);
        S.I64(O.BulkDataStart);
        S.I32(0);                                   // WorldTileInfoDataOffset
        S.I32(0);                                   // ChunkIDs
        S.I32(PreloadCount);
        S.I32(O.PreloadOff);
        return S.B;
    };

    /*
    Uncooked AssetRegistryData: an int64 pointing past the rows, then one row per object, then the
    per-import "used in game" bit arrays the offset names. This is what the content browser reads
    without loading the package, so an uncooked asset with an empty block shows up as nothing.
    */
    std::vector<uint8> RegistryRows;
    std::vector<uint8> DepBlock;
    if (bUncooked)
    {
        auto I32Into = [](std::vector<uint8>& B, int32 V) {
            const uint8* P = reinterpret_cast<const uint8*>(&V);
            B.insert(B.end(), P, P + 4);
        };
        I32Into(RegistryRows, int32(RegistryObjects.size()));
        for (const FRegistryObject& Row : RegistryObjects)
        {
            WriteFString(RegistryRows, Row.ObjectPath);
            WriteFString(RegistryRows, Row.ClassName);
            I32Into(RegistryRows, int32(Row.Tags.size()));
            for (const auto& Tag : Row.Tags)
            {
                WriteFString(RegistryRows, Tag.first);
                WriteFString(RegistryRows, Tag.second);
            }
        }
        // TBitArray: bit count, then one uint32 per 32 bits. Every import counts as used in game.
        I32Into(DepBlock, NumImports);
        for (size_t Word = 0; Word * 32 < size_t(NumImports); ++Word)
        {
            const size_t Bits = size_t(NumImports) - Word * 32;
            I32Into(DepBlock, Bits >= 32 ? int32(0xFFFFFFFF) : int32((1u << Bits) - 1));
        }
        I32Into(DepBlock, 0);                       // SoftPackageUsedInGame: no soft references
    }

    const int32 ExportEntrySize = bUE5 ? kExportEntrySizeUE5 : kExportEntrySize;
    const int32 SummarySize = int32(WriteSummary(Off).size());
    Off.NameOff = SummarySize;
    Off.ImportOff = Off.NameOff + int32(NameTable.size());
    Off.ExportOff = Off.ImportOff + int32(ImportTable.B.size());
    Off.DependsOff = Off.ExportOff + ExportEntrySize * int32(Exports.size());
    Off.AssetRegistryOff = Off.DependsOff + 4 * int32(Exports.size());
    Off.PreloadOff = Off.AssetRegistryOff
                   + (bUncooked ? 8 + int32(RegistryRows.size()) + int32(DepBlock.size()) : 4);
    Off.TotalHeaderSize = Off.PreloadOff + int32(PreloadDeps.B.size());

    int64 PayloadCursor = Off.TotalHeaderSize;
    for (const std::vector<uint8>& P : Payloads) PayloadCursor += int64(P.size());
    Off.BulkDataStart = PayloadCursor;

    FArc ExportTable(Self);
    for (size_t I = 0; I < Exports.size(); ++I)
    {
        const FExport& E = Exports[I];
        int64 SerialOffset = Off.TotalHeaderSize;
        for (size_t J = 0; J < I; ++J) SerialOffset += int64(Payloads[J].size());

        ExportTable.Idx(E.ClassIndex);
        ExportTable.Idx(E.SuperIndex);
        ExportTable.Idx(E.TemplateIndex);
        ExportTable.Idx(E.OuterIndex);
        ExportTable.Name(E.ObjectName);
        ExportTable.U32(E.ObjectFlags);
        ExportTable.I64(int64(Payloads[I].size()));
        ExportTable.I64(SerialOffset);
        ExportTable.Bool(false);                    // bForcedExport
        ExportTable.Bool(false);                    // bNotForClient
        ExportTable.Bool(false);                    // bNotForServer
        if (bUE5) ExportTable.Bool(false);          // bIsInheritedInstance
        else for (int32 J = 0; J < 4; ++J) ExportTable.U32(0);   // PackageGuid
        ExportTable.U32(0);                         // PackageFlags
        ExportTable.Bool(false);                    // bNotAlwaysLoadedForEditorGame
        ExportTable.Bool(E.bIsAsset);
        if (bUE5) ExportTable.Bool(false);          // bGeneratePublicHash
        ExportTable.I32(FirstDep[I]);
        for (const std::vector<int32>& List : Deps[I]) ExportTable.I32(int32(List.size()));
        if (bUE5)
        {
            /* Relative to the payload: the tags start at 0 (MarkScriptSerializationStart runs before the control
               byte) and end past their None. A non-shipping loader check()s both (LinkerLoad.cpp 6434, 6463). */
            ExportTable.I64(0);
            ExportTable.I64(PropsEnd[I] < 0 ? 0 : PropsEnd[I]);
        }
    }
    if (ExportTable.B.size() != size_t(ExportEntrySize) * Exports.size())
        return Fail("export entry size drifted");

    std::vector<uint8> Header = WriteSummary(Off);
    Header.insert(Header.end(), NameTable.begin(), NameTable.end());
    Header.insert(Header.end(), ImportTable.B.begin(), ImportTable.B.end());
    Header.insert(Header.end(), ExportTable.B.begin(), ExportTable.B.end());
    for (size_t I = 0; I < Exports.size(); ++I) { const int32 Z = 0; Header.insert(Header.end(), (const uint8*)&Z, (const uint8*)&Z + 4); }
    if (bUncooked)
    {
        const int64 DependencyDataOffset = int64(Off.AssetRegistryOff) + 8 + int64(RegistryRows.size());
        Header.insert(Header.end(), (const uint8*)&DependencyDataOffset, (const uint8*)&DependencyDataOffset + 8);
        Header.insert(Header.end(), RegistryRows.begin(), RegistryRows.end());
        Header.insert(Header.end(), DepBlock.begin(), DepBlock.end());
    }
    else
    { const int32 Z = 0; Header.insert(Header.end(), (const uint8*)&Z, (const uint8*)&Z + 4); }   // AssetRegistry: no tags
    Header.insert(Header.end(), PreloadDeps.B.begin(), PreloadDeps.B.end());
    if (int32(Header.size()) != Off.TotalHeaderSize) return Fail("header size mismatch");

    std::vector<uint8> Exp;
    for (const std::vector<uint8>& P : Payloads) Exp.insert(Exp.end(), P.begin(), P.end());
    const uint32 Tail = kPackageFileTag;            // .uexp ends with the package tag
    Exp.insert(Exp.end(), (const uint8*)&Tail, (const uint8*)&Tail + 4);

    auto Dump = [&](const std::string& Path, const std::vector<uint8>& Bytes) {
        FILE* F = fopen(Path.c_str(), "wb");
        const bool bOk = F && fwrite(Bytes.data(), 1, Bytes.size(), F) == Bytes.size();
        if (F) fclose(F);
        if (!bOk && Err) *Err = CannotWrite(Path);
        return bOk;
    };
    if (bUncooked)
    {
        Header.insert(Header.end(), Exp.begin(), Exp.end());
        remove((OutBaseNoExt + ".uexp").c_str());   // a stale cooked pair next to it would shadow this
        return Dump(OutBaseNoExt + ".uasset", Header);
    }
    return Dump(OutBaseNoExt + ".uasset", Header) && Dump(OutBaseNoExt + ".uexp", Exp);
}

}   // namespace Uasset
