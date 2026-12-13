#!/usr/bin/env python3
"""bpdecomp's writer and entry point: each asset as C++ declarations and bodies, the umbrella header, the Assets.h of
UE_ASSET_AT lines, the raw packages copied out, NOTES.md. Usage: see bpdecomp.py."""
import argparse, os, re, shutil, struct, sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import invariants
import bpdecomp_flow as F
import bpdecomp_body as B
from bpdecomp_model import *
from bpdecomp import Run, Ctx, Values, CallInfo, instanced_export
from bpdecomp_emit_util import split_top

HEADER_BANNER = '// Decompiled from %s by AssetGen/tools/bpdecomp.py; edit freely, it is source now.\n'


def ns_open(ns):
    return 'namespace %s {\n' % '::'.join(ns) if ns else ''


def ns_close(ns):
    return '}   // namespace %s\n' % '::'.join(ns) if ns else ''


REP_CONDS = ['None', 'InitialOnly', 'OwnerOnly', 'SkipOwner', 'SimulatedOnly', 'AutonomousOnly', 'SimulatedOrPhysics',
             'InitialOrOwner', 'Custom', 'ReplayOrOwner', 'ReplayOnly', 'SimulatedOnlyNoReplay',
             'SimulatedOrPhysicsNoReplay', 'SkipReplay', 'Never']     # ELifetimeCondition
ZERO = ('0', 'false', 'FName()', '""', '0.0f', '{}', 'nullptr', 'FDateTime(0)', '0ULL', '(int64)0')


def designated(v):
    """(type, [(field, value)]) of a `T{.a = x, ...}` initializer, or None."""
    m = re.fullmatch(r'([\w:]+)\{(\..*)\}', v, re.S)
    if not m: return None
    return m.group(1), [tuple(p[1:].split(' = ', 1)) for p in split_top(m.group(2))]


def is_zero(v):
    d = designated(v)
    return v in ZERO or (d is not None and all(is_zero(x) for _f, x in d[1]))


def field_assigns(lhs, v, partial=False, skip_zero=False):
    """`lhs = v;` as statements; a native struct's designated initializer (an aggregate to the compiler only for a
    mod struct) becomes one assignment per field. `partial`: a mod struct's too - a value read over an archetype's
    (an inherited default, a component template) holds only the members that differ from it, which the constructor says
    member by member; braces would give the others the struct's own defaults instead."""
    if partial and re.fullmatch(r'[\w:]+\{\}', v): return []     # a struct tag holding no member: nothing differs
    d = designated(v)
    if d is None or ('::' in d[0] and not partial): return [] if skip_zero and is_zero(v) else ['%s = %s;' % (lhs, v)]
    return [x for f, val in d[1] for x in field_assigns('%s.%s' % (lhs, f), val, partial, skip_zero)]   # a tag holds only what differs


class Out:
    """One asset's output: its header text, its .cpp text (or None), the mod assets its declaration needs complete."""
    def __init__(s, a):
        s.a, s.header, s.cpp, s.deps, s.fwd = a, '', None, set(), set()
        s.cooked = None         # why the class ships as its cooked package (UE_COOKED), or None


def emit_enum(run, a):
    o = Out(a)
    lines = [HEADER_BANNER % a.path, '#pragma once\n', ns_open(a.ns)]
    lines.append('enum class %s : uint8 {\n' % a.cpp)
    raw = run.enum_raw(a)
    disp = run.model.display_names(a)
    keep = []
    for (name, v), r in zip(run.enum_entries(a), raw):
        lines.append('    %s = %d,\n' % (name, v))
        if name != r or disp.get(r, r) != name:
            keep.append('%s=%s' % (name, r) + ('=' + disp[r] if r in disp and disp[r] != name else ''))
    # the sentinel the engine adds, which a default may hold (EEE's ETemperature_MAX, its "unset")
    lines.append('    %s_MAX = %d,\n' % (a.cpp, max([v for _, v in run.enum_entries(a)] + [-1]) + 1))
    lines.append('};\nUE_ENUM(%s);\n' % a.cpp)
    if keep:      # the names the editor cooked it with, which kept assets and saved games hold, and its display names
        lines.append('static constexpr const char* %s__UeEnumNames = %s;\n' % (a.cpp, B.cstring('|'.join(keep))))
    lines.append(ns_close(a.ns))
    o.header = ''.join(lines)
    return o


class AssetEmit:
    """A standalone asset whose objects are all tags (a Cascade UParticleSystem) as a UE_ASSET_DEFAULTS block: each object
    under it a UE_INSTANCED local, declared (outer first) before the first statement that points at it, then its own
    tags. The asset's tags come last, so its `Emitters = {...}` pulls in the tree. An object nothing points at is
    written too, except a distribution: DRG's cook keeps a baked one's object, which nothing reads. LODValidity is not
    written: AssetGen derives it from the LOD levels."""
    DERIVED = ('LODValidity',)

    def __init__(s, run, a):
        s.run, s.a, s.pkg = run, a, a.pkg
        s.cx = Ctx(run, a)
        s.cx.instanced, s.cx.all_instanced = s.instanced, True
        s.lines, s.locals = [], {}

    def member_dim(s, cls, name):
        """The length of a tag's member as a C array on the class or a parent, or 0 for any other member."""
        c = cls
        while c:
            n = s.run.api.member_dim(c, name)
            if n: return n
            c = s.run.api.bases.get(c)
        return 0

    def member(s, cls, name):
        """A tag's member as UeApi spells it on the class or a parent: the tag holds the FName's first spelling, which
        may differ in case (`Lifetime` for UParticleModuleLifetime's `LifeTime`)."""
        c = cls
        while c:
            hit = s.run.api.members(c).get(name.lower())
            if hit: return hit
            c = s.run.api.bases.get(c)
        return ident(name)

    def enum_bytes(s, cls, t):
        """An array of enum bytes (TArray<EObjectTypeQuery>) as its enumerators, or None. Its tag names no enum, so the
        type is UeApi's; Values alone would write bare numbers, which C++ will not convert to the enum."""
        if t['type'] != 'ArrayProperty' or t.get('inner') != 'ByteProperty': return None
        c, ty = cls, None
        while c and not ty: ty, c = s.run.api.member_type(c, t['name']), s.run.api.bases.get(c)
        m = re.match(r'TArray<\s*(?:TEnumAsByte<\s*)?(E\w+)\s*>?\s*>$', ty or '')
        b = bytes(t['value'])
        n = struct.unpack_from('<i', b)[0]
        if not m or not n: return None
        e = m.group(1)
        if len(b) == 4 + 8 * n:      # each its enumerator's FName (TEnumAsByte serializes so)
            return '{%s}' % ', '.join('%s::%s' % (e, Values.name_at(None, s.pkg, b, 4 + 8 * k).split('::')[-1]) for k in range(n))
        if len(b) == 4 + n:
            return '{%s}' % ', '.join(s.cx.cenum_entry(e, x) or '(%s)%d' % (e, x) for x in b[4:])
        return None

    # Bools AssetGen starts at the editor's value when the source leaves them unset (Cascade.cpp kBoolStarts), each
    # with its class default: a cooked module without the tag holds the class default, so the source must say it.
    BOOL_STARTS = (('UParticleModuleRequired', 'bUseLegacyEmitterTime', 'true'),
                   ('UParticleModuleAccelerationBase', 'bAlwaysInWorldSpace', 'false'))

    def class_defaults(s, cls, tags, lhs):
        chain, c = [], cls
        while c: chain.append(c); c = s.run.api.bases.get(c)
        have = {t['name'].lower() for t in tags}
        for owner, member, default in s.BOOL_STARTS:
            if owner in chain and member.lower() not in have: s.lines.append('%s%s = %s;' % (lhs, member, default))

    def tags(s, i, lhs):
        vals = Values(s.cx)     # its own: one mid-container (Emitters = {...}) writes elements whole
        cls = s.run.types.cls(s.pkg, s.pkg.exports[i]['cls'], s.a)
        tags = s.pkg.tags(i)
        for t in tags:
            if t['name'] in s.DERIVED: continue
            # a C array's elements, a tag each by index (DistributionVectorParticleParameter::ParamModes[3])
            dim = s.member_dim(cls, t['name'])
            if not dim and (t.get('index') or sum(x['name'] == t['name'] for x in tags) > 1):
                if not t.get('index'):
                    s.cx.notes.append('%s: default %s not rendered (a C array UeApi does not declare)' % (s.a.path, t['name']))
                continue
            v = s.enum_bytes(cls, t) or vals.tag(s.pkg, t, None, s.a)
            at = '[%d]' % t.get('index', 0) if dim else ''
            if v is not None: s.lines += field_assigns(lhs + s.member(cls, t['name']) + at, v, partial=True)
        s.class_defaults(cls, tags, lhs)

    def instanced(s, i):
        if i in s.locals: return s.locals[i]
        e = s.pkg.exports[i]
        o = e['outer'] - 1
        outer = 'this' if o == s.a.export else s.instanced(o)
        cls = s.run.types.cls(s.pkg, e['cls'], s.a)
        local, n = ident(e['name']), 2
        while local in s.locals.values() or local == 'this' or local.lower() in s.own_members():
            local, n = '%s_%d' % (ident(e['name']), n), n + 1
        s.locals[i] = local
        s.lines.append('%s *%s = UE_INSTANCED(%s, %s, %s);' % (cls, local, cls, outer, B.cstring(e['name'])))
        s.tags(i, local + '->')
        return local

    HANDLE = re.compile(r'FNiagaraEmitterHandle\((FGuid\([^)]*\)), ("[^"]*"|FName\(\)), (true|false), "([^"]*)", (\w+)\)')

    def disabled_emitters(s):
        """A Niagara system's disabled emitter, which the cook left out (its handle's Instance null), as a UE_INSTANCED
        stand-in AssetGen leaves out again: its name, and the sim target and persistent IDs its compiled data kept
        (UNiagaraSystem's EmitterCompiledData, after the tags), which AssetGen works out from it."""
        pkg, i = s.pkg, s.a.export
        at = next((k for k, l in enumerate(s.lines) if l.startswith('EmitterHandles = ')), None)
        if pkg.class_of(i + 1) != 'NiagaraSystem' or at is None: return
        b, o = bytes(pkg.blob(i)), pkg.tags(i).end + 4
        if len(b) < o + 4: return
        vals, kept, count = Values(s.cx), [], struct.unpack_from('<i', b, o)[0]
        o += 4
        for _ in range(count):
            tags, o = vals.read_tags(pkg, b, o)
            d = next((t for t in tags if t['name'] == 'DataSetCompiledData'), None)
            inner = vals.read_tags(pkg, bytes(d['value']), 0)[0] if d else []
            sim = next((vals.name_at(pkg, bytes(t['value']), 0) for t in inner if t['name'] == 'SimTarget'), '')
            kept.append((sim.split('::')[-1], any(t['name'] == 'bRequiresPersistentIDs' and t['bool'] for t in inner)))
        add, k = [], [0]

        def stand_in(m):
            n, k[0] = k[0], k[0] + 1
            if m.group(3) != 'false' or m.group(5) != 'nullptr' or n >= len(kept): return m.group(0)
            local, j = ident(m.group(4)), 2
            while local in s.locals.values() or local.lower() in s.own_members(): local, j = '%s_%d' % (ident(m.group(4)), j), j + 1
            s.locals[('disabled', n)] = local
            add.append('UNiagaraEmitter *%s = UE_INSTANCED(UNiagaraEmitter, this, %s);' % (local, B.cstring(m.group(4) + '_Disabled')))
            add.append('%s->UniqueEmitterName = %s;' % (local, B.cstring(m.group(4))))
            if kept[n][0] and kept[n][0] != 'CPUSim': add.append('%s->SimTarget = ENiagaraSimTarget::%s;' % (local, kept[n][0]))
            if kept[n][1]: add.append('%s->bRequiresPersistentIDs = true;' % local)
            return m.group(0)[:-len('nullptr)')] + local + ')'
        s.lines[at] = s.HANDLE.sub(stand_in, s.lines[at])
        s.lines[at:at] = add

    def own_members(s):
        """The asset class's members (its bases' too), lowercased: a local of one's name would hide it, and
        `SystemSpawnScript = SystemSpawnScript;` assign the local to itself."""
        if not hasattr(s, '_own'):
            s._own, c = set(), s.run.types.cls(s.pkg, s.pkg.exports[s.a.export]['cls'], s.a)
            while c: s._own |= set(s.run.api.members(c)); c = s.run.api.bases.get(c)
        return s._own

    def emit(s):
        a, pkg = s.a, s.pkg
        o = Out(a)
        s.tags(a.export, '')
        s.disabled_emitters()
        for i, e in enumerate(pkg.exports):
            if i == a.export or i in s.locals or not e['outer']: continue
            if pkg.class_of(i + 1).startswith('Distribution'): continue
            s.instanced(i)
        cls = s.run.types.cls(pkg, pkg.exports[a.export]['cls'], a)
        o.header = ''.join([HEADER_BANNER % a.path, '#pragma once\n', ns_open(a.ns),
                            'UE_ASSET_DEFAULTS(%s, %s) {\n' % (cls, a.cpp), ''.join('  %s\n' % l for l in s.lines), '}\n',
                            # a name C++ cannot spell (P_Tri-Jaw_...) cooks under its own by the marker
                            'static constexpr const char *%s__UeName = %s;\n' % (a.cpp, B.cstring(a.name)) if a.cpp != a.name else '',
                            ns_close(a.ns)])
        return o


