"""Two dumps of one game build give one UeApi: genueapi's last pass (like_reference) takes from the UeApi it replaces the
spellings, method order and parameter tails Dumper-7 varies from run to run. The dump test regenerates the public SDK
from two dumps of one build, named by GENUEAPI_DUMPS (two paths joined by `;`) and GENUEAPI_SDK (the UeApi made from
the first): `python test_genueapi_stable.py` from here, about 3 minutes, most of it reading back two fresh UeApi folders
past the on-access scanner. Without them only the made-up example runs."""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import genueapi

HERE = os.path.dirname(os.path.abspath(__file__))
SDK = os.environ.get("GENUEAPI_SDK", "")                                   # generated from the first dump
DUMPS = tuple(d for d in os.environ.get("GENUEAPI_DUMPS", "").split(";") if d)
# What differs between the two dumps' live objects, not their spellings: the fresh run's BP_GameInstance CDO had no
# FSDSendToURL subobject. With --game (the cooked extract) both have it.
LIVE_STATE = {"Game/UBP_GameInstance.h"}

OLD = {
    "FSD.h": "class AFlareGun : public AActor\n{\npublic:\n    UE_CLASS(\"/Script/FSD\", \"FlareGun\");\n"
             "    UE_PURE bool IsDead() const;\n    UE_PURE bool IsWalking() const;\n};\n\n"
             "class ABomb : public AActor\n{\npublic:\n    UE_PURE bool IsWalking() const;\n    UE_PURE bool IsDead() const;\n};\n",
    "Game/AWPN_FlareGun.h": "#include \"FSD.h\"\nclass AWPN_FlareGun : public AFlareGun\n{\npublic:\n"
                            "    bool Can_Use;\n    virtual void ReceiveTick(float DeltaSeconds_ReceiveTick);\n"
                            "    virtual void OnRep_Burning();\n    virtual void Fire();\n"
                            "    static constexpr const char* Can_Use__UeName = \"Can Use\";\n"
                            "    int Name;\n    void name();\n};\n",
}
# The same build dumped again: every way a run varies, plus one real change (Reload).
NEW = {
    "FSD.h": OLD["FSD.h"].replace("FlareGun", "Flaregun").replace(
        "    UE_PURE bool IsDead() const;\n    UE_PURE bool IsWalking() const;\n};\n\nclass ABomb",
        "    UE_PURE bool IsWalking() const;\n    UE_PURE bool IsDead() const;\n};\n\nclass ABomb"),
    "Game/AWPN_Flaregun.h": "#include \"FSD.h\"\nclass AWPN_Flaregun : public AFlaregun\n{\npublic:\n"
                            "    bool Can_use;\n    virtual void Fire();\n    virtual void Reload();\n"
                            "    virtual void ReceiveTick(float DeltaSeconds);\n    virtual void OnRep_Burning();\n"
                            "    static constexpr const char* Can_use__UeName = \"Can use\";\n"
                            "    int Name;\n    void Name();\n};\n",
}
LIKE = {
    "FSD.h": OLD["FSD.h"],
    "Game/AWPN_FlareGun.h": "#include \"FSD.h\"\nclass AWPN_FlareGun : public AFlareGun\n{\npublic:\n"
                            # the new Reload keeps its place among the old ones, which take the old order
                            "    bool Can_Use;\n    virtual void ReceiveTick(float DeltaSeconds_ReceiveTick);\n"
                            "    virtual void Reload();\n    virtual void OnRep_Burning();\n    virtual void Fire();\n"
                            "    static constexpr const char* Can_Use__UeName = \"Can Use\";\n"
                            # `name` is spelled two ways in the old one: left as this run has it
                            "    int Name;\n    void Name();\n};\n",
}


class LikeReference(unittest.TestCase):
    def test_a_rerun_dump_is_written_as_the_old_ueapi(self):
        with tempfile.TemporaryDirectory() as out, patch.object(genueapi, "WRITTEN", {}):
            for rel, text in NEW.items():
                os.makedirs(os.path.dirname(os.path.join(out, rel)), exist_ok=True)
                genueapi.write_out(os.path.join(out, rel), "utf-8-sig", text)
            self.assertEqual(genueapi.like_reference(out, OLD), 2)
            self.assertEqual(genueapi.read_tree(out), LIKE)


@unittest.skipUnless(len(DUMPS) == 2 and all(os.path.isdir(d) for d in DUMPS + (SDK,)), "needs GENUEAPI_DUMPS and GENUEAPI_SDK")
class TwoDumps(unittest.TestCase):
    def test_both_dumps_regenerate_the_public_sdk(self):
        with tempfile.TemporaryDirectory() as tmp:
            outs = [os.path.join(tmp, str(i), "UeApi") for i in range(len(DUMPS))]
            runs = []
            for dump, out in zip(DUMPS, outs):
                os.makedirs(os.path.dirname(out))       # an empty parent: no mod sources beside it
                runs.append(subprocess.Popen([sys.executable, os.path.join(HERE, "genueapi.py"),
                                              os.path.join(dump, "SDK", "SDK"), out, "--like", SDK],
                                             stdout=subprocess.DEVNULL))
            self.assertEqual([r.wait() for r in runs], [0] * len(runs))
            sdk = genueapi.read_tree(SDK)
            for dump, out in zip(DUMPS, outs):
                got = genueapi.read_tree(out)
                self.assertEqual(sorted(got), sorted(sdk), dump)
                self.assertEqual(sorted(p for p in sdk if got[p] != sdk[p] and p not in LIVE_STATE), [], dump)


if __name__ == "__main__":
    unittest.main()
