"""S40: runscript.py and runvm.py run UE 5.6 packages, so they are RogueCore's offline oracle as they are DRG's
(docs/manual/queue.md 144). The four RC mods (BpMods/RC: HelloRc, MathRc, FloatRefRc, TagsRc) are compiled against
RC's UeApi (RC_UEAPI, a folder named UeApi made by genueapi on the RC dump) with the assetgen in ASSETGEN_EXE, then
every case RC ran in game (tools/rcq-jobs/cases-rc.json and the invokes of 35-bpcheck-paks.json; RC printed these
numbers on 2026-11-12, rcq 37) must come out of both runners. Skipped where assetgen or the UeApi is missing; the
parser tests need neither."""
import contextlib
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import types
import unittest

import runscript
import runvm
import asgslot  # the machine-wide AssetGen queue

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, '..', '..'))
EXE = os.environ.get('ASSETGEN_EXE', os.path.join(REPO, 'x64', 'Release', 'assetgen.exe'))
API = os.environ.get('RC_UEAPI') or next((d for d in ('D:/tmp/s40rc/rcapi/UeApi', os.path.join(REPO, 'BpMods', 'RC', 'UeApi'))
                                          if os.path.exists(os.path.join(d, 'Engine.h'))), '')
JOBS = os.path.join(REPO, 'tools', 'rcq-jobs')
MODS = ('HelloRc', 'MathRc', 'FloatRefRc', 'TagsRc')
CONTROL = 99        # cases-rc.json's controls: a wrong answer on purpose, which RC reported as a FAIL


class ParserTests(unittest.TestCase):
    """P5 reads the 5.6 operands with their disk and memory sizes; no package needed."""
    def walk(self, code):
        t = runscript.P5(code, 0, ['None'], [], [])
        n = t.node()
        self.assertEqual(t.o, len(code))
        return n, t.mem

    def test_double_const_is_eight_bytes(self):
        n, mem = self.walk(b'\x37' + struct.pack('<d', 1e10 + 1))
        self.assertEqual((n.val, mem), (1e10 + 1, 9))

    def test_vector_and_rotator_consts_are_doubles(self):
        # Script.h 226-227: EX_RotationConst 0x22, EX_VectorConst 0x23
        n, mem = self.walk(b'\x23' + struct.pack('<ddd', 1.5, 2.5, 3.5))
        self.assertEqual((n.val, mem), ({'X': 1.5, 'Y': 2.5, 'Z': 3.5}, 25))
        n, _ = self.walk(b'\x22' + struct.pack('<ddd', 10, 20, 30))
        self.assertEqual(n.val, {'Pitch': 10, 'Yaw': 20, 'Roll': 30})
        n, mem = self.walk(b'\x41' + struct.pack('<fff', 1, 2, 3))
        self.assertEqual((n.val, mem), ({'X': 1, 'Y': 2, 'Z': 3}, 13))
        n, mem = self.walk(b'\x2b' + struct.pack('<10d', 0, 0, 0, 1, 4, 5, 6, 1, 1, 1))
        self.assertEqual((n.val['Rotation']['W'], n.val['Translation']['Y'], mem), (1, 5, 81))

    def test_a_vector_const_is_a_vector_to_the_natives(self):
        n, _ = self.walk(b'\x23' + struct.pack('<ddd', 3, 4, 12))
        self.assertEqual(runscript.MATH5['VSize'](n.val), 13)

    def test_cast_tokens_are_5_6_numbers(self):
        # ECastToken was renumbered: ObjectToBool 1 and InterfaceToBool 2 read as 4.27's 0x47 / 0x49, the reals by name
        for token, want in ((1, 0x47), (2, 0x49), (3, 'DoubleToFloat'), (4, 'FloatToDouble')):
            n, _ = self.walk(b'\x38' + bytes([token]) + b'\x37' + struct.pack('<d', 0.1))
            self.assertEqual((n.val, n.kids[0].val), (want, 0.1))

    def test_nothing_int32_carries_four_bytes(self):
        n, mem = self.walk(b'\x0c' + struct.pack('<i', 7))
        self.assertEqual((n.val, mem), (7, 5))

    def test_bitfield_const_is_a_fieldpath_and_a_byte(self):
        # EX_BitFieldConst 0x11: an FFieldPath (count, segments, owner) then the uint8 value. P5 keeps (property, value).
        code = b'\x11' + struct.pack('<i', 1) + struct.pack('<ii', 0, 0) + struct.pack('<i', 0) + bytes([1])
        n, mem = self.walk(code)
        self.assertEqual((n.op, n.val, mem), (0x11, ('None', 1), 10))


