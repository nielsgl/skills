import os
from pathlib import Path
import tempfile
import unittest
import test_config
from pack import read
from captures import capture, probe, views


def adapter():
    return read(Path(__file__).resolve().parent/'fixtures/captures.json')


class AdapterTest(unittest.TestCase):
    def test_invented_matrix(self):
        matrix = views(adapter())
        self.assertEqual(len(matrix), 8)
        self.assertEqual({v['theme'] for v in matrix}, {'light','dark'})
        self.assertEqual({v['viewport'][0] for v in matrix}, {390,1100})
        self.assertEqual({v['state']['storage'].get('busy') for v in matrix}, {None,'yes'})

    def test_unsafe_targets_and_incomplete_state(self):
        for key, value in [('command','check --typo'),('data','live'),('entry','../index.html'),
                           ('root','/'),('viewports',[[390,844]]),('themes',['dark'])]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                views(dict(adapter(), **{key:value}))
        for key in ('ready','clock','pairing','storage','responses'):
            data = adapter()
            del data['states']['normal'][key]
            with self.assertRaises(ValueError):
                views(data)

    def test_suspect_credential_is_never_echoed(self):
        data = adapter()
        token = 'Bearer ' + 'X' * 24
        data['states']['normal']['storage']['session'] = token
        with self.assertRaisesRegex(ValueError, 'credential') as error:
            views(data)
        self.assertNotIn(token, str(error.exception))

    @unittest.skipUnless(os.environ.get('PACK_CAPTURE_TEST'), 'requires installed Chrome and Node')
    def test_browser_and_missing_pairing(self):
        data = adapter()
        probe(data)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'index.html').write_text('<p data-ready="normal">Missing pair</p><p style="visibility:hidden" data-paired="yes">Pair</p>')
            with self.assertRaisesRegex(ValueError, 'Expected fixture state absent'):
                capture(root, views(data)[:1], root)
