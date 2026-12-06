"""invariants.Package reads UE 5.6 packages: the tagged tag grammar (FPropertyTypeName trees), the unversioned property
header RogueCore's own packages carry, and 5.6's script operands. The last test runs over RC's extracted content
(`pak.py extract ... .uasset .uexp .umap`; RC_CONTENT names the .../RogueCore/Content folder) and is skipped without it."""
import glob
import os
import struct
import unittest

import invariants


def fake(blob, names, unversioned=False):
    """A Package of one export holding blob, without a file: only what tags / struct read."""
    p = invariants.Package.__new__(invariants.Package)
    p.names, p.ue, p.total, p.ue5, p.unversioned_props = names, blob, 0, True, unversioned
    p.exports = [dict(off=0, size=len(blob), cls=0, outer=0, name='X')]
    p._structs, p._tags, p.imports = {}, {}, []
    return p


def n(names, text, num=0):
    return struct.pack('<ii', names.index(text), num)


class Tag5Tests(unittest.TestCase):
    NAMES = ['None', 'Foo', 'ArrayProperty', 'EnumProperty', 'EMode', '/Script/Game', 'Flag', 'BoolProperty',
             'StructProperty', 'FVec', 'MapProperty', 'IntProperty', 'NameProperty']

    def test_tagged_trees(self):
        nm = self.NAMES
        b = b'\x00'                                                      # SerializationControlExtensions
        # Foo: ArrayProperty(1) -> EnumProperty(1) -> EMode(1) -> /Script/Game(0); size 8, no flags
        b += n(nm, 'Foo') + n(nm, 'ArrayProperty') + struct.pack('<i', 1) + n(nm, 'EnumProperty') + struct.pack('<i', 1)
        b += n(nm, 'EMode') + struct.pack('<i', 1) + n(nm, '/Script/Game') + struct.pack('<i', 0) + struct.pack('<i', 8)
        b += b'\x00' + b'\xaa' * 8
        # Flag: BoolProperty(0), size 0, flags BoolTrue
        b += n(nm, 'Flag') + n(nm, 'BoolProperty') + struct.pack('<i', 0) + struct.pack('<i', 0) + b'\x10'
        # Foo: StructProperty(1) -> FVec(1) -> /Script/Game(0); size 4, HasArrayIndex then the index 2
        b += n(nm, 'Foo') + n(nm, 'StructProperty') + struct.pack('<i', 1) + n(nm, 'FVec') + struct.pack('<i', 1)
        b += n(nm, '/Script/Game') + struct.pack('<i', 0) + struct.pack('<i', 4) + b'\x01' + struct.pack('<i', 2) + b'\xbb' * 4
        # Foo: MapProperty(2) -> NameProperty(0), IntProperty(0); size 1
        b += n(nm, 'Foo') + n(nm, 'MapProperty') + struct.pack('<i', 2) + n(nm, 'NameProperty') + struct.pack('<i', 0)
        b += n(nm, 'IntProperty') + struct.pack('<i', 0) + struct.pack('<i', 1) + b'\x00' + b'\xcc'
        b += n(nm, 'None')
        tags = fake(b, nm).tags(0)
        self.assertEqual([t['type'] for t in tags], ['ArrayProperty', 'BoolProperty', 'StructProperty', 'MapProperty'])
        self.assertEqual(tags[0]['inner'], 'EnumProperty')
        self.assertEqual(tags[0]['enum'], 'EMode')                       # an array's enum element names its enum too
        self.assertEqual(tags[0]['value'], b'\xaa' * 8)
        self.assertEqual(tags[1]['bool'], 1)
        self.assertEqual((tags[2]['struct'], tags[2]['index'], tags[2]['value']), ('FVec', 2, b'\xbb' * 4))
        self.assertEqual((tags[3]['inner'], tags[3]['value_type'], tags[3]['value']), ('NameProperty', 'IntProperty', b'\xcc'))
        self.assertEqual(tags.end, len(b))

    def test_plain_byte_reads_enum_none(self):
        # Foo: ByteProperty(0), size 1, no flags: a uint8 with no enum has no tree child, and reads as UE4 spells it
        nm = self.NAMES + ['ByteProperty']
        b = b'\x00' + n(nm, 'Foo') + n(nm, 'ByteProperty') + struct.pack('<i', 0) + struct.pack('<i', 1) + b'\x00\x07'
        b += n(nm, 'None')
        self.assertEqual(fake(b, nm).tags(0)[0]['enum'], 'None')

    def test_unversioned_header_has_no_tags(self):
        # fragments: skip 13 properties, last (0x010d), then the lazy-guid bool, as a UClass export of RC starts
        b = struct.pack('<H', 0x010d) + struct.pack('<i', 0)
        tags = fake(b, self.NAMES, unversioned=True).tags(0)
        self.assertEqual((list(tags), tags.end), ([], 2))