def emit_particles(run, a):
    return AssetEmit(run, a).emit()


def prop_decl(run, a, p, cur=None):
    return '%s %s' % (run.types.of(a.pkg, p, cur or a), ident(authored(p.name)))


def deps_of_type(run, pkg, p, out):
    """Mod assets a member of property p needs declared in full first: by-value structs, enums, inside containers."""
    if p.type == 'StructProperty' or (p.type == 'ByteProperty' and p.ref) or p.type == 'EnumProperty':
        idx = p.ref if p.type != 'EnumProperty' else p.enum
        a = run.model.asset_of_object(pkg.path(idx))
        if a: out.add(a.path)
    for q in p.subs: deps_of_type(run, pkg, q, out)


def emit_struct(run, a):
    o = Out(a)
    st = a.pkg.struct(a.export)
    vals = Values(Ctx(run, a))
    defaults = {t['name']: t for t in (getattr(st, 'defaults', None) or [])}
    lines = [HEADER_BANNER % a.path, '#pragma once\n', ns_open(a.ns), 'struct %s {\n    UE_STRUCT;\n' % a.cpp]
    for p in st.props:
        deps_of_type(run, a.pkg, p, o.deps)
        init = ''
        t = defaults.get(p.name)
        if t is not None:
            v = vals.tag(a.pkg, t, p, a)
            if v is not None and not is_zero(v): init = ' = ' + v
        lines.append('    %s%s;\n' % (prop_decl(run, a, p), init))
    # the members' editor names, `Kills_3_<guid>`, which kept assets and saved games hold
    lines.append('private:\n    struct UeMarkers {\n%s    };\n' % ''.join(
        '        static constexpr const char* %s__UeName = "%s";\n' % (ident(authored(p.name)), p.name) for p in st.props))
    lines.append('};\n')
    lines.append(ns_close(a.ns))
    o.header = ''.join(lines)
    return o


def func_exports(a):
    pkg = a.pkg
    out = []
    for i, e in enumerate(pkg.exports):
        if e['outer'] != a.export + 1: continue
        k = pkg.class_of(i + 1)
        if k in ('Function', 'DelegateFunction') and not pkg.struct(i).function_flags & FUNC_Delegate:
            out.append((i, k))        # a dispatcher's signature is its UE_DISPATCHER line; a bound event (BndEvt__) is a method
    return out


def param_ident(name):
    """A parameter's C++ name: the editor's hidden `__WorldContext` is `WorldContextObject`, which AssetGen takes for the
    world context; anything else as ident() spells it."""
    return 'WorldContextObject' if name == '__WorldContext' else ident(name)


def signature(run, a, i, st, name=None, cls_prefix=None, static=None):
    """`Ret Name(params)` of function export i, and the return property's name."""
    ret, ps, retname = 'void', [], None
    for p in st.props:
        if not p.flags & CPF_Parm: continue
        ty = run.types.of(a.pkg, p, a)
        if p.flags & CPF_ReturnParm: ret = ty; retname = p.name; continue
        if p.flags & CPF_OutParm and not p.flags & CPF_ConstParm: ty += '&'
        elif p.flags & CPF_ReferenceParm or (p.flags & CPF_OutParm and p.flags & CPF_ConstParm):
            ty = '%s const&' % ty if ty.endswith('*') else 'const %s&' % ty
        ps.append('%s %s' % (ty, param_ident(p.name)))
    fname = (cls_prefix + '::' if cls_prefix else '') + ident(name or a.pkg.exports[i]['name'])
    return '%s %s(%s)' % (ret, fname, ', '.join(ps)), retname, ret


