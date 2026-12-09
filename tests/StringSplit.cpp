#include "UeApi/Types.h"

#include "UeApi/Engine.h"

UE_MOD_PACKAGE("/Game/_ElytrasMods/StringSplit");

/*
FString has two Split methods: UKismetStringLibrary::Split, the string node (five arguments), and
UBlueprintPathsLibrary::Split, the paths node (three). genueapi declares both as overloads, and the call's argument
count picks the library.
*/
class StringSplit : public AActor {
public:
  FString Left, Right;

  bool Words(FString S, bool bFromEnd)
  {
    FString L, R;
    bool B = bFromEnd ? S.Split("|", L, R, ESearchCase::CaseSensitive, ESearchDir::FromEnd)
                      : S.Split("|", L, R, ESearchCase::CaseSensitive, ESearchDir::FromStart);
    Left = L;
    Right = R;
    return B;
  }

  FString Path(FString S)
  {
    FString P, F, E;
    S.Split(P, F, E);
    return P + "+" + F + "+" + E;
  }
};