class AutoRtfmTests(unittest.TestCase):
    """uasset.W5 decodes 5.6's AutoRTFM tokens (ScriptSerialization.h 648-665) and EX_BitFieldConst exactly, on disk and in
    memory. No shipped RogueCore script holds AutoRTFM (`uasset.py ops`, DESIGN.md S40), so the bytes are hand-made."""
    def test_transaction_walks_to_its_stop_token(self):
        nm = ['None', 'bFlag']
        prop = struct.pack('<i', 1) + n(nm, 'bFlag') + struct.pack('<i', 0)       # an FFieldPath: one segment, no owner
        b = (b'\x70' + struct.pack('<iI', 7, 99)                                  # EX_AutoRtfmTransact id 7, code offset
             + b'\x72\x27'                                                        # EX_AutoRtfmAbortIfNot EX_True
             + b'\x11' + prop + b'\x01'                                           # EX_BitFieldConst bFlag = 1
             + b'\x71' + struct.pack('<ib', 7, 1)                                 # EX_AutoRtfmStopTransact id 7, AbortingExit
             + b'\x04\x0b\x53')                                                   # EX_Return EX_Nothing, EX_EndOfScript
        pkg = fake(b, nm)
        pkg.dumps_imports, pkg.dumps_exports = [], []
        w = invariants.Walk5(b, 0, pkg)
        while w.o < len(b): w.expr()
        top = w.stack[0].kids
        self.assertEqual([t.op for t in top], [0x70, 0x04, 0x53])
        self.assertEqual([k.op for k in top[0].kids], [0x72, 0x11, 0x71])
        self.assertEqual([k.size for k in top[0].kids], [2, 1 + 8 + 1, 1 + 4 + 1])  # an FProperty* is 8 bytes in memory
        self.assertEqual((top[0].size, w.mem), (9 + 2 + 10 + 6, 9 + 2 + 10 + 6 + 3))
        self.assertEqual(w.o, len(b))

    def test_deprecated_op4a_walks_in_both_grammars(self):
        # EX_DeprecatedOp4A is declared by 4.27 and 5.6 alike, with no operand: W reads it, so `ops` over DRG is exact
        import uasset
        b = b'\x4a\x04\x0b\x53'                                         # DeprecatedOp4A, Return Nothing, EndOfScript
        for grammar in (uasset.W, uasset.W5):
            w = grammar(b, 0, ['None'], [], [])
            while w.o < len(b): w.expr()
            self.assertEqual(([e[4].strip() for e in sorted(w.log)][:1], w.o, w.mem), (['DeprecatedOp4A'], 4, 4))


class RunscriptMathTests(unittest.TestCase):
    def test_runscript_evaluates_ue5_double_math(self):
        import runscript
        m = runscript.MATH
        self.assertEqual((m['Add_DoubleDouble'](1.5, 2.0), m['Percent_DoubleDouble'](5.0, 3.0)), (3.5, 2.0))
        self.assertEqual(m['Conv_DoubleToFloat'](0.1), 0.10000000149011612)      # the narrowing keeps a float's 24 bits
        self.assertEqual(m['Conv_FloatToDouble'](2), 2.0)


