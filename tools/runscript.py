#!/usr/bin/env python3
"""usage: runscript.py <base-path-without-ext> <Function> [Parm=value ...]

Runs one generated UFunction's bytecode offline, for the int / bool / float subset of Kismet:
locals, jumps, the execution-flow stack, SwitchValue, KismetMathLibrary calls. Prints the
ReturnValue. Anything outside the subset stops with `unsupported`, so a test that passes ran
every instruction it reached. Parms not given start at 0, the way a frame zeroes them.

As a module: run(base, function, **parms) -> (return value, locals)."""
import copy, math, struct, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import uasset_io
from uasset import W, W5

FLOW_OPS = {6, 7, 0x4C, 0x4D, 0x4E, 0x4F}


# The package tools that became uasset.py subcommands, by their old file names, which the suite still calls:
UASSET_TOOLS = {'dumpexp.py': ['exports'], 'dumpstruct.py': ['struct'], 'dumptags.py': ['tags'], 'dumpedl.py': ['deps'],
                'dumpar.py': ['registry'], 'walkscript.py': ['walk'], 'walk5.py': ['walk', '--ue5']}


def tool_output(tool, *args):
    """What `python <tool> <args>` prints, run in this process instead: a process per call was most of the processes a
    test run started, and on some Windows machines every exited process stays in the kernel until a reboot. sys.argv
    and sys.stdout are the process's, so one thread at a time. A tool that fails gives what it printed before, as the
    process's stdout did; what it writes to stderr is dropped, as it was."""
    import contextlib, importlib, io
    out, argv = io.StringIO(), sys.argv
    sub = UASSET_TOOLS.get(tool)
    sys.argv = (['uasset.py'] + sub if sub else [tool]) + [str(a) for a in args]
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            importlib.import_module('uasset' if sub else tool[:-3]).main()
    except (SystemExit, Exception):
        pass
    finally:
        sys.argv = argv
    return out.getvalue()


class Node:
    def __init__(s, op, mem):
        s.op, s.mem, s.kids, s.val, s.own = op, mem, [], None, False


class P(W):
    """uasset.W's bytecode reader, building a tree instead of a log."""
    def of_own_class(s, p):
        """imp[i]: a function of this package's own class, which a compile names as an import (a call bound to it)."""
        i = int(p[4:p.index(']')])
        outer = getattr(s.imports[i], 'outer', 0) if i < len(s.imports) else 0
        return outer < 0 and s.imports[-outer - 1].split("'")[-2] in {e['name'] for e in s.exports}

    def node(s):
        mem = s.mem
        op = s.u8()
        n = Node(op, mem)
        k = n.kids
        if op in (0, 1, 0x48): n.val = s.fieldpath().split('@')[0]
        elif op in (4, 0x4E, 0x4F): k.append(s.node())
        elif op == 6: n.val = s.i32()
        elif op == 7: n.val = s.i32(); k.append(s.node())
        elif op in (0xB, 0x16, 0x17, 0x25, 0x26, 0x27, 0x28, 0x2A, 0x2D, 0x30, 0x32, 0x3A, 0x3C, 0x4D, 0x53, 0x66, 0x40): pass
        elif op == 0x2F:                                             # StructConst: the struct by bare name, its size,
            p = s.ptr().split(':', 1)[-1]                            # then its members up to EX_EndStructConst
            n.val = p.split("'")[1] if "'" in p else p
            s.i32()
            while True:
                m = s.node()
                if m.op == 0x30: break
                k.append(m)
        elif op == 0x1F: n.val = s.cstr()
        elif op == 0x34:                                             # UnicodeStringConst: UTF-16 up to a 0 unit
            st = s.o
            while s.b[s.o] or s.b[s.o + 1]: s.o += 2
            n.val = s.b[st:s.o].decode('utf-16-le'); s.raw(2); s.mem += s.o - 2 - st
        elif op == 0x29:                                             # TextConst: its source string stands for the text
            n.val = s.u8()
            if n.val == 1: k.extend(s.node() for _ in range(3))
            elif n.val in (2, 3): k.append(s.node())
            elif n.val != 0: raise SystemExit('unsupported text literal type %d at mem %d' % (n.val, mem))
        elif op in (0x12, 0x19, 0x1A): k.append(s.node()); s.i32(); s.fieldpath(); k.append(s.node())
        elif op == 0xF: s.fieldpath(); k.append(s.node()); k.append(s.node())
        elif op in (0x14, 0x5F, 0x6B): k.append(s.node()); k.append(s.node())
        elif op in (0x1B, 0x45): n.val = s.name(); s.args(k)
        elif op in (0x31, 0x39, 0x3B):                               # SetArray / SetSet / SetMap: the variable, a set's
            k.append(s.node())                                       # or map's count, the elements up to the End op
            if op != 0x31: n.val = s.i32()
            s.args(k, op + 1)
        elif op == 0x67: k.append(s.node())                          # SoftObjectConst: its path string
        elif op == 0x65: s.fieldpath(); s.i32(); s.args(k, 0x66)      # ArrayConst: inner property, count, elements to EndArrayConst
        elif op == 0x3F: s.fieldpath(); s.fieldpath(); s.i32(); s.args(k, 0x40)   # MapConst: key and value property, count, pairs to EndMapConst
        elif op == 0x38: n.val = s.u8(); k.append(s.node())          # PrimitiveCast: the cast, then its operand
        elif op == 0x20:                                             # ObjectConst: the object by bare name
            p = s.ptr().split(':', 1)[-1]
            n.val = p.split("'")[1] if "'" in p else p
        elif op in (0x1C, 0x46, 0x68):
            p = s.ptr()                                              # exp[i]:Name, or imp[i]:Class'Name'
            n.own = p.startswith('exp[') or s.of_own_class(p)
            n.val = p.split(':', 1)[1] if p.startswith('exp[') else p.split("'")[-2]
            n.imp = int(p[4:p.index(']')]) if p.startswith('imp[') else None   # MATH may name one import: (base, index)
            s.args(k)
        elif op == 0x1D: n.val = s.i32()
        elif op == 0x1E: n.val = struct.unpack_from('<f', s.b, s.o)[0]; s.raw(4)
        elif op in (0x24, 0x2C): n.val = s.u8()
        elif op == 0x35: n.val = struct.unpack_from('<q', s.b, s.o)[0]; s.raw(8)
        elif op == 0x4C: n.val = s.i32()
        elif op == 0x21: n.val = s.name()
        elif op == 0x42: n.val, n.owner = (s.fieldpath().split('@') + [''])[:2]; k.append(s.node())
        elif op == 0x69:                                             # SwitchValue: each skip is where the VM goes on
            cnt = s.u16(); end = s.i32(); k.append(s.node())
            n.val = []
            for _ in range(cnt):
                key = s.node(); nxt = s.i32(); n.val.append((key, s.node()))
                if nxt != s.mem: raise SystemExit('SwitchValue at mem %d: a case skips to %d, not %d' % (mem, nxt, s.mem))
            k.append(s.node())
            if end != s.mem: raise SystemExit('SwitchValue at mem %d skips to %d, not %d' % (mem, end, s.mem))
        else: raise SystemExit('unsupported op %02x at mem %d' % (op, mem))
        return n

    def args(s, out, end=0x16):
        while True:
            a = s.node()
            if a.op == end: return
            out.append(a)


def ue5_of(base):
    """Whether base is a UE5 package (LegacyFileVersion -8 or below, as RogueCore's 5.6 ones are): its script is then
    read with the 5.6 operands (P5), its parameters and locals off invariants.Package, and the natives only 5.6 has
    answered from MATH5 / OUTS5. A 4.27 package takes none of that: what it runs is what it ran before S40's port."""
    with open(base + '.uasset', 'rb') as f: _, legacy = struct.unpack('<Ii', f.read(8))
    return legacy <= -8                 # uasset_io.summary's 'ue5', read fresh: a test may recompile base in place


# ECastToken on 5.6 (Script.h 319-323), renumbered from 4.27's: ObjectToBool and InterfaceToBool by 4.27's numbers,
# which ev already answers, and the two real casts by name.
CAST5 = {1: 0x47, 2: 0x49, 3: 'DoubleToFloat', 4: 'FloatToDouble'}


class P5(P, W5):
    """P over the 5.6 operands (ScriptSerialization.h): EX_DoubleConst 0x37, the LWC vector / rotator / transform
    consts of doubles, EX_Vector3fConst 0x41, EX_NothingInt32 0x0C, EX_BitFieldConst 0x11, and EX_Cast 0x38's 5.6
    tokens. Every other op goes to P.node as it is then (runvm extends it), whose sub-expressions come back here."""
    def node(s):
        op, mem = s.b[s.o], s.mem
        if op not in (0x0C, 0x11, 0x22, 0x23, 0x2B, 0x37, 0x38, 0x41): return P.node(s)
        s.u8()
        n = Node(op, mem)
        xyz = lambda read, names='X Y Z': dict(zip(names.split(), (read(), read(), read())))
        if op == 0x37: n.val = s.f64()
        elif op == 0x23: n.val = xyz(s.f64)                         # EX_VectorConst (Script.h 227)
        elif op == 0x22: n.val = xyz(s.f64, 'Pitch Yaw Roll')       # EX_RotationConst (226)
        elif op == 0x41: n.val = xyz(s.f32)
        elif op == 0x2B:                                             # rotation (a quat), translation, scale: doubles
            n.val = {'Rotation': dict(zip('XYZW', (s.f64(), s.f64(), s.f64(), s.f64()))),
                     'Translation': xyz(s.f64), 'Scale3D': xyz(s.f64)}
        elif op == 0x0C: n.val = s.i32()
        elif op == 0x11: n.val = (s.fieldpath().split('@')[0], s.u8())
        elif op == 0x38:
            cast = s.u8()
            n.val = CAST5.get(cast, cast)
            n.kids.append(s.node())
        return n


def _struct5(base, function):
    """invariants.Package's UStruct body of export `function` of a UE5 package, read fresh (a test may recompile the
    package in place); StopIteration when there is no such export, as params_of's lookup raises on 4.27."""
    import invariants
    pkg = invariants.Package(base)
    i = pkg.find(function)
    if i is None: raise StopIteration(function)
    return pkg, i, pkg.struct(i)


