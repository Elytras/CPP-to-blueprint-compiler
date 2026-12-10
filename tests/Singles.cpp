#include "UeApi/Types.h"

#include "UeApi/Engine.h"
#include "UeApi/FSD.h"
#include "UeApi/Game/ABP_SpiderHoarder_C.h"
#include "UeApi/Game/BP_LiftPod_C.h"
#include "UeApi/Game/ENE_Spider_ExploderTank_C.h"
#include "UeApi/Game/UI_AvailablePerkPoints_C.h"
#include "UeApi/Game/UI_KPI_Tab_C.h"
#include "UeApi/SlateCore.h"
#include "UeApi/UMG.h"

UE_MOD_PACKAGE("/Game/_ElytrasMods/Singles");

/*
Classes test_bytecode.py once compiled one mod each, gathered so the suite compiles them once (each section names the
test that reads its class's package or log). None reads another's: a class here is checked as it was alone.
*/

// typing_refusals: `return (void)<value>;` in a void function returns there.
class TypingVoidCast : public AActor {
public:
    int32 N;
    void Cast5() { N = 1; return (void)5; N = 2; }
    void CastVar() { N = 7; return (void)N; N = 8; }
};

// cast_keeps_call: an unused Cast<T>(Call()) still makes the call.
class CastGone : public AActor {
public:
    int32 Counter;
    AActor* Bump() { Counter = Counter + 1; return this; }
    void Unused() { CastGone* X = Cast<CastGone>(Bump()); }
};

// no_world_warning: self as a world context from a class with no world is warned about; an actor is not.
class NoWorldCtx : public UObject {
public:
    APawn *Pawn;
    void Run() { Pawn = UGameplayStatics::GetPlayerPawn(0); }
};
class NoWorldCtxActor : public AActor {
public:
    APawn *Pawn;
    void Run() { Pawn = UGameplayStatics::GetPlayerPawn(0); }
};

// ctx_struct_arg: a struct from a call on another object, passed on, is the context's r-value.
class CtxStructArg final : public AActor {
public:
    CtxStructArg *Peer;
    FVector Scale;
    UE_PURE FVector Where() const { return Scale; }
    void Folded() { FVector S = Peer->Where(); Scale = S * 2.0f; }
    void Direct() { Scale = Peer->Where() * 2.0f; }
};

// bool_eq_spill: bool == is EqualEqual_BoolBool; a container read on a call's result.
class BoolEqSpill : public AActor {
public:
    TArray<int32> Upto(int32 N) { TArray<int32> R; for (int32 I = 0; I < 2 * N; ++I) R.Add(I); return R; }
    int32 Eq(bool X, bool Y) { return (X == true ? 1 : 0) + (X != Y ? 10 : 0) + (Y == false ? 100 : 0); }
    int32 Count(int32 N) { return Upto(N).Num() * 10 + (Upto(N).Contains(3) ? 1 : 0); }
};

// partial_qual: a mod class named as far as its namespace needs is an object.
namespace PqOuter::PqLib {
class PqMgr : public AActor {
public:
    int32 N;
};
class PqData : public AActor {
public:
    ::PqOuter::PqLib::PqMgr *Cached;
    void SetMgr(::PqOuter::PqLib::PqMgr *M) { Cached = M; }
};
}
namespace PqOuter {
class PqUser : public AActor {
public:
    PqLib::PqData *D;
    void Pick(bool C) { PqLib::PqMgr *A = nullptr; D->SetMgr(C ? A : D->Cached); }
};
}

// enum_asset_ref: a UE_ENUM used as a type and named as an asset of this mod is one import.
enum class EPick : uint8 { A = 0, B = 1, EPick_MAX = 2 };
UE_ENUM(EPick);
namespace Assets::_ElytrasMods::Singles {
UE_ASSET_AT(::UUserDefinedEnum, EPickAsset, "/Game/_ElytrasMods/Singles/EPick.EPick");
}
class EnumAssetRef : public AActor {
public:
    EPick Cur;
    FString Named(EPick P) {
        Cur = P;
        return UKismetNodeHelperLibrary::GetEnumeratorUserFriendlyName(&Assets::_ElytrasMods::Singles::EPickAsset, (uint8)P);
    }
};

// str_select: a ?: over string literals stores a string.
class StrSelect : public AActor {
public:
    FString Said(bool Init) { return FString(Init ? "Enabled" : "Disabled") + " listener"; }
};

