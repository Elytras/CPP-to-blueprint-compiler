#include "UeApi/Types.h"

#include "UeApi/Engine.h"
#include "UeApi/FSD.h"

UE_MOD_PACKAGE("/Game/_ElytrasMods/UeNameMarker");

/* Functions an editor named with what C++ cannot spell (DRGLib's interface has `Compare Function`): a `__UeName` marker
   in the class gives the name they cook under, which callers and an interface's implementations use too. */

class IOrdering {
public:
  UE_INTERFACE;
  UE_OUT(A_B);
  void Compare_Function(UObject *A, UObject *B, bool &A_B);

private:
  struct UeMarkers {
    static constexpr const char *Compare_Function__UeName = "Compare Function";
    static constexpr const char *Compare_Function__A_B__UeName = "A>B";   // a parameter, `<Function>__<Parm>__UeName`
  };
};

class UeNameMarker : public AActor, public IOrdering {
public:
  void Compare_Function(UObject *A, UObject *B, bool &A_B) { A_B = A == nullptr; }
  bool AskThrough(TScriptInterface<IOrdering> I) {
    bool R = false;
    I->Compare_Function(nullptr, this, R);
    return R;
  }
  int32 Twice_Over(int32 X) { return 2 * X; }
  int32 Call() { return Twice_Over(3); }
  void Halve(int32 X_Y, int32 &Half_Of) { Half_Of = X_Y / 2; }
  int32 CallHalve() {
    int32 R = 0;
    Halve(7, R);
    return R;
  }
  // The editor's library statics name their world context `__WorldContext`; C++ keeps WorldContextObject, which
  // makes it the world context of the calls that leave theirs out.
  static APawn *PawnOf(UObject *WorldContextObject = nullptr) { return UGameplayStatics::GetPlayerPawn(0); }

private:
  struct UeMarkers {
    static constexpr const char *Twice_Over__UeName = "Twice Over";
    static constexpr const char *PawnOf__WorldContextObject__UeName = "__WorldContext";
    static constexpr const char *Halve__X_Y__UeName = "X-Y";
    static constexpr const char *Halve__Half_Of__UeName = "Half of";
  };
};
