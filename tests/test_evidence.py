from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_captures import adapter
from pack import save, read
from evidence import prepare, publish


HEAD = 'a'*40
PR = dict(headRefOid=HEAD,number=7,baseRefOid='b'*40)


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.area = Path(tmp.name).resolve()
        self.visual = dict(adapter=adapter(),workspace=str(self.area),large=True)
        self.state = dict(visual=self.visual,repo='test/demo')
        for name in ['baseline','first','checked','reference-A','reference-B','reference-C']:
            folder = self.area/(name+'-test')
            folder.mkdir()
            images = [folder/f'view-{i+1}.png' for i in range(8)]
            for image in images:
                image.write_bytes(b'\x89PNG\r\n\x1a\n'+str(image.name).encode())
            save(self.area/(name+'.json'),dict(images=list(map(str,images)),stage=name.split('-')[0],head=HEAD,
                 digests=[sha256(i.read_bytes()).hexdigest() for i in images],issues=[]))
        save(self.area/'selection.json',dict(winner='B',completed=3))
        save(self.area/'picture-review.json',dict(strength='private note'))
        git = patch('evidence.git',side_effect=lambda *a: HEAD if a[0]=='rev-parse' else '')
        git.start()
        self.addCleanup(git.stop)

    def test_artifact_is_complete_commit_bound_and_idempotent(self):
        result = prepare(self.state)
        body = Path(result['path']).read_text()
        self.assertIn('Option B · Chosen',body)
        self.assertEqual(body.count('data:image/png;base64,'),30)
        for word in ('private note','Fern House',str(self.area),'<script'):
            self.assertNotIn(word,body)
        current = dict(state='open',head=dict(sha=HEAD),base=dict(sha=PR['baseRefOid']))
        with patch('evidence.subprocess.run') as call:
            call.return_value = subprocess.CompletedProcess([],0,json.dumps(current))
            self.assertTrue(publish(self.state,PR)['published'])
            self.assertTrue(publish(self.state,PR)['published'])
            self.assertEqual(call.call_count,2)
            self.assertIn('repos/test/demo/pulls/7/artifacts/screen-comparison',call.call_args.args[0])
            self.assertEqual(json.loads(call.call_args.kwargs['input']),dict(body=body,type='embedded_html',commit_oid=HEAD))

    def test_ordinary_without_baseline_and_no_stale_or_changed_images(self):
        self.visual['large'] = False
        (self.area/'baseline.json').unlink()
        body = Path(prepare(self.state)['path']).read_text()
        self.assertEqual(body.count('data:image/png;base64,'),16)
        with patch('evidence.subprocess.run') as call:
            self.assertFalse(publish(self.state,dict(PR,headRefOid='c'*40))['published'])
            (self.area/'first-test/view-1.png').write_bytes(b'changed')
            self.assertFalse(publish(self.state,PR)['published'])
            call.assert_not_called()

    def test_outage_and_moved_remote_never_claim_success(self):
        prepare(self.state)
        with patch('evidence.subprocess.run') as call:
            call.side_effect = [OSError(),subprocess.CompletedProcess([],0,'{"state":"closed"}')]
            for _ in range(2):
                self.assertFalse(publish(self.state,PR)['published'])
            self.assertEqual(call.call_count,2)
        self.visual['adapter']['data'] = 'personal'
        with self.assertRaisesRegex(ValueError,'invented'):
            prepare(self.state)

    def test_changed_option_cannot_reach_a_reviewer(self):
        from visual import compare
        self.visual['builder'] = 'codex'
        (self.area/'selection.json').unlink()
        for letter in 'ABC':
            path = self.area/f'reference-{letter}.json'
            save(path,dict(read(path),round=3))
        (self.area/'reference-C-test/view-2.png').write_bytes(b'substitute')
        with patch('pictures.rank') as rank:
            with self.assertRaisesRegex(ValueError,'Capture changed'):
                compare(self.state,dict(review={}))
            rank.assert_not_called()

    def test_setup_preserves_guide_and_shipped_picture(self):
        from guide import setup, snapshot, GUIDE
        from contextlib import chdir
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), patch('guide.git',side_effect=lambda *a: HEAD if a[0]=='rev-parse' else ''):
            self.assertTrue(setup()['created'])
            self.assertEqual(GUIDE.read_text().count('## '),3)
            GUIDE.write_text('Project decisions')
            self.assertFalse(setup()['created'])
            self.assertEqual(GUIDE.read_text(),'Project decisions')
            with self.assertRaises(ValueError):
                snapshot(self.state,'../outside')
            result = snapshot(self.state,'schedule')
            self.assertTrue(result['changed'])
            self.assertEqual(Path(result['picture']).read_bytes(),(self.area/'checked-test/view-1.png').read_bytes())
            self.assertFalse(snapshot(self.state,'schedule')['changed'])

    def test_checked_document_pairs_keep_initial_viewports(self):
        self.visual['adapter']['states']['awkward']['layout'] = 'document'
        for stage in ['baseline','first','checked']:
            file = self.area/(stage+'.json')
            rec = read(file)
            rec['documents'] = {}
            for i in range(4,8):
                path = Path(rec['images'][i]).with_name(f'document-{i+1}.png')
                data = b'\x89PNG\r\n\x1a\nfull'
                path.write_bytes(data)
                rec['documents'][str(i)] = dict(image=str(path),digest=sha256(data).hexdigest())
            save(file,rec)
        body = Path(prepare(self.state)['path']).read_text()
        self.assertEqual(body.count('data:image/png;base64,'),42)
        self.assertEqual(body.count(' · Full page'),4)
        self.assertEqual(body.count(' · Viewport'),8)
        path.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'Capture changed'):
            prepare(self.state)