class ClassEmit:
    def __init__(s, run, a):
        s.run, s.a, s.pkg = run, a, a.pkg
        s.cx = Ctx(run, a)
        s.st = a.pkg.struct(a.export)
        s.out = Out(a)
        s.methods = []        # (access, decl, body lines or None)
        s.members = []        # (access, text)
        s.extra_members = []
        s.ucs = []            # statements for UserConstructionScript (components the mod declares)
        s.defaults = []       # the default constructor's statements
        s.markers = []        # UeMarkers lines
        s.const_dropped = []  # Const functions declared without const
        s.notes = run.notes
        s.notes_from = len(run.notes)
        s.inst_locals = {}    # an instanced object's export -> the constructor's local holding it
        s.cx.instanced = s.instanced

    def run_all(s):
        a, pkg, st = s.a, s.pkg, s.st
        funcs = func_exports(a)
        ug = next((i for i, k in funcs if pkg.exports[i]['name'].startswith('ExecuteUbergraph_')), None)
        s.cx.ubergraph = ug
        if ug is not None:
            s.cx.frame_props = {p.name: p for p in pkg.struct(ug).props}
        s.ug_stmts = pkg.script(ug) if ug is not None else None
        dispatchers = {}
        for p in st.props:
            if p.type in ('MulticastInlineDelegateProperty', 'MulticastDelegateProperty'): dispatchers[p.name] = p
        s.components()
        s.widget_layout()
        s.member_props(dispatchers)
        s.functions(funcs, ug, dispatchers)
        s.class_defaults()
        if s.a.kind != 'widget': s.defaults += s.component_bindings()
        return s.write()

    # -- members

    def member_props(s, dispatchers):
        own_defaults = s.cdo_tags()
        vals = Values(s.cx)
        for p in s.st.props:
            if p.name == 'UberGraphFrame': continue
            if p.name in s.component_vars or p.name in s.widget_vars: continue
            if p.name in dispatchers:
                sig = s.run.types.params(s.pkg, p.ref, s.a)
                ps = ', '.join('%s %s' % (t, ident(n)) for t, n, _ in sig[1]) if sig else ''
                s.members.append(('public', 'UE_DISPATCHER(%s%s);' % (ident(p.name), ', ' + ps if ps else '')))
                continue
            deps_of_type(s.run, s.pkg, p, s.out.deps)
            init = ''
            t = own_defaults.pop(p.name, None)
            if t is not None:
                v = vals.tag(s.pkg, t, p, s.a)
                d = designated(v) if v is not None else None
                if v is None or is_zero(v): pass
                elif d is not None and d[0].split('::')[-1] not in {x.cpp for x in s.run.model.assets.values()
                                                                    if x.kind == 'struct'}:
                    # a native struct is no aggregate, and AssetGen takes a variable's own default as its initializer
                    # only: what the cooked default sets past zero is the note's to check against the struct's own
                    left = field_assigns(ident(p.name), v, skip_zero=True)
                    if left:
                        s.notes.append('%s: variable %s has a native struct default C++ cannot initialize, dropped: %s'
                                       % (s.a.path, p.name, ' '.join(left)))
                else: init = ' = ' + v
            cpp = ident(p.name)
            if cpp != p.name: s.markers.append('static constexpr const char* %s__UeName = %s;' % (cpp, B.cstring(p.name)))
            ty = s.run.types.of(s.pkg, p, s.a)
            if p.flags & CPF_Net:
                notify = p.notify if p.notify and p.notify != 'None' else None
                cond = REP_CONDS[p.cond] if 0 < p.cond < len(REP_CONDS) else None
                macro = 'UE_REPLICATED' + ('_USING' if notify else '') + ('_IF' if cond else '')
                args = [ty, cpp] + ([ident(notify)] if notify else []) + ([cond] if cond else [])
                s.members.append(('public', '%s(%s)%s;' % (macro, ', '.join(args), init)))
            else:
                s.members.append(('public', '%s %s%s;' % (ty, cpp, init)))
        subs = {}                # a default subobject's export -> the inherited member that points at it
        for name, t in own_defaults.items():
            if name == 'UberGraphFrame': continue
            sub = s.subobject_of(t)
            if sub is not None:
                subs.setdefault(sub, name)
                continue
            if s.a.kind == 'widget' and name in ('bHasScriptImplementedTick', 'bHasScriptImplementedPaint'):
                continue                # AssetGen sets both from the class's own Tick and OnPaint, as the compiler does
            v = vals.tag(s.pkg, t, s.inherited_prop(name), s.a)
            if v is None: continue
            cpp = s.member_cpp(name)
            if cpp is None:     # the engine skips a tag of a property the class no longer has
                s.notes.append('%s: inherited default %s, which no parent declares (to AssetGen) any more; dropped'
                               % (s.a.path, name))
                continue
            s.defaults += field_assigns(cpp, v, partial=True)
        s.inherited_components(subs)

    def member_cpp(s, name):
        """An inherited member as the declaring class spells it: a tag carries the engine's name, which a UeApi header
        may spell in another case (Temperature, `temperature`) or rename (`X__UeName`)."""
        low = name.lower()
        for cn in s.run.model.ancestors(s.a.cpp)[1:]:
            mine = [x for x in s.run.model.assets.values() if x.cpp == cn and x.kind in ('class', 'widget')]
            if mine:
                x = mine[0]
                st = x.pkg.struct(x.export)
                names = [p.name for p in st.props] if st else []
                for i, e in enumerate(x.pkg.exports):
                    if x.pkg.class_of(i + 1) == 'SCS_Node':
                        t = {tt['name']: tt for tt in x.pkg.tags(i)}.get('InternalVariableName')
                        if t: names.append(x.pkg.names[struct.unpack('<i', bytes(t['value'])[:4])[0]])
                hit = next((n for n in names if n.lower() == low), None)
                if hit: return ident(hit)
                continue
            hit = s.run.api.members(cn).get(low)
            if hit: return hit
        return None

    def subobject_of(s, t):
        """The export a CDO's object tag points at when it is one of this class's own subobjects (a default subobject
        under the CDO, a component template under the class), else None. The engine sets such a pointer itself as it
        makes the object, so it is no default to restate."""
        if t['type'] != 'ObjectProperty' or len(bytes(t['value'])) != 4: return None
        idx = struct.unpack('<i', bytes(t['value']))[0]
        if idx <= 0 or instanced_export(s.pkg, idx - 1): return None
        outer = s.pkg.exports[idx - 1]['outer']
        return idx - 1 if outer in (s.st.cdo, s.a.export + 1) and outer else None

    def inherited_components(s, subs):
        """The defaults of components this class inherits, as `Comp->Field = value;`: a native parent's default
        subobject, under the CDO, named by the member that points at it; and a parent Blueprint's SCS component, an
        override template `<Var>_GEN_VARIABLE` under the class (UInheritableComponentHandler's record)."""
        pkg, cdo = s.pkg, s.st.cdo
        for i, e in enumerate(pkg.exports):
            if cdo and e['outer'] == cdo:
                name = subs.get(i)
                if name is None:
                    if pkg.tags(i) and not instanced_export(pkg, i):     # an instanced one is written where it is pointed at
                        s.notes.append('%s: default subobject %s has defaults but no member points at it; dropped'
                                       % (s.a.path, e['name']))
                    continue
                s.object_defaults(i, s.member_cpp(name) or ident(name))
            elif e['outer'] == s.a.export + 1 and e['name'].endswith('_GEN_VARIABLE') and i + 1 not in s.own_templates \
                    and pkg.class_of(i + 1) not in ('SCS_Node', 'SimpleConstructionScript'):
                var = e['name'][:-len('_GEN_VARIABLE')]
                cpp = s.member_cpp(var)
                if cpp is None:     # the engine skips a record whose parent node is gone: a game update removed it
                    s.notes.append('%s: overrides inherited component %s, which no parent declares any more; dropped'
                                   % (s.a.path, var))
                    continue
                s.object_defaults(i, cpp)

    def object_defaults(s, i, cpp):
        """Export i's tags, a component's values over its archetype, as `cpp->Field = value;` lines. A pointer to one
        of the class's own subobjects (AttachParent) is the engine's, and CreationMethod is set as it makes the
        component; neither is restated."""
        vals = Values(s.cx)
        cn = s.pkg.class_of(i + 1)
        h = s.run.api.header_of(cn) if not any(x.cpp == cn[:-2] for x in s.run.model.assets.values()) else None
        if h: s.run.extra_includes.setdefault(s.a.mod.name, set()).add(h)
        for t in s.pkg.tags(i):
            if t['name'] in ('CreationMethod', 'UCSSerializationIndex', 'UCSModifiedProperties'): continue
            if t['type'] == 'ObjectProperty' and len(bytes(t['value'])) == 4:
                idx = struct.unpack('<i', bytes(t['value']))[0]
                if idx > 0 and s.pkg.exports[idx - 1]['outer'] in (s.st.cdo, s.a.export + 1) \
                        and not instanced_export(s.pkg, idx - 1): continue
            v = vals.tag(s.pkg, t, s.class_prop(s.pkg.exports[i]['cls'], t['name']), s.a)
            if v is not None: s.defaults += field_assigns('%s->%s' % (cpp, s.field_cpp(i, t['name'])), v, partial=True)

    def field_cpp(s, i, name):
        """Member `name` of export i's class as its UeApi header spells it: a tag carries the engine's name, which the
        header may spell in another case (a ResourceReward's Amount, `amount`)."""
        low = name.lower()
        for cn in s.run.model.ancestors(s.run.types.cls(s.pkg, s.pkg.exports[i]['cls'], s.a).split('::')[-1]):
            hit = s.run.api.members(cn).get(low)
            if hit: return hit
        return ident(name)

    def instanced(s, i):
        """Export i, an object instanced in the defaults, as the constructor's local holding it: its NewObject line and
        its own tags go in first, before the default that points at it, and an object under it before its own line that
        does. Its outer is `this`, the component whose template holds it, or another such local."""
        if i in s.inst_locals: return s.inst_locals[i]
        pkg, e = s.pkg, s.pkg.exports[i]
        o = e['outer'] - 1
        oe = pkg.exports[o]
        if o + 1 == s.st.cdo: outer = 'this'
        elif instanced_export(pkg, o): outer = s.instanced(o)
        elif oe['name'].endswith('_GEN_VARIABLE'):
            var = oe['name'][:-len('_GEN_VARIABLE')]
            outer = ident(var) if var in s.component_vars else (s.member_cpp(var) or ident(var))
        else:       # a default subobject: the member of the CDO that points at it
            tag = next((t for t in pkg.tags(s.st.cdo - 1) if t['type'] == 'ObjectProperty' and len(bytes(t['value'])) == 4
                        and struct.unpack('<i', bytes(t['value']))[0] == o + 1), None)
            if tag is None: raise ValueError('instanced %s is under %s, which no member points at' % (e['name'], oe['name']))
            outer = s.member_cpp(tag['name']) or ident(tag['name'])
        cls = s.run.types.cls(pkg, e['cls'], s.a)
        local, n = ident(e['name']), 2
        while local in s.inst_locals.values(): local, n = '%s_%d' % (ident(e['name']), n), n + 1
        s.inst_locals[i] = local
        h = s.run.api.header_of(cls)
        if h: s.run.extra_includes.setdefault(s.a.mod.name, set()).add(h)
        s.defaults.append('%s *%s = NewObject<%s>(%s, %s);' % (cls, local, cls, outer, B.cstring(e['name'])))
        s.object_defaults(i, local)
        return local

    def class_prop(s, cls, name):
        """Property `name` of the Blueprint class the FPackageIndex cls names, or of a parent of it; None for a native
        one, whose members the tags' own types render."""
        at = s.pkg.resolve(cls)
        st = at and at[0].struct(at[1])
        if st is None: return None
        p = next((q for q in st.props if q.name == name), None)
        if p:
            def mark(q):
                q._tpkg = at[0]
                for r in q.subs or []: mark(r)
            mark(p)
            return p
        return s.inherited_prop(name, st, at[0])

    def inherited_prop(s, name, st=None, pkg=None):
        st = st or s.st
        pkg = pkg or s.pkg
        while st is not None and st.super:
            at = pkg.resolve(st.super)
            if not at: return None
            pkg, k = at
            st = pkg.struct(k)
            p = next((q for q in st.props if q.name == name), None)
            if p:       # its type's indices (a struct's, an enum's) are that parent's package's, as struct_members marks
                def mark(q):
                    q._tpkg = pkg
                    for r in q.subs or []: mark(r)
                mark(p)
                return p
        return None

    def cdo_tags(s):
        cdo = s.st.cdo
        if not cdo: return {}
        return {t['name']: t for t in s.pkg.tags(cdo - 1)} if cdo > 0 else {}

    def components(s):
        s.component_vars = set()
        s.own_templates = set()
        pkg = s.pkg
        scs = next((i for i, e in enumerate(pkg.exports) if pkg.class_of(i + 1) == 'SimpleConstructionScript'
                    and e['outer'] == s.a.export + 1), None)
        if scs is None: return
        nodes = [i for i, e in enumerate(pkg.exports) if pkg.class_of(i + 1) == 'SCS_Node']
        for i in nodes:
            tags = {t['name']: t for t in pkg.tags(i)}
            var = s.name_tag(tags.get('InternalVariableName'))
            cls_idx = struct.unpack('<i', bytes(tags['ComponentClass']['value'])[:4])[0] if 'ComponentClass' in tags else 0
            tmpl = struct.unpack('<i', bytes(tags['ComponentTemplate']['value'])[:4])[0] if 'ComponentTemplate' in tags else 0
            cls = s.run.types.cls(pkg, cls_idx, s.a)
            s.component_vars.add(var)
            cpp = ident(var)
            is_mod = s.run.model.asset_of_object(pkg.path(cls_idx)) is not None
            if var == 'DefaultSceneRoot' and cls == 'USceneComponent':
                continue                       # AssetGen gives an actor with no scene component this same root
            if cpp != var: s.markers.append('static constexpr const char* %s__UeName = %s;' % (cpp, B.cstring(var)))
            if 'VariableGuid' in tags:      # the node's guid, which a subclass's override record names it by
                s.markers.append('static constexpr const char* %s__UeScsNode = "%s";'
                                 % (cpp, bytes(tags['VariableGuid']['value'])[:16].hex()))
            s.members.append(('public', '%s* %s;' % (cls, cpp)))
            s.defaults.append('%s = CreateDefaultSubobject<%s>(%s);' % (cpp, cls, B.cstring(cpp)))
            if tmpl > 0:
                s.own_templates.add(tmpl)
                s.object_defaults(tmpl - 1, cpp)

    # -- a widget class: its tree, its widgets' event bindings and its animations (S39)

    LAYOUT_TAGS = {'Slot', 'Slots', 'bIsVariable', 'Parent', 'Content'}     # the tree's links, which the layout makes
    CHANNELS = {('Translation', 0): 'Translation.X', ('Translation', 1): 'Translation.Y', ('Rotation', 0): 'Angle',
                ('Scale', 0): 'Scale.X', ('Scale', 1): 'Scale.Y', ('Shear', 0): 'Shear.X', ('Shear', 1): 'Shear.Y'}

    def component_bindings(s):
        """The class's ComponentDelegateBinding, one `Comp->Delegate.Add(this, &C::F);` per entry: the line of a widget's
        layout, or of an actor's constructor (the editor's component-bound events)."""
        pkg, ci = s.pkg, s.a.export + 1
        cdb = next((i for i, e in enumerate(pkg.exports) if e['outer'] == ci and pkg.class_of(i + 1) == 'ComponentDelegateBinding'), None)
        return ['%s->%s.Add(this, &%s::%s);' % (ident(b['ComponentPropertyName']), ident(b['DelegatePropertyName']), s.a.cpp,
                                                ident(b['FunctionNameToBind']))
                for b in (s.struct_list(cdb, 'ComponentDelegateBindings') if cdb is not None else [])]

    def widget_layout(s):
        """A widget class as AssetGen's widget layout: a UE_WIDGET for each widget of the tree, the root first and each
        panel before what it holds, and a UE_ANIMATION for each animation; a constructor that adds each widget to its
        panel and sets the members of each widget and slot, binds the widgets' events and keys the animations. The
        variables these are, are left out of member_props."""
        s.widget_vars, s.ctor = set(), []
        if s.a.kind != 'widget': return
        pkg, a, ci = s.pkg, s.a, s.a.export + 1
        ref = lambda t: struct.unpack('<i', bytes(t['value'])[:4])[0]
        def refs(t):
            v = bytes(t['value']) if t else b'\0\0\0\0'
            return list(struct.unpack_from('<%di' % struct.unpack_from('<i', v)[0], v, 4))
        vals = Values(s.cx)
        decls = []
        def assign(lhs, t):
            v = vals.tag(pkg, t, None, a)
            if v is not None: s.ctor.extend(field_assigns(lhs, v))
        def uses(cls_idx):          # a mod widget class nested here: its header first, for its members
            o = s.run.model.asset_of_object(pkg.path(cls_idx))
            if o is not None: s.out.deps.add(o.path)
        tree = next((i for i, e in enumerate(pkg.exports) if e['outer'] == ci and pkg.class_of(i + 1) == 'WidgetTree'), None)
        placed = set()
        def walk(w):
            placed.add(w)
            e = pkg.exports[w]
            name = ident(e['name'])
            uses(e['cls'])
            decls.append('UE_WIDGET(%s, %s);' % (s.run.types.cls(pkg, e['cls'], a), name))
            s.widget_vars.add(e['name'])
            for t in pkg.tags(w):
                if t['name'] not in s.LAYOUT_TAGS: assign('%s->%s' % (name, ident(t['name'])), t)
            for sl in refs(pkg.tag(w, 'Slots')):
                tags = pkg.tags(sl - 1)
                child = ref(next(t for t in tags if t['name'] == 'Content')) - 1
                cname = ident(pkg.exports[child]['name'])
                own = [t for t in tags if t['name'] not in s.LAYOUT_TAGS]
                if own:
                    scls = s.run.types.cls(pkg, pkg.exports[sl - 1]['cls'], a)
                    local = cname + '_Slot'
                    s.ctor.append('%s *%s = Cast<%s>(%s->AddChild(%s));' % (scls, local, scls, name, cname))
                    for t in own: assign('%s->%s' % (local, ident(t['name'])), t)
                else:
                    s.ctor.append('%s->AddChild(%s);' % (name, cname))
                walk(child)
        if tree is not None and pkg.tag(tree, 'RootWidget'):
            walk(ref(pkg.tag(tree, 'RootWidget')) - 1)
        for i, e in enumerate(pkg.exports):
            if tree is not None and e['outer'] == tree + 1 and i not in placed:
                s.notes.append('%s: widget %s is in no panel of the tree; left out' % (a.path, e['name']))
        if pkg.tag(a.export, 'Bindings'):
            s.notes.append('%s: property bindings (UE_BIND) not decompiled' % a.path)
        s.ctor += s.component_bindings()
        for inst in refs(pkg.tag(a.export, 'Animations')):
            scene = ref(pkg.tag(inst - 1, 'MovieScene')) - 1
            anim = pkg.exports[scene]['name']
            s.widget_vars.add(anim)
            lo_t, lo, hi_t, end = struct.unpack_from('<BiBi', bytes(pkg.tag(scene, 'PlaybackRange')['value']))
            if (lo_t, lo, hi_t) != (1, 0, 0):
                s.notes.append('%s: animation %s plays from frame %d, not 0; played from 0' % (a.path, anim, lo))
            last = -1
            for b in s.struct_list(scene, 'ObjectBindings'):
                for track in b.get('Tracks', []):
                    ti = track - 1
                    prop = s.struct_list(ti, 'PropertyBinding', single=True)
                    if pkg.class_of(track) != 'MovieScene2DTransformTrack' or prop.get('PropertyName') != 'RenderTransform':
                        s.notes.append('%s: animation %s: a %s track of %s not decompiled; AssetGen keys RenderTransform only'
                                       % (a.path, anim, pkg.class_of(track), b['BindingName']))
                        continue
                    for sec in refs(pkg.tag(ti, 'Sections')):
                        for t in pkg.tags(sec - 1):
                            if t.get('struct') != 'MovieSceneFloatChannel': continue
                            keys = s.float_channel(bytes(t['value']), '%s %s.%s' % (anim, b['BindingName'], t['name']))
                            if not keys: continue
                            last = max(last, keys[-1][0])
                            s.ctor.append('UE_KEYS(%s, %s->RenderTransform.%s, %s);' % (
                                ident(anim), ident(b['BindingName']), s.CHANNELS[(t['name'], t['index'])],
                                ', '.join(s.key_text(*k) for k in keys)))
            decls.append('UE_ANIMATION(%s%s);' % (ident(anim), '' if end == last + 1 else ', %s' % B.cfloat(end / 60000)))
        s.members[0:0] = [('public', d) for d in decls]

    def float_channel(s, v, what):
        """An FMovieSceneFloatChannel as its Serialize wrote it: [(frame, value, arrive, leave, interp, tangent mode)]
        at 60000 ticks a second. What UE_KEYS cannot say is noted."""
        pre, post = v[0], v[1]
        _, n = struct.unpack_from('<ii', v, 2)
        frames = struct.unpack_from('<%di' % n, v, 10)
        at = 10 + 4 * n + 8
        keys = []
        for k in range(n):
            value, arrive, leave, _aw, _lw, weight, interp, tmode = struct.unpack_from('<5fBxxxBB', v, at + 28 * k)
            keys.append((frames[k], value, arrive, leave, interp, tmode))
            if weight: s.notes.append('%s: %s: weighted tangents dropped' % (s.a.path, what))
            if tmode == 2: s.notes.append('%s: %s: a broken tangent kept as its leave slope' % (s.a.path, what))
        has_default = struct.unpack_from('<i', v, at + 28 * n + 4)[0]
        if pre != 4 or post != 4 or has_default or struct.unpack_from('<ii', v, at + 28 * n + 8) != (60000, 1):
            s.notes.append('%s: %s: extrapolation, default value or tick rate not decompiled' % (s.a.path, what))
        return keys

    @staticmethod
    def key_text(frame, value, arrive, leave, interp, tmode):
        """A UE_KEYS key, (time, value[, Constant | Cubic[, slope]]): the time the shortest that lands on the frame, the
        slope (value per second) only where the tangent is not Auto."""
        num = lambda x: B.cfloat(x)[:-1]
        t = next(u for u in ('%.*g' % (d, frame / 60000) for d in range(1, 12)) if round(float(u) * 60000) == frame)
        out = [t, num(value)]
        if interp == 1: out.append('Constant')
        elif interp == 2:
            out.append('Cubic')
            if tmode: out.append(num(leave * 60000))
        return '(%s)' % ', '.join(out)

    def struct_list(s, i, name, single=False):
        """Export i's tag `name`, an array of structs (or with single, one struct), as [{member: value}]: names and
        strings as str, object references and arrays of them as package indices, anything else as its bytes."""
        t = s.pkg.tag(i, name)
        if t is None: return {} if single else []
        def read(at):
            tl = s.pkg.tags(i, at)
            out = {}
            for x in tl:
                v = bytes(x['value'])
                if x['type'] == 'NameProperty': out[x['name']] = s.name_tag(x)
                elif x['type'] == 'StrProperty': out[x['name']] = read_fstring(v, 0)[0]
                elif x['type'] == 'ObjectProperty': out[x['name']] = struct.unpack('<i', v)[0]
                elif x['type'] == 'ArrayProperty' and x['inner'] == 'ObjectProperty':
                    out[x['name']] = list(struct.unpack_from('<%di' % struct.unpack_from('<i', v)[0], v, 4))
                else: out[x['name']] = v
            return out, tl.end
        if single: return read(t['at'])[0]
        at, out = t['at'] + 4 + 49, []      # past the count and the elements' one inner StructProperty tag
        for _ in range(struct.unpack_from('<i', bytes(t['value']))[0]):
            e, at = read(at)
            out.append(e)
        return out

    def name_tag(s, t):
        if t is None: return None
        b = bytes(t['value'])
        i, n = struct.unpack('<ii', b[:8])
        return s.pkg.names[i] + ('_%d' % (n - 1) if n else '')

    # -- functions

    def event_entry(s, i, ug):
        """(entry mem, frame var -> param) when function i is an event stub that runs part of the ubergraph."""
        ugname = s.pkg.exports[ug]['name']
        entry, copies = None, {}
        for n in s.pkg.script(i):
            if n.op in (0x1C, 0x46):
                f = s.pkg.obj(next(o[1] for o in n.ops if o[0] == 'obj'))
                if f['name'] == ugname:
                    arg = n.kids[0]
                    entry = next(o[1] for o in arg.ops if o[0] == 'int') if arg.op == 0x1D else 0
            elif n.op == 0x64 and n.kids and n.kids[0].op in (0x00, 0x48):
                copies[B.var_name(n)[0]] = B.var_name(n.kids[0])[0]
        return (entry, copies) if entry is not None else None

    def latent_splits(s, stmts):
        out = {}
        for k, n in enumerate(stmts):
            for x in B.walk(n):
                if x.op == 0x2F and s.pkg.path(next(o[1] for o in x.ops if o[0] == 'obj')).endswith('.LatentActionInfo'):
                    link = x.kids[0]
                    out[k] = ('latent', next(o[1] for o in link.ops if o[0] == 'int'))
        return out

    def frame_vars_reached(s, entry, split):
        """(every frame variable the event starting at entry touches, those it may read before writing them)."""
        g = F.Graph(s.ug_stmts, entry, split)
        probe = B.Body(s.cx, s.cx.ubergraph, s.ug_stmts, entry, {}, split)
        names, rw = set(), {}
        for k, (kind, pay, _) in g.nodes.items():
            if pay is None: continue
            for x in B.walk(pay):
                if x.op in (0x00, 0x48, 0x64):
                    nm, owner = B.var_name(x)
                    if owner and owner - 1 == s.cx.ubergraph: names.add(nm)
            rw[k] = s.frame_rw(probe, pay)
        # Then the variables live at the entry: backward liveness to a fixpoint. A DoOnce's or a Gate's flag is read
        # first and written after, so it is live; a call's return value is written first, so it is not. A latent
        # call's resume edge is left out: the code after the call runs first, and the resumed part is a method that
        # waits, whose locals are kept anyway.
        live = {k: set() for k in g.nodes}
        changed = True
        while changed:
            changed = False
            for k, (kind, pay, succs) in g.nodes.items():
                if k not in rw: continue
                use, df = rw[k]
                if kind == 'latent': succs = succs[:1]
                out = set().union(*(live[x] for x in succs)) if succs else set()
                new = use | (out - df)
                if new != live[k]: live[k] = new; changed = True
        return names, live[g.entry], set().union(*(df for _, df in rw.values()))

    def frame_rw(s, body, root):
        """(frame variables one flow node reads, those it writes). A Let's target and a call's out argument are
        written, not read; a container a call changes in place is read too (Array_Add keeps what it held). A Let into
        one member of a struct counts as writing all of it, as a Make Struct node does."""
        use, df = set(), set()
        def frame(x):
            nm, owner = B.var_name(x)
            return nm if owner and owner - 1 == s.cx.ubergraph else None
        def visit(x, obj=None):
            if x.op in (0x00, 0x48):
                n = frame(x)
                if n: use.add(n)
                return
            dst = x.kids[0] if x.op in B.LETS | {0x31, 0x39, 0x3B, 0x61} and x.kids else None
            while dst is not None and dst.op == 0x42: dst = dst.kids[0]     # StructMemberContext: the struct
            if dst is not None and dst.op in (0x00, 0x48):
                for k in x.kids[1:]: visit(k)
                n = frame(dst)
                if n: df.add(n)
                return
            if x.op == 0x64:
                for k in x.kids: visit(k)
                n = frame(x)
                if n: df.add(n)
                return
            if x.op in (0x19, 0x1A) and len(x.kids) > 1 and x.kids[1].op in B.CALLS:
                visit(x.kids[0])
                visit(x.kids[1], x.kids[0])
                return
            if x.op in B.CALLS:
                try: info = s.cx.callee(body, x, obj)
                except Exception: info = None          # unknown: every argument counts as read
                outs = []
                for j, a in enumerate(k for k in x.kids if k.op != 0x16):
                    if info and j in info.out and a.op in (0x00, 0x48) and not (info.container and j <= 1):
                        outs.append(a)
                    else: visit(a)
                for a in outs:
                    n = frame(a)
                    if n: df.add(n)
                return
            for k in x.kids: visit(k)
        visit(root)
        return use, df

    def functions(s, funcs, ug, dispatchers):
        pkg = s.pkg
        events = {}
        split = s.latent_splits(s.ug_stmts) if ug is not None else {}
        for i, kind in funcs:
            if kind != 'Function' or i == ug: continue
            if ug is not None:
                ev = s.event_entry(i, ug)
                if ev: events[i] = ev
        reach, live, written = {}, {}, set()
        for i, ev in events.items():
            reach[i], live[i], df = s.frame_vars_reached(ev[0], split)
            live[i] -= set(ev[1])               # a parameter's copy is written before the entry
            written |= df
        count = defaultdict(int)
        for i, names in reach.items():
            for n in names: count[n] += 1
        shared = {n for n, c in count.items() if c > 1}
        # The ubergraph's frame is one per object and outlives the call, so a variable an event reads before writing
        # (a DoOnce's or a Gate's flag) keeps its value between calls. It is a static of the event: AssetGen keeps a
        # static in the ubergraph's frame and runs its method there, as the editor runs the event. One nothing writes
        # holds its default every call (a Select's pin), and a method that returns a value or writes through a
        # parameter cannot run in the ubergraph, so its state is a member.
        kept = {}
        for i in events:
            kept[i] = (live[i] & written) - shared
            if any(p.flags & (CPF_ReturnParm | CPF_OutParm) and not p.flags & CPF_ConstParm for p in pkg.struct(i).props):
                shared |= kept.pop(i)
        s.shared_frame = shared
        for n in sorted(shared):
            p = s.cx.frame_props[n]
            s.members.append(('private', '%s %s;   // shared by several events' % (s.run.types.of(pkg, p, s.a), ident(n))))
        for i, kind in funcs:
            if kind != 'Function' or i == ug: continue
            e = pkg.exports[i]
            st = pkg.struct(i)
            if i in events:
                s.event_method(i, st, events[i], split, reach[i], shared, kept.get(i, ()))
            else:
                s.plain_method(i, st)

    def flags_decl(s, st, decl):
        f = st.function_flags
        if s.run.types.cls(s.pkg, s.st.super, s.a) == 'UBlueprintFunctionLibrary':
            f |= FUNC_Static              # a library's private helper is cooked without Static; nothing instances one
        pre = ''
        if f & FUNC_BlueprintPure and not decl.startswith('void '): pre += 'UE_PURE '
        if f & FUNC_Net and not st.super and not {'AActor', 'UActorComponent'} & set(s.run.model.ancestors(s.a.cpp)):
            s.notes.append('%s.%s: an RPC on a class that does not replicate, which runs where it is called: '
                           'declared a plain function' % (s.a.path, decl.split('(')[0].split()[-1]))
        elif f & FUNC_Net and not st.super:      # an override takes its parent's replication
            pre += 'UE_SERVER ' if f & FUNC_NetServer else 'UE_CLIENT ' if f & FUNC_NetClient else 'UE_MULTICAST '
            if f & FUNC_NetReliable: pre += 'UE_RELIABLE '
        if f & FUNC_Static: pre += 'static '
        # A return node's pin is an output alone (OutParm, no ReferenceParm), where `T&` alone is an input by reference.
        pre = ''.join('UE_OUT(%s);\n    ' % param_ident(p.name) for p in st.props if p.flags & CPF_OutParm
                      and not p.flags & (CPF_ReferenceParm | CPF_ConstParm | CPF_ReturnParm)) + pre
        post = ' const' if f & FUNC_Const and not f & FUNC_Static and st.super else ''
        if f & FUNC_Const and not st.super and not f & FUNC_Static: s.const_dropped.append(decl.split('(')[0])
        access = 'private' if f & FUNC_Private else 'protected' if f & FUNC_Protected else 'public'
        return access, pre, post

    def body_text(s, body, retname, rettype, local_props, extra_first=()):
        try:
            tree = body.build()
        except Exception as ex:
            if os.environ.get('BPDECOMP_TRACE'): import traceback; traceback.print_exc()
            s.notes.append('%s.%s: not decompiled (%s: %s)' % (s.a.path, body.method, type(ex).__name__, ex))
            return ['    // bpdecomp: not decompiled (%s)' % ex] + (['    return {};'] if rettype != 'void' else [])
        rv = ident(retname) if retname else None
        tree = B.tidy(tree, rv)
        if rv:
            def fix(xs):
                for x in xs:
                    if isinstance(x, B.CReturn) and x.text is None: x.text = rv
                    elif isinstance(x, B.CIf): fix(x.then); fix(x.other)
                    elif isinstance(x, B.CWhile): fix(x.body)
            fix(tree)
        decls = []
        lines = B.render(tree)
        text = '\n'.join(lines)
        for name in sorted(body.locals_used):
            if name in body.frame: continue
            p = local_props.get(name)
            if p is None or (p.flags & CPF_Parm and not p.flags & CPF_ReturnParm): continue
            # The return value is a local only where the body names it: `return X;` alone needs none.
            if p.flags & CPF_ReturnParm and not re.search(r'\b%s\b' % re.escape(s.cx.local_ident(body, name)), text):
                continue
            ty = s.run.types.of(s.pkg, p, s.a)
            for d in [set()]:
                deps_of_type(s.run, s.pkg, p, d)
            decls.append('    %s %s;' % (ty, s.cx.local_ident(body, name)))
        for n in body.notes: s.notes.append('%s: %s' % (s.a.path, n))
        for name, helper in body.latent_helpers:
            s.methods.append(('private', 'void %s();' % name, B.render(B.tidy(helper))))
        return list(extra_first) + decls + lines

    def mark_function_name(s, i, st):
        """A function the editor named with what C++ cannot spell (`Compare Function`) keeps that name through its
        `__UeName` marker: callers find a Blueprint function by name, and an interface's implementations by its. Each
        parameter signature() respells keeps its own the same way (`Compare_Function__A_B__UeName = "A>B"`), the hidden
        `__WorldContext` too, so an editor Blueprint overriding the recompiled function finds its pins."""
        name = s.pkg.exports[i]['name']
        if ident(name) != name:
            s.markers.append('static constexpr const char* %s__UeName = %s;' % (ident(name), B.cstring(name)))
        for p in st.props:
            if not p.flags & CPF_Parm or p.flags & CPF_ReturnParm: continue
            if param_ident(p.name) != p.name:
                s.markers.append('static constexpr const char* %s__%s__UeName = %s;'
                                 % (ident(name), param_ident(p.name), B.cstring(p.name)))

    def plain_method(s, i, st):
        s.mark_function_name(i, st)
        decl, retname, rettype = signature(s.run, s.a, i, st)
        access, pre, post = s.flags_decl(st, decl)
        stmts = s.pkg.script(i)
        body = B.Body(s.cx, i, stmts)
        lines = s.body_text(body, retname, rettype, body.props) if stmts else []
        s.methods.append((access, pre + decl + post + ';', lines, decl, post))

    def event_method(s, i, st, ev, split, reached, shared, kept):
        entry, copies = ev
        s.mark_function_name(i, st)
        decl, retname, rettype = signature(s.run, s.a, i, st)
        access, pre, post = s.flags_decl(st, decl)
        frame = {fv: ident(fv) for fv in kept}
        first = ['    static %s %s;   // kept between calls' % (s.run.types.of(s.pkg, s.cx.frame_props[fv], s.a), ident(fv))
                 for fv in sorted(kept)]
        for fv, param in copies.items():
            pid = param_ident(param)
            if fv in shared: first.append('    %s = %s;' % (ident(fv), pid))
            else: frame[fv] = pid
        for fv in shared: frame.setdefault(fv, ident(fv))
        body = B.Body(s.cx, s.cx.ubergraph, s.ug_stmts, entry, frame, split, s.pkg.exports[i]['name'])
        body.props = dict(s.cx.frame_props)
        lines = s.body_text(body, None, rettype, s.cx.frame_props, first)
        s.methods.append((access, pre + decl + post + ';', lines, decl, post))

    def class_defaults(s):
        # AssetGen turns bReplicates on for a class with a replicated variable or an RPC of its own; the editor does
        # that for an actor only, and a cooked CDO without the tag holds its native parent's false (EEE_BaseComponent)
        replicates = any('UE_REPLICATED' in m for _, m in s.members) or \
            any(re.search(r'\bUE_(SERVER|CLIENT|MULTICAST) ', m[1]) for m in s.methods)
        if replicates and 'bReplicates' not in s.cdo_tags() and s.st.super < 0 and \
                s.pkg.path(s.st.super).startswith('/Script/'):
            s.defaults.insert(0, 'bReplicates = false;')
        if s.ucs:
            has = any(m[1].split('(')[0].endswith(' UserConstructionScript') for m in s.methods)
            if has:
                s.notes.append('%s: has a UserConstructionScript of its own; the component adds were put first' % s.a.path)
                for k, m in enumerate(s.methods):
                    if m[1].split('(')[0].endswith(' UserConstructionScript'):
                        s.methods[k] = (m[0], m[1], ['    ' + l for l in s.ucs] + m[2], m[3], m[4])
            else:
                s.methods.insert(0, ('public', 'void UserConstructionScript();', ['    ' + l for l in s.ucs],
                                     'void UserConstructionScript()', ''))

    # -- text

    def write(s):
        a, st, pkg = s.a, s.st, s.pkg
        o = s.out
        mine = s.notes[s.notes_from:]
        if any('has defaults but no member points at it' in n for n in mine):
            o.cooked = 'its defaults hold a subobject no member points at, which AssetGen cannot write'
        elif any(' not rendered (' in n or ': inherited default ' in n for n in mine):
            # dropping it would ship the class without it (a Niagara component's parameter store: the user parameters
            # read as unset)
            o.cooked = 'a default of it bpdecomp cannot render yet (NOTES.md names it)'
        elif a.path in s.run.cook:      # --cook: what its source needs that AssetGen cannot compile yet
            o.cooked = s.run.cook[a.path]
        if o.cooked: s.notes.append('%s: shipped as its cooked package (UE_COOKED): %s' % (a.path, o.cooked))
        parent = s.run.types.cls(pkg, st.super, a)
        pa = s.run.model.asset_of_object(pkg.path(st.super))
        if pa: o.deps.add(pa.path)
        bases = [parent]
        for (ci, _, k2) in st.interfaces:
            ia = s.run.model.asset_of_object(pkg.path(ci))
            if ia: o.deps.add(ia.path)
            bases.append(s.run.types.cls(pkg, ci, a))
        is_iface = a.kind == 'interface'
        lines = [HEADER_BANNER % a.path, '#pragma once\n', ns_open(a.ns)]
        if is_iface:
            iparent = [b for b in bases if b not in ('UInterface', 'IInterface', 'UObject')]
            lines.append('class %s%s {\npublic:\n    UE_INTERFACE;\n' % (a.cpp, ' : public ' + iparent[0] if iparent else ''))
        else:
            lines.append('class %s : %s {\n' % (a.cpp, ', '.join('public ' + b for b in bases)))
        # The defaults are the default constructor's body. A widget's layout is a constructor already, after the members:
        # they go first in it (AssetGen reads a UE_DEFAULTS block before the constructor); otherwise it heads public.
        if (s.defaults or s.ctor) and not is_iface:
            defaults = s.defaults
            if o.cooked:    # nothing reads them; one naming another mod class would order the umbrella around it
                own = {x.cpp for x in s.run.model.assets.values()}
                defaults = ['// %s   (UE_COOKED: the cooked package holds it)' % d
                            if any(n.split('::')[-1] in own for n in re.findall(r'([\w:]+)::StaticClass\(\)', d)) else d
                            for d in defaults]
            ctor = ('public', '%s() {\n%s    }' % (a.cpp, ''.join('        %s\n' % l for l in defaults + s.ctor)))
            if s.ctor: s.members.append(ctor)
            else: s.members.insert(0, ctor)
        for access in ('public', 'protected', 'private'):
            ms = [m for acc, m in s.members if acc == access]
            fs = [f for f in s.methods if f[0] == access]
            if not ms and not fs: continue
            if not is_iface or access != 'public': lines.append('%s:\n' % access)
            for m in ms: lines.append('    %s\n' % m)
            for f in fs:
                if is_iface:
                    lines.append('    %s\n' % f[1])
                else:
                    lines.append('    %s\n' % f[1])
        if s.markers:
            lines.append('private:\n    struct UeMarkers {\n%s    };\n' % ''.join('        %s\n' % m for m in s.markers))
        lines.append('};\n')
        lines.append(ns_close(a.ns))
        o.header = ''.join(lines)
        # A class a default names (X::StaticClass(), a component's type, whose members a `Comp->` default reaches)
        # must be complete before this one: its declaration comes first in the umbrella.
        by_cpp = s.run.__dict__.setdefault('by_cpp', {})
        if not by_cpp:
            for x in s.run.model.assets.values(): by_cpp.setdefault(x.cpp, []).append(x.path)
        code = re.sub(r'//[^\n]*', '', o.header)
        for name in set(re.findall(r'([\w:]+)::StaticClass\(\)', code)) | \
                set(re.findall(r'UE_COMPONENT\(([\w:]+),', code)) | set(re.findall(r'([\w:]+)\* \w+;', code)):
            hits = by_cpp.get(name.split('::')[-1], [])
            if len(hits) == 1 and hits[0] != a.path: o.deps.add(hits[0])
        if not is_iface:
            body = []
            for f in s.methods:
                if len(f) < 5: continue
                access, d, blines, decl, post = f
                if blines is None: continue
                ret, rest = decl.split(' ', 1) if not decl.startswith('const ') else (decl, '')
                m = re.match(r'^(.*?\b)(\w+)(\(.*)$', decl)
                full = '%s%s::%s%s%s' % (m.group(1), a.cpp, m.group(2), m.group(3), post)
                body.append(full + ' {\n' + ''.join(l + '\n' for l in blines) + '}\n\n')
            for access, d, blines in [m for m in s.methods if len(m) == 3]:
                mm = re.match(r'^(.*?\b)(\w+)(\(.*\));$', d)
                body.append('%s%s::%s%s {\n%s}\n\n' % (mm.group(1), a.cpp, mm.group(2), mm.group(3), ''.join(l + '\n' for l in blines)))
            if body:
                o.cpp = (HEADER_BANNER % a.path) + '#include "%s"\n\n' % '{UMBRELLA}' + ns_open(a.ns) + '\n' + ''.join(body) + ns_close(a.ns)
        return o