// object_through_interface: TScriptInterface<I>(Obj)->Fn() is InterfaceContext of the object; Cast<T> of a weak member.
class ObjThroughIface : public AActor {
public:
    UHealthComponentBase *H = nullptr;
    AProjectileBase *P = nullptr;
    void Go(APlayerCharacter *Player, FDamageData Data) {
        H = TScriptInterface<ITargetable>(Player)->GetTargetHealthComponent();
        P = Cast<AProjectileBase>(Data.DamageCauser);
    }
};

// native_interface_members: a native interface's functions are members of the game class implementing it.
class NativeIfaceMembers : public ASpiderEnemy {
public:
    FVector At;
    float Len = 0.0f;
    void Mine(UAnimMontage *M) { At = GetTargetCenterMass(); Len = QueueMontage(M); }
    void Theirs(ASpiderEnemy *Other, UAnimMontage *M) { Len = Other->QueueMontage(M); }
};

// derived_struct_conv: a struct passes where its base's conversion is wanted.
class DerivedStructConv : public AActor {
public:
    FTransform T;
    FVector V;
    void Take(const FTransform &X) { T = X; }
    void Go(FHitResult Hit) { Take(Hit.Location); V = Hit.ImpactPoint; }
};

// static_class_of_declared: StaticClassOf<T>() of a class only declared so far.
class MutEgg;
class MutHen : public AActor {
public:
    TSubclassOf<AActor> Egg = StaticClassOf<MutEgg>();
    UClass *Which() { return StaticClassOf<MutEgg>(); }
};
class MutEgg : public AActor {
public:
    TSubclassOf<AActor> Hen = MutHen::StaticClass();
};

// wildcard_setters: a wildcard parameter is passed the variable itself.
struct FWsPair { UE_STRUCT; TMap<FName, FVector> Spots; };
class WsSetter : public AActor {
public:
    FVector V;
    TMap<FName, FVector> M;
    TArray<FVector> Arr;
    FWsPair P;
    void Go(AActor *A) {
        UKismetSystemLibrary::SetStructurePropertyByName(A, "V", V);
        UBlueprintMapLibrary::SetMapPropertyByName(A, "M", (TMap<int, int>&)P.Spots);
        UKismetArrayLibrary::SetArrayPropertyByName(A, "Arr", (TArray<int>&)Arr);
    }
};

// ich_game_between: an override template is archetyped on a game Blueprint's record between.
class IchKid : public ENE_Spider_ExploderTank_C {
public:
    UE_DEFAULTS { enemy->KillShout = nullptr; }
};

// soft_path_values: FSoftObjectPath / FSoftClassPath and PerPlatform values as defaults.
struct FSoftHolder {
    UE_STRUCT;
    FSoftObjectPath Ref = FSoftObjectPath("/Game/A/B.B", "Sub");
    FSoftClassPath Cls = FSoftClassPath("/Game/C/D.D_C", "");
};
class ASoftBox : public AActor {
public:
    FSoftObjectPath Path = FSoftObjectPath("/Game/E/F.F", "");
    FSoftHolder Held;
    FPerPlatformFloat Scale = FPerPlatformFloat(2.5f);
    FPerPlatformInt Count = FPerPlatformInt(7);
    FPerPlatformBool On = FPerPlatformBool(true);
};

// pointer_more: the address of FHitResult's Distance, whose reflected members add up.
class AddrHitMember : public AActor {
public:
    int64 Good(FHitResult *H) { return (int64)&H->Distance; }
};

// ref_return_on_peer: a reference return called on another object runs on it.
class RefPeer : public AActor {
public:
    TArray<int32> Slots;
    RefPeer *Peer;
    int32 &Slot(int32 I) { return Slots[I]; }
    int32 ReadPeer() { return Peer->Slot(1); }
    void WritePeer() { Peer->Slot(1) = 7; }
};

// inline_mixed_overloads: an inline overload beside the UFunction one.
class MixOk : public AActor {
public:
    int32 Get(int32 A, int32 B) { return A * B; }
    inline int32 Get(int32 A) { return A + 1; }
    int32 Both(int32 V) { return Get(V) * 10 + Get(V, 2); }
};