def _script5(base, function):
    """A 5.6 function's statements: the script lies where its UStruct body says (no search for the size fields as on
    4.27), and the walk must end on both of the header's sizes, on disk and in memory."""
    try: pkg, i, st = _struct5(base, function)
    except StopIteration: raise SystemExit('%s: no such export' % function)
    if st is None or not st.script_disk: raise SystemExit('%s: no script found' % function)
    t, end, stmts = P5(pkg.blob(i), st.script_at, pkg.names, pkg.dumps_imports, pkg.dumps_exports), st.script_at + st.script_disk, []
    while t.o < end: stmts.append(t.node())
    if (t.o, t.mem) != (end, st.script_mem):
        raise SystemExit('%s: the walk ends at disk %d mem %d, the header says %d / %d'
                         % (function, t.o - st.script_at, t.mem, st.script_disk, st.script_mem))
    return stmts


def script_of(base, function):
    if ue5_of(base): return _script5(base, function)
    ua, ue, total, names, imports, exports = uasset_io.load(base)
    for e in exports:
        if e['name'] != function: continue
        blob = ue[e['off'] - total: e['off'] - total + e['size']]
        for end, cand in ((len(blob) - t, c) for t in (12, 14) for c in range(4, len(blob) - t - 4)):   # 14: FUNC_Net
            if struct.unpack_from('<i', blob, cand)[0] != end - (cand + 4) or struct.unpack_from('<i', blob, cand - 4)[0] <= 0:
                continue
            try:
                t = P(blob, cand + 4, names, imports, exports)
                stmts = []
                while t.o < end: stmts.append(t.node())
                if t.o == end: return stmts
            except (Exception, SystemExit): pass
        raise SystemExit('%s: no script found' % function)
    raise SystemExit('%s: no such export' % function)


def params_of(base, function, flag=0x80):
    """The function's parameters in order, the return value left out, read off dumpstruct.py's property lines.
    flag=0x100 (CPF_OutParm): only its reference parameters. A parameter with an empty name (an unnamed one, as
    AssetGen cooked it before it named such a parameter P<index>) is listed as '': the VM fills a callee's parameters
    by their order, so it keeps its place."""
    import re
    if ue5_of(base):
        return [p.name for p in _struct5(base, function)[2].props if p.flags & flag and not p.flags & 0x400]
    exports = uasset_io.load(base)[5]
    idx = next(i for i, e in enumerate(exports) if e['name'] == function)
    out = tool_output('dumpstruct.py', base, idx)
    found = re.findall(r'^\s+\w+Property (.*?) ?objflags=.*? flags=(0x[0-9a-fA-F]+)', out, re.M)   # `A>B`, `Half of`
    return [name for name, flags in found if int(flags, 16) & flag and not int(flags, 16) & 0x400]


def props_of(base, function, _cache={}):
    """The function's own properties (parms and locals), name -> FProperty class, off dumpstruct.py's top-level lines.
    An EnumProperty over a byte (an enum class) reads as the ByteProperty it is to the VM."""
    import re
    if (base, function) not in _cache and ue5_of(base):
        _cache[base, function] = {p.name: 'ByteProperty' if (p.type, p.elem_size) == ('EnumProperty', 1) else p.type
                                  for p in _struct5(base, function)[2].props}
    if (base, function) not in _cache:
        exports = uasset_io.load(base)[5]
        idx = next(i for i, e in enumerate(exports) if e['name'] == function)
        out = tool_output('dumpstruct.py', base, idx)
        _cache[base, function] = dict((n, 'ByteProperty' if (t, size) == ('EnumProperty', '1') else t)
                                      for t, n, size in re.findall(r'^  (\w+Property) (.+?) objflags=\S+ \S+ size=(\d+)', out, re.M))
    return _cache[base, function]


# ProcessScriptFunction zeroes the frame, then runs InitializeValue on each local from Function->FirstPropertyToInit on
# (ScriptCore.cpp 825, 910), which UFunction::Link finds only under FUNC_HasDefaults (Class.cpp 5652). A local of a
# UserDefinedStruct then holds the struct's default instance (UUserDefinedStruct::InitializeStruct): its Data stream,
# read over each member's own default - a nested struct member's being its own struct's default instance.
FUNC_HasDefaults, FUNC_UbergraphFunction = 0x800000, 0x8000
# What InitializeValue leaves in a local of these engine structs, which have no STRUCT_ZeroConstructor (Property.cpp's
# TStructOpsTypeTraits): FTransform() is the identity, FQuat's W starts at one, FHitResult::Init sets Time 1
# (EngineTypes.h:2074). A member left out reads zero.
NATIVE_CTORS = {'Transform': {'Rotation': {'W': 1.0}, 'Scale3D': {'X': 1.0, 'Y': 1.0, 'Z': 1.0}},
                'Quat': {'W': 1.0}, 'HitResult': {'Time': 1.0}}
# The engine structs NoExportTypes.h declares USTRUCT(immutable): a tag holds one as its members' bytes
# (UScriptStruct::UseBinarySerialization, Class.cpp 2706-2711), in PropertyLink order, which is their declaration order
# (none has a super). Each is its unpack format and its members; EX_StructConst steps them in that order too
# (ScriptCore.cpp 3376-3405).
IMMUTABLE = {'Vector': ('<fff', 'X Y Z'), 'Vector2D': ('<ff', 'X Y'), 'Vector4': ('<ffff', 'X Y Z W'),
             'Rotator': ('<fff', 'Pitch Yaw Roll'), 'Quat': ('<ffff', 'X Y Z W'), 'IntPoint': ('<ii', 'X Y'),
             'IntVector': ('<iii', 'X Y Z'), 'Color': ('<BBBB', 'B G R A'), 'LinearColor': ('<ffff', 'R G B A'),
             'Guid': ('<iiii', 'A B C D')}
# Other engine structs a literal may build, by their members in declaration order (EX_StructConst's).
LITERAL_MEMBERS = {'FormatArgumentData': 'ArgumentName ArgumentValueType ArgumentValue ArgumentValueInt '
                                         'ArgumentValueFloat ArgumentValueGender'}


class Unconstructed:
    """An FText local of a function without FUNC_HasDefaults: the frame leaves it zeroed, a null TextData that any read
    dereferences (FText has no TIsZeroConstructType). A store over it is fine - FText's assignment takes a null
    reference - so only a read stops the run."""
    def __init__(s, what): s.what = what
    def __deepcopy__(s, memo): return s


def frame_defaults(base, function, _cache={}):
    """name -> value of the locals a frame of `function` starts with that are not zero: each UserDefinedStruct local
    whose default instance is not, when the function is FUNC_HasDefaults (not the ubergraph: its persistent frame is
    runvm's). Zero members are left out, as a missing one reads zero; an enum member reads its enumerator's value
    (_enumerator); an engine struct's member is not decoded but an IMMUTABLE one's."""
    if (base, function) not in _cache:
        import invariants
        pkg = invariants.load(base)
        i = pkg.find(function)
        st = pkg.struct(i) if i is not None else None
        flags, out = getattr(st, 'function_flags', 0), {}
        if flags & FUNC_HasDefaults and not flags & FUNC_UbergraphFunction:
            for p in st.props:
                v = None if p.flags & 0x80 else _initialized(pkg, p)
                if v: out[p.name] = v
                if p.type == 'TextProperty' and not p.flags & 0x80: out[p.name] = ''
        elif st is not None and not flags & FUNC_UbergraphFunction:
            for p in st.props:
                if p.type == 'TextProperty' and not p.flags & 0x80: out[p.name] = Unconstructed('FText ' + p.name)
        _cache[base, function] = out
    return copy.deepcopy(_cache[base, function])


def _initialized(pkg, p, depth=0):
    """What InitializeValue leaves in property p of package pkg when it is of a UserDefinedStruct type: the non-zero
    members of the struct's default instance. None (zero) for any other type."""
    if p.type == 'StructProperty' and p.ref < 0 and pkg.path(p.ref).startswith('/Script/'):
        return copy.deepcopy(NATIVE_CTORS.get(pkg.obj(p.ref)['name']))
    try: at = pkg.resolve(p.ref) if p.type == 'StructProperty' and depth < 8 else None
    except Exception: at = None
    if not at or at[0].class_of(at[1] + 1) != 'UserDefinedStruct': return None
    sp, k = at
    st = sp.struct(k)
    v = {q.name: d for q in st.props for d in [_initialized(sp, q, depth + 1)] if d}
    _load_tags(sp, k, getattr(st, 'defaults', []), sp, st, v, depth)
    return v


def _load_tags(pkg, i, tags, sp, st, v, depth):
    """Tags of export i of pkg loaded over v, a value of struct st (of package sp). A tag reaches its member by FName,
    else by authored name (UUserDefinedStruct::CustomFindProperty); a value not decoded leaves the member as it was."""
    authored = lambda n: n[:-33][:n[:-33].rfind('_')] if len(n) > 35 and n[:-33].rfind('_') > 0 else n
    for t in tags:
        q = next((q for q in st.props if q.name.lower() == t['name'].lower()), None) or \
            next((q for q in st.props if authored(q.name).lower() == t['name'].lower()), None)
        decoded, x = _tag_value(pkg, i, t, sp, q, v.get(q.name) if q else None, depth) if q else (False, None)
        if decoded and x not in (0, None, '', 'None', [], {}): v[q.name] = x
        elif decoded: v.pop(q.name, None)


