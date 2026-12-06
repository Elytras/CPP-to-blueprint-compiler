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
    run = subprocess.run([EXE, 'compile', src, API, os.path.join(out, 'out')], capture_output=True, text=True)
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


if __name__ == '__main__':
    unittest.main()