class TagTests(unittest.TestCase):
    """_tag_value5 on hand-made tag values; no package needed."""
    def test_a_set_with_elements_to_remove_is_left_undecoded(self):
        # FSetProperty::SerializeItem: the count of elements to remove, those elements, then Num and the elements. A
        # delta against an archetype's set has some to remove: not decoded rather than read from the wrong place.
        q = types.SimpleNamespace(type='SetProperty', subs=[types.SimpleNamespace(type='IntProperty')])
        tag = lambda b: {'type': 'SetProperty', 'value': b}
        self.assertEqual(runscript._tag_value5(None, 0, tag(struct.pack('<4i', 0, 2, 7, 9)), None, q, 0), (True, [7, 9]))
        self.assertEqual(runscript._tag_value5(None, 0, tag(struct.pack('<4i', 1, 5, 1, 7)), None, q, 0), (False, None))


class EngineTests(unittest.TestCase):
    def test_ue5_of_reads_the_package_as_it_is_now(self):
        # a test may compile a 4.27 and a 5.6 package to one path in one process
        d = tempfile.mkdtemp()
        try:
            base = os.path.join(d, 'P')
            for legacy, want in ((-7, False), (-8, True), (-7, False)):
                with open(base + '.uasset', 'wb') as f: f.write(struct.pack('<Ii', 0x9E2A83C1, legacy))
                self.assertEqual(runscript.ue5_of(base), want)
        finally: shutil.rmtree(d, ignore_errors=True)