def _tag_value(pkg, i, t, sp, q, before, depth):
    """(decoded, value) of one tagged value of property q: ints, floats, bools, enums, names, strings, an IMMUTABLE engine
    struct (its non-zero members), a UserDefinedStruct (loaded over what the member held), an array of those."""
    ty, b = t['type'], bytes(t['value'])
    if getattr(pkg, 'ue5', False):
        decoded = _tag_value5(pkg, i, t, sp, q, depth)
        if decoded[0]: return decoded
    if ty == 'StructProperty' and q.type == 'StructProperty' and t.get('struct') in IMMUTABLE:
        fmt, members = IMMUTABLE[t['struct']]
        if len(b) != struct.calcsize(fmt): return False, None
        return True, {m: x for m, x in zip(members.split(), struct.unpack(fmt, b)) if x}
    if ty in ('IntProperty', 'Int64Property', 'Int16Property', 'Int8Property'): return True, int.from_bytes(b, 'little', signed=True)
    if ty in ('UInt16Property', 'UInt32Property', 'UInt64Property'): return True, int.from_bytes(b, 'little')
    if ty == 'ByteProperty' and t['enum'] == 'None': return True, b[0]
    if ty in ('ByteProperty', 'EnumProperty') and len(b) == 8: return _enumerator(pkg, t['enum'], sp, q, _name(pkg, b, 0))
    if ty in ('FloatProperty', 'DoubleProperty'): return True, struct.unpack('<f' if len(b) == 4 else '<d', b)[0]
    if ty == 'BoolProperty': return True, bool(t['bool'])
    if ty == 'NameProperty': return True, _name(pkg, b, 0)
    if ty == 'StrProperty': return True, _fstring(b, 0)[0]
    if ty == 'StructProperty' and q.type == 'StructProperty':
        try: at = sp.resolve(q.ref)
        except Exception: at = None
        if not at or at[0].class_of(at[1] + 1) != 'UserDefinedStruct': return False, None
        v = copy.deepcopy(before) if isinstance(before, dict) else (_initialized(sp, q, depth + 1) or {})
        _load_tags(pkg, i, pkg.tags(i, t['at']), at[0], at[0].struct(at[1]), v, depth + 1)
        return True, v
    if ty == 'ArrayProperty' and q.type == 'ArrayProperty':
        e, n, o = q.subs[0], struct.unpack_from('<i', b, 0)[0], 4
        size = {'IntProperty': 4, 'FloatProperty': 4, 'Int64Property': 8, 'NameProperty': 8, 'BoolProperty': 1}.get(e.type)
        if size:
            fmt = {'IntProperty': '<i', 'FloatProperty': '<f', 'Int64Property': '<q', 'BoolProperty': '<?'}.get(e.type)
            return True, [struct.unpack_from(fmt, b, o + k * size)[0] if fmt else _name(pkg, b, o + k * size) for k in range(n)]
        if e.type == 'StrProperty':
            out = []
            for _ in range(n): s, o = _fstring(b, o); out.append(s)
            return True, out
    return False, None


# S40: on UE5 the LWC structs hold doubles; the rest of IMMUTABLE is as on 4.27.
IMMUTABLE5 = {'Vector': ('<ddd', 'X Y Z'), 'Vector2D': ('<dd', 'X Y'), 'Vector4': ('<dddd', 'X Y Z W'),
              'Rotator': ('<ddd', 'Pitch Yaw Roll'), 'Quat': ('<dddd', 'X Y Z W')}


def _tag_value5(pkg, i, t, sp, q, depth):
    """(decoded, value) of what a 5.6 tag holds that _tag_value does not read: an LWC struct of doubles, the containers
    (an array, a set, a map: their elements as below) and a soft path. (False, None) leaves it to _tag_value. A
    container's value is its elements and nothing else on 5.6 (no inner tag); a set and a map lead with the count of
    elements to remove (FSetProperty / FMapProperty::SerializeItem), 0 unless the default is a delta against an
    archetype's, which is left undecoded."""
    ty, b = t['type'], bytes(t['value'])
    if ty == 'StructProperty' and q.type == 'StructProperty' and t.get('struct') in IMMUTABLE:
        fmt, members = IMMUTABLE5.get(t['struct'], IMMUTABLE[t['struct']])
        if len(b) != struct.calcsize(fmt): return False, None
        return True, {m: x for m, x in zip(members.split(), struct.unpack(fmt, b)) if x}
    if ty in ('SoftObjectProperty', 'SoftClassProperty'): return True, _soft_path5(pkg, b, 0)[0]
    if ty not in ('ArrayProperty', 'SetProperty', 'MapProperty') or q.type != ty: return False, None
    o = 0
    if ty != 'ArrayProperty':
        # a delta against an archetype's set or map (a child Blueprint's default) lists elements to remove first:
        # not decoded, so the member is left out rather than read from the wrong place
        if struct.unpack_from('<i', b, 0)[0]: return False, None
        o = 4
    n, o = struct.unpack_from('<i', b, o)[0], o + 4
    out = {} if ty == 'MapProperty' else []
    for _ in range(n):
        k, o = _elem5(pkg, i, t, sp, q.subs[0], b, o, depth)
        if k is _UNREAD: return False, None
        if ty != 'MapProperty':
            out.append(k); continue
        v, o = _elem5(pkg, i, t, sp, q.subs[1], b, o, depth)
        if v is _UNREAD: return False, None
        out[k] = v
    return True, out


_UNREAD = object()


def _elem5(pkg, i, t, sp, e, b, o, depth):
    """(value, offset past it) of one container element of inner property e at b[o:], as 5.6 serializes an item
    (FProperty::SerializeItem in a tagged archive): numbers raw, an FName as its index and number, an enum by its
    enumerator's FName, an IMMUTABLE struct binary, a UserDefinedStruct as a tag list ending in None. _UNREAD where it
    is none of those."""
    raw = {'IntProperty': '<i', 'Int64Property': '<q', 'DoubleProperty': '<d', 'FloatProperty': '<f', 'BoolProperty': '<?',
           'UInt32Property': '<I', 'Int16Property': '<h', 'Int8Property': '<b'}.get(e.type)
    if e.type == 'ByteProperty' and not e.ref: raw = '<B'
    if raw: return struct.unpack_from(raw, b, o)[0], o + struct.calcsize(raw)
    if e.type == 'NameProperty': return _name(pkg, b, o), o + 8
    if e.type == 'StrProperty': return _fstring(b, o)
    if e.type in ('SoftObjectProperty', 'SoftClassProperty'): return _soft_path5(pkg, b, o)
    if e.type in ('ByteProperty', 'EnumProperty'):
        ref = e.ref if e.type == 'ByteProperty' else e.enum
        decoded, v = _enumerator(pkg, sp.obj(ref)['name'] if ref else t.get('enum', ''), sp, e, _name(pkg, b, o))
        return (v if decoded else _UNREAD), o + 8
    if e.type != 'StructProperty' or not e.ref: return _UNREAD, o
    name = sp.obj(e.ref)['name']
    if name in IMMUTABLE:
        fmt, members = IMMUTABLE5.get(name, IMMUTABLE[name])
        return {m: x for m, x in zip(members.split(), struct.unpack_from(fmt, b, o)) if x}, o + struct.calcsize(fmt)
    try: at = sp.resolve(e.ref)
    except Exception: at = None
    if not at or at[0].class_of(at[1] + 1) != 'UserDefinedStruct': return _UNREAD, o
    tl = pkg.tags(i, t['at'] + o)
    v = _initialized(sp, e, depth + 1) or {}
    _load_tags(pkg, i, tl, at[0], at[0].struct(at[1]), v, depth + 1)
    return v, tl.end - t['at']


def _soft_path5(pkg, b, o):
    """(the path as its string, offset past it) of a 5.6 FSoftObjectPath: an FTopLevelAssetPath (package FName, asset
    FName) and the SubPathString (SoftObjectPath.cpp ToString: Package.Asset[:SubPath]); '' for a null one."""
    package, asset = _name(pkg, b, o), _name(pkg, b, o + 8)
    sub, end = _fstring(b, o + 16)
    if package == 'None': return '', end
    return package + ('.' + asset if asset != 'None' else '') + (':' + sub if sub else ''), end


def class_defaults(base, cls=None):
    """name -> value of what the class default object of base's class (cls, else <base name>_C) holds off its tags, as
    _load_tags reads a UserDefinedStruct's defaults: what `invoke Default__<Class>` reads in game, and what NewObject
    copies into a new object. A member no tag sets, or whose value is not decoded, is left out (it reads zero). Pass it
    as run()'s self_vars, or as VM(base, **class_defaults(base))."""
    import invariants
    pkg = invariants.Package(base)
    cls = cls or os.path.basename(base) + '_C'
    k, cdo = pkg.find(cls), pkg.find('Default__' + cls)
    if k is None or cdo is None: raise SystemExit('%s: no class %s with a default object' % (base, cls))
    v = {}
    _load_tags(pkg, cdo, pkg.tags(cdo), pkg, pkg.struct(k), v, 0)
    return v


def _enumerator(pkg, enum, sp, q, name):
    """(decoded, value) of an enum tag's value, an FName '<Enum>::<Short>', as the loader looks it up in the enum's
    names (UEnum::GetValueByName): a UserDefinedEnum's entries off its package, a native enum's values as the UeApi
    header declares them. Not decoded when neither the enum nor the name is found."""
    from invariant_rules import user_types
    short = name.split('::')[-1]
    found = user_types.enum_of(pkg, enum, sp, q)
    if found and found[0] == 'ude':
        return next(((True, v) for n, v in found[1] if n == name or n.split('::')[-1] == short), (False, None))
    values = native_enum_values().get(enum, {})
    return (True, values[short]) if short in values else (False, None)


_NATIVE_ENUM_VALUES = {}


def native_enum_values():
    """name -> {short enumerator name: value} of every native enum Types.json lists, off the header of its module
    (/Script/Engine's in Engine.h), where genueapi writes each value. {} without a UeApi (INVARIANTS_UEAPI)."""
    import json, re
    d = os.environ.get('INVARIANTS_UEAPI')
    if not _NATIVE_ENUM_VALUES and d and os.path.exists(os.path.join(d, 'Types.json')):
        enums = json.load(open(os.path.join(d, 'Types.json'), encoding='utf-8'))['enums']
        for module in sorted({e['package'].rsplit('/', 1)[-1] for e in enums.values()}):
            h = os.path.join(d, module + '.h')
            if not os.path.exists(h): continue
            text = open(h, encoding='utf-8', errors='replace').read()
            for m in re.finditer(r'^enum\s+(?:class\s+)?(\w+)\s*(?::\s*\w+)?\s*\{([^}]*)\}', text, re.M):
                if m.group(1) in enums:
                    _NATIVE_ENUM_VALUES.setdefault(m.group(1), {n: int(v, 0) for n, v in
                                                   re.findall(r'^\s*(\w+)\s*=\s*(-?(?:0x[0-9a-fA-F]+|\d+))', m.group(2), re.M)})
        _NATIVE_ENUM_VALUES.setdefault('', {})
    return _NATIVE_ENUM_VALUES


