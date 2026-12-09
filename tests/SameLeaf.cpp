/*
SameLeaf.cpp - a class or enum whose leaf name another one shares, used through a template's instantiation.

Red::UCell and Blue::UCell, Red::EHue and Blue::EHue: no bare name says which, and clang spells a type of an
instantiation by its leaf (`TArray<UCell *>`, NewObject's `TSubclassOf<UCell>`, TEnum's `TEnum<EHue>`). The function
holding that spelling names the type qualified somewhere, which says which one it is (REFERENCE.md
#templates.same-leaf).
*/
#include "UeApi/Types.h"

#include "UeApi/Engine.h"

#include "../include/Objects.h"

UE_MOD_PACKAGE("/Game/_ElytrasMods/SameLeaf");

namespace Red {
enum class EHue : uint8 { Dim, Bright, Off };
UE_ENUM(EHue);
class UCell : public UObject {
public:
  int32       N;
  TEnum<EHue> Hue;
};
} // namespace Red

namespace Red {
// The short name inside its own namespace is Red's, as C++ finds it: a member's type, a parameter's, a local's.
class AHolder : public AActor {
public:
  UCell *Mine;
  int32  Keep(UCell *C) {
    UCell *L = C;
    Mine = L;
    return L->N;
  }
};
} // namespace Red

namespace Blue {
// Its own enumerator names and cooked name, EBlueHue (so EBlueHue_MAX): the engine keeps them in one table.
enum class EHue : uint8 { Blank, Pale, Vivid };
UE_ENUM(EHue);
static constexpr const char *EHue__UeName = "EBlueHue";
class UCell : public UObject {
public:
  int32       N;
  TEnum<EHue> Hue;
};
} // namespace Blue

// Each through a template parameter: a local array of V*, a TEnum member assigned through V*, NewObject<V>.
template <typename V> inline int32 SumOf(V *A, V *B) {
  TArray<V *> Cells;
  Cells.Add(A);
  Cells.Add(B);
  int32 Total = 0;
  for (V *C : Cells) Total += C->N;
  return Total * 10 + Cells.Num();
}
template <typename V, typename E> inline void Paint(V *C, E Hue) { C->Hue = Hue; }
template <typename V> inline V *Make(UObject *Outer, int32 N) {
  V *C = NewObject<V>(Outer);
  C->N = N;
  return C;
}

class SameLeaf : public AActor {
public:
  int32       SumRed(Red::UCell *A, Red::UCell *B) { return SumOf(A, B); }
  int32       SumBlue(Blue::UCell *A, Blue::UCell *B) { return SumOf(A, B); }
  void        PaintRed(Red::UCell *C) { Paint(C, Red::EHue::Bright); }
  void        PaintBlue(Blue::UCell *C) { Paint(C, Blue::EHue::Vivid); }
  void        PaintBlueHere(Blue::UCell *C) { C->Hue = Blue::EHue::Pale; }      // no template: TEnum's own operator=
  void        PaintInLambda(Red::UCell *C) {
    auto Off = [&]() { C->Hue = Red::EHue::Off; };
    Off();
  }
  Red::UCell  *MakeRed(int32 N) { return Make<Red::UCell>(this, N); }
  Blue::UCell *MakeBlue() { return NewObject<Blue::UCell>(this); }             // no template: NewObject's own
};
