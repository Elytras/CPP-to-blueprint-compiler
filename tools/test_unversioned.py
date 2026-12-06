"""S40: unversioned.py on RogueCore's own packages (PKG_UnversionedProperties), against the usmap of the dump of the
same build. Needs RC's extracted content (RC_CONTENT, `pak.py extract` of RogueCore-Windows.pak) and the Dumper-7 usmap
of that build (RC_USMAP); skipped where either is missing. RC_USMAP_OLD, the usmap of an older build, shows what the
read itself catches of a schema that does not match the package (some of it), and what only build_check does (the rest).
DecoderChecks and BuildCheck need neither."""
import os
import struct
import tempfile
import types
import unittest

import invariants
import unversioned

CONTENT = os.environ.get('RC_CONTENT', 'D:/tmp/s40rc/content/RogueCore/Content')
USMAP = os.environ.get('RC_USMAP', 'C:/Dumper-7/5.6.1-163674+Live-RogueCore/Mappings/5.6.1-163674+Live-RogueCore.usmap')
USMAP_OLD = os.environ.get('RC_USMAP_OLD',
                           'C:/Dumper-7/5.6.1-158178+main-RogueCore/Mappings/5.6.1-158178+main-RogueCore.usmap')
THRASHER = 'Enemies/Rafkan/Rammer/Thrasher/ENE_Rafkan_Thrasher'
RF_DEFAULT_SUBOBJECT = 0x40000


def one_value(t, raw):
    """An unversioned struct of one property of type t (a header of one fragment: no skip, no zeroes, one value, the
    last) and its bytes, with a schema to read it against."""
    return unversioned.R(struct.pack('<H', 1 << 9 | 0x100) + raw), [unversioned.Prop('P', 1, t)]


class DecoderChecks(unittest.TestCase):
    """The value checks a usmap of another build can fail (bytes that read cleanly under the wrong names otherwise), and
    a bad read in a package the read reaches raising Undecodable. Offline: a package of two imports and three exports."""

    def setUp(self):
        usmap = types.SimpleNamespace(version=4, enums={'EFoo': {0: 'A', 1: 'B', 2: 'EFoo_MAX'}}, structs={})
        self.dec = unversioned.Decoder(usmap)
        self.pkg = types.SimpleNamespace(imports=[None] * 2, exports=[None] * 3, names=['None'])

    def read(self, t, raw):
        r, schema = one_value(t, raw)
        return self.dec.read_struct(self.pkg, r, schema)

    def test_a_bool_is_0_or_1(self):
        self.assertEqual(self.read(('BoolProperty',), b'\x01')[0].value, 1)
        with self.assertRaises(unversioned.Undecodable): self.read(('BoolProperty',), b'\x02')

    def test_a_native_enums_value_is_one_of_its_values(self):
        enum = ('EnumProperty', ('ByteProperty',), 'EFoo')
        self.assertEqual(self.read(enum, b'\x02')[0].value, 2)
        with self.assertRaises(unversioned.Undecodable): self.read(enum, b'\x05')
        # a Blueprint's enum is not in the usmap: any value
        self.assertEqual(self.read(('EnumProperty', ('ByteProperty',), 'UserEnum'), b'\x05')[0].value, 5)

    def test_an_object_index_is_inside_the_package(self):
        for i in (-2, 0, 3):
            self.assertEqual(self.read(('ObjectProperty',), struct.pack('<i', i))[0].value, ('object', i))
        for i in (-3, 4):
            with self.assertRaises(unversioned.Undecodable): self.read(('ObjectProperty',), struct.pack('<i', i))

    def test_a_bad_read_in_another_package_is_undecodable(self):
        # a UserDefinedStruct value's schema is built during the read, off its package: Package.struct's ValueError
        # (no struct body found) and the like come out as Undecodable, never as a crash of the caller
        def fail(ref): raise ValueError('no struct body found past its unversioned header')
        self.dec.struct_schema = fail
        with self.assertRaises(unversioned.Undecodable): self.read(('StructProperty', (None, 0)), b'\x00\x01')