def _name(pkg, b, o):
    i, num = struct.unpack_from('<ii', b, o)
    return pkg.names[i] + ('_%d' % (num - 1) if num else '')


def _fstring(b, o):
    n = struct.unpack_from('<i', b, o)[0]
    if n >= 0: return b[o + 4:o + 3 + n].decode('latin-1') if n else '', o + 4 + n
    return b[o + 4:o + 2 - 2 * n].decode('utf-16-le'), o + 4 - 2 * n


# A native writes its whole return type through RESULT_PARAM, so these put 4 bytes wherever they are evaluated into.
INT32_RESULT = {'Add_IntInt', 'Subtract_IntInt', 'Multiply_IntInt', 'Divide_IntInt', 'Percent_IntInt', 'Not_Int', 'Or_IntInt',
                'And_IntInt', 'Xor_IntInt', 'Conv_BoolToInt', 'Conv_ByteToInt', 'Conv_Int64ToInt'}
# ...and these 8 bytes; an int64 parameter starts at 0 and takes only the 4 bytes an int32 operand copies in.
INT64_RESULT = {'Conv_IntToInt64', 'FTrunc64', 'Not_Int64'} | {op + '_Int64Int64' for op in
                ('Add', 'Subtract', 'Multiply', 'Divide', 'Percent', 'And', 'Or', 'Xor')}
# The operands that leave Stack.MostRecentPropertyAddress, which StructMemberContext and ArrayGetByRef offset into:
# a call evaluated into nothing leaves none (and a native writes its result through a null RESULT_PARAM).
ADDRESSABLE = {0, 1, 0x48, 0x42, 0x6B}


def read_late(a):
    """A reference argument whose place is found without running anything: a variable, or a member of one, however
    deep (execStructMemberContext leaves MostRecentPropertyAddress at the member inside the real struct, ScriptCore.cpp
    2957). The callee reads such a place through its address after every argument has run (ProcessScriptFunction's
    out-parm list, EX_LocalOutVariable), so an oracle reads it then too. An element is read in place: its index may
    run code."""
    return a.op in (0, 1, 0x48) or (a.op == 0x42 and read_late(a.kids[0]))
# The arguments a native reads by address: a const reference parameter (P_GET_PROPERTY_REF takes the address the
# argument left) and a container library's containers (stepped into no buffer, then read where they lie). A call or a
# cast there leaves the address of whatever ITS operands read last, and the native reads that - an int64 as an FText
# crashed DRG. A constant leaves none, so a UHT thunk reads its own buffer, and so does a SoftObjectConst of a literal
# path (execSoftObjectConst steps the path into a local). Any other container function: the container.
NATIVE_REFS = {'Conv_TextToString': (0,), 'Array_Append': (0, 1), 'Array_Identical': (0, 1), 'Set_AddItems': (0, 1),
               'Set_RemoveItems': (0, 1), 'Set_Difference': (0, 1, 2), 'Set_Intersection': (0, 1, 2),
               'Set_Union': (0, 1, 2), 'Set_ToArray': (0, 1), 'Map_Keys': (0, 1), 'Map_Values': (0, 1),
               # Seen in IDA for the class ones and SoftObjectReferenceToObject; the soft-object ones are the same UHT thunk
               'Conv_ClassToSoftClassReference': (0,), 'Conv_SoftClassReferenceToClass': (0,),
               'Conv_SoftClassReferenceToString': (0,), 'Conv_SoftObjectReferenceToObject': (0,),
               'Conv_SoftObjectReferenceToString': (0,), 'EqualEqual_SoftClassReference': (0, 1),
               'NotEqual_SoftClassReference': (0, 1), 'EqualEqual_SoftObjectReference': (0, 1),
               'NotEqual_SoftObjectReference': (0, 1),
               # KismetNodeHelperLibrary's `int32& Data`: P_GET_PROPERTY_REF, the place it writes
               'MarkBit': (0,), 'ClearBit': (0,), 'ClearAllBits': (0,)}
CONSTS = {0x17, 0x1D, 0x1E, 0x1F, 0x21, 0x24, 0x25, 0x26, 0x27, 0x28, 0x29, 0x2A, 0x2C, 0x2D, 0x34, 0x35,
          0x22, 0x23, 0x2B, 0x37, 0x41}     # the last five: 5.6 (P5)


def native_refs(n):
    refs = NATIVE_REFS.get(n.val, (0,) if n.val.startswith(('Array_', 'Set_', 'Map_')) else ())
    for i in refs:
        a = n.kids[i] if i < len(n.kids) else None
        if a is not None and a.op not in ADDRESSABLE | CONSTS and not (a.op in (0x19, 0x1A) and a.kids[1].op in ADDRESSABLE) \
                and not (a.op == 0x67 and a.kids[0].op in CONSTS):
            raise SystemExit('%s reads argument %d by address, and op %02x at mem %d leaves the address of what it read'
                             % (n.val, i, a.op, a.mem))


def i32(v): return (v + 2**31) % 2**32 - 2**31
def i64(v): return (v + 2**63) % 2**64 - 2**63
def idiv(a, b):
    if not b: return 0      # KismetMathLibrary: a zero divisor is a logged warning and 0, for / and % alike
    q = abs(a) // abs(b); return q if (a < 0) == (b < 0) else -q

MATH = {
    'Add_IntInt': lambda a, b: i32(a + b), 'Subtract_IntInt': lambda a, b: i32(a - b),
    'Multiply_IntInt': lambda a, b: i32(a * b), 'Divide_IntInt': idiv,
    'Percent_IntInt': lambda a, b: a - idiv(a, b) * b if b else 0,
    'Less_IntInt': lambda a, b: a < b, 'Greater_IntInt': lambda a, b: a > b,
    'LessEqual_IntInt': lambda a, b: a <= b, 'GreaterEqual_IntInt': lambda a, b: a >= b,
    'EqualEqual_ByteByte': lambda a, b: a == b, 'EqualEqual_IntInt': lambda a, b: a == b, 'NotEqual_IntInt': lambda a, b: a != b,
    'Conv_IntToBool': lambda a: a != 0,
    'Not_PreBool': lambda a: not a, 'BooleanAND': lambda a, b: a and b, 'BooleanOR': lambda a, b: a or b,
    'EqualEqual_BoolBool': lambda a, b: bool(a) == bool(b), 'NotEqual_BoolBool': lambda a, b: bool(a) != bool(b),
    'BooleanXOR': lambda a, b: bool(a) != bool(b),
    'Add_FloatFloat': lambda a, b: a + b, 'Multiply_FloatFloat': lambda a, b: a * b,
    'Conv_IntToFloat': float, 'Not_Int': lambda a: ~a, 'Not_Int64': lambda a: ~a,
    'Subtract_FloatFloat': lambda a, b: a - b, 'Divide_FloatFloat': lambda a, b: a / b if b else 0.0,
    'Add_Int64Int64': lambda a, b: i64(a + b), 'Subtract_Int64Int64': lambda a, b: i64(a - b),
    'Less_FloatFloat': lambda a, b: a < b, 'Greater_FloatFloat': lambda a, b: a > b, 'NotEqual_FloatFloat': lambda a, b: a != b,
    'Conv_ByteToInt': lambda a: int(a) & 0xFF, 'NotEqual_ByteByte': lambda a, b: a != b,
    'Conv_IntToByte': lambda a: int(a) & 0xFF, 'Conv_Int64ToByte': lambda a: int(a) & 0xFF, 'Conv_BoolToByte': int,
    'NotEqual_Int64Int64': lambda a, b: a != b, 'EqualEqual_Int64Int64': lambda a, b: a == b, 'NotEqual_NameName': lambda a, b: str(a).lower() != str(b).lower(),
    'EqualEqual_NameName': lambda a, b: str(a).lower() == str(b).lower(),
    'Or_IntInt': lambda a, b: int(a) | int(b), 'And_IntInt': lambda a, b: int(a) & int(b), 'Xor_IntInt': lambda a, b: int(a) ^ int(b),
    'Divide_Int64Int64': idiv, 'And_Int64Int64': lambda a, b: int(a) & int(b),
    'Or_Int64Int64': lambda a, b: int(a) | int(b), 'Xor_Int64Int64': lambda a, b: int(a) ^ int(b),
    'Less_Int64Int64': lambda a, b: a < b, 'Greater_Int64Int64': lambda a, b: a > b,
    'LessEqual_Int64Int64': lambda a, b: a <= b, 'GreaterEqual_Int64Int64': lambda a, b: a >= b,
    'FTrunc': lambda a: i32(int(a)), 'FTrunc64': int,     # FMath::TruncToInt: toward zero, as C++ converts
    'Conv_BoolToInt': int, 'Multiply_Int64Int64': lambda a, b: i64(a * b), 'Conv_IntToInt64': int, 'Conv_Int64ToInt': lambda a: i32(a),
    'InRange_IntInt': lambda v, lo, hi, imin, imax: (v >= lo if imin else v > lo) and (v <= hi if imax else v < hi),
    'Abs_Int': lambda a: i32(abs(a)), 'RandomInteger': lambda a: 0,     # RandomInteger: a stand-in; CALLS shows it ran
    'Max': max, 'Min': min, 'FMax': max, 'FMin': min, 'Abs': abs, 'Clamp': lambda v, lo, hi: min(max(v, lo), hi),
    'FClamp': lambda v, lo, hi: min(max(v, lo), hi), 'Percent_FloatFloat': lambda a, b: math.fmod(a, b) if b else 0.0,
    'SelectInt': lambda a, b, pick: a if pick else b,
}
# S40: UE5's real is a double: KismetMathLibrary names the arithmetic X_DoubleDouble, and a native float meets it through
# Conv_FloatToDouble / Conv_DoubleToFloat (the narrowing rounds to the 4 bytes a float holds).
for _k in [k for k in MATH if k.endswith('_FloatFloat')]: MATH[_k[:-len('_FloatFloat')] + '_DoubleDouble'] = MATH[_k]
MATH.update({'Conv_IntToDouble': float, 'Conv_FloatToDouble': float,
             'Conv_DoubleToFloat': lambda a: struct.unpack('<f', struct.pack('<f', a))[0]})
