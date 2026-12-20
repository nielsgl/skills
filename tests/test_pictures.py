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
