"""S40: the 5.6 tag grammar of what assetgen writes for a UE5 target, read back with invariants.Package. Compiles
BpMods/RC/TagsRc.cpp against RC's UeApi (RC_UEAPI, a folder named UeApi made by genueapi on the RC dump) with the
assetgen in ASSETGEN_EXE; skipped where either is missing."""
import glob
import os
import shutil
import struct
import subprocess
import tempfile
import unittest

import invariants
import asgslot  # the machine-wide AssetGen queue

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, '..', '..'))
EXE = os.environ.get('ASSETGEN_EXE', os.path.join(REPO, 'x64', 'Release', 'assetgen.exe'))
API = os.environ.get('RC_UEAPI', 'D:/tmp/s40rc/rcapi/UeApi')


@unittest.skipUnless(os.path.exists(EXE) and os.path.isdir(API), 'needs assetgen.exe and an RC UeApi')
class TagTreeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = tempfile.mkdtemp()
        # compiled from a copy: BpMods/RC's own UeApi/ (two tracked headers) would shadow the generated one
        src = os.path.join(cls.out, 'src', 'TagsRc.cpp')
        os.makedirs(os.path.dirname(src))
        shutil.copy(os.path.join(REPO, 'BpMods', 'RC', 'TagsRc.cpp'), src)
        run = asgslot.run([EXE, 'compile', src, API, os.path.join(cls.out, 'out')],
                             capture_output=True, text=True)
        assert run.returncode == 0, run.stdout + run.stderr
        base = glob.glob(os.path.join(cls.out, 'out', '**', 'TagsRc.uasset'), recursive=True)[0][:-len('.uasset')]
        cls.pkg = invariants.Package(base)
        cdo = cls.pkg.find('Default__TagsRc_C') or cls.pkg.find('Default__TagsRc')
        cls.tags = {t['name']: t for t in cls.pkg.tags(cdo)}

    def test_the_structural_rules_hold_on_a_5_6_package(self):
        # the table, EDL, flag, opcode and body rules read 5.x headers and rows (the SDK-bound rules need --sdk)
        only = ['table_bounds', 'names_split', 'import_chains', 'import_unique', 'export_rows', 'export_outer_within',
                'export_name_unique', 'payload_exact', 'cdo_body_exact', 'edl_preload_arcs', 'package_flags',
                'typing_opcodes_known', 'struct_body_exact']
        self.assertEqual(invariants.check(self.pkg, only), [])

    def test_every_script_class_import_names_its_5_6_module(self):
        # an import of a class from the wrong module resolves to null in game: on 5.6 UserDefinedStruct moved from Engine
        # to CoreUObject, and TagsRc's map of FTagRow then loaded as FallbackStruct and NameN crashed (rcq, 2026-11-12)
        import re
        module = {}
        for h in glob.glob(os.path.join(API, '*.h')):
            for pkg, name in re.findall(r'UE_CLASS\("(/Script/[^"]+)", "([^"]+)"\)', __import__('pathlib').Path(h).read_text(encoding='utf-8-sig')):
                module[name] = pkg
        bad = []
        for base in glob.glob(os.path.join(self.out, 'out', '**', '*.uasset'), recursive=True):
            pkg = invariants.Package(base[:-len('.uasset')])
            for im in pkg.imports:
                outer = pkg.imports[-im['outer'] - 1]['name'] if im['outer'] < 0 else None
                if im['class_name'] == 'Class' and outer in module.values() and module.get(im['name'], outer) != outer:
                    bad.append((base, im['name'], outer, module[im['name']]))
                if im['class_package'].startswith('/Script/') and module.get(im['class_name'], im['class_package']) != im['class_package']:
                    bad.append((base, im['name'], im['class_package'], module[im['class_name']]))
        self.assertGreater(len(module), 1000)
        self.assertEqual(bad, [])

    def test_array_of_structs_names_its_struct_and_has_no_inner_tag(self):
        self.assertEqual(self.tags['Points']['inner'], 'StructProperty')
        # the count and two FVectors of three doubles: 5.6 writes no inner tag between them
        self.assertEqual(len(self.tags['Points']['value']), 4 + 2 * 24)
        self.assertEqual((self.tags['Points']['struct'], self.tags['Rows']['struct']), ('Vector', 'FTagRow'))

    def test_array_of_enum_names_its_enum(self):
        self.assertEqual(self.tags['Modes']['inner'], 'ByteProperty')
        self.assertEqual(self.tags['Modes']['enum'], 'ETagMode')

    def test_map_has_a_key_and_a_value_tree(self):
        self.assertEqual((self.tags['ByName']['inner'], self.tags['ByName']['value_type']), ('NameProperty', 'StructProperty'))

    def test_soft_path_is_a_top_level_asset_path_and_a_sub_path(self):
        value = self.tags['Icon']['value']
        names = self.pkg.names
        package, asset = struct.unpack_from('<ii', value, 0)[0], struct.unpack_from('<ii', value, 8)[0]
        self.assertEqual((names[package], names[asset], struct.unpack_from('<i', value, 16)[0], len(value)),
                         ('/Engine/EngineResources/DefaultTexture', 'DefaultTexture', 0, 20))


