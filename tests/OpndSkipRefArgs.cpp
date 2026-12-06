#include "UeApi/Types.h"

#include "UeApi/FSD.h"

UE_MOD_PACKAGE("/Game/_ElytrasMods/OpndSkipRefArgs");

/*
A native the engine may skip, here two authority-only FSD statics, still has each argument stepped where it is skipped:
UObject::SkipFunction (ScriptCore.cpp 764-776) steps an out parameter's argument with a null result, and a const
reference parameter is CPF_OutParm. SpawnEnemiesAtLocationWithCallback's Callback is a `const FDelegate&` (UeApi spells
it by value; ValueRefs.json names it), GetPlayersInRange's Origin a `const FVector&`. A bare EX_InstanceDelegate or
EX_VectorConst there writes through the null result: EEE_Spawner crashed every client so. Each goes into a local first,
as the editor's Create Event node keeps its delegate in one. RegisterForKeepInsideWorld's Actor is an `AActor* const&`:
its local has the parameter's type, nullptr's own being none. PlayEffect is a BlueprintImplementableEvent of a native
class: no FUNC_Native, so it runs as script on every machine (ProcessScriptFunction), which steps its `const FVector&`
Location with no result buffer the same way.
*/
class OpndSkipRefArgs : public AActor {
public:
  UEnemyDescriptor *Descriptor;
  int32 Got = 0;
  void Spawned(APawn *Enemy) { Got += 1; }
  void Spawn() {
    USpawningBlueprintLibrary::SpawnEnemiesAtLocationWithCallback(this, Descriptor, 1, FVector(0.0f, 0.0f, 0.0f),
        {this, &OpndSkipRefArgs::Spawned}, true, false, EDeepPathFinderSize::Medium);
  }
  int32 Near() { return UActorFunctionLibrary::GetPlayersInRange(this, FVector(1.0f, 2.0f, 3.0f), 100.0f, true).Num(); }
  UExplosiveSpoilsEffect *Fx;
  void Keep() { UKeepInsideWorld::RegisterForKeepInsideWorld(this, nullptr); }
  void Blast() { Fx->PlayEffect(FVector(4.0f, 5.0f, 6.0f), nullptr, nullptr); }
};