// unlike_cpp_refusals: a call by name through a base pointer, a call and a cast compiles.
class QoBase : public AActor {
public:
    int32 Bump(int32 V) { return V + 1; }
};
class QoKid : public QoBase {
public:
    int32 Bump(int32 V) { return V + 2; }
};
class QoByName : public AActor {
public:
    QoBase *Other;
    QoBase *GetOther() { return Other; }
    int32 Go(AActor *A) { return Other->Bump(1) + GetOther()->Bump(1) + Cast<QoBase>(A)->Bump(1); }
};

// replication refusals: a component replicates, so its replicated variable and RPC compile.
class ReplComponentCtl : public UActorComponent {
    UE_REPLICATED(int32, A);

public:
    UE_SERVER void S() { A = 1; }
};

// actor_bind: Comp->OnX.Add(this, &C::F) in an actor's constructor, own and native component.
class ABindMine : public AActor {
public:
    UE_COMPONENT(USphereComponent, Trigger);
    int32 Hits;
    ABindMine() { Trigger->OnComponentBeginOverlap.Add(this, &ABindMine::OnTouch); }
    void OnTouch(UPrimitiveComponent *OverlappedComponent, AActor *OtherActor, UPrimitiveComponent *OtherComp,
                 int32 OtherBodyIndex, bool bFromSweep, const FHitResult &SweepResult) { Hits = Hits + 1; }
};
class ABindShot : public AProjectile {
public:
    int32 Stops;
    ABindShot() { MovementComponent->OnProjectileStop.Add(this, &ABindShot::OnStop); }
    void OnStop(const FHitResult &ImpactResult) { Stops = Stops + 1; }
};

// struct_slices: a child struct where its parent is wanted is its conversion's result.
class StructSlice : public AActor {
public:
    bool Native(const FPointerEvent &E) { return UKismetInputLibrary::InputEvent_IsControlDown(E); }
    bool Sugar(const FPointerEvent &E) { return E.InputEvent_IsControlDown(); }
    void Take(FInputEvent In) {}
    void ByValue(const FKeyEvent &K) { Take(K); }
    FInputEvent Held;
    FInputEvent Returned(const FPointerEvent &M) { return M; }
    void Assigned(const FPointerEvent &M) { Held = M; }
    void Initialised(const FPointerEvent &M) { FInputEvent E = M; Take(E); }
};

// widget_no_tree_warns: a widget with no tree is warned about unless it or a mod parent sets one, or it paints.
class UWtBare : public UUserWidget {
public:
    int32 Shown = 0;
    void Construct() { Shown += 1; }
};
class UWtGameKid : public Game::UI::HUD_SpaceRig::KPI::UI_AvailablePerkPoints_C {};
class UWtTree : public UUserWidget {
public:
    void OnInitialized() {
        WidgetTree->RootWidget = Cast<UTextBlock>(UGameplayStatics::SpawnObject(UTextBlock::StaticClass(), WidgetTree));
    }
};
class UWtTreeKid : public UWtTree {};
class UWtPaint : public UUserWidget {
public:
    void OnPaint(FPaintContext &Context) const {}
};

// ctor_class_assets: an asset of a mod class with a constructor; one member of a struct with a constructor.
UE_FLOAT_CURVE(Dens, (0, 0), (1, 1));
class UCeiling : public UDebrisPositioning {
public:
    UCeiling() { MinVerticalAngle = 150.0f; InfluencerDensityCurve.ExternalCurve = &Dens; }
};
UCeiling DP_Ceiling = {};
UEnemyDescriptor ED_Ceiling = {.Positioning = &DP_Ceiling};
UE_ASSET_DEFAULTS(UDebrisPositioning, DP_Size) { InfluencerSizeCurve.ExternalCurve = &Dens; }

// anim_blueprints: a mesh's AnimClass of an anim Blueprint pinned in another folder.
class ABP_Other : public UAnimInstance {
public:
    UE_CLASS_IN("/Game/_MyMods/Critters");
    UE_SKELETON("/Game/_MyMods/Critter/SK_Critter_Skeleton");
};
class AnimUser : public AActor {
public:
    UE_COMPONENT(USkeletalMeshComponent, Mesh);
    UE_DEFAULTS { Mesh->AnimClass = ABP_Other::StaticClass(); }
};

// template_instance_refusals: a lambda argument keeps a template expanded.
template <class F> int32 Apply(int32 V, F Fn) { return Fn(V) + 1; }
class TiLambda : public AActor {
public:
    int32 Use(int32 X) { return Apply(X, [&](int32 A) { return A * 2; }); }
};

// name_too_long: an FName of 1023 characters, the most it holds, cooks.
class NameAtLimit : public AActor {
public:
    bool F() { return FName("xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx") == FName("A"); }
};

