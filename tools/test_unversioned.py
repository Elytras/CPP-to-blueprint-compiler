"""S40: unversioned.py on RogueCore's own packages (PKG_UnversionedProperties), against the usmap of the dump of the
same build. Needs RC's extracted content (RC_CONTENT, `pak.py extract` of RogueCore-Windows.pak) and the Dumper-7 usmap
of that build (RC_USMAP); skipped where either is missing. RC_USMAP_OLD, the usmap of an older build, checks that a
schema that does not match the package is caught rather than misread."""
import os
import unittest

import invariants
import unversioned

CONTENT = os.environ.get('RC_CONTENT', 'D:/tmp/s40rc/content/RogueCore/Content')
USMAP = os.environ.get('RC_USMAP', 'C:/Dumper-7/5.6.1-163674+Live-RogueCore/Mappings/5.6.1-163674+Live-RogueCore.usmap')
USMAP_OLD = os.environ.get('RC_USMAP_OLD',
                           'C:/Dumper-7/5.6.1-158178+main-RogueCore/Mappings/5.6.1-158178+main-RogueCore.usmap')
THRASHER = 'Enemies/Rafkan/Rammer/Thrasher/ENE_Rafkan_Thrasher'
RF_DEFAULT_SUBOBJECT = 0x40000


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
    def test_another_builds_schema_is_caught(self):
        # 158178's ARammer-side classes differ from 163674's: the header counts values past the old schema
        old = unversioned.Decoder(unversioned.Usmap(USMAP_OLD))
        with self.assertRaises(unversioned.Undecodable):
            old.checked(self.pkg, self.cdo)


if __name__ == '__main__':
    unittest.main()
