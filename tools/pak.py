#!/usr/bin/env python3
"""usage: pak.py ls <file.pak>
       pak.py extract <file.pak> <out-dir> <path-substring>... [--oodle <oo2core_9_win64.dll>] [--build <version>]
       pak.py find <path-substring> <file.pak or folder>...
       pak.py pack <folder> <out.pak> [--mount ../../../FSD/]

  ls       every file in a legacy .pak, its mount point included
  extract  the files whose pak path contains one of the substrings, from a v11 .pak as UE 5 writes it (encoded
           entries, full directory index, unencrypted index), which UE 4.27's UnrealPak lists but refuses to extract.
           Oodle entries need oo2core_9_win64.dll (MINT and most UE5 games ship one): pass --oodle, or have it on PATH.
           Stamps <out-dir>/pak-build.txt with the game's build, the ProductVersion of the shipping exe beside the pak
           (Live-CL-165890), or --build's: genueapi / unversioned.py compare it with the usmap's (unversioned.build_check)
  find     each pak, of those given and the .pak files under each folder, holding a path with the substring
  pack     the folder as UE 4.27's UnrealPak packs it (repak when there is no UnrealPak), mounted at --mount"""
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pakkit  # noqa: E402


def option(args, flag, default):
    """The value after flag in args, removing both, else default."""
    if flag not in args:
        return default
    i = args.index(flag)
    value = args[i + 1]
    del args[i:i + 2]
    return value


def ls(args):
    with open(args[0], "rb") as f:
        for path in pakkit.files(f):
            print(path)


def exe_version(path):
    """The ProductVersion string of a Windows exe's version resource (a UE game's is <branch>-CL-<changelist>), else
    None: no resource, or not on Windows."""
    try:
        import ctypes
        from ctypes import wintypes
        ver = ctypes.WinDLL("version")
    except (ImportError, OSError, AttributeError):
        return None
    ver.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p]
    ver.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    ver.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
                                   ctypes.POINTER(wintypes.UINT)]
    n = ver.GetFileVersionInfoSizeW(path, None)
    buf = ctypes.create_string_buffer(n) if n else None
    if not buf or not ver.GetFileVersionInfoW(path, 0, n, buf):
        return None
    p, size = ctypes.c_void_p(), wintypes.UINT()
    if not ver.VerQueryValueW(buf, r"\VarFileInfo\Translation", ctypes.byref(p), ctypes.byref(size)) or size.value < 4:
        return None
    lang, page = ctypes.cast(p, ctypes.POINTER(wintypes.WORD))[0], ctypes.cast(p, ctypes.POINTER(wintypes.WORD))[1]
    key = r"\StringFileInfo\%04x%04x\ProductVersion" % (lang, page)
    if not ver.VerQueryValueW(buf, key, ctypes.byref(p), ctypes.byref(size)) or not size.value:
        return None
    return ctypes.wstring_at(p.value, size.value).rstrip(chr(0))


def game_build(pak):
    """The build of the game a pak ships in: <game>/<Project>/Content/Paks/x.pak beside
    <game>/<Project>/Binaries/Win64/*-Shipping.exe, that exe's ProductVersion; None for a pak away from its game."""
    project = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(pak))))
    exes = sorted(glob.glob(os.path.join(project, "Binaries", "Win64", "*-Shipping.exe")))
    return exe_version(exes[0]) if exes else None


def extract(args):
    oodle = option(args, "--oodle", "oo2core_9_win64.dll")
    build = option(args, "--build", None) or game_build(args[0])
    for path, size, method in pakkit.extract(args[0], args[1], args[2:], oodle):
        print(path, size, method)
    # Which build the extract is of, for the readers that need a usmap of the same one (unversioned.build_check)
    os.makedirs(args[1], exist_ok=True)
    with open(os.path.join(args[1], "pak-build.txt"), "w", encoding="utf-8") as f:
        f.write("%s\n%s\n" % (build or "unknown", os.path.abspath(args[0])))
    print("build: %s" % (build or "unknown (no shipping exe beside the pak; pass --build)"))


def find(args):
    needle, paks = args[0], []
    for p in args[1:]:
        paks += sorted(glob.glob(os.path.join(p, "**", "*.pak"), recursive=True)) if os.path.isdir(p) else [p]
    for pak in paks:
        try:
            with open(pak, "rb") as f:
                hits = [path for path in pakkit.files(f) if needle in path]
        except pakkit.PakError as e:
            print("%s: %s" % (pak, e), file=sys.stderr)
            continue
        for path in hits:
            print("%s: %s" % (pak, path))


def pack(args):
    mount = option(args, "--mount", "../../../FSD/")
    if not pakkit.pack(os.path.abspath(args[0]), os.path.abspath(args[1]), mount):
        sys.exit(1)


COMMANDS = {"ls": ls, "extract": extract, "find": find, "pack": pack}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in COMMANDS:
        sys.exit(__doc__)
    COMMANDS[argv[0]](argv[1:])


if __name__ == "__main__":
    main()
