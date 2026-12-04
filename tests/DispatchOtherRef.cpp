/* DispatchOtherRef: Broadcast on a game Blueprint's dispatcher whose parameter is a non-const reference,
   ENE_WalkingPlagueheart_C::UpdateShieldStatus(TArray<BP_PlagueHeartShield_Base_C *> &Shield). The editor's Call node
   broadcasts it; the engine copies the argument into the broadcast's own parameter block and never back, so what a
   handler writes through the reference stays there. The mod cannot take the parameter another way, so this warns where
   a dispatcher the mod declares is refused. */
#include "UeApi/Types.h"

#include "UeApi/FSD.h"
#include "UeApi/Game/ABP_PlagueHeartShield_Base.h"
#include "UeApi/Game/AENE_WalkingPlagueheart.h"

UE_MOD_PACKAGE("/Game/_ElytrasMods/DispatchOtherRef");

class DispatchOtherRef : public AActor {
public:
  AENE_WalkingPlagueheart *Heart = nullptr;
  int32 Got = 0;

  void Seen(TArray<ABP_PlagueHeartShield_Base *> &Shield) {
    Got = Shield.Num();
    Shield.Clear();
  }
  void Hook() { Heart->UpdateShieldStatus.Add(this, &DispatchOtherRef::Seen); }
  int32 Fire() {
    TArray<ABP_PlagueHeartShield_Base *> Shields = {nullptr, nullptr};
    Heart->UpdateShieldStatus.Broadcast(Shields);
    return Shields.Num();
  }
};