CALLS = []     # every library call run, as (name, args): a test can see an impure or kept call happen
CONTAINER_CALLS = []   # every Kismet container call run (Map_Find, Array_Add, ...), by name: how many map lookups ran
# The process memory a raw pointer reads and writes, address -> byte (unset bytes read 0). A deref is an
# ArrayGetByRef of a view struct's TArray field over the FDeref scratch; the field decides the element's size
# and signedness, as the engine's TArray<uint8> / <int32> / <int64> does.
MEM = {}
VIEWS = {'Kilobyte': (1, False), 'Mapping': (4, True), 'NameHashes': (8, True), 'Data': (4, 'f')}
# A whole struct through a pointer reads through the compiler's FDerefView_<T>, whose one field is __View_<T>__: the
# struct's members, by the names its dict uses, with their offsets and struct-module formats. A test adds its own.
STRUCT_VIEWS = {'FVector': (12, [('X', 0, '<f'), ('Y', 4, '<f'), ('Z', 8, '<f')])}


def mod_field(pkg, field):
    """A mod struct member's cooked name, as the compiler's ModFieldName mints it from the struct's package."""
    import zlib
    h = zlib.crc32((pkg + '.' + field).encode('utf-32-le'))
    return '%s_%d_%08X%08X%08X%08X' % (field, h % 1000000, ~h & 0xFFFFFFFF, h * 2654435761 & 0xFFFFFFFF, h ^ 0x9E3779B9, h)


def mem_read(addr, size, signed):
    if signed == 'f': return struct.unpack('<f', bytes(MEM.get(addr + i, 0) for i in range(4)))[0]
    return int.from_bytes(bytes(MEM.get(addr + i, 0) for i in range(size)), 'little', signed=signed)


def mem_write(addr, size, v):
    data = struct.pack('<f', v) if isinstance(v, float) and size == 4 else (int(v) & ((1 << 8 * size) - 1)).to_bytes(size, 'little')
    for i, b in enumerate(data): MEM[addr + i] = b


def view_of(field):
    """(element size, read(addr), write(addr, v)) of a deref view's TArray field, or None."""
    if field in VIEWS:
        size, signed = VIEWS[field]
        return size, lambda a: mem_read(a, size, signed), lambda a, v: mem_write(a, size, v)
    if field.startswith('__View_') and field[7:-2] in STRUCT_VIEWS:
        size, members = STRUCT_VIEWS[field[7:-2]]
        def read(a):
            return {m: struct.unpack(f, bytes(MEM.get(a + o + i, 0) for i in range(struct.calcsize(f))))[0]
                    for m, o, f in members}
        def write(a, v):
            for m, o, f in members:
                for i, b in enumerate(struct.pack(f, v.get(m, 0) if isinstance(v, dict) else 0)): MEM[a + o + i] = b
        return size, read, write
    return None


def scratch_view(n):
    """A deref view's TArray field over the FDeref scratch: ArrayGetByRef of it reads the memory at the scratch's Data."""
    return n.op == 0x42 and view_of(n.val) is not None and n.kids[0].op != 0x6B


class MemArray:
    """A TArray in MEM at an address, a view's TArray field laid over it (the compiler's ArrayThrough): its Data pointer
    and Num where the header lies, its elements read and written there at the view's element size. An index outside
    Num is the VM's out-of-bounds read, an error here."""
    def __init__(s, at, view): s.at, (s.size, s.read, s.write) = at, view
    def __len__(s): return mem_read(s.at + 8, 4, True)
    def _addr(s, i):
        if not 0 <= i < len(s): raise SystemExit('index %d of a TArray of %d in memory' % (i, len(s)))
        return mem_read(s.at, 8, False) + i * s.size
    def __getitem__(s, i): return s.read(s._addr(i))
    def __setitem__(s, i, v): s.write(s._addr(i), v)
    def __iter__(s): return (s[i] for i in range(len(s)))
    def __eq__(s, o): return o != 0 and list(s) == list(o)
    def __deepcopy__(s, memo): return list(s)


# A native int32 / uint8 parameter receives the low bytes of whatever the VM copies into it, so a wider value
# handed to an _IntInt / _ByteByte function is truncated, as it is in the engine.
for _k, _f in list(MATH.items()):
    if _k.endswith('_IntInt'): MATH[_k] = (lambda f: lambda *a: f(*[i32(x) for x in a]))(_f)
    elif _k.endswith('_ByteByte'): MATH[_k] = (lambda f: lambda *a: f(*[x & 0xFF for x in a]))(_f)


def sanitize_float(v):
    t = ('%f' % (v or 0.0)).rstrip('0')
    return t + '0' if t.endswith('.') else t


def atoi(t):
    import re
    m = re.match(r'\s*[+-]?\d+', t)
    return i32(int(m.group())) if m else 0


def format_text(pattern, args):
    """UKismetTextLibrary::Format, for a test to put in MATH while it runs (the mod tests log their Format calls
    instead): each {Name} is its argument's value - an Int or Float as FText::AsNumber writes it
    by default (grouped, at most 3 fractional digits), a Text as itself - and a backtick escapes the next brace, bar
    or backtick. A name no argument has stays as written."""
    import re
    values = {}
    for a in args:
        t = a.get('ArgumentValueType', 0)
        if t == 0: values[a['ArgumentName']] = '{:,}'.format(i32(a.get('ArgumentValueInt', 0)))
        elif t == 2: values[a['ArgumentName']] = '{:,.3f}'.format(a.get('ArgumentValueFloat', 0.0)).rstrip('0').rstrip('.')
        elif t == 4: values[a['ArgumentName']] = a.get('ArgumentValue', '')
        else: raise SystemExit('Format: unsupported argument type %d' % t)
    return re.sub(r'`([{}|`])|\{([^}]*)\}', lambda m: m.group(1) or values.get(m.group(2), m.group(0)), pattern)


def int64_to_text(v, sign, grouping, lo, hi):
    t = ('{:,}' if grouping else '{}').format(abs(v)).rjust(lo, '0')
    return ('-' if v < 0 else '+' if sign else '') + t


# Strings, names and texts are Python str (FName and FString == compare case-insensitively). Objects: SELF is the
# running object, None is null. A few engine calls the test mods make are stubbed: MESSAGES collects PostGameMessage.
SELF, GAME_STATE, MESSAGES = 'Self', 'GameState', []
MATH.update({
    'Concat_StrStr': lambda a, b: a + b, 'Len': len,
    'GetCharacterAsNumber': lambda s, i: ord(s[i]) if 0 <= i < len(s) else 0,
    'EqualEqual_StriStri': lambda a, b: a.lower() == b.lower(),
    'Conv_IntToString': str, 'Conv_FloatToString': sanitize_float, 'Conv_BoolToString': lambda b: 'true' if b else 'false',
    'Conv_StringToInt': atoi, 'Conv_Int64ToText': int64_to_text, 'Conv_ObjectToString': lambda o: str(o) if o else 'None',
    'Conv_StringToName': str, 'Conv_NameToString': str, 'Conv_NameToText': str, 'Conv_StringToText': str, 'Conv_TextToString': str,
    'Conv_BoolToText': lambda b: 'true' if b else 'false',
    'EqualEqual_ObjectObject': lambda a, b: a == b, 'NotEqual_ObjectObject': lambda a, b: a != b, 'IsValid': bool,
    'GetFSDGameState': lambda world: GAME_STATE, 'PostGameMessage': MESSAGES.append, 'GetTickableWhenPaused': lambda: False,
})


# S40: what a UE5 package's script calls that MATH does not answer. Only a UE5 package reaches these (ue5_of), so a 4.27
# run, and a runvm test's fake of the same name (runvm's natives win over MATH), are as they were. A struct is a dict of
# its members (runscript's) or EX_StructConst's members in order (runvm's Struct, a list); a vector's members are reals.
def _members(v, names):
    if isinstance(v, dict): return tuple(v.get(m, 0.0) for m in names.split())
    if isinstance(v, list): return tuple(list(v) + [0.0] * len(names.split()))[:len(names.split())]
    return (0.0,) * len(names.split())


def _vec(x, y, z): return {'X': x, 'Y': y, 'Z': z}
def _xyz(v): return _members(v, 'X Y Z')
def _single(v): return struct.unpack('<f', struct.pack('<f', v))[0]       # a native float result, 4 bytes


def _safe_normal(v, tolerance):
    """FVector::GetSafeNormal (Vector.h): itself when its squared length is 1, zero under the tolerance, else scaled by
    InvSqrt, which is 1 / sqrt for a double (FGenericPlatformMath::InvSqrt)."""
    x, y, z = _xyz(v)
    sq = x * x + y * y + z * z
    if sq == 1.0: return _vec(x, y, z)
    if sq < tolerance: return _vec(0.0, 0.0, 0.0)
    k = 1.0 / math.sqrt(sq)
    return _vec(x * k, y * k, z * k)


def _point_line_distance(point, origin, direction):
    """UKismetMathLibrary::GetPointDistanceToLine -> FMath::PointDistToLine (UnrealMath.cpp): the distance to the point
    on the line nearest it, along the direction's safe normal; a native float."""
    d = _xyz(_safe_normal(direction, 1e-8))
    p, o = _xyz(point), _xyz(origin)
    t = sum((pi - oi) * di for pi, oi, di in zip(p, o, d))
    return _single(math.sqrt(sum((oi + di * t - pi) ** 2 for pi, oi, di in zip(p, o, d))))


