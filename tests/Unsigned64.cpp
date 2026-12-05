#include "UeApi/Types.h"

#include "UeApi/FSD.h"

UE_MOD_PACKAGE("/Game/_ElytrasMods/Unsigned64");

/* A uint64 value in code: REFERENCE.md#bitwise-operators-and.uint64-x-4. Blueprint's int64 is signed and a uint64 is its bits, so a
   right shift and an order comparison take the unsigned forms. An enumerator or a case past INT64_MAX is its bits too:
   REFERENCE.md#switch.switch-uint64-x. */
enum EU64Mask : unsigned long long { U64All = 0xFFFFFFFFFFFFFFFFull, U64Top = 0x8000000000000000ull, U64Big = 0x100000000ull };

class Unsigned64 : public AActor {
public:
  int64 Shr(int64 X) { return int64(uint64(X) >> 4); }
  int64 Top(int64 X) { return int64(uint64(X) >> 63); }
  int64 Shr0(int64 X) { return int64(uint64(X) >> 0); }
  bool Less(int64 A, int64 B) { return uint64(A) < uint64(B); }
  bool Greater(int64 A, int64 B) { return uint64(A) > uint64(B); }
  bool LessEq(int64 A, int64 B) { return uint64(A) <= uint64(B); }
  bool GreaterEq(int64 A, int64 B) { return uint64(A) >= uint64(B); }
  bool Past(int64 A) { return uint64(A) > 5; } // a constant side
  bool Same(int64 A, int64 B) { return uint64(A) == uint64(B); }
  int64 Div(int64 A) { return int64(uint64(A) / 3); } // warns: a signed division
  int64 Signed(int64 X) { return X >> 4; } // unchanged: floors
  // an enumerator used as a value keeps all 64 bits, not 32 sign-extended ones
  int64 TopBit() { return int64(U64Top); }
  int64 Big() { return int64(U64Big); }
  bool IsTop(int64 X) { return uint64(X) == U64Top; }
  bool IsBig(int64 X) { return uint64(X) == U64Big; }
  int32 Pick(int64 X) {
    switch (uint64(X)) {
    case U64All: return 1;
    case 0x8000000000000000ull: return 2;
    case 5: return 3;
    default: return 0;
    }
  }
};
