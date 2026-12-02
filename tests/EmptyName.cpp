#include "UeApi/Types.h"

#include "UeApi/Engine.h"

UE_MOD_PACKAGE("/Game/_ElytrasMods/EmptyName");

/*
An empty string literal where an FName is wanted is None (FName("") == NAME_None in the engine): as a default, an
array element, an argument, a local's initializer, a comparison operand and a returned value. The suite
(test_bytecode.py, empty_name) runs each function and reads the package's name table, which must hold no empty name.
*/
class EmptyName : public AActor {
public:
  FName Blank = "";
  FName Ore = "Ore";
  TArray<FName> Parts = {"", "Ore"};

  bool IsNone(FName N) { return N == FName(); }
  bool ArgIsNone() { return IsNone(""); }
  bool LocalIsNone() {
    FName L = "";
    return L == FName();
  }
  bool EqualsEmpty(FName N) { return N == ""; }
  bool ElementIsNone() {
    TArray<FName> A = {"", "Ore"};
    return A[0] == FName() && A[1] != FName();
  }
  FName Pick(bool bEmpty) {
    if (bEmpty) return "";
    return "Ore";
  }
  bool AssignedIsNone() {
    Ore = "";
    return Ore == FName();
  }
};