RC = os.environ.get('RC_CONTENT', 'D:/tmp/s40rc/content/RogueCore/Content')


@unittest.skipUnless(os.path.isdir(RC + '/AI'), 'RC content not extracted')
class RcPackagesTests(unittest.TestCase):
    def test_every_ai_class_and_script_reads_to_its_header(self):
        bad, count = [], 0
        for base in invariants.packages([RC + '/AI']):
            pkg = invariants.Package(base)
            for i, msg in invariants.struct_body_exact(pkg):
                bad.append((base, pkg.exports[i]['name'], msg))
            count += 1
        self.assertGreater(count, 20)
        self.assertEqual(bad[:5], [])

    def test_unversioned_enum_names_and_struct_defaults(self):
        import genueapi
        names = genueapi.cooked_enum_names([RC], '/Game/GameElements/Barrier/EBarrierState')
        self.assertEqual(names[0], 'NewEnumerator0')            # the header counts a values-map, so the body is searched for
        self.assertGreaterEqual(len(names), 4)
        pkg = invariants.Package(RC + '/GameElements/Objectives/Excavation/Struct_WeigtedActor')
        self.assertIsNone(pkg.struct(0).defaults)                # a UserDefinedStruct's unversioned default is opaque

    def test_uasset_tags_and_struct_read_a_5_6_package(self):
        import contextlib, io, uasset
        base = RC + '/AI/Decorators/DEC_CanGrabTarget'
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            uasset.main(['tags', base, '0'])
            uasset.main(['struct', base, '2'])
        self.assertIn('unversioned properties', out.getvalue())
        self.assertIn('SuperStruct', out.getvalue())
        self.assertIn('consumed', out.getvalue())

    def test_ops_walks_every_ai_script_exactly(self):
        # `uasset.py ops` over the AI folder: every script reaches both header sizes, none holds a rare UE5 token
        import contextlib, io, uasset
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            uasset.main(['ops', RC + '/AI', '--ops=0c,11,4a,70,71,72', '--jobs=1'])
        self.assertRegex(out.getvalue().splitlines()[-2], r'[1-9]\d* script function\(s\) walked, 0 failed; 0 hit\(s\)$')

    @unittest.skipUnless(os.path.isfile(RC + '/Maps/UILevels/LVL_Loading_Tentacle.umap'), 'RC maps not extracted')
    def test_ops_reads_map_packages(self):
        # a level blueprint lives in a .umap: `ops` finds it under a dir and by its base, and walks its script
        import contextlib, io, uasset
        for root in (RC + '/Maps/UILevels', RC + '/Maps/UILevels/LVL_Loading_Tentacle'):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                uasset.main(['ops', root, '--ops=11', '--jobs=1'])
            self.assertIn('LVL_Loading_Tentacle_C:Start Player  BitFieldConst at mem 56 (disk +60)', out.getvalue())
            self.assertRegex(out.getvalue().splitlines()[-2], r' 0 failed; [1-9]\d* hit\(s\) BitFieldConst=\d+$')

    def test_ops_refuses_what_it_cannot_scan(self):
        # `ops` proves a token absent, so a misread option or root stops it instead of printing '0 hit(s)'
        import contextlib, io, uasset
        for args in ([RC + '/AI', '--jobs', '8'], [RC + '/AI', '--op=70'], [RC + '/NoSuchDir'], ['--ops=70']):
            with self.assertRaises(SystemExit) as stop, contextlib.redirect_stdout(io.StringIO()):
                uasset.main(['ops'] + args)
            self.assertIn('usage: uasset.py ops', str(stop.exception))


if __name__ == '__main__':
    unittest.main()
