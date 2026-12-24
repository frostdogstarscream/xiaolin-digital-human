from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import render_variant as variant


class RenderVariantTests(unittest.TestCase):
    def test_conflicting_field_changes_are_not_shipped(self):
        with self.assertRaisesRegex(ValueError, 'manual review'):
            variant.combine(b'original\n',b'modular\n',b'field\n')
        same = b'\n'.join(str(n).encode() for n in range(15))
        self.assertEqual(variant.combine(b'A\n'+same+b'\nB\n',b'new\n'+same+b'\nB\n',
                                         b'A\n'+same+b'\nfield\n'),b'new\n'+same+b'\nfield\n')

    def test_different_lip_revision_is_refused(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/'example.py'
            with patch.object(variant, 'FIELD', {'example.py':variant.trial.digest(b'x=0\n')}):
                source.write_bytes(b'x=0\r\n')
                self.assertEqual(list(variant.verified_renderers(root).values()),[b'x=0\n'])
                source.write_bytes(b'x=1\n')
                with self.assertRaisesRegex(ValueError, 'mismatch'):
                    variant.verified_renderers(root)