// own_instanced: own members pointed at named instanced objects.
class OwnProbe : public UObject {
public:
    int32 V = 1;
};
class OwnInstanced : public AActor {
public:
    TArray<UObject *> Probes;
    UObject *One;
    OwnInstanced() {
        OwnProbe *L = NewObject<OwnProbe>(this, "lower");
        L->V = 7;
        Probes = {L, NewObject<OwnProbe>(this, "Upper")};
    }
    UE_DEFAULTS { One = UE_INSTANCED(OwnProbe, this, "Single"); }
};

// func_qualified_multicast: the parent's multicast called by qualified name stays a call by name, warned about.
class QcMultiBase : public AActor {
public:
    int32 Seen = 0;
    UE_MULTICAST void Ping() { Seen = 1; }
};
class QcMulti : public QcMultiBase {
public:
    void Use() { QcMultiBase::Ping(); }
};

// rpc_override_ref_params: an RPC's override takes its reference parameters by value.
class RpcRefBase : public AActor {
public:
    float Seen = 0;
    UE_MULTICAST UE_RELIABLE void MultiAt(const FVector &Where, int32 N) { Seen = Where.X; }
};
class RpcRefKid : public RpcRefBase {
public:
    void MultiAt(const FVector &Where, int32 N) { Seen = Where.Y + N; }
};

// game_blueprint_kinds: an import of a game widget or anim Blueprint class names that kind.
class UGkTab : public UI_KPI_Tab_C {};
class UGkKid : public UGkTab {};
class GkUser : public AActor {
public:
    TSubclassOf<UUserWidget> Tab = UI_KPI_Tab_C::StaticClass();
    TSubclassOf<UAnimInstance> Anim = ABP_SpiderHoarder_C::StaticClass();
    TSubclassOf<AActor> Pod = BP_LiftPod_C::StaticClass();
};

// audit_leftovers: FKey warnings of constants come in source order; the lowest int64 over -1 compiles, unfolded.
const FKey kZed = FKey{"LeftShfit"};
const FKey kAlpha = FKey{"LeftShfit"};
const FKey kMid = FKey{"LeftShfit"};
const FKey kBeta = FKey{"LeftShfit"};
const FKey kYaw = FKey{"LeftShfit"};
const FKey kCee = FKey{"LeftShfit"};
const FKey kXi = FKey{"LeftShfit"};
const FKey kDee = FKey{"LeftShfit"};
class KeyOrder : public AActor {
public:
    int32 F() { return 1; }
};
class LowestOverMinusOne : public AActor {
public:
    int64 Quot() { return (-9223372036854775807LL - 1) / -1; }
    int64 Near() { return (-9223372036854775807LL) / -1; } // folds: the largest int64
};

// none_locals: a local or parameter named None, in any case, is renamed <Base>_<N>, with a warning naming its line.
class NoneLocal : public AActor {
public:
    int32 Sum(int32 V) {
        int32 None = V + 1;
        None = None * 2;
        return None;
    }
};
class NoneTaken : public AActor {
public:
    int32 None_0 = 5;
    int32 Add(int32 V) { int32 None = V; None = None + 1; return None + None_0; }
};
class NoneParm : public AActor {
public:
    int32 Twice(int32 none) { return none * 2; }
};
class NoneEvent : public AActor {
public:
    int32 Count = 0;
    void ReceiveBeginPlay();
};
void NoneEvent::ReceiveBeginPlay() {
    int32 NONE = 2;
    Count = NONE;
}
inline int32 Half(int32 X) { int32 None = X / 2; return None; }
class NoneFree : public AActor {
public:
    int32 Count = 0;
    void Bump() { Count = Half(Count); }
};

// latent_on_object: a latent method called on another object parks its function and resumes after it.
class LatentPeer : public AActor {
public:
    UDeepPathfinderMovement *Mover;
    int32 Stage;
    FVector At;
    void Seek() {
        bool Ok = false;
        FVector Where;
        Stage = 1;
        Mover->FindNearestPathfinderPoint_Async(At, 500.0f, Ok, Where);
        Stage = Ok ? 2 : 3;
    }
};

// static_locals: a static local of a method that does not wait is still one per object, in the ubergraph's frame.
class StaticPlain : public AActor {
public:
    int32 N;
    void F() { static int32 Count = N; ++Count; N = Count; }
};