@unittest.skipUnless(os.path.exists(EXE) and os.path.isdir(API), 'needs assetgen.exe and an RC UeApi')
class FloatRefTests(unittest.TestCase):
    def test_float_ref_goes_through_a_four_byte_temp(self):
        out = tempfile.mkdtemp()
        src = os.path.join(out, 'src', 'FloatRefRc.cpp')
        os.makedirs(os.path.dirname(src))
        shutil.copy(os.path.join(REPO, 'BpMods', 'RC', 'FloatRefRc.cpp'), src)
        run = asgslot.run([EXE, 'compile', src, API, os.path.join(out, 'out')], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        pkg = invariants.Package(glob.glob(os.path.join(out, 'out', '**', 'FloatRefRc.uasset'), recursive=True)[0][:-7])
        fn = pkg.find('Sum')
        st = pkg.struct(fn)
        self.assertIn('FloatProperty', [p.type for p in st.props])          # the 4-byte temps
        self.assertIn('DoubleProperty', [p.type for p in st.props])         # the mod's own float locals
        called = {pkg.path(op[1]).split(':')[-1] for n in pkg.script(fn) for m in n.walk() for op in m.ops
                  if op[0] == 'obj' and op[1] < 0}
        self.assertTrue({'BreakColor', 'Conv_DoubleToFloat', 'Conv_FloatToDouble'} <= called, called)


@unittest.skipUnless(os.path.exists(EXE) and os.path.isdir(API), 'needs assetgen.exe and an RC UeApi')
class FloatViewTests(unittest.TestCase):
    SOURCE = chr(10).join(['#include "UeApi/Types.h"', '#include "UeApi/Engine.h"', '#include "../include/Intrin.h"',
                         'UE_MOD_PACKAGE("/Game/_ElytrasMods/FloatViewRc");',
                         'class FloatViewRc : public UObject {', 'public:',
                         '  float ReadAt(int64 A) { return __ReadFloat__(A); }', '};', ''])

    def test_float_read_through_an_address_is_widened(self):
        out = tempfile.mkdtemp()
        os.makedirs(os.path.join(out, 'src'))
        shutil.copytree(os.path.join(REPO, 'AssetGen', 'include'), os.path.join(out, 'include'))
        src = os.path.join(out, 'src', 'FloatViewRc.cpp')
        open(src, 'w').write(self.SOURCE)
        run = asgslot.run([EXE, 'compile', src, API, os.path.join(out, 'out')], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        pkg = invariants.Package(glob.glob(os.path.join(out, 'out', '**', 'FloatViewRc.uasset'), recursive=True)[0][:-7])
        fn = pkg.find('ReadAt')
        called = {pkg.path(op[1]).split(':')[-1] for n in pkg.script(fn) for m in n.walk() for op in m.ops
                  if op[0] == 'obj' and op[1] < 0}
        self.assertIn('Conv_FloatToDouble', called)             # the view's element is a FloatProperty, widened where it is used


@unittest.skipUnless(os.path.exists(EXE) and os.path.isdir(API), 'needs assetgen.exe and an RC UeApi')
class ZeroStructTests(unittest.TestCase):
    SOURCE = chr(10).join(['#include "UeApi/Types.h"', '#include "UeApi/CoreUObject.h"', '#include "UeApi/Engine.h"',
                           'UE_MOD_PACKAGE("/Game/_ElytrasMods/ZeroColorRc");',
                           'class ZeroColorRc : public UObject {', 'public:', '  FLinearColor Tint;',
                           '  void Reset() { Tint = FLinearColor(); }', '};', ''])

    def test_a_native_structs_zero_writes_its_floats_as_four_bytes(self):
        # FLinearColor's R/G/B/A are 4-byte FloatProperties: an EX_DoubleConst steps 8 bytes into each, past the struct's end
        out = tempfile.mkdtemp()
        os.makedirs(os.path.join(out, 'src'))
        src = os.path.join(out, 'src', 'ZeroColorRc.cpp')
        open(src, 'w').write(self.SOURCE)
        run = asgslot.run([EXE, 'compile', src, API, os.path.join(out, 'out')], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        pkg = invariants.Package(glob.glob(os.path.join(out, 'out', '**', 'ZeroColorRc.uasset'), recursive=True)[0][:-7])
        ops = [m.op for n in pkg.script(pkg.find('Reset')) for m in n.walk()]
        self.assertNotIn(0x37, ops)                         # EX_DoubleConst
        self.assertEqual(ops.count(0x1E), 4, ops)           # EX_FloatConst, one per member


@unittest.skipUnless(os.path.exists(EXE) and os.path.isdir(API), 'needs assetgen.exe and an RC UeApi')
class ModStructOffsetTests(unittest.TestCase):
    SOURCE = chr(10).join(['#include "UeApi/Types.h"', '#include "UeApi/CoreUObject.h"', '#include "UeApi/Engine.h"',
                           'UE_MOD_PACKAGE("/Game/_ElytrasMods/MineRc");',
                           'struct FMine {', '  UE_STRUCT;', '  float A;', '  int32 B;', '};',
                           'class MineRc : public UObject {', 'public:',
                           '  int64 AddrOfB(FMine* P) { return (int64)&P->B; }', '};', ''])

    def test_a_member_after_a_mod_structs_float_sits_past_its_double(self):
        # a mod struct's float is an 8-byte DoubleProperty on UE5, so B is 8 bytes in, as StructLayout lays it out
        out = tempfile.mkdtemp()
        os.makedirs(os.path.join(out, 'src'))
        src = os.path.join(out, 'src', 'MineRc.cpp')
        open(src, 'w').write(self.SOURCE)
        run = asgslot.run([EXE, 'compile', src, API, os.path.join(out, 'out')], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        pkg = invariants.Package(glob.glob(os.path.join(out, 'out', '**', 'MineRc.uasset'), recursive=True)[0][:-7])
        fn = pkg.find('AddrOfB')
        offsets = [struct.unpack_from('<q', pkg.blob(fn), m.disk + 1)[0] for n in pkg.script(fn) for m in n.walk()
                   if m.op == 0x35]                         # EX_Int64Const: P + the member's offset
        self.assertEqual(offsets, [8])


@unittest.skipUnless(os.path.exists(EXE) and os.path.isdir(API), 'needs assetgen.exe and an RC UeApi')
class FloatRefOnObjectTests(unittest.TestCase):
    SOURCE = chr(10).join(['#include "UeApi/Types.h"', '#include "UeApi/CoreUObject.h"', '#include "UeApi/Engine.h"',
                           'UE_MOD_PACKAGE("/Game/_ElytrasMods/StickRc");',
                           'class StickRc : public AActor {', 'public:', '  APlayerController* PC;', '  float Sum;',
                           '  void Read() {', '    float X = 0.0f, Y = 0.0f;',
                           '    PC->GetInputAnalogStickState(EControllerAnalogStick::CAS_LeftStick, X, Y);',
                           '    Sum = X + Y;', '  }', '};', ''])

    def test_a_native_float_ref_call_on_another_object_runs_on_it(self):
        # the call goes through 4-byte temps in a block of its own; the call in it still runs on PC, not on this actor
        out = tempfile.mkdtemp()
        os.makedirs(os.path.join(out, 'src'))
        src = os.path.join(out, 'src', 'StickRc.cpp')
        open(src, 'w').write(self.SOURCE)
        run = asgslot.run([EXE, 'compile', src, API, os.path.join(out, 'out')], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        pkg = invariants.Package(glob.glob(os.path.join(out, 'out', '**', 'StickRc.uasset'), recursive=True)[0][:-7])
        calls = [on for n in pkg.script(pkg.find('Read')) for m, on in n.on_self() for op in m.ops
                 if op[0] == 'obj' and op[1] < 0 and pkg.path(op[1]).split(':')[-1] == 'GetInputAnalogStickState']
        self.assertEqual(calls, [False])                    # one call, inside an EX_Context of PC


def compile_rc(name, source, include=False):
    """Compiles source (BpMods/RC/<name>.cpp when None) for RC into a temp folder: (run, Package or None). The copy
    sits in <temp>/src beside AssetGen's include/ (with `include`), so a BpMods/RC source's ../../AssetGen/include/ is
    rewritten to ../include/."""
    out = tempfile.mkdtemp()
    os.makedirs(os.path.join(out, 'src'))
    if source is None:
        with open(os.path.join(REPO, 'BpMods', 'RC', name + '.cpp'), encoding='utf-8-sig') as f:
            source = f.read()
        include = include or '../../AssetGen/include/' in source
        source = source.replace('../../AssetGen/include/', '../include/')
    if include: shutil.copytree(os.path.join(REPO, 'AssetGen', 'include'), os.path.join(out, 'include'))
    src = os.path.join(out, 'src', name + '.cpp')
    with open(src, 'w', encoding='utf-8') as f:
        f.write(source)
    run = asgslot.run([EXE, 'compile', src, API, os.path.join(out, 'out')], capture_output=True, text=True)
    found = glob.glob(os.path.join(out, 'out', '**', name + '.uasset'), recursive=True)
    return run, invariants.Package(found[0][:-7]) if run.returncode == 0 and found else None


def called(pkg, fn):
    return [pkg.path(op[1]).split(':')[-1] for n in pkg.script(pkg.find(fn)) for m in n.walk() for op in m.ops
            if op[0] == 'obj' and op[1] < 0]


@unittest.skipUnless(os.path.exists(EXE) and os.path.isdir(API), 'needs assetgen.exe and an RC UeApi')
class FloatArrayTests(unittest.TestCase):
    """A native TArray<float> (FCustomPrimitiveData::Data) taken element by element, and a float stored through a pointer:
    BpMods/RC/FloatArrayRc.cpp, whose values the RC bpcheck run checks (tools/rcq-jobs/36-bpcheck-lwc.json)."""
    @classmethod
    def setUpClass(cls):
        cls.proc, cls.pkg = compile_rc('FloatArrayRc', None)

    def test_it_compiles(self):
        self.assertEqual(self.proc.returncode, 0, self.proc.stdout + self.proc.stderr)
        self.assertEqual(invariants.check(self.pkg, ['typing_opcodes_known', 'struct_body_exact', 'payload_exact']), [])

    def test_an_element_read_is_widened(self):
        self.assertIn('Conv_FloatToDouble', called(self.pkg, 'AddRead'))
        self.assertIn('Conv_FloatToDouble', called(self.pkg, 'SumLoop'))     # the range-for's by-value element

    def test_an_item_goes_in_as_four_bytes(self):
        # Add's constant item is an EX_FloatConst; Rounds' parameter, a double, goes through Conv_DoubleToFloat
        ops = [m.op for n in self.pkg.script(self.pkg.find('AddRead')) for m in n.walk()]
        self.assertIn(0x1E, ops)
        self.assertIn('Conv_DoubleToFloat', called(self.pkg, 'Rounds'))

    def test_an_element_store_and_an_update_narrow_the_value(self):
        self.assertIn('Conv_DoubleToFloat', called(self.pkg, 'SetIndex'))   # `[0] += 0.25`: a double sum stored
        self.assertIn('Conv_DoubleToFloat', called(self.pkg, 'RefLoop'))    # `V *= 2` through a float& loop variable

    def test_get_fills_a_four_byte_temp(self):
        st = self.pkg.struct(self.pkg.find('GetOut'))
        self.assertIn('FloatProperty', [p.type for p in st.props])
        self.assertTrue({'Array_Get', 'Conv_FloatToDouble'} <= set(called(self.pkg, 'GetOut')))

    def test_a_float_store_through_a_pointer_narrows_the_value(self):
        self.assertIn('Conv_DoubleToFloat', called(self.pkg, 'PtrWrite'))

    def test_a_float_ref_bound_to_a_native_float_is_stored_back(self):
        # Bump(float&) on Cpd.Data[1] and on Tint.G: a double copy each, narrowed back into the four bytes after the call
        self.assertEqual(called(self.pkg, 'RefArg').count('Conv_DoubleToFloat'), 2)
        self.assertIn('a native 4-byte float', self.proc.stdout)

    def test_a_float_ref_bound_through_memory_is_stored_back(self):
        # Bump on (*A)[1] and on (*(TArray<float>*)H)[2]: each call on a double copy is followed by a statement that
        # narrows it back into the four bytes (ArrayThrough's float view), before the next call or the return
        stmts = self.pkg.script(self.pkg.find('RefThru'))
        def calls(n): return [self.pkg.path(op[1]).split(':')[-1] for m in n.walk() for op in m.ops if op[0] == 'obj' and op[1] < 0]
        bumps = [i for i, n in enumerate(stmts) if any(op == ('name', 'Bump') for m in n.walk() for op in m.ops)]
        self.assertEqual(len(bumps), 2)
        for i, j in zip(bumps, bumps[1:] + [len(stmts)]):
            self.assertTrue(any('Conv_DoubleToFloat' in calls(n) for n in stmts[i + 1:j]), i)

    def test_native_float_arrays_meet_only_native_ones(self):
        def build(body, extra=()):
            src = chr(10).join(['#include "UeApi/Types.h"', '#include "UeApi/CoreUObject.h"', '#include "UeApi/Engine.h"',
                                *extra, 'UE_MOD_PACKAGE("/Game/_ElytrasMods/NativeArrRc");', 'class NativeArrRc : public UObject {',
                                'public:', '  FCustomPrimitiveData Cpd;', '  ' + body, '};', ''])
            return compile_rc('NativeArrRc', src)
        # the mod's TArray<float> (doubles) to a native's TArray<float> in and out: refused
        run, _ = build('int F() { TArray<float> In; In.Add(100.0f); TArray<float> Out; '
                       'UAudioMixerBlueprintLibrary::GetMagnitudeForFrequencies(In, Out, nullptr); return Out.Num(); }',
                       ['#include "UeApi/AudioMixer.h"'])
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('GetMagnitudeForFrequencies: its argument 1 is a TArray<float>', run.stdout + run.stderr)
        # a native TArray<float> result: refused, kept or not
        for body in ('int F(UNiagaraComponent* C) { TArray<float> R = UNiagaraDataInterfaceArrayFunctionLibrary::'
                     'GetNiagaraArrayFloat(C, FName("X")); return R.Num(); }',
                     'void F(UNiagaraComponent* C) { UNiagaraDataInterfaceArrayFunctionLibrary::GetNiagaraArrayFloat(C, FName("X")); }'):
            run, _ = build(body, ['#include "UeApi/Niagara.h"'])
            self.assertNotEqual(run.returncode, 0, body)
            self.assertIn('returns a native TArray<float>', run.stdout + run.stderr, body)
        # native to native: both hold 4-byte floats, so the member goes in as it is
        run, pkg = build('void F(UPrimitiveComponent* C) { C->SetCustomPrimitiveDataFloatArray(0, Cpd.Data); }')
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn('SetCustomPrimitiveDataFloatArray', called(pkg, 'F'))

    def test_a_float_argument_without_the_world_context_is_narrowed(self):
        # SetGlobalTimeDilation(float) is genueapi's overload without the world context: its float is still 4 bytes
        src = chr(10).join(['#include "UeApi/Types.h"', '#include "UeApi/CoreUObject.h"', '#include "UeApi/Engine.h"',
                            'UE_MOD_PACKAGE("/Game/_ElytrasMods/WcoFloatRc");', 'class WcoFloatRc : public UObject {',
                            'public:', '  void F(float D) { UGameplayStatics::SetGlobalTimeDilation(D * 0.5f); }', '};', ''])
        run, pkg = compile_rc('WcoFloatRc', src)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn('Conv_DoubleToFloat', called(pkg, 'F'))

    def test_read_double_reads_eight_bytes(self):
        st = self.pkg.struct(self.pkg.find('ReadDoubleBits'))
        self.assertIn('DoubleProperty', [p.type for p in st.props if p.flags & invariants.CPF_ReturnParm])
        self.assertNotIn('Conv_FloatToDouble', called(self.pkg, 'ReadDoubleBits'))

    def test_a_whole_copy_is_refused(self):
        for body in ('TArray<float> L = Cpd.Data; return L.Num();', 'Cpd.Data = TArray<float>(); return 0;',
                     'TArray<float> L; L.Append(Cpd.Data); return L.Num();',
                     'TArray<float>& A = Cpd.Data; return A.Num();'):
            src = chr(10).join(['#include "UeApi/Types.h"', '#include "UeApi/CoreUObject.h"', '#include "UeApi/Engine.h"',
                                'UE_MOD_PACKAGE("/Game/_ElytrasMods/CopyRc");', 'class CopyRc : public UObject {',
                                'public:', '  FCustomPrimitiveData Cpd;', '  int Copy() { ' + body + ' }', '};', ''])
            run, _ = compile_rc('CopyRc', src)
            self.assertNotEqual(run.returncode, 0, body)
            self.assertIn('TArray<float>', run.stdout + run.stderr, body)


@unittest.skipUnless(os.path.exists(EXE) and os.path.isdir(API), 'needs assetgen.exe and an RC UeApi')
class ReadDoubleTests(unittest.TestCase):
    SOURCE = chr(10).join(['#include "UeApi/Types.h"', '#include "UeApi/Engine.h"', '#include "../include/Intrin.h"',
                           'UE_MOD_PACKAGE("/Game/_ElytrasMods/DoubleViewRc");',
                           'class DoubleViewRc : public UObject {', 'public:',
                           '  double ReadAt(int64 A) { return __ReadDouble__(A); }', '};', ''])

    def test_a_double_read_is_eight_bytes_into_a_double_with_no_conversion(self):
        # the int64 view's element (an 8-byte Int64Property copy) is stepped straight into the DoubleProperty return
        # value: the double's bits, which nothing widens or narrows. Its value in game is RC's to show (rcq).
        run, pkg = compile_rc('DoubleViewRc', self.SOURCE, include=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        st = pkg.struct(pkg.find('ReadAt'))
        self.assertIn('DoubleProperty', [p.type for p in st.props if p.flags & invariants.CPF_ReturnParm])
        names = called(pkg, 'ReadAt')
        self.assertNotIn('Conv_FloatToDouble', names)
        self.assertIn('FDerefI64View', [o['name'] for o in pkg.imports + pkg.exports])


@unittest.skipUnless(os.path.exists(EXE) and os.path.isdir(API), 'needs assetgen.exe and an RC UeApi')
class ActorExportTests(unittest.TestCase):
    """BpMods/RC/ActorRc: each export kind an actor mod writes, on 5.6. The actor class, its CDO and SimpleConstructionScript
    with an SCS_Node per component, a component template per node (SceneComponent, StaticMeshComponent, PointLightComponent
    and a mod's own SceneComponent class), a UserDefinedStruct with defaults and a UserDefinedEnum with a display label,
    and ActorRcChild's override of an inherited component. Compiled into a Content folder, as bpbuild lays a mod out, so
    the rules follow an import of the mod's own class into its package."""
    RULES = ['table_bounds', 'names_split', 'import_chains', 'import_unique', 'export_rows', 'export_outer_within',
             'export_name_unique', 'payload_exact', 'cdo_body_exact', 'edl_preload_arcs', 'package_flags',
             'typing_opcodes_known', 'struct_body_exact', 'tag_type_names_struct', 'scs_ich_records',
             'cooked_instancing_flags']

    @classmethod
    def setUpClass(cls):
        cls.out = tempfile.mkdtemp()
        src = os.path.join(cls.out, 'src', 'ActorRc.cpp')
        os.makedirs(os.path.dirname(src))
        shutil.copy(os.path.join(REPO, 'BpMods', 'RC', 'ActorRc.cpp'), src)
        out = os.path.join(cls.out, 'RogueCore', 'Content', '_ElytrasMods', 'ActorRc')
        run = asgslot.run([EXE, 'compile', src, API, out], capture_output=True, text=True)
        assert run.returncode == 0, run.stdout + run.stderr
        cls.log = run.stdout
        cls.bases = {os.path.basename(b)[:-len('.uasset')]: b[:-len('.uasset')]
                     for b in glob.glob(os.path.join(out, '*.uasset'))}
        cls.pkgs = {name: invariants.Package(base) for name, base in cls.bases.items()}
        cls.actor = cls.pkgs['ActorRc']

    def test_every_package_holds_the_structural_rules(self):
        self.assertEqual(sorted(self.pkgs), ['ActorRc', 'ActorRcChild', 'ActorRcCounter', 'EActorRcMode', 'FActorRcRow'])
        for name, pkg in self.pkgs.items():
            self.assertEqual(invariants.check(pkg, self.RULES), [], name)

    def tail(self, name, pkg=None):
        """The int32 words after an export's tag list, to its end."""
        pkg = pkg or self.actor
        k = pkg.find(name)
        b, end = pkg.blob(k), pkg.tags(k).end
        self.assertEqual((len(b) - end) % 4, 0, name)
        return list(struct.unpack_from('<%di' % ((len(b) - end) // 4), b, end))

    def test_a_component_template_ends_in_its_ue5_native_tail(self):
        # the lazy-object GUID bool, then UActorComponent's UCSModifiedProperties count (5.6); a static mesh adds LODData's
        # count, bSerializeAsCookedData (true) and a null MeshPaintTexture, as every RC StaticMeshComponent template ends;
        # a scene component whose bComputeBoundsOnceForGame is set the bIsCooked bool
        self.assertEqual(self.tail('DefaultSceneRoot_GEN_VARIABLE'), [0, 0])
        self.assertEqual(self.tail('Root_GEN_VARIABLE'), [0, 0, 0])
        self.assertEqual(self.tail('Mesh_GEN_VARIABLE'), [0, 0, 0, 1, 0])
        self.assertEqual(self.tail('Lamp_GEN_VARIABLE'), [0, 0])

    def test_a_template_whose_archetype_sets_bounds_once_has_the_bool(self):
        # the flag is the object's value after its tags load, so one its archetype holds counts: Counter's archetype is
        # ActorRcCounter's default object, ActorRcChild's Root override is archetyped on ActorRc's Root template
        self.assertNotIn('bComputeBoundsOnceForGame', [t['name'] for t in self.actor.tags(self.actor.find('Counter_GEN_VARIABLE'))])
        self.assertEqual(self.tail('Counter_GEN_VARIABLE'), [0, 0, 0])
        child = self.pkgs['ActorRcChild']
        self.assertEqual([t['name'] for t in child.tags(child.find('Root_GEN_VARIABLE'))], ['bVisible'])
        self.assertEqual(self.tail('Root_GEN_VARIABLE', child), [0, 0, 0])
        self.assertNotIn('warning', self.log)

    def test_payload_exact_follows_the_archetype_for_bounds_once(self):
        # four bytes short on either template is the loader's Serial size mismatch, though neither tags the flag itself
        for pkg_name, name, msg in (('ActorRc', 'Counter_GEN_VARIABLE', 'a ActorRcCounter_C (native SceneComponent) reads to 50 of 46 bytes'),
                                    ('ActorRcChild', 'Root_GEN_VARIABLE', 'a SceneComponent (native SceneComponent) reads to 46 of 42 bytes')):
            pkg = invariants.Package(self.bases[pkg_name])
            pkg.exports[pkg.find(name)]['size'] -= 4
            self.assertEqual(invariants.check(pkg, ['payload_exact']), [('payload_exact', name, msg)])

    def test_payload_exact_sees_a_static_mesh_without_its_mesh_paint_texture(self):
        # 5.6 reads bSerializeAsCookedData and MeshPaintTexture after LODData: Mesh 8 bytes short was RC's Serial size
        # mismatch, Got 176 Expected 168 (rcq queue 301)
        pkg = invariants.Package(self.bases['ActorRc'])
        k = pkg.find('Mesh_GEN_VARIABLE')
        size = pkg.exports[k]['size']
        pkg.exports[k]['size'] -= 8
        self.assertEqual(invariants.check(pkg, ['payload_exact']),
                         [('payload_exact', 'Mesh_GEN_VARIABLE',
                           'a StaticMeshComponent (native StaticMeshComponent) reads to %d of %d bytes' % (size, size - 8))])

    def test_payload_exact_sees_a_missing_bounds_bool(self):
        # the rule reads the same tail: Root four bytes short is the loader's Serial size mismatch
        pkg = invariants.Package(self.bases['ActorRc'])
        k = pkg.find('Root_GEN_VARIABLE')
        pkg.exports[k]['size'] -= 4
        self.assertEqual(invariants.check(pkg, ['payload_exact']),
                         [('payload_exact', 'Root_GEN_VARIABLE', 'a SceneComponent (native SceneComponent) reads to 46 of 42 bytes')])

    def test_an_override_record_array_has_no_inner_tag_on_5_6(self):
        # 5.6 reads an array of structs' elements right after the count and matches the struct by the type tree
        # (PropertyArray.cpp 660, 1415): a 4.27 inner tag there, or a tree without the struct, loses every override
        child = self.pkgs['ActorRcChild']
        k = next(i for i in range(len(child.exports)) if child.class_of(i + 1) == 'InheritableComponentHandler')
        records = child.tag(k, 'Records')
        self.assertEqual((records['inner'], records['struct']), ('StructProperty', 'ComponentOverrideRecord'))
        self.assertEqual(struct.unpack_from('<i', records['value'])[0], 1)
        first = child.tags(k, records['at'] + 4)
        self.assertEqual([t['name'] for t in first], ['ComponentClass', 'ComponentTemplate', 'ComponentKey'])
        self.assertEqual(first.end, records['at'] + records['size'])
        key = {t['name']: t for t in child.tags(k, first[2]['at'])}
        self.assertEqual(child.names[struct.unpack_from('<i', key['SCSVariableName']['value'])[0]], 'Root')

    def test_tag_type_names_struct_sees_a_struct_array_without_its_struct(self):
        child = invariants.Package(self.bases['ActorRcChild'])
        k = next(i for i in range(len(child.exports)) if child.class_of(i + 1) == 'InheritableComponentHandler')
        del child.tag(k, 'Records')['struct']                    # the tree AssetGen wrote before: ArrayProperty(StructProperty)
        self.assertEqual(invariants.check(child, ['tag_type_names_struct']),
                         [('tag_type_names_struct', child.exports[k]['name'],
                           'tag Records: an ArrayProperty of StructProperty whose type tree names no struct')])

    def test_template_and_cdo_native_floats_are_float_properties(self):
        lamp = {t['name']: t for t in self.actor.tags(self.actor.find('Lamp_GEN_VARIABLE'))}
        self.assertEqual((lamp['Intensity']['type'], struct.unpack('<f', lamp['Intensity']['value'])[0]),
                         ('FloatProperty', 1234.5))
        self.assertEqual(lamp['LightColor']['struct'], 'Color')
        cdo = {t['name']: t for t in self.actor.tags(self.actor.find('Default__ActorRc_C'))}
        self.assertEqual((cdo['CustomTimeDilation']['type'], struct.unpack('<f', cdo['CustomTimeDilation']['value'])[0]),
                         ('FloatProperty', 0.75))
        mesh = {t['name']: t for t in self.actor.tags(self.actor.find('Mesh_GEN_VARIABLE'))}
        self.assertEqual(struct.unpack('<3d', mesh['RelativeLocation']['value']), (0.0, 0.0, 50.0))

    def test_the_scs_holds_a_node_per_component(self):
        scs = {t['name']: t for t in self.actor.tags(self.actor.find('SimpleConstructionScript_0'))}
        self.assertEqual(struct.unpack_from('<i', scs['AllNodes']['value'])[0], 4)         # Root, Mesh, Lamp, Counter
        self.assertEqual(struct.unpack_from('<i', scs['RootNodes']['value'])[0], 1)        # Root; the others hang below it

    def test_struct_defaults_and_enum_names(self):
        row = self.pkgs['FActorRcRow']
        d = {t['name'].split('_')[0]: t for t in row.struct(0).defaults}
        self.assertEqual(struct.unpack('<i', d['N']['value'])[0], 7)
        self.assertEqual((d['W']['type'], struct.unpack('<d', d['W']['value'])[0]), ('DoubleProperty', 2.5))
        self.assertEqual(struct.unpack('<3d', d['V']['value']), (1.0, 2.0, 3.0))
        self.assertEqual((d['On']['bool'], d['Text']['value']), (1, b'\x03\x00\x00\x00hi\x00'))
        self.assertEqual(row.names[struct.unpack_from('<i', d['Mode']['value'])[0]], 'EActorRcMode::Done')
        enum = self.pkgs['EActorRcMode']
        b, at = enum.blob(0), enum.tags(0).end + 4                # past the lazy-object GUID bool
        count = struct.unpack_from('<i', b, at)[0]
        names = [(enum.names[struct.unpack_from('<i', b, at + 4 + 16 * i)[0]], struct.unpack_from('<q', b, at + 12 + 16 * i)[0])
                 for i in range(count)]
        self.assertEqual(names, [('EActorRcMode::Idle', 0), ('EActorRcMode::Busy', 1), ('EActorRcMode::Done', 2),
                                 ('EActorRcMode::EActorRcMode_MAX', 3)])
        self.assertEqual(at + 4 + 16 * count + 1, len(b))        # then the CppForm byte, and nothing more
        self.assertIn('DisplayNameMap', [t['name'] for t in enum.tags(0)])


@unittest.skipUnless(os.path.exists(EXE) and os.path.isdir(API), 'needs assetgen.exe and an RC UeApi')
class Ue5ComponentGapTests(unittest.TestCase):
    """What AssetGen cannot know of a 5.6 component template: a game class's bComputeBoundsOnceForGame (warned, and a
    UE_DEFAULTS line stating it closes the gap), and a native Serialize not yet read for 5.6 (refused)."""
    HEAD = ['#include "UeApi/Types.h"', '#include "UeApi/CoreUObject.h"', '#include "UeApi/Engine.h"',
            # Constraints.h first: MovieSceneTracks.h, which RogueCore.h reaches, uses its struct without including it
            '#include "UeApi/Constraints.h"', '#include "UeApi/RogueCore.h"', 'UE_MOD_PACKAGE("/Game/_ElytrasMods/GapRc");']

    def compile(self, body):
        out = tempfile.mkdtemp()
        src = os.path.join(out, 'src', 'GapRc.cpp')
        os.makedirs(os.path.dirname(src))
        with open(src, 'w') as f: f.write(chr(10).join(self.HEAD + body) + chr(10))
        run = asgslot.run([EXE, 'compile', src, API, os.path.join(out, 'out')], capture_output=True, text=True)
        return run, os.path.join(out, 'out')

    def test_a_game_scene_component_warns_unless_stated(self):
        run, _ = self.compile(['class GapRc : public AActor {', 'public:',
                               '  URotatingSceneComponent *Spin = CreateDefaultSubobject<URotatingSceneComponent>("Spin");', '};'])
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn('GapRc::Spin: URotatingSceneComponent holds a bComputeBoundsOnceForGame that no header says', run.stdout)
        run, out = self.compile(['class GapRc : public AActor {', 'public:',
                                 '  URotatingSceneComponent *Spin = CreateDefaultSubobject<URotatingSceneComponent>("Spin");',
                                 '  GapRc() { Spin->bComputeBoundsOnceForGame = false; }', '};'])
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertNotIn('no header says', run.stdout)

    def test_an_instanced_static_mesh_template_is_refused(self):
        run, _ = self.compile(['class GapRc : public AActor {', 'public:',
                               '  UInstancedStaticMeshComponent *Ism = CreateDefaultSubobject<UInstancedStaticMeshComponent>("Ism");', '};'])
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("InstancedStaticMeshComponent's native Serialize has not been read for UE 5.6", run.stdout + run.stderr)


if __name__ == '__main__':
    unittest.main()
