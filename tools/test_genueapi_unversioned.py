"""S40: genueapi's reads of RogueCore's unversioned packages (UNVERSIONED, object_tags, struct_defaults, game_structs'
DoubleProperty, unversioned_decoder's build and usmap guards). What the RC UeApi's component-member joins
(GAME_MEMBER_SUBOBJECTS) and game-struct initializers are made from: without these, a regression drops them back to none
and nothing else fails. The RC tests need the extract and the 163674 usmap (as test_unversioned.py) and are skipped
without; UnversionedDecoderGuards runs anywhere."""
from contextlib import ExitStack
import os
import struct
import tempfile
import unittest
from unittest.mock import patch

import genueapi
import invariants
import unversioned

CONTENT = os.environ.get('RC_CONTENT', 'D:/tmp/s40rc/content/RogueCore/Content')
USMAP = os.environ.get('RC_USMAP', 'C:/Dumper-7/5.6.1-163674+Live-RogueCore/Mappings/5.6.1-163674+Live-RogueCore.usmap')
THRASHER = 'Enemies/Rafkan/Rammer/Thrasher/ENE_Rafkan_Thrasher'
MENU_COLOR = '/Game/UI/Art/WidgetParts/MenuColorAndOpacity'


def stamped(text):
    """A content dir of an extract whose pak-build.txt says text (none for None)."""
    d = tempfile.mkdtemp()
    content = os.path.join(d, 'RogueCore', 'Content')
    os.makedirs(content)
    if text is not None:
        with open(os.path.join(d, unversioned.BUILD_STAMP), 'w') as f: f.write(text + '\n')
    return content


class UnversionedDecoderGuards(unittest.TestCase):
    """unversioned_decoder: a usmap of another build than the extract's is not read; one that does not read (a zstd
    usmap on a Python before 3.14, a versioned one) leaves the values out rather than stopping the run."""

    def test_no_usmap(self):
        self.assertIsNone(genueapi.unversioned_decoder(None, stamped(None))[0])

    def test_another_build_is_not_read(self):
        dec, why = genueapi.unversioned_decoder('C:/x/Mappings/5.6.1-163674+Live-RogueCore.usmap',
                                                stamped('Live-CL-165890'))
        self.assertIsNone(dec)
        self.assertIn('NOT READ', why)
        self.assertIn('CL-165890', why)

    def test_an_unreadable_usmap_is_left_out(self):
        bad = os.path.join(tempfile.mkdtemp(), '5.6.1-163674+Live-RogueCore.usmap')
        with open(bad, 'wb') as f: f.write(b'not a usmap')
        dec, why = genueapi.unversioned_decoder(bad, stamped('Live-CL-163674'))
        self.assertIsNone(dec)
        self.assertIn('unreadable', why)
        with patch.object(unversioned, 'Usmap', side_effect=ImportError("No module named 'compression'")):
            dec, why = genueapi.unversioned_decoder(bad, stamped(None))
        self.assertIsNone(dec)
        self.assertIn('Python 3.14', why)


@unittest.skipUnless(os.path.isdir(CONTENT) and os.path.exists(USMAP), 'needs RC content and its usmap')
class UnversionedGenueapi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        invariants.GAME_CONTENT[:] = [CONTENT]
        cls.dec = unversioned.Decoder(unversioned.Usmap(USMAP))

    def setUp(self):
        self.stack = ExitStack()
        self.stack.enter_context(patch.object(genueapi, 'UNVERSIONED', self.dec))
        self.addCleanup(self.stack.close)

    def test_an_unstamped_extract_is_read_with_a_warning(self):
        dec, why = genueapi.unversioned_decoder(USMAP, CONTENT)
        self.assertIsNotNone(dec)
        self.assertIn('WARNING', why)

    def test_object_tags_reads_a_cdos_component_members(self):
        p = invariants.load(os.path.join(CONTENT, THRASHER))
        rows = dict((t['name'], t) for t in genueapi.object_tags(p, p.find('Default__ENE_Rafkan_Thrasher_C')))
        for member in ('HealthComponent', 'RootComponent'):
            self.assertEqual((rows[member]['type'], rows[member]['size']), ('ObjectProperty', 4))
            # scan_game's join: the value is the index of a subobject of the CDO
            self.assertGreater(struct.unpack_from('<i', rows[member]['value'])[0], 0)

    def test_object_tags_is_none_without_a_decoder(self):
        p = invariants.load(os.path.join(CONTENT, THRASHER))
        with patch.object(genueapi, 'UNVERSIONED', None):
            self.assertIsNone(genueapi.object_tags(p, p.find('Default__ENE_Rafkan_Thrasher_C')))

    def test_struct_defaults_reads_an_unversioned_default_instance(self):
        rows = genueapi.struct_defaults([CONTENT], MENU_COLOR)
        self.assertIsInstance(rows, list)
        opacity = [t for t in rows if t['name'].startswith('Opacity_')]
        self.assertEqual(opacity[0]['type'], 'DoubleProperty')
        self.assertEqual(struct.unpack('<d', opacity[0]['value'])[0], 1.0)
        with patch.object(genueapi, 'UNVERSIONED', None):
            self.assertEqual(genueapi.struct_defaults([CONTENT], MENU_COLOR), 'unversioned defaults')

    def game_struct(self, real_fields):
        """FMenuColorAndOpacity as parse_structs would have it, alone in STRUCTS, its members joined to real_fields."""
        st = genueapi.Struct('FMenuColorAndOpacity', '', MENU_COLOR, 'MenuColorAndOpacity', 0x10)
        st.is_game, st.complete = True, True
        st.fields = [(t, n) for t, n, _ in real_fields]
        st.raw_fields = [(t, n, False) for t, n, _ in real_fields]
        real = dict((8 * k, [r]) for k, (_, _, r) in enumerate(real_fields))
        for name, value in (('STRUCTS', {st.cpp: st}), ('GAPS', []), ('GAME_STRUCT_NAMES', {}), ('DECLARED', set()),
                            ('REAL_FIELDS', {MENU_COLOR + '.MenuColorAndOpacity': real})):
            self.stack.enter_context(patch.object(genueapi, name, value))
        return st

    def test_game_structs_reads_the_decoded_defaults(self):
        rows = genueapi.struct_defaults([CONTENT], MENU_COLOR)
        color, opacity = [t['name'] for t in rows]
        # The real struct: its Color, an ENUM_MenuColors byte of 8, is a default no initializer says, so it is dropped
        # for that (not for "unversioned defaults"): no RC struct of the 2026-11-11 extract has a double initializer.
        st = self.game_struct([('EENUM_MenuColors', 'Color', color), ('double', 'Opacity', opacity)])
        genueapi.game_structs('/Game/_ElytrasMods/', [CONTENT])
        self.assertNotIn(st.cpp, genueapi.STRUCTS)
        self.assertEqual([g[-1] for g in genueapi.GAPS], ['a ByteProperty default'])

    def test_game_structs_says_a_double_default(self):
        # The DoubleProperty branch on the decoded Opacity, the struct's defaults with Color left out
        opacity = [t for t in genueapi.struct_defaults([CONTENT], MENU_COLOR) if t['name'].startswith('Opacity_')]
        st = self.game_struct([('double', 'Opacity', opacity[0]['name'])])
        with patch.object(genueapi, 'struct_defaults', return_value=opacity):
            genueapi.game_structs('/Game/_ElytrasMods/', [CONTENT])
        self.assertEqual(st.inits, {'Opacity': '1.0'})


if __name__ == '__main__':
    unittest.main()
