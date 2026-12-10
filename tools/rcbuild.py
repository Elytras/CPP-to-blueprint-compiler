"""The RogueCore compile test_runvm_ue5 and test_ue5_tags share: both read TagsRc and FloatRefRc, so a run of the two in
one process compiles each once. EXE is the assetgen in ASSETGEN_EXE, API RC's UeApi (RC_UEAPI, else the S40 one under
D:/tmp, else BpMods/RC/UeApi once bpbuild has generated it there); API is '' when none of them holds Engine.h."""
import atexit
import hashlib
import os
import shutil
import tempfile

import asgslot  # the machine-wide AssetGen queue

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, '..', '..'))
EXE = os.environ.get('ASSETGEN_EXE', os.path.join(REPO, 'x64', 'Release', 'assetgen.exe'))
API = os.environ.get('RC_UEAPI') or next((d for d in ('D:/tmp/s40rc/rcapi/UeApi', os.path.join(REPO, 'BpMods', 'RC', 'UeApi'))
                                          if os.path.exists(os.path.join(d, 'Engine.h'))), '')

_built, _dirs = {}, []
atexit.register(lambda: [shutil.rmtree(d, ignore_errors=True) for d in _dirs])


def rc_build(mod):
    """BpMods/RC/<mod>.cpp compiled for RC: (the compile's CompletedProcess, the folder its packages are in). Compiled
    once per process for an exe, a source and an API. Compiled from a copy, since BpMods/RC's own UeApi/ (two tracked
    headers) would shadow a generated one elsewhere. The folder is a Content tree's _ElytrasMods/<mod>, where
    Package.resolve finds a mod's struct and enum; the packages' bytes do not depend on the folder."""
    with open(os.path.join(REPO, 'BpMods', 'RC', mod + '.cpp'), 'rb') as f:
        source = f.read()
    key = (EXE, API, mod, hashlib.sha1(source).hexdigest())
    if key not in _built:
        out = tempfile.mkdtemp()
        _dirs.append(out)
        src = os.path.join(out, 'src', mod + '.cpp')
        os.makedirs(os.path.dirname(src))
        with open(src, 'wb') as f:
            f.write(source)
        folder = os.path.join(out, 'RogueCore', 'Content', '_ElytrasMods', mod)
        _built[key] = asgslot.run([EXE, 'compile', src, API, folder], capture_output=True, text=True), folder
    return _built[key]
