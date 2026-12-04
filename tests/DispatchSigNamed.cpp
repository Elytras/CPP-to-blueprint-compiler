/* DispatchSigNamed: a function of the mod's own whose name ends in __DelegateSignature, as the editor names a bound
   event's (`BndEvt__..._DeathSig__DelegateSignature`), here a parent's handler kept under a prefix. It has a body, so a
   call to it is an ordinary call; only a dispatcher's signature, OnPing__DelegateSignature, does nothing when called. */
#include "UeApi/Types.h"

#include "UeApi/Engine.h"

UE_MOD_PACKAGE("/Game/_ElytrasMods/DispatchSigNamed");

class DispatchSigNamed : public AActor {
public:
  UE_DISPATCHER(OnPing, int32 N);
  int32 Got = 0;

  void Base_BndEvt__Ping_K2Node_ComponentBoundEvent_0_PingSig__DelegateSignature(int32 N) { Got += N; }
  void Fire(int32 N) { Base_BndEvt__Ping_K2Node_ComponentBoundEvent_0_PingSig__DelegateSignature(N); }
};
