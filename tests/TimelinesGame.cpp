/* TimelinesGame: a child of a game Blueprint that has timelines, BP_NewSandStorm_C (Fadin, Fadeout), redefining the
   functions the editor made for their pins, `<Timeline>__UpdateFunc` / `<Timeline>__FinishedFunc`. The parent's
   TimelineTemplate names them, and UBlueprintGeneratedClass::CreateTimelineComponent binds each by name on the actor
   (BindUFunction), so on this class the engine calls these overrides, as for any function the game reaches by name.
   Both are Fadin's: a dump spells an FName as its first load did, and the release SDK has FadeOut__FinishedFunc where
   a modded dump has Fadeout__FinishedFunc. An override must match its SDK's spelling; Fadin's agree in both. */
#include "UeApi/Types.h"

#include "UeApi/Engine.h"
#include "UeApi/Game/ABP_NewSandStorm.h"

UE_MOD_PACKAGE("/Game/_ElytrasMods/TimelinesGame");

class TimelinesGame : public ABP_NewSandStorm {
public:
  int32 Updates = 0, Ends = 0;
  float Seen = 0.0f;

  void Fadin__UpdateFunc() {
    Updates += 1;
    Seen = Fadin_ZeroToOne_D260EBF6476C34297BC10A928022C9AF;
  }
  void Fadin__FinishedFunc() { Ends += 1; }
};
