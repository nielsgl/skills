import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_config import BASIC
from pack import config
from pictures import once

REPORT = dict(strength='Clear.', weaknesses=['One','Two','Three'])


class PictureTest(unittest.TestCase):
    def test_blind_opposite_provider_and_single_call(self):
        for builder, other in [('claude','codex'),('codex','claude')]:
            with tempfile.TemporaryDirectory() as tmp, patch('pictures.run_reviewer') as run:
                area = Path(tmp)
                image = area/'secret-ticket-name.png'
                image.write_bytes(b'pixels')
                review = config(BASIC)['review']
                review['reviewers'] = ['codex','claude']
                out = dict(structured_output=REPORT) if other == 'claude' else REPORT
                run.return_value = subprocess.CompletedProcess([],0,json.dumps(out),'')
                result = once(area,builder,review,[image])
                self.assertEqual(result,dict(provider=other,**REPORT))
                self.assertEqual(once(area,builder,review,[image]),result)
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0][0],other)
                self.assertNotIn(image.name,str(run.call_args))
                self.assertNotIn('secret-ticket-name',run.call_args.kwargs['input'])

    def test_no_fallback_or_verdict(self):
        with tempfile.TemporaryDirectory() as tmp, patch('pictures.run_reviewer') as run:
            review = config(BASIC)['review']
            self.assertIn('unavailable',once(Path(tmp),'claude',review,[]))
            run.assert_not_called()
        for result in (dict(REPORT,score=3),dict(REPORT,weaknesses=['One'])):
            with tempfile.TemporaryDirectory() as tmp, patch('pictures.run_reviewer') as run:
                run.return_value = subprocess.CompletedProcess([],0,json.dumps(dict(structured_output=result)),'')
                self.assertIn('unavailable',once(Path(tmp),'codex',review,[]))


class ComparisonTest(unittest.TestCase):
    def test_blind_balanced_rank_and_resume(self):
        from pictures import rank
        review = config(BASIC)['review']
        review['reviewers'] = ['codex','claude']
        pairs = {k:[k+'wide',k+'narrow'] for k in 'ABC'}
        for builder, other in [('codex','claude'),('claude','codex')]:
            with tempfile.TemporaryDirectory() as tmp, patch('pictures.request') as call:
                call.side_effect = [dict(ranking=r,reason='Readable') for r in ('213','132','321')]
                result = rank(Path(tmp),builder,review,pairs)
                self.assertEqual(result['winner'],'B')
                self.assertEqual([b['ranking'] for b in result['ballots']],['BAC','BAC','BAC'])
                self.assertEqual(rank(Path(tmp),builder,review,pairs),result)
                self.assertEqual(call.call_count,3)
                for args, order in zip(call.call_args_list,['ABC','BCA','CAB']):
                    self.assertEqual(args.args[0],other)
                    self.assertEqual(args.args[2],sum([pairs[k] for k in order],[]))
                    self.assertNotIn('Picture review',args.args[5])

    def test_malformed_and_absent_ballots(self):
        from pictures import rank
        with tempfile.TemporaryDirectory() as tmp, patch('pictures.request') as call:
            review = config(BASIC)['review']
            review['reviewers'] = ['claude']
            call.side_effect = [dict(ranking='111',reason=''),ValueError(),dict(ranking='132',reason='Layout')]
            result = rank(Path(tmp),'codex',review,{k:[] for k in 'ABC'})
            self.assertEqual((result['completed'],result['winner']),(1,'C'))
            with tempfile.TemporaryDirectory() as unavailable:
                result = rank(Path(unavailable),'claude',review,{k:[] for k in 'ABC'})
                self.assertEqual((result['completed'],result['winner']),(0,'A'))
                self.assertEqual(call.call_count,3)
