import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import test_config
from pack import ROOT, read
from captures import capture, probe, views


def adapter():
    return read(Path(__file__).resolve().parent/'fixtures/captures.json')


class AdapterTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'requires Node')
    def test_browser_uses_mock_keychain(self):
        # Record the launch arguments without opening Chrome or touching the login keychain.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            browser = root/'chrome'
            browser.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > args\n')
            browser.chmod(0o700)
            payload = dict(chrome=str(browser), profile=str(root/'profile'), views=[])
            subprocess.run(['node', ROOT/'scripts/capture.mjs'], cwd=root, check=True,
                           input=json.dumps(payload), text=True, capture_output=True, timeout=10)
            self.assertIn('--use-mock-keychain', (root/'args').read_text().splitlines())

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


class TimeZoneTest(unittest.TestCase):
    def test_invalid_zone_fails_preflight_validation(self):
        for zone in ('', '../region', 'Missing/Nowhere', None, 3):
            data = adapter()
            data['states']['awkward']['time_zone'] = zone
            with self.subTest(zone=zone), self.assertRaisesRegex(ValueError,'time_zone'):
                views(data)

    @unittest.skipUnless(os.environ.get('PACK_CAPTURE_TEST'), 'requires installed Chrome and Node')
    def test_browser_local_day_and_utc_default(self):
        data = adapter()
        data['states']['normal']['time_zone'] = 'Europe/Amsterdam'
        for state in data['states'].values():
            state.update(clock='2031-04-12T23:30:00Z',ready=['#correct'])
        probe(data)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'index.html').write_text("""<!doctype html><body>Clock<script>
            const date=new Date(), zone=window.captureFixture.time_zone ?? 'UTC';
            const local=zone==='Europe/Amsterdam';
            if (Intl.DateTimeFormat().resolvedOptions().timeZone===zone &&
                date.getDate()===(local?13:12) && date.getHours()===(local?1:23) &&
                Date.now()===Date.parse('2031-04-12T23:30:00Z')) document.body.id='correct';
            </script>""")
            matrix = views(data)
            self.assertFalse(capture(root,[matrix[0],matrix[-1]],root)[1])


class StatusTest(unittest.TestCase):
    def test_require_matching_stubs_and_valid_statuses(self):
        for statuses in (None, [], {'/other':403}, {'/a':True}, {'/a':'503'}, {'/a':199},
                         {'/a':600}, {'/a':204}, {'/a':205}, {'/a':304}):
            data = adapter()
            data['states']['normal'].update(responses={'/a':{}},response_statuses=statuses)
            with self.subTest(statuses=statuses), self.assertRaises(ValueError):
                views(data)

    @unittest.skipUnless(os.environ.get('PACK_CAPTURE_TEST'), 'requires installed Chrome and Node')
    def test_http_errors_and_unmodified_legacy_json(self):
        data = adapter()
        for state,code in zip(data['states'].values(),[403,503]):
            state.update(ready=[f'#status-{code}'],responses={
                '/error':{'status':'offline'}, '/empty':None, '/plain':{'status':409,'body':'ordinary'}},
                response_statuses={'/error':code,'/empty':204})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'index.html').write_text("""<!doctype html><body>Fixture<script type="module">
            const [error,plain,empty]=await Promise.all(['/error','/plain','/empty'].map(p=>fetch(p)));
            const original=await plain.json();
            const denied=await fetch('/error',{method:'POST'}).then(()=>false,()=>true);
            if (denied && !error.ok && (await error.json()).status==='offline' &&
                plain.status===200 && original.status===409 && original.body==='ordinary' &&
                empty.status===204 && await empty.text()==='') document.body.id='status-'+error.status;
            </script>""")
            matrix = views(data)
            self.assertFalse(capture(root,[matrix[0],matrix[-1]],root)[1])


class DocumentTest(unittest.TestCase):
    def test_strict_default_and_per_state_override(self):
        data = adapter()
        self.assertEqual({v['layout'] for v in views(data)}, {'viewport'})
        data['layout'] = 'document'
        data['states']['normal']['layout'] = 'viewport'
        matrix = views(data)
        self.assertEqual([v['layout'] for v in matrix],['viewport']*4+['document']*4)
        for obj in [data['states']['normal'], data]:
            obj['layout'] = 'auto'
            with self.assertRaisesRegex(ValueError, 'layout'):
                views(data)
            del obj['layout']

    @unittest.skipUnless(os.environ.get('PACK_CAPTURE_TEST'), 'requires installed Chrome and Node')
    def test_scrollable_height_and_unreachable_controls(self):
        data = dict(adapter(),layout='document')
        probe(data)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'index.html').write_text("""<!doctype html><style>
            body{margin:0}main{height:1300px}button{margin-top:1100px}
            </style><main><button>Last</button></main>""")
            (root/'broken.html').write_text("""<!doctype html><main style="height:1400px">
            <section style="height:50px;overflow:hidden"><button style="margin-top:180px">Clipped</button></section>
            <button id="lost" style="position:fixed;top:950px">Lost</button>
            <p style="position:absolute;top:1000px">One</p><p style="position:absolute;top:1000px">Two</p>
            <section style="width:1600px">Overflow</section></main>""")
            (root/'locked.html').write_text('<!doctype html><body style="overflow:hidden"><main style="height:1300px">'
                                           '<button id="locked" style="margin-top:1100px">Lost</button></main>')
            v = views(data)[1]
            v['state']['ready'] = ['main']
            deep = dict(v,state=dict(v['state'],ready=['button']))
            shots, issues = capture(root,[deep,dict(v,layout='viewport'),dict(v,entry='broken.html'),
                                           dict(v,entry='locked.html')],root)
            def dimensions(path):
                import struct
                return struct.unpack('>II',path.read_bytes()[16:24])
            self.assertEqual(dimensions(shots[0]),(390,844))
            self.assertEqual(dimensions(root/'document-1.png'),(390,1300))
            self.assertFalse((root/'document-2.png').exists())
            self.assertFalse(any(i.startswith('view 1:') for i in issues),issues)
            for issue in ('2: outside viewport: button','3: clipped content: button',
                          '3: outside viewport: #lost','3: horizontal scrolling',
                          '3: overlapping text: p and p','4: outside viewport: #locked'):
                self.assertIn('view '+issue,issues)