class BuildCheck(unittest.TestCase):
    """pak.py extract's stamp against the usmap's name (unversioned.build_check)."""

    def stamped(self, text):
        d = tempfile.mkdtemp()
        content = os.path.join(d, 'RogueCore', 'Content')
        os.makedirs(content)
        if text is not None:
            with open(os.path.join(d, unversioned.BUILD_STAMP), 'w') as f: f.write(text + '\nX.pak\n')
        return content

    def test_builds(self):
        usmap = 'C:/x/Mappings/5.6.1-163674+Live-RogueCore.usmap'
        self.assertEqual(unversioned.usmap_build(usmap), 163674)
        self.assertIs(unversioned.build_check(self.stamped('Live-CL-163674'), usmap)[0], True)
        self.assertIs(unversioned.build_check(self.stamped('Live-CL-165890'), usmap)[0], False)
        self.assertIsNone(unversioned.build_check(self.stamped(None), usmap)[0])
        self.assertIsNone(unversioned.build_check(self.stamped('unknown'), usmap)[0])
        self.assertIsNone(unversioned.build_check(self.stamped('Live-CL-163674'), 'C:/x/renamed.usmap')[0])


@unittest.skipUnless(os.path.isdir(CONTENT) and os.path.exists(USMAP), 'needs RC content and its usmap')
class UnversionedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        invariants.GAME_CONTENT[:] = [CONTENT]
        cls.dec = unversioned.Decoder(unversioned.Usmap(USMAP))
        cls.pkg = invariants.load(os.path.join(CONTENT, THRASHER))
        cls.cdo = cls.pkg.find('Default__ENE_Rafkan_Thrasher_C')

    def test_the_usmap_reads(self):
        sup, props = self.dec.usmap.structs['Vector']
        self.assertEqual([(p.name, p.type) for p in props], [(n, ('DoubleProperty',)) for n in 'XYZ'])
        self.assertIsNone(sup)
        self.assertEqual(self.dec.usmap.structs['Pawn'][0], 'Actor')

    def test_a_schema_is_own_properties_first_then_each_super(self):
        # UStruct::Link's TFieldIterator walk (Class.cpp 1068, UnrealType.h 6736): the Blueprint's own variables, its
        # native parents' after, AActor's before UObject's nothing
        names = [p.name for p in self.dec.class_schema(self.pkg, self.pkg.exports[self.cdo]['cls'])]
        self.assertEqual(names[0], 'UberGraphFrame')
        self.assertLess(names.index('Charge Sound'), names.index('HealthComponent'))
        self.assertLess(names.index('HealthComponent'), names.index('RootComponent'))     # a game class's, then AActor's
        self.assertEqual(names[-len(self.dec.native_schema('Actor')):], [p.name for p in self.dec.native_schema('Actor')])

    def test_a_blueprint_cdo_reads_to_its_object_guid_flag(self):
        v = self.dec.checked(self.pkg, self.cdo)
        self.assertEqual(self.pkg.blob(self.cdo)[v.end:], bytes(4))      # HasGuid 0, and nothing after on an actor
        self.assertEqual(v.get('GameplayTags').value, ['Attitude.Hostile', 'Creatures.CoreSpawn', 'Enemy.Type.Regular'])
        self.assertEqual(v.get('MaxColdSlowdown').value, 0.5)

    def test_component_members_name_the_cdos_default_subobjects(self):
        # what genueapi's GAME_MEMBER_SUBOBJECTS joins: a native member's value is the CDO's subobject of its name
        rows = {t['name']: t for t in unversioned.rows(self.dec.checked(self.pkg, self.cdo))}
        for member in ('HealthComponent', 'PawnStats', 'Death', 'RootComponent'):
            t = rows[member]
            self.assertEqual((t['type'], t['size']), ('ObjectProperty', 4))
            o = self.pkg.obj(t['decoded'][1])
            self.assertEqual(o['outer'], self.cdo + 1)
            self.assertTrue(o['flags'] & RF_DEFAULT_SUBOBJECT)
        joined = lambda m: (self.pkg.obj(rows[m]['decoded'][1])['name'], self.pkg.class_of(rows[m]['decoded'][1]))
        self.assertEqual(joined('HealthComponent'), ('HealthComponent', 'EnemyHealthComponent'))
        self.assertEqual(joined('Death'), ('Death', 'DeathFXComponent'))
        self.assertEqual(joined('RootComponent'), ('SceneComponent', 'DeepPathfinderSceneComponent'))   # not by name

    def test_an_anim_blueprint_cdo_reads_its_sparse_class_data_to_the_end(self):
        # BlueprintGeneratedClass.cpp 836-878: the SparseClassDataStruct index after the values, then that struct
        pkg = invariants.load(os.path.join(CONTENT, 'Enemies/Rafkan/Rammer/ABP_Rammer'))
        v = self.dec.checked(pkg, pkg.find('Default__ABP_Rammer_C'))
        self.assertIsNotNone(v.sparse)
        self.assertEqual(v.sparse.end, len(pkg.blob(pkg.find('Default__ABP_Rammer_C'))))

    def test_an_anim_blueprint_class_body_is_found_past_its_header_values(self):
        # Package.struct's search: a wrong start read to the end too, with its AnimGraph function as the super
        pkg = invariants.load(os.path.join(CONTENT, 'Critters/LootBug/ABP_LootBugTest'))
        cdo = pkg.find('Default__ABP_LootBugTest_C')
        st = pkg.struct(pkg.exports[cdo]['cls'] - 1)
        self.assertEqual(pkg.path(st.super), '/Script/RogueCore.TestAnimInstance')
        self.assertEqual(st.cdo, cdo + 1)
        self.dec.checked(pkg, cdo)

    def test_component_templates_read(self):
        k = self.pkg.find('ExplosionCapsule_GEN_VARIABLE')
        self.dec.checked(self.pkg, k)

    def test_a_user_defined_structs_defaults_read_to_the_exports_end(self):
        pkg = invariants.load(os.path.join(CONTENT, 'UI/Art/WidgetParts/MenuColorAndOpacity'))
        i = pkg.find('MenuColorAndOpacity')
        rows = unversioned.rows(self.dec.struct_defaults(pkg, i, pkg.struct(i).defaults_at))
        self.assertEqual([(t['name'].split('_')[0], t['type'], t['decoded']) for t in rows],
                         [('Color', 'ByteProperty', 8), ('Opacity', 'DoubleProperty', 1.0)])

    @unittest.skipUnless(os.path.exists(USMAP_OLD), 'needs an older build\'s usmap')
    def test_another_builds_schema_is_sometimes_caught(self):
        # Caught by the read: 158178's ARammer-side classes differ from 163674's, so the header counts values past the
        # old schema; BP_EliteDropPod_RamRod's bytes read as RequireAllPlayersInTransport = 2, no bool.
        old = unversioned.Decoder(unversioned.Usmap(USMAP_OLD))
        with self.assertRaises(unversioned.Undecodable):
            old.checked(self.pkg, self.cdo)
        ramrod = invariants.load(os.path.join(CONTENT, 'GameElements/DropPod/BP_EliteDropPod_RamRod'))
        self.dec.checked(ramrod, ramrod.find('Default__BP_EliteDropPod_RamRod_C'))
        with self.assertRaisesRegex(unversioned.Undecodable, 'a bool of 2'):
            old.checked(ramrod, ramrod.find('Default__BP_EliteDropPod_RamRod_C'))
        # Not caught by the read: BP_Elevator_Exit_Safe's CDO reads to its end under both, its RootComponent (export
        # 0x12) as AActor's ParentComponent under 158178. Only build_check, the extract's build against the usmap's,
        # refuses that pair.
        lift = invariants.load(os.path.join(CONTENT, 'GameElements/Elevator/BP_Elevator_Exit_Safe'))
        cdo = lift.find('Default__BP_Elevator_Exit_Safe_C')
        named = lambda d: [v.name for v in d.checked(lift, cdo) if v.value == ('object', 0x12)]
        self.assertEqual((named(self.dec), named(old)), (['RootComponent'], ['ParentComponent']))
        d = tempfile.mkdtemp()
        with open(os.path.join(d, unversioned.BUILD_STAMP), 'w') as f: f.write('Live-CL-163674\n')
        self.assertEqual(unversioned.build_check(d, USMAP), (True, 'CL-163674'))
        self.assertIs(unversioned.build_check(d, USMAP_OLD)[0], False)


if __name__ == '__main__':
    unittest.main()