MATH5 = {
    'LessEqual_DoubleDouble': lambda a, b: a <= b, 'GreaterEqual_DoubleDouble': lambda a, b: a >= b,
    'EqualEqual_DoubleDouble': lambda a, b: a == b, 'Conv_DoubleToString': sanitize_float,
    'MakeVector': _vec, 'VSize': lambda v: math.sqrt(sum(c * c for c in _xyz(v))),
    'Dot_VectorVector': lambda a, b: sum(x * y for x, y in zip(_xyz(a), _xyz(b))),
    'Add_VectorVector': lambda a, b: _vec(*[x + y for x, y in zip(_xyz(a), _xyz(b))]),
    'Subtract_VectorVector': lambda a, b: _vec(*[x - y for x, y in zip(_xyz(a), _xyz(b))]),
    'Multiply_VectorVector': lambda a, b: _vec(*[x * y for x, y in zip(_xyz(a), _xyz(b))]),
    'Multiply_VectorFloat': lambda a, k: _vec(*[x * k for x in _xyz(a)]),      # 5.6 kept the name; k is a double
    'Normal': _safe_normal, 'GetPointDistanceToLine': _point_line_distance,
    'Conv_SoftObjectReferenceToString': lambda p: p or '',                     # a soft path is its string here
}
# ...and the natives that write through a reference parameter, which see their argument nodes as CONTAINERS do:
# FLinearColor::BreakColor (KismetMathLibrary.inl) writes each float& from the color's own members.
OUTS5 = {'BreakColor': lambda ev, store, a: [store(a[k + 1], m) for k, m in enumerate(_members(ev(a[0]), 'R G B A'))
                                             if k + 1 < len(a)] and None}
# Natives that write through a reference parameter on any engine, by (package base, import index) as MATH's keyed rows
# are: one package can import two functions of one name (FString's two Split methods). A test fills it.
OUTS = {}
# The natives above whose parameters are a native float (RC's UeApi, Engine.h), by argument index; '&' marks a float&
# the native writes. A Blueprint real is a double on 5.6, so each takes a float temp and a conversion (FloatRefRc's
# __Single0__.., MathRc's Tolerance literal): a double handed straight in is what double_into_float5 stops.
FLOAT_PARAMS5 = {'BreakColor': {1: 'R&', 2: 'G&', 3: 'B&', 4: 'A&'}, 'Normal': {1: 'Tolerance'}}


def _double_arg(n, type_of):
    """What makes argument node n a double, for double_into_float5's message; None when it is not one (or unknown)."""
    if n.op in (0x19, 0x1A): return _double_arg(n.kids[1], type_of)
    if n.op == 0x37: return 'an EX_DoubleConst'
    if n.op == 0x38 and n.val == 'FloatToDouble': return 'a FloatToDouble cast'
    if n.op in (0x1C, 0x46, 0x68) and n.val == 'Conv_FloatToDouble': return 'Conv_FloatToDouble'
    if n.op in (0, 1, 0x48) and type_of(n) == 'DoubleProperty': return 'the DoubleProperty ' + n.val
    if n.op == 0x42 and any("'%s'" % st in getattr(n, 'owner', '') for st in IMMUTABLE5):
        return 'the double member ' + n.val
    return None


def double_into_float5(name, kids, type_of):
    """Stops a 5.6 run where a native float parameter gets a double, which the game does not survive as the oracle
    would: through a float& (StepCompiledInRef hands the native the variable's own address) the native writes 4 bytes
    into the double's low half and leaves the other half, so FloatRefRc's Green would read about 1e10, not 0.5; by
    value the double's 8 bytes land in the thunk's 4-byte float. type_of(node) is a variable node's FProperty class,
    None when unknown. run() and runvm call it before any 5.6 native, whoever answers the call."""
    for k, param in FLOAT_PARAMS5.get(name, {}).items():
        what = _double_arg(kids[k], type_of) if k < len(kids) else None
        if what and param.endswith('&'):
            raise SystemExit('%s: native float& %s onto %s: the VM writes 4 bytes into an 8-byte double'
                             % (name, param[:-1], what))
        if what: raise SystemExit('%s: native float %s gets %s: the VM writes 8 bytes into a 4-byte float'
                                  % (name, param, what))


def class_props5(base):
    """name -> FProperty class of the properties of base's class (<base name>_C) on a 5.6 package, read fresh;
    {} without one. What an instance variable is, for double_into_float5."""
    import invariants
    pkg = invariants.Package(base)
    k = pkg.find(os.path.basename(base) + '_C')
    st = pkg.struct(k) if k is not None else None
    return {p.name: p.type for p in getattr(st, 'props', None) or []}


# Container library calls see their argument NODES, so an out-parm can be written. A TSet is a list of
# unique values and a TMap a dict, both in insertion order. An unset container variable reads as 0 and is
# created on first use; values are copied in, as the VM copies them.
def _made(ev, store, node, empty):
    v = ev(node)
    if v == 0:
        store(node, empty)
        v = ev(node)                # the stored object, not the copy store() was handed
    return v


def _append(ev, store, a):
    target, source = _made(ev, store, a[0], []), _made(ev, store, a[1], [])
    if source is target:            # GenericArray_Append rereads the source's length as it grows it: past the end
        raise RuntimeError('Array_Append of an array onto itself')
    target.extend(copy.deepcopy(source))


def _union(ev, store, a):
    sets = [_made(ev, store, x, []) for x in a[:3]]
    sets[2].clear()                 # GenericSet_Union empties Result first, so an input that is Result reads empty
    for v in sets[0] + sets[1]: _set_add(sets[2], copy.deepcopy(v))


def _set_filter(keep):
    """Set_Difference (keep=False) / Set_Intersection (keep=True): A's elements that B lacks / holds, Result emptied
    first as GenericSet_Difference / GenericSet_Intersect do."""
    def op(ev, store, a):
        sets = [_made(ev, store, x, []) for x in a[:3]]
        picked = [copy.deepcopy(v) for v in sets[0] if _has(sets[1], v) == keep]
        sets[2].clear()
        sets[2].extend(picked)
    return op


def _resize(arr, n):
    """Array_Resize: new elements are the inner type's default, here 0 / False."""
    del arr[max(n, 0):]
    arr.extend([0] * (n - len(arr)))


def _set(arr, i, v, size_to_fit):
    """Array_Set: past the end it grows the array only with bSizeToFit, else it logs and does nothing."""
    if i >= len(arr) and size_to_fit: _resize(arr, i + 1)
    if 0 <= i < len(arr): arr[i] = copy.deepcopy(v)


def _get(arr, i):
    """Array_Get: out of range (negative included) GenericArray_Get logs and gives the inner type's default, here 0."""
    return copy.deepcopy(arr[i]) if 0 <= i < len(arr) else 0


def checked(arr, i):
    """i, for an EX_ArrayGetByRef into arr: out of range the engine leaves no address (execArrayGetByRef), so the
    oracle stops rather than let Python wrap a negative index or raise a bare IndexError."""
    if isinstance(arr, list) and not 0 <= i < len(arr):
        raise SystemExit('ArrayGetByRef index %d out of bounds (length %d)' % (i, len(arr)))
    return i


def _has(c, v):
    """Contains: an FName or FString compares case-insensitively, as its == does (and a cooked name that differs
    from an earlier one only in case is that one's entry)."""
    low = lambda x: x.lower() if isinstance(x, str) else x
    return low(v) in map(low, c)


def _find(c, v):
    """Find: the first index whose element equals v, as _has compares, else INDEX_NONE (TArray::Find)."""
    low = lambda x: x.lower() if isinstance(x, str) else x
    return next((i for i, x in enumerate(c) if low(x) == low(v)), -1)


def _set_add(lst, v):
    """FScriptSet::Add: an element equal to v (as _has compares) is rebuilt from v in its slot, so the last spelling
    of an FName / FString wins and keeps the first one's place; else v goes last."""
    i = _find(lst, v)
    if i >= 0: lst[i] = v
    else: lst.append(v)


def _map_key(m, k):
    """(found, the key of m equal to k as _has compares)."""
    i = _find(list(m), k)
    return (True, list(m)[i]) if i >= 0 else (False, None)


def _map_add(m, k, v):
    """Map_Add / a MapConst pair: FScriptMapHelper::AddPair replaces an equal key's whole element, spelling and value,
    in its place."""
    found, old = _map_key(m, k)
    if not found: m[k] = v; return
    items = [(k, v) if x == old else (x, y) for x, y in m.items()]
    m.clear()
    m.update(items)


def _map_find(ev, store, a):
    m = _made(ev, store, a[0], {})
    found, k = _map_key(m, ev(a[1]))
    store(a[2], m[k] if found else 0)
    return found


def _map_remove(m, k):
    found, k = _map_key(m, k)
    if found: del m[k]
    return found


class Slot:
    """A TMap element in the compiler's __Slots__ view of the map's storage: its Key, and its Value, which is the map's
    own, so a store through it changes the map."""
    def __init__(s, m, k): s.m, s.k = m, k
    def __getitem__(s, f):
        if f not in ('Key', 'Value'): raise SystemExit('a read of map slot member ' + f)
        return s.k if f == 'Key' else s.m[s.k]
    def __setitem__(s, f, v):
        if f != 'Value': raise SystemExit('a store to map slot member ' + f)
        s.m[s.k] = v


class SetSlot(Slot):
    """A TSet element in the same view: its element is the slot's Key, and const. A Slot, so every view site takes it."""
    def __init__(s, v): s.v = v
    def __getitem__(s, f):
        if f != 'Key': raise SystemExit('a read of set slot member ' + f)
        return s.v
    def __setitem__(s, f, v): raise SystemExit('a store to set slot member ' + f)


class Free:
    """A free slot of a sparse array: the memory of an element it lost. Reading or writing it is a bug."""
    def __getitem__(s, f): raise SystemExit('a read of a free map slot')
    def __setitem__(s, f, v): raise SystemExit('a store to a free map slot')


class Holey(dict):
    """A map that lost elements: its sparse array has free slots at the indices `holes`. A copy is packed, as
    FMapProperty::CopyValuesInternal packs one."""
    def __init__(s, items, holes): super().__init__(items); s.holes = holes
    def __deepcopy__(s, memo): return copy.deepcopy(dict(s), memo)


class HoleySet(list):
    """A set that lost elements, as Holey is a map."""
    def __init__(s, items, holes): super().__init__(items); s.holes = holes
    def __deepcopy__(s, memo): return copy.deepcopy(list(s), memo)


def slots_of(m):
    """The __Slots__ view of a map or set: its elements in order, with a holey one's free slots among them."""
    slots = [Slot(m, k) for k in m] if isinstance(m, dict) else [SetSlot(v) for v in m] if isinstance(m, list) else []
    for i in sorted(getattr(m, 'holes', ())): slots.insert(i, Free())
    return slots