def emit_class(run, a):
    return ClassEmit(run, a).run_all()


# ---- the umbrella, Assets.h, ordering, files

def order(outs):
    by = {o.a.path: o for o in outs}
    done, seq = set(), []
    def visit(o, stack=()):
        if o.a.path in done: return
        if o.a.path in stack: return
        for d in sorted(o.deps):
            if d in by and d != o.a.path: visit(by[d], stack + (o.a.path,))
        done.add(o.a.path); seq.append(o)
    rank = {'enum': 0, 'struct': 1, 'interface': 2, 'class': 3, 'widget': 3}
    for o in sorted(outs, key=lambda o: (rank.get(o.a.kind, 9), o.a.path)): visit(o)
    return seq


def rel_file(mod, a, ext):
    if not a.path.startswith(mod.root + '/'):      # a second root's asset, in its Game:: namespace
        return os.path.join('Game', *(a.path[len('/Game/'):].split('/'))) + ext
    return os.path.join(*(a.path[len(mod.root) + 1:].split('/'))) + ext


def file_stems(run, mod, seq):
    """{asset path: where its .h and .cpp go in the mod's folder, without the extension}. The mod's own files keep the
    names they are known by: <Mod>.h, the umbrella another mod includes; <Mod>.cpp, the file mods.yaml lists; Assets.h.
    An asset at the mod's root spelled like one of them (a mod named after its main class) takes its kind as a suffix
    instead, or the umbrella would overwrite its declaration and include itself. The file name is free: the package a
    class cooks at comes from its namespaces and name, not from where its source sits. Compared without case, as
    Windows opens them."""
    taken = {(mod.name + '.h').lower(), (mod.name + '.cpp').lower(), 'assets.h'}
    stems = {o.a.path: rel_file(mod, o.a, '') for o in seq}
    used = {s.lower() for s in stems.values()}
    for o in seq:
        stem = stems[o.a.path]
        if (stem + '.h').lower() in taken or (stem + '.cpp').lower() in taken:
            new = stem + '_' + o.a.kind.capitalize()
            while new.lower() in used: new += '_'
            used.add(new.lower())
            stems[o.a.path] = new
            run.notes.append('%s: written as %s.h, since %s.h and .cpp are the mod\'s own' % (o.a.path, new, stem))
    return stems


