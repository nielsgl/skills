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