class Link:
    """A slot in the compiler's __Free__ view: a free one's FFreeListLink, whose Next names the next free slot."""
    def __init__(s, nxt): s.nxt = nxt
    def __getitem__(s, f):
        if s.nxt is None: raise SystemExit('a free-list read of a live slot')
        if f != 'Next': raise SystemExit('a read of free slot member ' + f)
        return s.nxt
    def __setitem__(s, f, v): raise SystemExit('a store to free slot member ' + f)


def view_member(m, name):
    """A member of the compiler's views of a map or set's storage (SlotView): its slots, its free count and first free
    slot, and each free slot's link, the holes chained in ascending order; None for any other name."""
    holes = sorted(getattr(m, 'holes', ()))
    if name == '__Slots__': return slots_of(m)
    if name == '__NumFree__': return len(holes)
    if name == '__FirstFree__': return holes[0] if holes else -1
    if name == '__Free__':
        links = [Link(None) for _ in slots_of(m)]
        for i, h in enumerate(holes): links[h] = Link(holes[i + 1] if i + 1 < len(holes) else -1)
        return links
    return None


def _insert(arr, v, i):
    """Array_Insert (KismetArrayLibrary.cpp GenericArray_Insert): an index outside [0, Num] inserts nothing."""
    if 0 <= i <= len(arr): arr.insert(i, v)


def _remove_at(arr, i):
    """Array_Remove, the Remove Index node (GenericArray_Remove): an index outside the array removes nothing."""
    if 0 <= i < len(arr): del arr[i]


CONTAINERS = {
    'Array_Length': lambda ev, store, a: len(_made(ev, store, a[0], [])),
    'Map_Length': lambda ev, store, a: len(_made(ev, store, a[0], {})),
    'Set_Length': lambda ev, store, a: len(_made(ev, store, a[0], [])),
    'Array_Add': lambda ev, store, a: (_made(ev, store, a[0], []).append(copy.deepcopy(ev(a[1]))), len(ev(a[0])) - 1)[1],
    'Array_Insert': lambda ev, store, a: _insert(_made(ev, store, a[0], []), copy.deepcopy(ev(a[1])), ev(a[2])),
    'Array_Remove': lambda ev, store, a: _remove_at(_made(ev, store, a[0], []), ev(a[1])),
    'Array_Get': lambda ev, store, a: store(a[2], _get(ev(a[0]) or [], ev(a[1]))),
    'Array_Append': _append,
    'Set_Union': _union,
    'Set_Difference': _set_filter(False),
    'Set_Intersection': _set_filter(True),
    'Set_ToArray': lambda ev, store, a: store(a[1], list(ev(a[0]) or [])),     # an unset set reads as 0
    'Map_Keys': lambda ev, store, a: store(a[1], list((ev(a[0]) or {}).keys())),
    'Map_Find': _map_find,
    'Map_Add': lambda ev, store, a: _map_add(_made(ev, store, a[0], {}), ev(a[1]), copy.deepcopy(ev(a[2]))),
    'Map_Remove': lambda ev, store, a: _map_remove(_made(ev, store, a[0], {}), ev(a[1])),
    'Array_Clear': lambda ev, store, a: store(a[0], []),
    'Array_Resize': lambda ev, store, a: _resize(_made(ev, store, a[0], []), ev(a[1])),
    'Array_Set': lambda ev, store, a: _set(_made(ev, store, a[0], []), ev(a[1]), ev(a[2]), ev(a[3])),
    'Set_Clear': lambda ev, store, a: store(a[0], []),
    'Map_Clear': lambda ev, store, a: store(a[0], {}),
    'Array_Contains': lambda ev, store, a: _has(_made(ev, store, a[0], []), ev(a[1])),
    'Array_Find': lambda ev, store, a: _find(_made(ev, store, a[0], []), ev(a[1])),
    'Set_Contains': lambda ev, store, a: _has(_made(ev, store, a[0], []), ev(a[1])),
    'Map_Contains': lambda ev, store, a: _has(_made(ev, store, a[0], {}), ev(a[1])),
    # Not containers, but they write their first argument: KismetNodeHelperLibrary's bit functions (KismetNodeHelperLibrary.cpp
    # 12-38). An index past 31 does nothing, and BitIsMarked tests `> 0`, so bit 31 never reads as marked.
    'BitIsMarked': lambda ev, store, a: ev(a[1]) < 32 and i32((1 << ev(a[1])) & ev(a[0])) > 0,
    'MarkBit': lambda ev, store, a: ev(a[1]) < 32 and store(a[0], i32(ev(a[0]) | 1 << ev(a[1]))),
    'ClearBit': lambda ev, store, a: ev(a[1]) < 32 and store(a[0], i32(ev(a[0]) & ~(1 << ev(a[1])))),
    'ClearAllBits': lambda ev, store, a: store(a[0], 0),
}

# No map value is one of these: a container inside a map is the Value of a wrapper struct.
BARE_CONTAINERS = {'ArrayProperty', 'SetProperty', 'MapProperty'}


_LIBRARY = {}


def library_of(base, n):
    """(package base, function) of the static script function in another /Game package of the same build that final
    call n names - a function library's static, which the engine runs on its class's default object - else None. A
    test that answers the function itself (MATH) keeps answering it."""
    if n.op not in (0x1C, 0x68) or n.own or getattr(n, 'imp', None) is None: return None
    if (base, n.imp) in MATH or n.val in MATH: return None
    key = (base, n.imp)
    if key not in _LIBRARY:
        import invariants
        hit, r = None, invariants.load(base).resolve(-n.imp - 1)
        if r:
            other, k = r
            st = other.struct(k)
            if st is not None and getattr(st, 'function_flags', 0) & 0x2000:      # FUNC_Static
                hit = (other.base, other.exports[k]['name'])
        _LIBRARY[key] = hit
    return _LIBRARY[key]


def same_case(key, k, v):
    """An EX_SwitchValue case matches by its index property's Identical: an FName's compares the comparison index, so
    a NameConst case ignores case, as EqualEqual_NameName does."""
    return str(k).lower() == str(v).lower() if key.op == 0x21 else k == v