def implied_path(a):
    """The package a class with no UE_CLASS cooks at: the mod's root (a Game:: namespace is rooted at /Game), its
    namespaces, its name."""
    if a.ns and a.ns[0] == 'Game': return '/' + '/'.join(a.ns + [a.cpp])
    return '/'.join([a.mod.root] + a.ns + [a.cpp])


def link_mods(run, model, per_mod):
    """A mod whose code names another's classes includes that mod's umbrella; each class of such a mod says with
    UE_CLASS where it is cooked, or the other mod would cook it a second time and a kept asset of it would load as
    null. A class of any other mod needs one only where its namespace and name do not give its package, or where a
    parent and an interface each bring a StaticClass, which X::StaticClass() would find ambiguous."""
    run.mod_needs = defaultdict(list)
    texts = {m.name: ''.join(o.header + (o.cpp or '') for o in per_mod[m.name]) for m in model.mods}
    for m in model.mods:
        for n in model.mods:
            if n is m: continue
            classes = [o for o in per_mod[n.name] if o.a.kind in ('class', 'widget')]
            if not any(re.search(r'(?<![\w:])(?:::)?%s\b' % re.escape('::'.join(o.a.ns + [o.a.cpp])), texts[m.name])
                       for o in classes): continue
            run.mod_needs[m.name].append(n.name)
    # A struct or enum another declaration of its own mod names needs no marker: AssetGen cooks it for that use (REFERENCE
    # mod-structs-ue.struct-fstats-int32-kills-float). One only other mods name keeps it, or its owner would cook nothing.
    for m in model.mods:
        outs = per_mod[m.name]
        for o in [o for o in outs if o.a.kind in ('struct', 'enum')]:
            rest = ''.join(re.sub(r'//[^\n]*', '', p.header + (p.cpp or '')) for p in outs if p is not o)
            if not re.search(r'(?<!\w)%s\b' % re.escape(o.a.cpp), rest): continue
            if o.a.kind == 'struct':
                o.header = o.header.replace('struct %s {\n    UE_STRUCT;\n' % o.a.cpp, 'struct %s {\n' % o.a.cpp, 1)
            else:
                o.header = o.header.replace('};\nUE_ENUM(%s);\n' % o.a.cpp, '};\n', 1)
    needed = {n for ns in run.mod_needs.values() for n in ns}
    for m in model.mods:
        for o in [o for o in per_mod[m.name] if o.a.kind in ('class', 'widget')]:
            name = o.a.pkg.exports[o.a.export]['name']
            if m.name not in needed and not o.cooked and name == o.a.cpp + '_C' and implied_path(o.a) == o.a.path and \
                    not o.a.pkg.struct(o.a.export).interfaces:
                continue
            line = '    UE_CLASS("%s", "%s");\n' % (o.a.path, name)
            if o.cooked:
                line += ('    UE_COOKED;   // bpdecomp: %s. The package ships as it was cooked (mods.yaml kept:),\n'
                         '                 // and this class is imported; its .cpp is not compiled. Drop UE_COOKED then.\n' % o.cooked)
            o.header, n = re.subn(r'(\nclass %s\b[^\n]*\{\n(?:.*\n)*?public:\n)' % re.escape(o.a.cpp),
                                  lambda mm: mm.group(1) + line, o.header, count=1)
            if not n:               # a class with no members has no public: section yet
                o.header = re.sub(r'(\nclass %s\b[^\n]*\{\n(?:.*\n)*?)(\};\n)' % re.escape(o.a.cpp),
                                  lambda mm: mm.group(1) + 'public:\n' + line + mm.group(2), o.header, count=1)