@unittest.skipUnless(os.path.exists(EXE) and API, 'needs assetgen.exe and an RC UeApi')
class RcOracleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = tempfile.mkdtemp()
        cls.base = {}
        for mod in MODS:
            # compiled from a copy: BpMods/RC's own UeApi/ (two tracked headers) would shadow a generated one elsewhere;
            # each mod's package lands in a Content tree, where Package.resolve finds TagsRc's struct and enum
            src = os.path.join(cls.out, 'src', mod + '.cpp')
            os.makedirs(os.path.dirname(src), exist_ok=True)
            shutil.copy(os.path.join(REPO, 'BpMods', 'RC', mod + '.cpp'), src)
            folder = os.path.join(cls.out, 'RogueCore', 'Content', '_ElytrasMods', mod)
            run = asgslot.run([EXE, 'compile', src, API, folder], capture_output=True, text=True)
            assert run.returncode == 0, run.stdout + run.stderr
            cls.base[mod] = os.path.join(folder, mod)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.out, ignore_errors=True)

    def test_the_packages_are_5_6_ones(self):
        self.assertTrue(all(runscript.ue5_of(b) for b in self.base.values()))

    def test_every_bpcheck_case_rc_ran_comes_out_of_both_runners(self):
        # bpcheck zeroes the members a case leaves out (ZeroMembers), as a run with only the case's self does
        cases = json.load(open(os.path.join(JOBS, 'cases-rc.json'), encoding='utf-8'))
        self.assertEqual(len([c for c in cases if c['mod'] == 'MathRc' and c.get('ret') != CONTROL]), 13)
        for c in cases:
            base = self.base[c['mod']]
            got = runscript.run(base, c['fn'], dict(c.get('self', {})), **c['args'])[0]
            vm = runvm.VM(base, **c.get('self', {})).call(c['fn'], **c['args'])
            with self.subTest(mod=c['mod'], fn=c['fn'], ret=c.get('ret')):
                self.assertEqual(got, vm)
                if c.get('ret') == CONTROL: self.assertNotEqual(got, CONTROL)
                else: self.assertEqual(got, c.get('ret'))

    def test_the_sink_lines_rc_logged(self):
        # LogToModManager is the class's own function: its Msg is the frame runvm logs as the call starts
        for mod, fn, self_vars, line in (('HelloRc', 'Hello', {}, 'Hello from AssetGen on RogueCore'),
                                         ('MathRc', 'Report', {'Scale': 2.5, 'Big': 1e10},
                                          'MathRc Mix 6.0 Precise 1.0 Length 13.0 NormalZ 1.0 LineDistance 3.0 Trunc -7')):
            vm = runvm.VM(self.base[mod], **self_vars)
            vm.ref_params = True
            vm.call(fn)
            self.assertEqual([e['Msg'] for e in vm.env_log if 'Msg' in e], [line])

    def test_the_class_default_object_holds_its_5_6_container_defaults(self):
        # `invoke Default__TagsRc_C <Fn>` in 35-bpcheck-paks.json: RC returned 2, 5, 8, 2, true, 4, 3 and the path
        want = {'PointCount': 2, 'PointY': 5.0, 'RowN': 8, 'RowW': 2.0, 'ModesOk': True, 'NameN': 4, 'IdCount': 3,
                'IconPath': '/Engine/EngineResources/DefaultTexture.DefaultTexture'}
        job = json.load(open(os.path.join(JOBS, '35-bpcheck-paks.json'), encoding='utf-8'))
        self.assertEqual([c.split()[-1] for c in job['commands'] if c.startswith('invoke Default__TagsRc_C')], list(want))
        base = self.base['TagsRc']
        for fn, ret in want.items():
            with self.subTest(fn=fn):
                self.assertEqual(runscript.run(base, fn, runscript.class_defaults(base))[0], ret)
                self.assertEqual(runvm.VM(base, **runscript.class_defaults(base)).call(fn), ret)
        self.assertEqual(runscript.class_defaults(self.base['MathRc']), {'Scale': 2.5, 'Big': 1e10})

    def patched(self, mod, fn, edit):
        """Runs `fn` of `mod` in both runners with its statements edited by edit(stmts) -> stmts; the two SystemExit
        messages, which must agree."""
        base, script_of, msgs = self.base[mod], runscript.script_of, []
        stmts = edit(script_of(base, fn))
        runscript.script_of = lambda b, f: stmts if (b, f) == (base, fn) else script_of(b, f)
        try:
            for runner in (lambda: runscript.run(base, fn), lambda: runvm.VM(base).call(fn)):
                with self.assertRaises(SystemExit) as e: runner()
                msgs.append(str(e.exception.code))
        finally: runscript.script_of = script_of
        self.assertEqual(msgs[0], msgs[1])
        return msgs[0]

    def test_a_double_through_a_native_float_ref_stops_the_run(self):
        # FloatRefRc.Green without its __Single temps: BreakColor would write 4 bytes into each double local, and Green
        # would read about 1e10 in game, not the 0.5 the unpatched tree returns
        def drop_temps(stmts):
            call = next(s for s in stmts if s.op == 0x68 and s.val == 'BreakColor')
            singles = [k.val for k in call.kids[1:]]
            call.kids[1:] = [s.kids[0] for s in stmts if s.op == 0x0F and s.kids[0].val in ('A', 'B', 'C', 'D')][:4]
            return [s for s in stmts if not (s.op == 0x0F and (s.kids[0].val in singles or s.kids[1].op == 0x68
                                                                and s.kids[1].kids[0].val in singles))]
        self.assertEqual(runscript.run(self.base['FloatRefRc'], 'Green')[0], 0.5)
        self.assertEqual(self.patched('FloatRefRc', 'Green', drop_temps),
                         'BreakColor: native float& R onto the DoubleProperty A: the VM writes 4 bytes into an 8-byte double')

    def test_a_double_into_a_native_float_parameter_stops_the_run(self):
        # MathRc.NormalZ's Tolerance is a float literal; an EX_DoubleConst there writes 8 bytes into the native's float
        def double_tolerance(stmts):
            call = next(s.kids[1] for s in stmts if s.op == 0x0F and s.kids[1].op == 0x68 and s.kids[1].val == 'Normal')
            self.assertEqual(call.kids[1].op, 0x1E)
            call.kids[1] = runscript.Node(0x37, call.kids[1].mem)
            call.kids[1].val = 1e-4
            return stmts
        self.assertEqual(self.patched('MathRc', 'NormalZ', double_tolerance),
                         'Normal: native float Tolerance gets an EX_DoubleConst: the VM writes 8 bytes into a 4-byte float')

    def test_the_command_line_queue_144_names(self):
        # `runscript.py <build>/FloatRefRc Sum` printed "no script found" before the port
        for fn, line in (('Sum', '2.5'), ('Green', '0.5')):
            out, argv = io.StringIO(), sys.argv
            sys.argv = ['runscript.py', self.base['FloatRefRc'], fn]
            try:
                with contextlib.redirect_stdout(out): runscript.main()
            finally: sys.argv = argv
            self.assertEqual(out.getvalue().strip(), line)


if __name__ == '__main__':
    unittest.main()