def run(base, function, self_vars=None, **parms):
    stmts = script_of(base, function)
    at = {n.mem: i for i, n in enumerate(stmts)}
    env = {**frame_defaults(base, function), **parms}
    flow = []
    self_vars = self_vars if self_vars is not None else {}
    types = props_of(base, function)
    ue5 = ue5_of(base)
    type_of = lambda n: types.get(n.val) if n.op in (0, 0x48) else class_props5(base).get(n.val) if n.op == 1 else None

    def addressable(n):
        if n.op in (0x42, 0x6B) and n.kids[0].op not in ADDRESSABLE:
            raise SystemExit('op %02x at mem %d reads through op %02x, which leaves no address' % (n.op, n.mem, n.kids[0].op))

    def is32(v):
        return v.op == 0x1D or v.op in (0x1C, 0x46, 0x68) and v.val in INT32_RESULT or v.op in (0, 0x48) and types.get(v.val) == 'IntProperty'

    def fits(dest, v):
        if is32(v) and types.get(dest) == 'ByteProperty':
            raise SystemExit('an int32 evaluated into the 1-byte %s at mem %d' % (dest, v.mem))
        if v.op in (0x1C, 0x46, 0x68) and v.val in INT64_RESULT and types.get(dest) in ('IntProperty', 'ByteProperty'):
            raise SystemExit('an int64 evaluated into the %s %s at mem %d' % (types[dest], dest, v.mem))

    def ev(n):
        o = n.op
        addressable(n)
        if o in (0, 0x48):
            if isinstance(env.get(n.val), Unconstructed):
                raise SystemExit('%s read at mem %d, never constructed: %s lacks FUNC_HasDefaults' % (env[n.val].what, n.mem, function))
            return env.get(n.val, 0)
        if o == 1: return self_vars.get(n.val, 0)
        if o in (0x1D, 0x1E, 0x24, 0x2C, 0x35, 0x21): return n.val
        if o == 0x65: return [ev(x) for x in n.kids]                   # ArrayConst: a fresh array of its elements
        if o == 0x3F:                                                # MapConst: a fresh map, each pair Added
            v, e = {}, [ev(x) for x in n.kids]
            for k, x in zip(e[::2], e[1::2]): _map_add(v, k, x)
            return v
        if o == 0x37: return n.val                                   # P5's: a double; the LWC struct consts a dict
        if o == 0x11: return n.val[1]                                 # EX_BitFieldConst: the uint8 value of a native bitfield bool
        if o in (0x22, 0x23, 0x2B, 0x41): return copy.deepcopy(n.val)
        if o == 0x42 and n.kids[0].op == 0x6B and scratch_view(n.kids[0].kids[0]) and view_of(n.val):
            k = n.kids[0]                                            # a TArray at the address the view's element is at
            return MemArray(ev(k.kids[0].kids[0])['Data'] + ev(k.kids[1]) * view_of(k.kids[0].val)[0], view_of(n.val))
        if o == 0x42:
            s = ev(n.kids[0])
            if isinstance(s, (Slot, Free, Link)): return s[n.val]
            if n.val == 'Value': return s                            # a nested container's wrapper is its Value
            if (v := view_member(s, n.val)) is not None: return v
            # A donor member at offset 0 reads the operand's own 4 bytes: Vector.X an int32's as a float, IntPoint.X a
            # float's as an int32 (the compiler's __AsFloat__ / __FloatBits__).
            if n.val == 'X' and "'Vector'" in n.owner and isinstance(s, int) and not isinstance(s, bool):
                return struct.unpack('<f', struct.pack('<i', i32(s)))[0]
            if n.val == 'X' and "'IntPoint'" in n.owner and isinstance(s, float):
                return struct.unpack('<i', struct.pack('<f', s))[0]
            return s.get(n.val, 0) if isinstance(s, dict) else 0     # a struct is a dict; an unset member reads 0
        if o in (0x1F, 0x34): return n.val
        if o == 0x2F:                                                # an IMMUTABLE engine struct's literal: a dict
            members = IMMUTABLE[n.val][1] if n.val in IMMUTABLE else LITERAL_MEMBERS.get(n.val)
            if not members: raise SystemExit('unsupported struct literal %s at mem %d' % (n.val, n.mem))
            return dict(zip(members.split(), [ev(k) for k in n.kids]))
        if o == 0x67: return ev(n.kids[0])
        if o == 0x29: return ev(n.kids[0]) if n.kids else ''
        if o == 0x17: return SELF
        if o in (0x2A, 0x2D): return None
        if o == 0x38 and n.val == 'DoubleToFloat': return _single(ev(n.kids[0]))   # 5.6's EX_Cast of a real
        if o == 0x38 and n.val == 'FloatToDouble': return ev(n.kids[0])
        if o == 0x38:                                                # CST_ObjectToBool / CST_InterfaceToBool: not null
            if n.val not in (0x47, 0x49): raise SystemExit('unsupported PrimitiveCast %#x at mem %d' % (n.val, n.mem))
            return ev(n.kids[0]) not in (None, 0)
        # An object literal: here only a library's default object, the context a wildcard native (a container call)
        # runs in (KismetCompilerVMBackend.cpp 1222-1231), which is never null.
        if o == 0x20: return n.val
        if o in (0x19, 0x1A):                                        # a native call on another object; null skips it
            if n.kids[1].op != 0x1C: raise SystemExit('unsupported context expression op %02x' % n.kids[1].op)
            return ev(n.kids[1]) if ev(n.kids[0]) else 0
        if o == 0x25: return 0
        if o == 0x26: return 1
        if o == 0x27: return True
        if o == 0x28: return False
        if o == 0x6B and scratch_view(n.kids[0]):
            size, read, _ = view_of(n.kids[0].val)
            return read(ev(n.kids[0].kids[0])['Data'] + ev(n.kids[1]) * size)
        if o == 0x6B:
            arr = ev(n.kids[0])
            return arr[checked(arr, ev(n.kids[1]))]
        lib = library_of(base, n)                                    # or a library's static, in its own package
        if o in (0x1B, 0x45) or n.own or lib:                        # the class's own function: a frame of its own
            callee_base, fn = lib or (base, n.val)
            names = params_of(callee_base, fn)
            outs = params_of(callee_base, fn, 0x100)
            # The VM steps a reference argument with no result buffer (ProcessScriptFunction), so a constant or a
            # call there writes through null in game: it must be a variable.
            for name, a in zip(names, n.kids):
                if name in outs and a.op not in ADDRESSABLE and not (a.op in (0x19, 0x1A) and a.kids[1].op in ADDRESSABLE):
                    raise SystemExit('%s: reference parameter %s gets a non-variable (op %02x), which crashes the VM' % (n.val, name, a.op))
            # A reference parameter is the caller's variable, which the callee reads through its address (EX_LocalOutVariable,
            # ProcessScriptFunction's out-parm list): what it holds once every argument has run, not when its argument came.
            bound = [i < len(names) and names[i] in outs and read_late(a) for i, a in enumerate(n.kids)]
            vals = [None if b else copy.deepcopy(ev(a)) for b, a in zip(bound, n.kids)]
            vals = [copy.deepcopy(ev(a)) if b else v for b, a, v in zip(bound, n.kids, vals)]
            r, callee = run(callee_base, fn, {} if lib else self_vars, **dict(zip(names, vals)))
            for name, a in zip(names, n.kids):                       # a reference parameter is its argument's variable
                if name in outs and a.op in ADDRESSABLE: store(a, callee.get(name, 0))
            return r
        if o in (0x1C, 0x46, 0x68): native_refs(n)
        if o in (0x1C, 0x46, 0x68) and ue5: double_into_float5(n.val, n.kids, type_of)
        if o in (0x1C, 0x46, 0x68) and n.val in CONTAINERS: CONTAINER_CALLS.append(n.val)
        if o in (0x1C, 0x46, 0x68) and n.val == 'Map_Find' and n.kids[2].op in (0, 0x48) and types.get(n.kids[2].val) in BARE_CONTAINERS:
            # execMap_Find writes in place only into the map's value property class, and a container value is its
            # wrapper StructProperty: a bare container local is left as it was.
            return CONTAINERS[n.val](ev, lambda d, v: d is n.kids[2] or store(d, v), n.kids)
        if o in (0x1C, 0x46, 0x68) and n.val in CONTAINERS: return CONTAINERS[n.val](ev, store, n.kids)
        if o in (0x1C, 0x46, 0x68) and (base, getattr(n, 'imp', None)) in OUTS:
            return OUTS[(base, n.imp)](ev, store, n.kids)
        if o in (0x1C, 0x46, 0x68) and ue5 and n.val in OUTS5 and n.val not in MATH: return OUTS5[n.val](ev, store, n.kids)
        if o in (0x1C, 0x46, 0x68):
            fn = MATH.get((base, getattr(n, 'imp', None))) or MATH.get(n.val)    # one package can import two classes' Fn
            fn = fn or (MATH5.get(n.val) if ue5 else None)
            if fn is None: raise SystemExit('unsupported call %s (in %s of %s)' % (n.val, function, base))
            args = [ev(a) for a in n.kids]
            if n.val.endswith('_Int64Int64'):
                args = [v & 0xFFFFFFFF if is32(a) else v for a, v in zip(n.kids, args)]
            CALLS.append((n.val, tuple(args)))
            return fn(*args)
        if o == 0x69:
            # execSwitchValue compares the cases with the index where it lies, so the index is a variable; and no case
            # matching throws a script exception (a logged warning) before the default runs.
            if n.kids[0].op not in ADDRESSABLE:
                raise SystemExit('SwitchValue at mem %d: its index (op %02x) leaves no address' % (n.mem, n.kids[0].op))
            v = ev(n.kids[0])
            for key, res in n.val:
                if same_case(key, ev(key), v): return ev(res)
            raise SystemExit('SwitchValue at mem %d: no case is %r, a script exception in game' % (n.mem, v))
        raise SystemExit('unsupported expression op %02x at mem %d' % (o, n.mem))

    def store(dest, v):
        v = copy.deepcopy(v)
        addressable(dest)
        if dest.op == 0x42 and isinstance(ev(dest.kids[0]), (Slot, Free)): ev(dest.kids[0])[dest.val] = v
        elif dest.op == 0x42 and dest.val == 'Value': store(dest.kids[0], v)
        elif dest.op == 0x42: _made(ev, store, dest.kids[0], {})[dest.val] = v
        elif dest.op in (0, 0x48): env[dest.val] = v
        elif dest.op == 1: self_vars[dest.val] = v
        elif dest.op == 0x6B and scratch_view(dest.kids[0]): locate(dest)(v)
        elif dest.op == 0x6B:
            arr = ev(dest.kids[0])
            arr[checked(arr, ev(dest.kids[1]))] = v
        else: raise SystemExit('unsupported destination op %02x' % dest.op)

    def locate(dest):
        # UObject::execLet steps the destination (its struct, array and index) before the value: evaluate those now,
        # return what stores into the place they found.
        addressable(dest)
        if dest.op == 0x42 and isinstance(ev(dest.kids[0]), (Slot, Free)):
            slot = ev(dest.kids[0])
            return lambda v: slot.__setitem__(dest.val, copy.deepcopy(v))
        if dest.op == 0x42 and dest.val == 'Value': return locate(dest.kids[0])
        if dest.op == 0x42:
            s = _made(ev, store, dest.kids[0], {})
            return lambda v: s.__setitem__(dest.val, copy.deepcopy(v))
        if dest.op == 0x6B and scratch_view(dest.kids[0]):
            size, _, write = view_of(dest.kids[0].val)
            at = ev(dest.kids[0].kids[0])['Data'] + ev(dest.kids[1]) * size
            return lambda v: write(at, v)
        if dest.op == 0x6B:
            arr = ev(dest.kids[0])
            i = checked(arr, ev(dest.kids[1]))
            return lambda v: arr.__setitem__(i, copy.deepcopy(v))
        return lambda v: store(dest, v)

    pc, steps = 0, 0
    while True:
        steps += 1
        if steps > 1000000: raise SystemExit('runaway loop')
        n = stmts[pc]
        o = n.op
        nxt = pc + 1
        if o in (0xF, 0x14, 0x5F):
            if n.kids[0].op in (0, 0x48): fits(n.kids[0].val, n.kids[1])
            locate(n.kids[0])(ev(n.kids[1]))
        elif o == 6: nxt = at[n.val]
        elif o == 7:
            if not ev(n.kids[0]): nxt = at[n.val]
        elif o == 0x4C: flow.append(n.val)
        elif o == 0x4D:
            if not flow: raise SystemExit('pop from an empty flow stack')
            nxt = at[flow.pop()]
        elif o == 0x4F:
            if not ev(n.kids[0]):
                if not flow: raise SystemExit('pop from an empty flow stack')
                nxt = at[flow.pop()]
        elif o == 0x4E: nxt = at[ev(n.kids[0])]
        elif o == 4:
            r = n.kids[0]
            if r.op != 0xB: fits('ReturnValue', r)
            v = ev(r) if r.op != 0xB else None
            return (list(v) if isinstance(v, MemArray) else v), env     # execReturn copies into the result buffer
        elif o in (0xB, 0x0C): pass                                  # EX_NothingInt32 (5.6) does nothing either
        elif o in (0x31, 0x39, 0x3B):                                # empties the variable, then adds each element
            elems = [ev(e) for e in n.kids[1:]]
            if o != 0x31 and n.val != len(elems) // (2 if o == 0x3B else 1):
                raise SystemExit('op %02x at mem %d says %d elements and has %d' % (o, n.mem, n.val, len(elems)))
            v = {} if o == 0x3B else elems if o == 0x31 else []       # a set or map Adds each: an equal one is replaced
            if o == 0x3B:
                for k, x in zip(elems[::2], elems[1::2]): _map_add(v, k, x)
            elif o == 0x39:
                for e in elems: _set_add(v, e)
            store(n.kids[0], v)
        elif o in (0x1B, 0x45, 0x1C, 0x46, 0x68, 0x19, 0x1A): ev(n)
        elif o == 0x53: raise SystemExit('ran off the end of the script')
        else: raise SystemExit('unsupported statement op %02x at mem %d' % (o, n.mem))
        pc = nxt


def main():
    base, fn = sys.argv[1], sys.argv[2]
    parms = {}
    for a in sys.argv[3:]:
        k, v = a.split('=', 1)
        parms[k] = float(v) if '.' in v else int(v)
    r, env = run(base, fn, **parms)
    print(r)


if __name__ == "__main__":
    main()