def unqualifier(run, seq):
    """A function dropping the namespaces from the mod's own type names, which the umbrella's using-directives find.
    A name keeps them where a variable spelled like it would hide it (`EEE_Manager*& EEE_Manager`, a member
    `SpawnControl SpawnControl`), where two of the mod's namespaces declare it, or where UeApi has it too."""
    text = ''.join(o.header + (o.cpp or '') for o in seq)
    count = defaultdict(int)
    for o in seq: count[o.a.cpp] += 1
    hidden = run.model.var_names() | set(re.findall(r'UE_(?:COMPONENT|WIDGET|ANIMATION)\(\s*[\w:<>]+,\s*(\w+)', text)) | \
        set(re.findall(r'UE_DISPATCHER\((\w+)', text)) | \
        set(re.findall(r'^ +[\w:<>,*& ]*?[\w>*&] [*&]?(\w+)(?: = [^\n]*)?;$', text, re.M))
    full = {'::'.join(o.a.ns + [o.a.cpp]): o.a.cpp for o in seq if o.a.ns and count[o.a.cpp] == 1
            and o.a.cpp not in hidden and run.api.header_of(o.a.cpp) is None}
    if not full: return lambda t: t
    rx = re.compile(r'(?<![\w:])::(%s)\b' % '|'.join(sorted(map(re.escape, full), key=len, reverse=True)))
    return lambda t: rx.sub(lambda m: full[m.group(1)], t)


