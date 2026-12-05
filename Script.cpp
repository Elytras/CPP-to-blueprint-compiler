#include "Script.h"

#include <algorithm>
#include <map>

#include <cstring>

namespace Uasset
{
namespace
{
constexpr int32 kDiskObjectRef = 4;
constexpr int32 kMemObjectRef = 8;
constexpr int32 kFNameSize = 12;    // sizeof(FScriptName): the in-memory bytecode form of a name (8 on disk)
}   // namespace

/* ---- properties ---- */

/* A Blueprint real: a double under UE5's large world coordinates (S40), as the editor makes every float variable. */
FPropertyDef FloatParam(const std::string& Name, uint64 ExtraFlags)
{
    return FPropertyDef{ IsUE5() ? "DoubleProperty" : "FloatProperty", Name, RF_Public, 1, IsUE5() ? 8 : 4,
                         CPF_Parm | CPF_BlueprintVisible | CPF_BlueprintReadOnly | ExtraFlags, Null() };
}

FPropertyDef SingleParam(const std::string& Name, uint64 ExtraFlags)
{
    return FPropertyDef{ "FloatProperty", Name, RF_Public, 1, 4,
                         CPF_Parm | CPF_BlueprintVisible | CPF_BlueprintReadOnly | ExtraFlags, Null() };
}

FPropertyDef IntParam(const std::string& Name, uint64 ExtraFlags)
{
    return FPropertyDef{ "IntProperty", Name, RF_Public, 1, 4,
                         CPF_Parm | CPF_BlueprintVisible | CPF_BlueprintReadOnly | ExtraFlags, Null() };
}

FPropertyDef Int64Param(const std::string& Name, uint64 ExtraFlags)
{
    return FPropertyDef{ "Int64Property", Name, RF_Public, 1, 8,
                         CPF_Parm | CPF_BlueprintVisible | CPF_BlueprintReadOnly | ExtraFlags, Null() };
}

FPropertyDef StringParam(const std::string& Name, uint64 ExtraFlags)
{
    // ElementSize 16 = the TArray<TCHAR> header, not any string's length.
    return FPropertyDef{ "StrProperty", Name, RF_Public, 1, 16,
                         CPF_Parm | CPF_BlueprintVisible | CPF_BlueprintReadOnly | ExtraFlags, Null() };
}

FPropertyDef NameParam(const std::string& Name, uint64 ExtraFlags)
{
    return FPropertyDef{ "NameProperty", Name, RF_Public, 1, 8,
                         CPF_Parm | CPF_BlueprintVisible | CPF_BlueprintReadOnly | ExtraFlags, Null() };
}

FPropertyDef TextParam(const std::string& Name, uint64 ExtraFlags)
{
    return FPropertyDef{ "TextProperty", Name, RF_Public, 1, 24,
                         CPF_Parm | CPF_BlueprintVisible | CPF_BlueprintReadOnly | ExtraFlags, Null() };
}

FPropertyDef BoolParam(const std::string& Name, uint64 ExtraFlags)
{
    return FPropertyDef{ "BoolProperty", Name, RF_Public, 1, 1,
                         CPF_Parm | CPF_BlueprintVisible | CPF_BlueprintReadOnly | ExtraFlags, Null() };
}

FPropertyDef ByteParam(const std::string& Name, uint64 ExtraFlags)
{
    return FPropertyDef{ "ByteProperty", Name, RF_Public, 1, 1,
                         CPF_Parm | CPF_BlueprintVisible | CPF_BlueprintReadOnly | ExtraFlags, Null() };
}

FPropertyDef ObjectParam(const std::string& Name, FIndex Class, uint64 ExtraFlags)
{
    return FPropertyDef{ "ObjectProperty", Name, RF_Public, 1, 8,
                         CPF_Parm | CPF_BlueprintVisible | CPF_BlueprintReadOnly | ExtraFlags, Class };
}

void ForEachValue(FDefaultValue& D, const std::function<void(FDefaultValue&)>& Fn)
{
    Fn(D);
    for (FDefaultValue& I : D.Items) ForEachValue(I, Fn);
    for (FDefaultValue& I : D.Removed) ForEachValue(I, Fn);
    if (D.Members) for (FPropertyDef& M : *D.Members) ForEachValue(M.Default, Fn);
}

void ForEachRef(std::vector<FPropertyDef>& Tags, const std::function<void(FDefaultValue&)>& Fn)
{
    for (FPropertyDef& T : Tags)
    {
        ForEachValue(T.Default, Fn);
        if (T.Members) ForEachRef(*T.Members, Fn);
    }
}

/* Container elements carry no parm flags of their own; the element property is named like its container. */
FPropertyDef Element(const FPropertyDef& In)
{
    FPropertyDef E = In;
    E.PropertyFlags &= ~uint64(CPF_Parm | CPF_OutParm | CPF_ReferenceParm | CPF_BlueprintVisible
                               | CPF_BlueprintReadOnly | CPF_Edit | CPF_DisableEditOnInstance);
    return E;
}

FPropertyDef ArrayParam(const std::string& Name, const FPropertyDef& Inner, uint64 ExtraFlags)
{
    FPropertyDef P{ "ArrayProperty", Name, RF_Public, 1, 16,
                    CPF_Parm | CPF_BlueprintVisible | CPF_BlueprintReadOnly | ExtraFlags, FIndex(), Inner.Type };
    P.Inner = std::make_shared<FPropertyDef>(Element(Inner));
    return P;
}

FPropertyDef SetParam(const std::string& Name, const FPropertyDef& Elem, uint64 ExtraFlags)
{
    FPropertyDef P{ "SetProperty", Name, RF_Public, 1, 80,
                    CPF_Parm | CPF_BlueprintVisible | CPF_BlueprintReadOnly | ExtraFlags, FIndex(), Elem.Type };
    P.Inner = std::make_shared<FPropertyDef>(Element(Elem));
    return P;
}

FPropertyDef MapParam(const std::string& Name, const FPropertyDef& Key, const FPropertyDef& Value, uint64 ExtraFlags)
{
    FPropertyDef P{ "MapProperty", Name, RF_Public, 1, 80,
                    CPF_Parm | CPF_BlueprintVisible | CPF_BlueprintReadOnly | ExtraFlags, FIndex(), Key.Type + "," + Value.Type };
    P.Inner = std::make_shared<FPropertyDef>(Element(Key));
    P.Value = std::make_shared<FPropertyDef>(Element(Value));
    return P;
}

FPropertyDef ClassParam(const std::string& Name, FIndex UClassImp, FIndex MetaClass, uint64 ExtraFlags)
{
    // Storage is a UClass* (8b). Extra = PropertyClass (always UClass); Extra2 = MetaClass filter.
    return FPropertyDef{ "ClassProperty", Name, RF_Public, 1, 8,
                         CPF_Parm | CPF_BlueprintVisible | CPF_BlueprintReadOnly | ExtraFlags,
                         UClassImp, "", MetaClass };
}

/* TSoftObjectPtr: FWeakObjectPtr + TagAtLastTest + FSoftObjectPath (FName + FString) = 40 bytes. */
FPropertyDef SoftObjectParam(const std::string& Name, FIndex Class, uint64 ExtraFlags)
{
    return FPropertyDef{ "SoftObjectProperty", Name, RF_Public, 1, 40,
                         CPF_Parm | CPF_BlueprintVisible | CPF_BlueprintReadOnly | ExtraFlags, Class };
}

FPropertyDef SoftClassParam(const std::string& Name, FIndex ClassClass, FIndex MetaClass, uint64 ExtraFlags)
{
    FPropertyDef P{ "SoftClassProperty", Name, RF_Public, 1, 40,
                    CPF_Parm | CPF_BlueprintVisible | CPF_BlueprintReadOnly | ExtraFlags, ClassClass };
    P.Extra2 = MetaClass;
    return P;
}

FPropertyDef StructParam(const std::string& Name, FIndex Struct, const std::string& StructName,
                         int32 Size, uint64 ExtraFlags)
{
    return FPropertyDef{ "StructProperty", Name, RF_Public, 1, Size,
                         CPF_Parm | CPF_BlueprintVisible | CPF_BlueprintReadOnly | ExtraFlags, Struct, StructName };
}

/* Measured on DRG (BP_PassedOut, ENE_Flea): 16 bytes, the interface class as the tail. */
FPropertyDef InterfaceParam(const std::string& Name, FIndex InterfaceClass, uint64 ExtraFlags)
{
    return FPropertyDef{ "InterfaceProperty", Name, RF_Public, 1, 16,
                         CPF_Parm | CPF_BlueprintVisible | CPF_BlueprintReadOnly | ExtraFlags, InterfaceClass };
}

/* Measured on MOD_Proxy_SpawnEnemy: 16 bytes, flags Edit | BlueprintVisible | DisableEditOnInstance |
   BlueprintAssignable | BlueprintCallable, the signature function as the tail. */
FPropertyDef DispatcherParam(const std::string& Name, FIndex Signature, uint64 ExtraFlags)
{
    return FPropertyDef{ "MulticastInlineDelegateProperty", Name, RF_Public, 1, 16,
                         CPF_Edit | CPF_BlueprintVisible | CPF_DisableEditOnInstance | CPF_BlueprintAssignable
                         | CPF_BlueprintCallable | ExtraFlags, Signature };
}

/* FScriptDelegate: the bound object's FWeakObjectPtr and the function's FName, 16 bytes, the signature as the tail. */
FPropertyDef DelegateParam(const std::string& Name, FIndex Signature, uint64 ExtraFlags)
{
    return FPropertyDef{ "DelegateProperty", Name, RF_Public, 1, 16,
                         CPF_Parm | CPF_BlueprintVisible | CPF_BlueprintReadOnly | ExtraFlags, Signature };
}

bool IsAscii(const std::string& Utf8)
{
    return std::all_of(Utf8.begin(), Utf8.end(), [](char C) { return uint8(C) < 0x80; });
}

std::u16string Utf8To16(const std::string& Utf8)
{
    std::u16string W;
    for (size_t I = 0; I < Utf8.size();)
    {
        const uint8 C = uint8(Utf8[I]);
        const int32 Extra = C >= 0xF0 ? 3 : C >= 0xE0 ? 2 : C >= 0xC0 ? 1 : 0;
        uint32 Cp = Extra == 0 ? C : C & (0x3F >> Extra);
        for (int32 J = 1; J <= Extra && I + J < Utf8.size(); ++J) Cp = (Cp << 6) | (uint8(Utf8[I + J]) & 0x3F);
        I += size_t(Extra) + 1;
        if (Cp >= 0x10000)
        {
            Cp -= 0x10000;
            W.push_back(char16_t(0xD800 + (Cp >> 10)));
            W.push_back(char16_t(0xDC00 + (Cp & 0x3FF)));
        }
        else W.push_back(char16_t(Cp));
    }
    return W;
}

namespace
{
/* FString's operator<<: empty is length 0, ANSI a positive length, UTF-16 a negative one (both count the null). */
void WriteFStringValue(FArc& Ar, const std::string& Utf8)
{
    if (Utf8.empty()) { Ar.I32(0); return; }
    if (IsAscii(Utf8)) { Ar.Str(Utf8); return; }
    const std::u16string W = Utf8To16(Utf8);
    Ar.I32(-int32(W.size() + 1));
    Ar.Raw(W.data(), W.size() * 2);
    Ar.U16(0);
}
}   // namespace

void DefaultRefs(const FDefaultValue& D, std::vector<int32>& Out)
{
    if (D.K == FDefaultValue::Obj && D.Object.V != 0 && std::find(Out.begin(), Out.end(), D.Object.V) == Out.end())
        Out.push_back(D.Object.V);
    for (const FDefaultValue& Item : D.Items) DefaultRefs(Item, Out);
    if (D.Members) for (const FPropertyDef& M : *D.Members) DefaultRefs(M.Default, Out);
}

/* UStruct::GetPreloadDependencies asks each property for these (Class.cpp 732-735): a struct property's struct, a byte
   or enum property's enum, and through an array, set or map its element properties - not an enum property's
   underlying one (PropertyStruct.cpp 183-187, PropertyByte.cpp 33-37, EnumProperty.cpp 366-371, PropertyArray.cpp
   41-48, PropertySet.cpp 248-255, PropertyMap.cpp 289-300). The owner links them while it is serialized: a struct's
   PropertiesSize becomes the property's ElementSize (PropertyStruct.cpp 91-103), an enum's names are read. */
void TypeRefs(const FPropertyDef& P, std::vector<int32>& Out)
{
    if ((P.Type == "StructProperty" || P.Type == "ByteProperty" || P.Type == "EnumProperty") && P.Extra.V != 0
        && std::find(Out.begin(), Out.end(), P.Extra.V) == Out.end())
        Out.push_back(P.Extra.V);
    if (P.Type == "ArrayProperty" || P.Type == "SetProperty" || P.Type == "MapProperty")
        for (const std::shared_ptr<FPropertyDef>& Element : { P.Inner, P.Value })
            if (Element) TypeRefs(*Element, Out);
}

namespace
{
/* D as P's value, without a tag: a tag's payload, or one array element. */
void WriteValue(FArc& V, const FPropertyDef& P, const FDefaultValue& D);
void WriteDefaultTagInner(FArc& Ar, const FPropertyDef& P);

/* An FSoftObjectPath, `/Game/A/B.B:Sub` or `None`: 4.27 writes the path's FName, then the SubPathString (empty here). */
void WriteSoftPath(FArc& V, const std::string& Path)
{
    if (!IsUE5()) { V.Name(Path); V.I32(0); return; }
    /* 5.6 (FSOFTOBJECTPATH_REMOVE_ASSET_PATH_FNAMES): an FTopLevelAssetPath, the package and the asset as two
       FNames, then the SubPathString: `/Game/A/B.B:Sub` is `/Game/A/B`, `B`, `Sub`; a path with no `.` names
       the asset by its package's last segment; none is `None`, `None`, empty. */
    const size_t Colon = Path.find(':');
    const std::string Top = Path.substr(0, Colon);
    size_t Dot = Top.find('.');
    const bool bPath = Path != "None";
    const std::string Package = !bPath ? Path : Top.substr(0, Dot);
    const std::string Asset = !bPath ? Path : Dot != std::string::npos ? Top.substr(Dot + 1) : Top.substr(Top.rfind('/') + 1);
    V.Name(Package);
    V.Name(Asset);
    WriteFStringValue(V, Colon == std::string::npos ? std::string() : Path.substr(Colon + 1));
}

/* A struct the engine serializes in a form of its own (WithSerializer), not as tags, whose form AssetGen knows; false for
   any other. FGameplayTagContainer::Serialize writes its tags, each tag its FName; FNiagaraTypeDefinitionHandle the
   definition it names, as tags; FNiagaraVariableBase its Name, then its handle, and FNiagaraVariable its VarData after
   that, FNiagaraVariableWithOffset its Offset (each measured on EEE's cooked cloud stores); FSoftObjectPath and
   FSoftClassPath their AssetPathName and SubPathString. A member the value does not
   give is its zero. */
bool WriteNativeForm(FArc& V, const FPropertyDef& P, const FDefaultValue& D)
{
    const std::string& S = P.StructName;
    if (S != "GameplayTagContainer" && S != "NiagaraTypeDefinitionHandle" && S != "NiagaraVariableBase"
        && S != "NiagaraVariable" && S != "NiagaraVariableWithOffset" && S != "SoftObjectPath" && S != "SoftClassPath"
        && S != "PerPlatformFloat" && S != "PerPlatformInt" && S != "PerPlatformBool" && S != "MovieSceneFrameRange"
        && S != "MovieSceneFloatChannel" && S != "SkeletalMeshSamplingLODBuiltData" && S != "NiagaraDataInterfaceGPUParamInfo")
        return false;
    const auto& Members = D.Members ? D.Members : P.Members;
    auto Member = [&](const char* Name) -> const FPropertyDef* {
        if (D.K == FDefaultValue::Struct && Members)
            for (const FPropertyDef& M : *Members) if (M.Name == Name) return &M;
        return nullptr;
    };
    if (S == "SoftObjectPath" || S == "SoftClassPath")
    {
        /* AssetPathName, then SubPathString (FSoftObjectPath::Serialize); a member the value does not give is empty. */
        const FPropertyDef *Asset = Member("AssetPathName"), *Sub = Member("SubPathString");
        const std::string Path = Asset && Asset->Default.K == FDefaultValue::Str && !Asset->Default.S.empty() ? Asset->Default.S : "None";
        const std::string Rest = Sub && Sub->Default.K == FDefaultValue::Str ? Sub->Default.S : std::string();
        if (IsUE5()) WriteSoftPath(V, Rest.empty() ? Path : Path + ":" + Rest);
        else { V.Name(Path); WriteFStringValue(V, Rest); }
        return true;
    }
    if (S == "SkeletalMeshSamplingLODBuiltData")
    {
        /* Written for the value gate (Cooked.cpp's reader says the layout): Prob and Alias, each a count and its words, then
           TotalWeight. */
        for (const char* Name : { "Prob", "Alias" })
        {
            const FPropertyDef* M = Member(Name);
            V.I32(M ? int32(M->Default.Items.size()) : 0);
            if (M) for (const FDefaultValue& W : M->Default.Items) V.U32(uint32(W.I));
        }
        const FPropertyDef* Total = Member("TotalWeight");
        V.U32(Total ? uint32(Total->Default.I) : 0);
        return true;
    }
    if (S == "NiagaraDataInterfaceGPUParamInfo")
    {
        /* Written for the value gate: the symbol and class name, then each generated function's definition name, instance
           name and specifier pairs. */
        const auto Text = [&](const char* Name) { const FPropertyDef* M = Member(Name); WriteFStringValue(V, M ? M->Default.S : std::string()); };
        Text("DataInterfaceHLSLSymbol"); Text("DIClassName");
        const FPropertyDef* Functions = Member("GeneratedFunctions");
        V.I32(Functions ? int32(Functions->Default.Items.size()) : 0);
        if (Functions)
            for (const FDefaultValue& F : Functions->Default.Items)
            {
                const auto Part = [&](const char* Name) -> const FPropertyDef* {
                    if (F.Members) for (const FPropertyDef& M : *F.Members) if (M.Name == Name) return &M;
                    return nullptr;
                };
                const FPropertyDef *Def = Part("DefinitionName"), *Instance = Part("InstanceName"), *Spec = Part("Specifiers");
                V.Name(Def && !Def->Default.S.empty() ? Def->Default.S : std::string("None"));
                WriteFStringValue(V, Instance ? Instance->Default.S : std::string());
                V.I32(Spec ? int32(Spec->Default.Items.size() / 2) : 0);
                if (Spec) for (const FDefaultValue& N : Spec->Default.Items) V.Name(N.S.empty() ? std::string("None") : N.S);
            }
        return true;
    }
    if (S == "MovieSceneFrameRange" || S == "MovieSceneFloatChannel")
    {
        /* Written for the value gate, which proves the forms; NativeUnwritten still refuses a mod's own value of either, as
           their defaults are not measured. Each member is written in order: bytes for the two Type / Extrapolation ones,
           ints for the rest, the bulk arrays behind their element size and count (Cooked.cpp's reader says the layout). */
        auto Word = [&](const char* Name, bool bByte) {
            const FPropertyDef* M = Member(Name);
            const uint32 W = M ? uint32(M->Default.I) : 0;
            if (bByte) V.U8(uint8(W)); else V.U32(W);
        };
        if (S == "MovieSceneFrameRange") { Word("LowerType", true); Word("LowerValue", false); Word("UpperType", true); Word("UpperValue", false); return true; }
        auto Bulk = [&](const char* Name, int32 Size, int32 Words) {
            const FPropertyDef* M = Member(Name);
            V.I32(Size);
            V.I32(M ? int32(M->Default.Items.size()) / Words : 0);
            if (M) for (const FDefaultValue& W : M->Default.Items) V.U32(uint32(W.I));
        };
        Word("PreInfinityExtrap", true); Word("PostInfinityExtrap", true);
        Bulk("Times", 4, 1); Bulk("Values", 28, 7);
        Word("DefaultValue", false); Word("bHasDefaultValue", false); Word("TickNumerator", false); Word("TickDenominator", false);
        return true;
    }
    if (S == "PerPlatformFloat" || S == "PerPlatformInt" || S == "PerPlatformBool")
    {
        /* A bool bCooked (4 bytes: a bool in an archive is a uint32), then Default alone, which is all a game reads; a
           cooked value always has bCooked set (FPerPlatformFloat's operator<<, PerPlatformProperties.h). */
        const FPropertyDef* Default = Member("Default");
        V.U32(1);
        if (S == "PerPlatformFloat") { const float F = Default ? float(Default->Default.F) : 0.0f; V.Raw(&F, 4); }
        else V.U32(Default ? uint32(Default->Default.I) : 0);
        return true;
    }
    if (S == "GameplayTagContainer")
    {
        const FPropertyDef* Tags = Member("GameplayTags");
        V.I32(Tags ? int32(Tags->Default.Items.size()) : 0);
        if (Tags)
            for (const FDefaultValue& Tag : Tags->Default.Items)
            {
                std::string Name = "None";
                if (Tag.Members)
                    for (const FPropertyDef& M : *Tag.Members)
                        if (M.Name == "TagName" && M.Default.K == FDefaultValue::Str && !M.Default.S.empty()) Name = M.Default.S;
                V.Name(Name);
            }
        return true;
    }
    if (S == "NiagaraTypeDefinitionHandle")
    {
        if (D.K == FDefaultValue::Struct && Members) for (const FPropertyDef& M : *Members) WriteDefaultTagInner(V, M);
        TagEnd(V);
        return true;
    }
    const FPropertyDef* Name = Member("Name");
    V.Name(Name && Name->Default.K == FDefaultValue::Str && !Name->Default.S.empty() ? Name->Default.S : std::string("None"));
    if (const FPropertyDef* H = Member("TypeDefHandle")) WriteValue(V, *H, H->Default);
    else TagEnd(V);
    if (S == "NiagaraVariable")
    {
        const FPropertyDef* Data = Member("VarData");
        V.I32(Data ? int32(Data->Default.Items.size()) : 0);
        if (Data) for (const FDefaultValue& B : Data->Default.Items) V.U8(uint8(B.I));
    }
    else if (S == "NiagaraVariableWithOffset")
    {
        const FPropertyDef* Offset = Member("Offset");
        V.I32(Offset ? int32(Offset->Default.I) : 0);
    }
    return true;
}

void WriteValue(FArc& V, const FPropertyDef& P, const FDefaultValue& D)
{
    const bool bSet = D.K != FDefaultValue::None;
    {
        if (P.Type == "IntProperty") V.I32(int32(D.I));
        else if (P.Type == "BoolProperty") V.U8(bSet && D.I != 0 ? 1 : 0);     // an element; a bool member is its tag
        else if (P.Type == "FloatProperty") { const float F = float(D.F); V.Raw(&F, 4); }
        else if (P.Type == "DoubleProperty") V.Raw(&D.F, 8);
        else if (P.Type == "Int64Property") V.I64(D.I);
        else if (P.Type == "UInt16Property" || P.Type == "Int16Property") V.U16(uint16(D.I));
        else if (P.Type == "UInt64Property") V.I64(D.I);
        else if (P.Type == "UInt32Property") V.U32(uint32(D.I));
        else if (P.Type == "EnumProperty") V.Name(D.K == FDefaultValue::Str ? D.S : P.EnumZero);
        else if (P.Type == "ByteProperty") { if (P.StructName.empty()) V.U8(uint8(D.I)); else V.Name(D.K == FDefaultValue::Str ? D.S : P.EnumZero); }   // an enum byte is its enumerator's name
        else if (P.Type == "StrProperty") WriteFStringValue(V, D.S);
        else if (P.Type == "NameProperty") V.Name(bSet ? D.S : std::string("None"));
        else if (P.Type == "TextProperty")
        {
            /* A literal is a culture-invariant text, like EX_TextConst's LiteralString: Flags,
               ETextHistoryType::None, bHasCultureInvariantString, the string. */
            const bool bText = bSet && !D.S.empty();
            if (D.TextHistory == 0 && D.Items.size() == 2)          // a localized text: namespace, key, source (FTextHistory_Base)
            {
                /* An empty string flagged in F (Cooked.cpp's ReadTextString) is a lone terminator, as the engine saves one. */
                const auto Part = [&](const std::string& S, double Terminator) {
                    if (S.empty() && Terminator != 0) { V.I32(1); V.U8(0); } else WriteFStringValue(V, S);
                };
                V.U32(uint32(D.I)); V.U8(0);
                Part(D.Items[0].S, D.Items[0].F); Part(D.Items[1].S, D.Items[1].F); Part(D.S, D.F);
            }
            else if (D.TextHistory == 11 && D.Items.size() == 2)    // a string table entry: the table's id, the key
            {
                V.U32(uint32(D.I)); V.U8(11);
                V.Name(D.Items[0].S);
                if (D.Items[1].S.empty() && D.Items[1].F != 0) { V.I32(1); V.U8(0); } else WriteFStringValue(V, D.Items[1].S);
            }
            else
            {
                V.U32(bText ? 2 : 0);           // ETextFlag::CultureInvariant
                V.U8(0xFF);
                V.I32(bText ? 1 : 0);
                if (bText) WriteFStringValue(V, D.S);
            }
        }
        else if (P.Type == "ObjectProperty" || P.Type == "ClassProperty") V.Idx(D.K == FDefaultValue::Obj ? D.Object : Null());
        else if (P.Type == "InterfaceProperty") V.Idx(D.K == FDefaultValue::Obj ? D.Object : Null());
        else if (P.Type == "FieldPathProperty")
        {
            V.I32(int32(D.Items.size()));
            for (const FDefaultValue& N : D.Items) V.Name(N.S.empty() ? std::string("None") : N.S);
            V.Idx(D.Object);
        }
        else if (P.Type == "MulticastInlineDelegateProperty" || P.Type == "MulticastSparseDelegateProperty")
        {
            V.I32(int32(D.Items.size()));
            for (const FDefaultValue& Bound : D.Items) { V.Idx(Bound.Object); V.Name(Bound.S.empty() ? std::string("None") : Bound.S); }
        }
        else if (P.Type == "DelegateProperty")      // FScriptDelegate: the object, the function's name (ScriptDelegates.h
        { V.Idx(Null()); V.Name("None"); }           // 138-142); a default is unbound, as a bound one is refused
        else if (P.Type == "SoftObjectProperty" || P.Type == "SoftClassProperty")    // FSoftObjectPath: AssetPathName, SubPathString
            WriteSoftPath(V, D.K == FDefaultValue::Str && !D.S.empty() ? D.S : std::string("None"));
        else if (P.Type == "SetProperty" || P.Type == "MapProperty")
        {
            /* The removed elements (a map's keys), then the count and the elements; a map's Items alternate key, value.
               Only an inherited one has any to remove: the loader reads it over the parent's value (PropertySet.cpp
               285-358, PropertyMap.cpp 316-400), a class's own over an empty one. */
            const bool bMap = P.Type == "MapProperty" && P.Value;
            V.I32(int32(D.Removed.size()));
            if (P.Inner) for (const FDefaultValue& Gone : D.Removed) WriteValue(V, *P.Inner, Gone);
            V.I32(int32(D.Items.size() / (bMap ? 2 : 1)));
            if (P.Inner)
                for (size_t I = 0; I < D.Items.size(); ++I)
                    WriteValue(V, bMap && I % 2 == 1 ? *P.Value : *P.Inner, D.Items[I]);
        }
        else if (P.Type == "ArrayProperty")
        {
            V.I32(int32(D.Items.size()));
            /* An array of structs carries an inner tag between the count and the elements, even when
               empty (FArrayProperty::SerializeItem; checked against an editor-saved array of two).
               Its Size is the elements' byte count, so they are measured first. */
            FArc Elements(V.Owner());
            if (P.Inner) for (const FDefaultValue& Item : D.Items) WriteValue(Elements, *P.Inner, Item);
            if (P.Inner && P.Inner->Type == "StructProperty" && !IsUE5())      // 5.6 has no inner tag: the type tree names the struct
            {
                V.Name(P.Name); V.Name("StructProperty"); V.I32(int32(Elements.B.size())); V.I32(0);
                V.Name(P.Inner->StructName);
                for (int32 I = 0; I < 4; ++I) V.U32(0);
                V.U8(0);
            }
            V.Append(Elements);
        }
        else if (P.Type == "StructProperty" && WriteNativeForm(V, P, D)) {}
        else if (P.Type == "StructProperty")
        {
            const int32 Native = NativeStructSize(P.StructName);
            const auto& Members = D.Members ? D.Members : P.Members;     // an element of a container brings its own
            if (D.K == FDefaultValue::Struct && Members)
            {
                if (!Native)
                {
                    for (const FPropertyDef& M : *Members) WriteDefaultTagInner(V, M);
                    TagEnd(V);
                }
                else
                {
                    /* Raw, in declaration order, then zero-padded to the size the engine reads -
                       which also supplies Box's trailing IsValid byte. */
                    FArc Raw(V.Owner());
                    for (const FPropertyDef& M : *Members) WriteValue(Raw, M, M.Default);
                    V.Append(Raw);
                    for (int32 i = int32(Raw.B.size()); i < Native; ++i) V.U8(0);
                }
            }
            else if (!Native) TagEnd(V);
            else for (int32 i = 0; i < Native; ++i) V.U8(0);
        }
    }
}

/* UE5: P's type as a tag carries it (PROPERTY_TAG_COMPLETE_TYPE_NAME): its GetID, then a struct's or an enum's name, an
   array's or set's element tree, a map's key and value trees. */
FTypeTree TypeTreeOf(const FPropertyDef& P)
{
    FTypeTree T{ TagId(P.Type), {} };
    if (P.Type == "StructProperty" || ((P.Type == "ByteProperty" || P.Type == "EnumProperty") && !P.StructName.empty()
                                       && P.StructName != "None"))
        T.Kids.push_back({ P.StructName, {} });
    else if (P.Type == "ArrayProperty" || P.Type == "SetProperty" || P.Type == "MapProperty")
        for (const std::shared_ptr<FPropertyDef>& Element : { P.Inner, P.Value })
            if (Element) T.Kids.push_back(TypeTreeOf(*Element));
    return T;
}

/* P's default as a tag: UE5 names a container's element types in full (a struct, an enum), 4.27's tag only their classes. */
void WriteTag(FArc& Ar, const FPropertyDef& P)
{
    const FDefaultValue& D = P.Default;
    if (P.Type == "BoolProperty") { TagBool(Ar, P.Name, D.K != FDefaultValue::None && D.I != 0); return; }
    if (IsUE5() && P.Inner && (P.Type == "ArrayProperty" || P.Type == "SetProperty" || P.Type == "MapProperty"))
    {
        TagTree(Ar, P.Name, TypeTreeOf(P), [&](FArc& V) { WriteValue(V, P, D); }, P.ArrayIndex);
        return;
    }
    Tag(Ar, P.Name, P.Type, [&](FArc& V) { WriteValue(V, P, D); }, P.StructName, P.ArrayIndex);
}

void WriteDefaultTagInner(FArc& Ar, const FPropertyDef& P) { WriteTag(Ar, P); }
}   // namespace

void WriteDefaultTag(FArc& Ar, const FPropertyDef& P) { WriteTag(Ar, P); }

void WriteDefaultValue(FArc& Ar, const FPropertyDef& P)
{
    WriteValue(Ar, P, P.Default);
}

int32 NativeStructSize(const std::string& StructName)
{
    /* A struct with a native Serialize writes raw bytes, not tags; a zero of this many bytes is its default. Box /
       Box2D serialize IsValid as one byte, so they are shorter than in memory. BoxSphereBounds is not one: the pak's
       2,270 values of it are tag lists (the S38 value gate). */
    static const std::map<std::string, int32> Native = {
        { "Vector", 12 }, { "Vector2D", 8 }, { "Vector4", 16 }, { "Rotator", 12 }, { "Quat", 16 },
        { "Plane", 16 }, { "Matrix", 64 }, { "Color", 4 }, { "LinearColor", 16 }, { "IntPoint", 8 },
        { "IntVector", 12 }, { "Guid", 16 }, { "DateTime", 8 }, { "Timespan", 8 }, { "Box", 25 },
        { "Box2D", 17 }, { "FrameNumber", 4 },
        /* RichCurveKey: Interp, TangentMode, TangentWeightMode, then Time, Value and the four tangent floats (RichCurve.cpp,
           FRichCurveKey::Serialize); all zeros is FRichCurveKey()'s default. */
        { "RichCurveKey", 27 },
        /* FMovieSceneSequenceID: its uint32 Value, 0 the root sequence, which is its default. */
        { "MovieSceneSequenceID", 4 } };
    /* UE5's large world coordinates make the math structs' components doubles (S40): the rest keep their 4.27 size. */
    static const std::map<std::string, int32> Lwc = {
        { "Vector", 24 }, { "Vector2D", 16 }, { "Vector4", 32 }, { "Rotator", 24 }, { "Quat", 32 },
        { "Plane", 32 }, { "Matrix", 128 }, { "Box", 49 }, { "Box2D", 33 } };
    if (IsUE5())
        if (const auto L = Lwc.find(StructName); L != Lwc.end()) return L->second;
    const auto N = Native.find(StructName);
    return N == Native.end() ? 0 : N->second;
}

bool NativeUnwritten(const std::string& StructName)
{
    // ponytail: the census's list; a native struct the pak holds no value of is not in it
    static const char* const Unwritten[] = {
        
        "KeyHandleMap", "FontData", "FontCharacter", "ColorMaterialInput", "ScalarMaterialInput", "VectorMaterialInput",
        "MaterialAttributesInput",
        "MovieSceneFloatChannel", "MovieSceneFrameRange", "MovieSceneEvaluationFieldEntityTree",
        "SkeletalMeshSamplingLODBuiltData", "LevelSequenceObjectReferenceMap", "UniqueNetIdRepl", "ModioUIColorRef" };
    return std::find(std::begin(Unwritten), std::end(Unwritten), StructName) != std::end(Unwritten);
}

int32 FixedValueSize(const FPropertyDef& P)
{
    const std::string& T = P.Type;
    if (T == "BoolProperty") return 1;
    if (T == "IntProperty" || T == "FloatProperty" || T == "ObjectProperty" || T == "ClassProperty" || T == "InterfaceProperty"
        || T == "UInt32Property")
        return 4;
    if (T == "UInt16Property" || T == "Int16Property") return 2;
    if (T == "Int64Property" || T == "UInt64Property" || T == "DoubleProperty" || T == "EnumProperty" || T == "NameProperty") return 8;
    if (T == "ByteProperty") return P.StructName.empty() ? 1 : 8;
    if (T == "StructProperty") return NativeStructSize(P.StructName);
    return 0;
}

void WriteProperty(FArc& Ar, const FPropertyDef& P, bool bUncooked)
{
    Ar.Name(P.Type);

    Ar.Name(P.Name);                    // FField::Serialize
    Ar.U32(P.ObjectFlags);
    // An uncooked (editor) package serializes a per-field metadata map; a cooked one strips it
    // (FField::Serialize gates it on !IsCooking). Every FField carries the flag, inner ones too.
    if (bUncooked) Ar.Bool(false);      // bHasMetaData

    Ar.I32(P.ArrayDim);                 // FProperty::Serialize
    Ar.I32(P.ElementSize);
    Ar.Raw(&P.PropertyFlags, 8);
    Ar.U16(0);                          // RepIndex: UClass::SetUpRuntimeReplicationData numbers CPF_Net properties at load
    Ar.Name(P.RepNotify.empty() ? std::string("None") : P.RepNotify);   // RepNotifyFunc
    Ar.U8(P.RepCondition);              // BlueprintReplicationCondition

    if (P.Type == "ObjectProperty" || P.Type == "SoftObjectProperty")
        Ar.Idx(P.Extra);                // PropertyClass
    else if (P.Type == "InterfaceProperty")
        Ar.Idx(P.Extra);                // InterfaceClass
    else if (P.Type == "MulticastInlineDelegateProperty" || P.Type == "DelegateProperty")
        Ar.Idx(P.Extra);                // SignatureFunction (PropertyDelegate.cpp 161-175)
    else if (P.Type == "ClassProperty" || P.Type == "SoftClassProperty")
    {
        Ar.Idx(P.Extra);                // PropertyClass = UClass
        Ar.Idx(P.Extra2);               // MetaClass (the subclass filter)
    }
    else if (P.Type == "StructProperty")
        Ar.Idx(P.Extra);                // Struct
    else if (P.Type == "BoolProperty")
    {
        /* A native C++ bool, as the editor makes every Blueprint bool (SetBoolSize(sizeof(bool), true),
           KismetCompilerMisc.cpp 1056-1061): the loader rebuilds it from BoolSize and NativeBool alone, and NativeBool 0
           would load a one-bit bitfield (PropertyBool.cpp 61-91), neither POD nor zero-constructed. */
        Ar.U8(1);                       // FieldSize
        Ar.U8(0);                       // ByteOffset
        Ar.U8(1);                       // ByteMask
        Ar.U8(0xFF);                    // FieldMask
        Ar.U8(1);                       // BoolSize
        Ar.U8(1);                       // NativeBool
    }
    else if (P.Type == "ByteProperty")
        Ar.Idx(P.Extra);                // Enum
    else if (P.Type == "EnumProperty")
    {
        Ar.Idx(P.Extra);                // Enum
        WriteProperty(Ar, *P.Inner, bUncooked);    // UnderlyingProp, through SerializeSingleField
    }
    else if (P.Type == "ArrayProperty" || P.Type == "SetProperty")
        WriteProperty(Ar, *P.Inner, bUncooked);    // SerializeSingleField: type name then the field
    else if (P.Type == "MapProperty")
    {
        WriteProperty(Ar, *P.Inner, bUncooked);    // KeyProp
        WriteProperty(Ar, *P.Value, bUncooked);    // ValueProp
    }
}

/* ---- bytecode ---- */

void FScript::ClassCast(EExprToken Token, FIndex Class, const std::function<void(FScript&)>& Expr)
{
    Op(Token);
    Ar.Idx(Class);
    Memory += kMemObjectRef;
    Expr(*this);
}

void FScript::PrimitiveCast(ECastToken Cast, const std::function<void(FScript&)>& Expr)
{
    Op(EX_PrimitiveCast);
    Ar.U8(uint8(Cast));
    Memory += 1;
    Expr(*this);
}

void FScript::InterfaceContext(const std::function<void(FScript&)>& InterfaceExpr)
{
    Op(EX_InterfaceContext);
    InterfaceExpr(*this);
}

void FScript::InstanceDelegate(const std::string& FunctionName)
{
    Op(EX_InstanceDelegate);
    Ar.Name(FunctionName);
    Memory += kFNameSize;
}

void FScript::BindDelegate(const std::string& FunctionName, const std::function<void(FScript&)>& Delegate,
                           const std::function<void(FScript&)>& Object)
{
    Op(EX_BindDelegate);
    Ar.Name(FunctionName);
    Memory += kFNameSize;
    Delegate(*this);
    Object(*this);
}

void FScript::AddMulticastDelegate(const std::function<void(FScript&)>& Dispatcher,
                                   const std::function<void(FScript&)>& Delegate)
{
    Op(EX_AddMulticastDelegate);
    Dispatcher(*this);
    Delegate(*this);
}

void FScript::RemoveMulticastDelegate(const std::function<void(FScript&)>& Dispatcher,
                                      const std::function<void(FScript&)>& Delegate)
{
    Op(EX_RemoveMulticastDelegate);
    Dispatcher(*this);
    Delegate(*this);
}

void FScript::ClearMulticastDelegate(const std::function<void(FScript&)>& Dispatcher)
{
    Op(EX_ClearMulticastDelegate);
    Dispatcher(*this);
}

void FScript::CallMulticastDelegate(FIndex Signature)
{
    Op(EX_CallMulticastDelegate);
    Ar.Idx(Signature);
    Memory += kMemObjectRef;
}

void FScript::Op(EExprToken Token)
{
    Ar.U8(uint8(Token));
    Memory += 1;
}

void FScript::Raw(const void* Bytes, size_t StorageBytes, int32 MemBytes)
{
    Ar.Raw(Bytes, StorageBytes);
    Memory += MemBytes;
}

void FScript::Self() { Op(EX_Self); }
void FScript::Nothing() { Op(EX_Nothing); }
void FScript::EndOfScript() { Op(EX_EndOfScript); }
void FScript::EndFunctionParms() { Op(EX_EndFunctionParms); }

void FScript::Return()
{
    BareReturnAt.insert(Memory);
    Op(EX_Return);
    Op(EX_Nothing);
}

void FScript::Return(const std::function<void(FScript&)>& Value)
{
    // The parm chain must carry a "ReturnValue" entry of the matching type; the VM finds it by name.
    Op(EX_Return);
    Value(*this);
}

void FScript::IntConst(int32 Value)
{
    Op(EX_IntConst);
    Ar.I32(Value);
    Memory += 4;
}

void FScript::Int64Const(int64 Value)
{
    Op(EX_Int64Const);
    Ar.Raw(&Value, 8);
    Memory += 8;
}

void FScript::ByteConst(uint8 Value)
{
    Op(EX_ByteConst);
    Ar.U8(Value);
    Memory += 1;
}

int32 FScript::Jump(int32 MemTarget)
{
    const int32 At = Memory;
    Op(EX_Jump);
    const int32 PatchAt = int32(Ar.B.size());
    JumpOperands.push_back(PatchAt);
    PlainJumpAt[At] = PatchAt;
    Ar.U32(uint32(MemTarget));
    Memory += 4;
    return PatchAt;
}

int32 FScript::JumpIfNot(int32 MemTarget, const std::function<void(FScript&)>& Cond)
{
    Op(EX_JumpIfNot);
    const int32 PatchAt = int32(Ar.B.size());
    JumpOperands.push_back(PatchAt);
    Ar.U32(uint32(MemTarget));
    Memory += 4;
    Cond(*this);
    return PatchAt;
}

void FScript::ComputedJump(const std::function<void(FScript&)>& OffsetExpr)
{
    Op(EX_ComputedJump);
    OffsetExpr(*this);
}

void FScript::RawInt32(int32 Value)
{
    Ar.U32(uint32(Value));
    Memory += 4;
}

int32 FScript::SkipOffsetConst(int32 MemTarget)
{
    Op(EX_SkipOffsetConst);
    const int32 PatchAt = int32(Ar.B.size());
    RawInt32(MemTarget);
    return PatchAt;
}

void FScript::PatchJumpTarget(int32 StorageOffset, int32 MemTarget)
{
    const uint32 V = uint32(MemTarget);
    Ar.B[StorageOffset + 0] = uint8(V);
    Ar.B[StorageOffset + 1] = uint8(V >> 8);
    Ar.B[StorageOffset + 2] = uint8(V >> 16);
    Ar.B[StorageOffset + 3] = uint8(V >> 24);
}

void FScript::ThreadJumps()
{
    auto Read = [&](int32 At) {
        return int32(uint32(Ar.B[At]) | uint32(Ar.B[At + 1]) << 8 | uint32(Ar.B[At + 2]) << 16 | uint32(Ar.B[At + 3]) << 24);
    };
    for (const int32 At : JumpOperands)
    {
        int32 Target = Read(At);
        for (int32 Hops = 0; Hops < 16; ++Hops)       // a cycle of jumps is an infinite loop either way
        {
            const auto Next = PlainJumpAt.find(Target);
            if (Next == PlainJumpAt.end() || Next->second == At) break;
            Target = Read(Next->second);
        }
        PatchJumpTarget(At, Target);
    }
    for (const auto& [JumpAt, Operand] : PlainJumpAt)
        if (BareReturnAt.count(Read(Operand)))
        {
            Ar.B[Operand - 1] = uint8(EX_Return);
            for (int32 I = 0; I < 4; ++I) Ar.B[Operand + I] = uint8(EX_Nothing);
        }
}

void FScript::FloatConst(double Value)
{
    if (!IsUE5()) { SingleConst(float(Value)); return; }
    Op(EX_DoubleConst);
    Ar.Raw(&Value, 8);
    Memory += 8;
}

void FScript::SingleConst(float Value)
{
    Op(EX_FloatConst);
    Ar.Raw(&Value, 4);
    Memory += 4;
}

void FScript::NameConst(const std::string& NameStr)
{
    Op(EX_NameConst);
    Ar.Name(NameStr);
    Memory += kFNameSize;
}

void FScript::StringConst(const std::string& Value)
{
    Op(EX_StringConst);
    Ar.Raw(Value.data(), Value.size());
    Ar.U8(0);
    Memory += int32(Value.size()) + 1;
}

void FScript::UnicodeStringConst(const std::u16string& Value)
{
    Op(EX_UnicodeStringConst);
    Ar.Raw(Value.data(), Value.size() * 2);
    Ar.U16(0);
    Memory += int32(Value.size() * 2) + 2;
}

void FScript::TextConst(const std::string& Value, bool bWide)
{
    Op(EX_TextConst);
    Ar.U8(3);                           // EBlueprintTextLiteralType::LiteralString
    Memory += 1;
    if (bWide || !IsAscii(Value)) UnicodeStringConst(Utf8To16(Value));
    else StringConst(Value);
}

void FScript::True() { Op(EX_True); }
void FScript::False() { Op(EX_False); }
void FScript::NoObject() { Op(EX_NoObject); }
void FScript::NoInterface() { Op(EX_NoInterface); }

void FScript::SoftObjectConst(const std::string& Path)
{
    Op(EX_SoftObjectConst);
    StringConst(Path);
}

void FScript::DynamicCast(FIndex Class, const std::function<void(FScript&)>& Expr)
{
    ClassCast(EX_DynamicCast, Class, Expr);
}

void FScript::ObjectConst(FIndex Object)
{
    Op(EX_ObjectConst);
    Ar.Idx(Object);
    Memory += kMemObjectRef;
}

void FScript::FieldPath(const std::string& PropertyName, FIndex Owner)
{
    FieldPath(std::vector<std::string>{ PropertyName }, Owner);
}

void FScript::FieldPath(const std::vector<std::string>& Path, FIndex Owner)
{
    // On disk: segment count, segments, owning object. In memory: one pointer.
    Ar.I32(int32(Path.size()));
    for (const std::string& Segment : Path) Ar.Name(Segment);
    Ar.Idx(!Path.empty() && IsFrameMember(Path.back(), Owner) ? MemberClass : Owner);
    Memory += kMemObjectRef;
}

void FScript::NullFieldPath()
{
    Ar.I32(0);
    Ar.Idx(Null());
    Memory += kMemObjectRef;
}

void FScript::LocalVariable(const std::string& PropertyName, FIndex Owner)
{
    Op(IsFrameMember(PropertyName, Owner) ? EX_InstanceVariable : EX_LocalVariable);
    FieldPath(PropertyName, Owner);
}

void FScript::LocalOutVariable(const std::string& PropertyName, FIndex Owner)
{
    Op(IsFrameMember(PropertyName, Owner) ? EX_InstanceVariable : EX_LocalOutVariable);
    FieldPath(PropertyName, Owner);
}

void FScript::InstanceVariable(const std::string& PropertyName, FIndex Owner)
{
    Op(EX_InstanceVariable);
    FieldPath(PropertyName, Owner);
}

void FScript::StructMember(const std::string& MemberName, FIndex MemberOwner,
                           const std::function<void(FScript&)>& StructExpr)
{
    Op(EX_StructMemberContext);
    FieldPath(MemberName, MemberOwner);
    StructExpr(*this);
}

void FScript::Let(EExprToken LetOp, const std::string& PropertyName, FIndex Owner,
                  const std::function<void(FScript&)>& Var,
                  const std::function<void(FScript&)>& Value)
{
    LetPath(LetOp, { PropertyName }, Owner, Var, Value);
}

void FScript::LetPath(EExprToken LetOp, const std::vector<std::string>& Path, FIndex Owner,
                      const std::function<void(FScript&)>& Var,
                      const std::function<void(FScript&)>& Value)
{
    Op(LetOp);
    if (LetOp == EX_Let)
        FieldPath(Path, Owner);
    Var(*this);
    Value(*this);
}

void FScript::Context(const std::function<void(FScript&)>& ObjectExpr,
                      const std::function<void(FScript&)>& ContextExpr,
                      const std::optional<FFieldRef>& RValue, EExprToken ContextOp)
{
    Op(ContextOp);
    ObjectExpr(*this);

    // Skip count is MEMORY bytes, so the inner expression is built and measured separately first.
    FScript Inner(Ar.Owner());
    Inner.FrameMembers = FrameMembers;
    Inner.FrameOwner = FrameOwner;
    Inner.MemberClass = MemberClass;
    ContextExpr(Inner);

    Ar.I32(Inner.MemorySize());
    Memory += 4;
    if (RValue) FieldPath(RValue->Name, RValue->Owner);    // RValuePointer
    else NullFieldPath();
    // A latent call inside (on another object, or on a CDO) leaves its Linkage patch position in Inner: carry it over,
    // rebased, so EmitStmts ends the statement with a return and patches the resume point.
    const int32 BaseStorage = int32(Ar.B.size());
    for (const int32 At : Inner.LatentResumes) LatentResumes.push_back(BaseStorage + At);
    ResumeSinks.insert(ResumeSinks.end(), Inner.ResumeSinks.begin(), Inner.ResumeSinks.end());
    Ar.Raw(Inner.Bytes().data(), Inner.Bytes().size());
    Memory += Inner.MemorySize();
}

void FScript::StructConst(FIndex Struct, int32 SerializedSize,
                          const std::function<void(FScript&)>& Members)
{
    Op(EX_StructConst);
    Ar.Idx(Struct);
    Memory += kMemObjectRef;
    Ar.I32(SerializedSize);
    Memory += 4;
    Members(*this);
    Op(EX_EndStructConst);
}

void FScript::IntZero() { Op(EX_IntZero); }
void FScript::IntOne() { Op(EX_IntOne); }

void FScript::ArrayGetByRef(const std::function<void(FScript&)>& ArrayExpr,
                            const std::function<void(FScript&)>& IndexExpr)
{
    Op(EX_ArrayGetByRef);
    ArrayExpr(*this);
    IndexExpr(*this);
}

void FScript::CallMath(FIndex Function)
{
    Op(EX_CallMath);
    Ar.Idx(Function);
    Memory += kMemObjectRef;
}

void FScript::FinalFunction(FIndex Function)
{
    Op(EX_FinalFunction);
    Ar.Idx(Function);
    Memory += kMemObjectRef;
}

void FScript::LocalFinalFunction(FIndex Function)
{
    Op(EX_LocalFinalFunction);
    Ar.Idx(Function);
    Memory += kMemObjectRef;
}

void FScript::LetValueOnPersistentFrame(const std::string& PropertyName, FIndex UberGraph,
                                        const std::function<void(FScript&)>& Value)
{
    if (IsFrameMember(PropertyName, UberGraph))
    {
        const EExprToken LetOp = FrameMembers->at(PropertyName);
        const FIndex Class = MemberClass;
        Let(LetOp, PropertyName, Class, [&](FScript& V) { V.InstanceVariable(PropertyName, Class); }, Value);
        return;
    }
    Op(EX_LetValueOnPersistentFrame);
    FieldPath(PropertyName, UberGraph);
    Value(*this);
}

void FScript::LocalVirtualFunction(const std::string& FunctionName)
{
    Op(EX_LocalVirtualFunction);
    Ar.Name(FunctionName);
    Memory += kFNameSize;
}

void FScript::VirtualFunction(const std::string& FunctionName)
{
    Op(EX_VirtualFunction);
    Ar.Name(FunctionName);
    Memory += kFNameSize;
}

void FScript::Unimplemented(EExprToken Token, std::string* Err)
{
    if (Err)
        *Err = std::string("TODO: unimplemented ") + ExprName(uint8(Token));
}

/* ---- functions ---- */

int32 AddFunctionExport(FPackage& P, const FFunctionDef& Def, FIndex OwnerClass,
                        FIndex FunctionClass, FIndex FunctionTemplate,
                        const std::function<void(FScript&)>& Body,
                        const std::vector<int32>& BytecodeRefs)
{
    FExport E;
    E.ClassIndex = FunctionClass;
    E.SuperIndex = Def.Super;
    E.TemplateIndex = FunctionTemplate;
    E.OuterIndex = OwnerClass;
    E.ObjectName = Def.Name;
    E.ObjectFlags = RF_Public;

    // As cooked: bytecode refs are CreateBeforeSer, the owning class CreateBeforeCreate,
    // and no SerBeforeCreate for class/template (unlike every other export).
    E.CreateBeforeSer = BytecodeRefs;
    E.CreateBeforeCreate = { OwnerClass.V };
    /* UStruct::GetPreloadDependencies (Class.cpp 719-735), which the cook lists as serialize-before-serialize: the
       function it overrides - fetched with bCheckSerialized while this one is serialized (AsyncLoading.cpp 3149-3162) -
       and the structs and enums its parameters and locals are typed by. */
    if (Def.Super.V != 0) E.SerBeforeSer.push_back(Def.Super.V);
    for (const FPropertyDef& Prop : Def.Params) TypeRefs(Prop, E.SerBeforeSer);

    const FFunctionDef Captured = Def;
    E.Serialize = [Captured, Body](FArc& Ar) {
        TagEnd(Ar);
        Ar.Bool(false);                 // lazy-object guid

        Ar.Idx(Captured.Super);         // UStruct::SuperStruct
        Ar.I32(0);                      // Children

        Ar.I32(int32(Captured.Params.size()));
        for (const FPropertyDef& Prop : Captured.Params)
            WriteProperty(Ar, Prop);

        FScript Script(Ar.Owner());
        Body(Script);
        Ar.I32(Script.MemorySize());
        Ar.I32(Script.StorageSize());
        Ar.Raw(Script.Bytes().data(), Script.Bytes().size());

        Ar.U32(Captured.FunctionFlags);
        if (Captured.FunctionFlags & 0x40) Ar.U16(0);   // FUNC_Net: the unused RepOffset
        Ar.Idx(Null());                 // EventGraphFunction
        Ar.I32(0);                      // EventGraphCallOffset
    };

    return P.AddExport(std::move(E));
}

}   // namespace Uasset
