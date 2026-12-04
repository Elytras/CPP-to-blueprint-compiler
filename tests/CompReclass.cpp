#include "UeApi/Types.h"

#include "UeApi/Engine.h"
#include "UeApi/FSD.h"
#include "UeApi/Game/AENE_TerminatorTentacle.h"
#include "UeApi/Game/UBP_TentacleGrab.h"

UE_MOD_PACKAGE("/Game/_ElytrasMods/CompReclass");

/*
A component a Blueprint parent declares, made a subclass in a child: `Part = CreateDefaultSubobject<URcPartPlus>("Part");`.
The child's InheritableComponentHandler record, keyed on the parent's node, holds a URcPartPlus template, which the
engine copies into every actor of the child, on each machine. GetArchetype finds no template above that is a
URcPartPlus, so the template's archetype is URcPartPlus's default object: it starts from that class's defaults, not from
RcBase's Power 5. RcGrandkid's override builds on CompReclass's (a URcPartPlus too). RcTentacle does the same to a game
Blueprint's node, keyed on its dumped guid: the Nemesis tentacle's GrabAttack.
*/
class URcPart : public UActorComponent {
public:
  float Power = 1.0f;
};

class URcPartPlus : public URcPart {
public:
  float Extra = 2.0f;
};

class RcBase : public AActor {
public:
  UE_COMPONENT(USceneComponent, Root);
  UE_COMPONENT(URcPart, Part);

  UE_DEFAULTS { Part->Power = 5.0f; }
};

class CompReclass : public RcBase {
public:
  CompReclass() { Part = CreateDefaultSubobject<URcPartPlus>("Part"); }
};

class RcGrandkid : public CompReclass {
  UE_DEFAULTS { Part->Power = 9.0f; }
};

class URcGrab : public UBP_TentacleGrab {
public:
  float Squeeze = 3.0f;
};

class RcTentacle : public AENE_TerminatorTentacle {
public:
  RcTentacle() {
    GrabAttack = CreateDefaultSubobject<URcGrab>("GrabAttack");
    GrabAttack->AttackName = "Grab";
  }
};