def write_mod(run, mod, outs, out_dir):
    root = os.path.join(out_dir)
    os.makedirs(root, exist_ok=True)
    umbrella = mod.name + '.h'
    seq = order(outs)
    fwd = defaultdict(list)
    for o in seq:
        if o.a.kind in ('class', 'interface', 'widget'): fwd[tuple(o.a.ns)].append('class %s;' % o.a.cpp)
        if o.a.kind == 'struct': fwd[tuple(o.a.ns)].append('struct %s;' % o.a.cpp)
    lines = ['// %s: the umbrella header. Every source of the mod includes it; it includes the declarations in the\n'
             '// order C++ needs them. Generated by AssetGen/tools/bpdecomp.py.\n' % mod.name, '#pragma once\n',
             '#include "../UeApi/Types.h"\n', '#include "../UeApi/UeMeta.h"\n', '#include "../UeApi/Engine.h"\n',
             '#include "../UeApi/FSD.h"\n', '#include "../UeApi/UMG.h"\n', '#include "../../AssetGen/include/Objects.h"\n']
    base = {'Types.h', 'UeMeta.h', 'Engine.h', 'FSD.h', 'UMG.h', 'CoreUObject.h'}
    text = ''.join(o.header + (o.cpp or '') for o in seq)
    # _C: a game Blueprint's. A dump taken with the mod loaded has headers for the mod's own classes too: not those.
    own = {a.cpp for a in run.model.assets.values()} | {a.pkg.exports[a.export]['name'] for a in run.model.assets.values()
                                                        if a.export is not None}
    words = set(re.findall(r'\b[UAFIE][A-Z]\w+\b', text)) | {w for w in re.findall(r'\b\w+_C\b', text) if w not in own and w[:-2] not in own}
    used = {run.api.header_of(w) for w in words} - base - {None}
    for h in sorted(used | run.extra_includes.get(mod.name, set())): lines.append('#include "../UeApi/%s"\n' % h)
    for n in run.mod_needs.get(mod.name, ()): lines.append('#include "../%s/%s.h"     // another mod\n' % (n, n))
    lines.append('\n')
    for ns, items in sorted(fwd.items()):
        lines.append('%s%s\n%s' % (ns_open(list(ns)), '\n'.join(items), ns_close(list(ns))))
    # A mod that another includes has no using-directives: they would pour its names into that mod.
    spaces = sorted({'::'.join(o.a.ns) for o in seq if o.a.ns})
    unqualify = lambda t: t
    if spaces and mod.name not in {n for ns in run.mod_needs.values() for n in ns}:
        lines.append("\n// The mod's namespaces set its package paths; its sources name their types without them.\n")
        lines += ['namespace %s {}\n' % ns for ns in spaces] + ['using namespace %s;\n' % ns for ns in spaces]
        unqualify = unqualifier(run, seq)
        for o in seq:
            o.header, o.cpp = unqualify(o.header), o.cpp and unqualify(o.cpp)
    lines.append('\n#include "Assets.h"\n\n')
    stems = file_stems(run, mod, seq)
    for o in seq:
        rel = stems[o.a.path] + '.h'
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # Each header includes the umbrella, so an editor opening it alone sees every type it names. In the build the
        # umbrella is already open when it reaches the header, and #pragma once skips the repeat.
        own = '#include "%s"\n' % ('../' * rel.count(os.sep) + umbrella)
        open(path, 'w', encoding='utf-8-sig', newline='\n').write(o.header.replace('#pragma once\n', '#pragma once\n' + own, 1))
        lines.append('#include "%s"\n' % rel.replace(os.sep, '/'))
        if o.cpp:
            cpath = os.path.join(root, stems[o.a.path] + '.cpp')
            depth = rel.count(os.sep)
            inc = '../' * depth + umbrella
            open(cpath, 'w', encoding='utf-8-sig', newline='\n').write(o.cpp.replace('{UMBRELLA}', inc))
    open(os.path.join(root, umbrella), 'w', encoding='utf-8-sig', newline='\n').write(''.join(lines))
    used = run.assets_used.get(mod.name, {})
    al = ['// The packages the mod points at that AssetGen does not cook (textures, materials, fonts, sounds, kept data\n'
          '// assets): each a UE_ASSET_AT. Generated by AssetGen/tools/bpdecomp.py.\n', '#pragma once\n\n']
    by_ns = defaultdict(list)
    for path, (cls, ns, name) in sorted(used.items()):
        cls = cls if cls.startswith('::') or '::' in cls else '::' + cls
        by_ns[tuple(ns)].append('UE_ASSET_AT(%s, %s, "%s");' % (cls, name, path))
    for ns, items in sorted(by_ns.items()):
        al.append('%s%s\n%s' % (ns_open(list(ns)), '\n'.join(items), ns_close(list(ns))))
    open(os.path.join(root, 'Assets.h'), 'w', encoding='utf-8-sig', newline='\n').write(unqualify(''.join(al)))
    cpps = sorted((stems[o.a.path] + '.cpp').replace(os.sep, '/') for o in seq if o.cpp and not o.cooked)
    open(os.path.join(root, mod.name + '.cpp'), 'w', encoding='utf-8-sig', newline='\n').write(
        '// The mod\'s package and its one translation unit: mods.yaml lists this file, which takes in every other source.\n'
        '#include "%s"\n\nUE_MOD_PACKAGE("%s");\n\n%s' % (umbrella, mod.root, ''.join('#include "%s"\n' % c for c in cpps)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('content'); ap.add_argument('out')
    ap.add_argument('--mod', action='append', required=True)
    ap.add_argument('--names'); ap.add_argument('--raw'); ap.add_argument('--keep', action='append', default=[])
    ap.add_argument('--cook', action='append', default=[], help='<asset path>=<why>: ship that class cooked (UE_COOKED)')
    ap.add_argument('--kinds', help='only these kinds, comma-separated (enum, struct, interface, class, widget, '
                                    'particles); the others are neither written nor kept as cooked')
    args = ap.parse_args()
    mods = [tuple(m.split('=', 1)) for m in args.mod]
    model = Model(args.content, mods, args.names)
    run = Run(model, args.raw, args.keep)
    run.extra_includes = defaultdict(set)
    run.cook = dict(c.split('=', 1) for c in args.cook)
    per_mod = defaultdict(list)
    raw = []
    kinds = set(args.kinds.split(',')) if args.kinds else None
    for a in model.assets.values():
        if kinds is not None and a.kind not in kinds: continue
        if a.path in run.keep or a.kind in ('raw', 'data'):
            raw.append(a); continue
        try:
            o = {'enum': emit_enum, 'struct': emit_struct, 'particles': emit_particles}.get(a.kind, emit_class)(run, a)
        except Exception as ex:
            import traceback; traceback.print_exc()
            run.notes.append('%s: not decompiled (%s: %s)' % (a.path, type(ex).__name__, ex))
            continue
        per_mod[a.mod.name].append(o)
        if o.cooked: raw.append(a)
    link_mods(run, model, per_mod)
    for mod in model.mods:
        write_mod(run, mod, per_mod[mod.name], os.path.join(args.out, mod.name))
    if args.raw:
        for a in raw:
            src = args.content + a.path[len('/Game'):]
            for ext in ('.uasset', '.uexp', '.ubulk'):
                if os.path.exists(src + ext):
                    dst = os.path.join(args.raw, 'Content', *a.path[len('/Game/'):].split('/')) + ext
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copy2(src + ext, dst)
    notes = sorted(set(run.notes)) + sorted('UeApi lacks ' + m for m in run.types.missing)
    open(os.path.join(args.out, 'NOTES.md'), 'w', encoding='utf-8', newline='\n').write(
        '# bpdecomp notes\n\nKept as cooked: %d packages (%s).\n\n' % (len(raw), ', '.join(sorted({a.kind for a in raw}))) +
        ''.join('- %s\n' % n for n in notes))
    print('decompiled %d assets, kept %d as cooked, %d notes' % (sum(len(v) for v in per_mod.values()), len(raw), len(notes)))


if __name__ == '__main__':
    main()
