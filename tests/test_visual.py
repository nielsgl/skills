from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_delivery import fixture, change
from test_captures import adapter
from test_config import BASIC
from pack import config, begin, git, save
from visual import TRIAGE, preflight, classification, unmarked_note
from left_open import review_summary


SETTINGS = BASIC + """
[visual]
adapter = ".agents/captures.json"
mechanical = "viewport"
ui_paths = ["ui/*"]
"""


def declare():
    Path(TRIAGE).parent.mkdir(parents=True)
    Path(TRIAGE).write_text('| Skill role | GitHub label | Meaning |\n| `visual` | `screen` | Changes presentation |\n')
    Path('.agents/workflow.toml').write_text(SETTINGS)
    save(Path('.agents/captures.json'), adapter())
    git('add','.')
    git('commit','-qm','configure')
    git('push','-q','origin','trunk')


def fake_issue(marked):
    return dict(state='open', assignees=[dict(login='worker')],
                labels=[dict(name='ready-for-agent')] + ([dict(name='screen')] if marked else []),
                issue_dependencies_summary=dict(blocked_by=0))


def tracker(marked):
    def gh(*args):
        if args[0] == 'repo':
            return dict(nameWithOwner='owner/sample',defaultBranchRef=dict(name='trunk'))
        return dict(login='worker') if args[-1] == 'user' else fake_issue(marked)
    return gh


class VisualTest(unittest.TestCase):
    def test_bad_preflight_before_claim(self):
        with fixture(), patch('pack.gh',side_effect=tracker(True)), patch('pack.claim_login') as login:
            declare()
            with patch('visual.probe', side_effect=ValueError('broken checker')):
                with self.assertRaisesRegex(ValueError, 'Visual preflight.*broken checker'):
                    begin(4,'w',host='codex')
            login.assert_not_called()
            self.assertFalse(Path('.git/ticket-workflow/4/run.json').exists())
            for key in ('adapter','mechanical'):
                for value in ('','unknown'):
                    c = config(SETTINGS)
                    c['visual'][key] = value
                    with self.assertRaisesRegex(ValueError, 'Visual preflight'):
                        preflight(c)
            with self.assertRaisesRegex(ValueError,'mechanical'):
                preflight(config(BASIC))
            Path('.agents/captures.json').unlink()
            with self.assertRaisesRegex(ValueError, 'missing capture adapter'):
                preflight(config(SETTINGS))

    def test_pin_from_triage_and_backstop(self):
        with fixture() as area, patch('visual.probe'), patch('pack.gh',side_effect=tracker(True)):
            self.assertIsNone(preflight(config(BASIC)))
            declare()
            cfg = config(SETTINGS)
            state = begin(4,'w',host='codex')
            self.assertEqual(state['visual']['builder'],'codex')
            self.assertEqual(state['visual']['adapter'],adapter())
            self.assertEqual(classification(preflight(cfg),fake_issue(False),'claude'),{})
            self.assertEqual(begin(4,'w'),state)
            unmarked = dict(policy=state['policy'])
            self.assertFalse(unmarked_note(unmarked,cfg,change('product','update')))
            Path('ui').mkdir()
            head = change('ui/panel','fixture')
            self.assertFalse(unmarked_note(state,cfg,head))
            notes = unmarked_note(unmarked,cfg,head)
            lines, counts = review_summary(area,7,None,notes)
            self.assertEqual(lines,['[noted] visual change without a visual mark'])
            self.assertEqual(counts['listed']['noted'],1)


class RoundTest(unittest.TestCase):
    def test_one_round_and_declined_notes(self):
        from visual import picture, respond, open_notes
        from test_pictures import REPORT
        with tempfile.TemporaryDirectory() as tmp, patch('visual.render', return_value=([],{})) as render, \
                patch('pictures.critique',return_value=REPORT) as critique:
            state = dict(visual=dict(builder='codex',workspace=tmp))
            cfg = config(SETTINGS)
            first = picture(state,cfg)
            self.assertEqual(picture(state,cfg),first)
            render.assert_called_once()
            critique.assert_called_once()
            self.assertEqual(len(open_notes(state)),3)
            answers = [dict(action='fixed',reason='Adjusted')]*2+[dict(action='declined',reason='Conflicts with task')]
            respond(Path(tmp),answers)
            self.assertEqual(open_notes(state),['[noted] Three — Conflicts with task'])
            self.assertEqual(respond(Path(tmp),answers),answers)
            with self.assertRaisesRegex(ValueError,'already'):
                respond(Path(tmp),[answers[0]]*3)

    def test_unavailable_review_is_advisory_broken_geometry_is_not(self):
        from visual import picture, check, open_notes
        with tempfile.TemporaryDirectory() as tmp, patch('visual.render',return_value=([],dict(images=['shot.png'],issues=[]))) as render:
            state = dict(visual=dict(builder='claude',workspace=tmp))
            self.assertIn('unavailable',picture(state,config(SETTINGS))['critique'])
            self.assertIn('unavailable',open_notes(state)[0])
            self.assertEqual(check(state)['issues'],[])
            render.return_value = ([],dict(images=['shot.png'],issues=['outside viewport']))
            with self.assertRaisesRegex(ValueError,'outside viewport'):
                check(state)


class EngineeringReviewTest(unittest.TestCase):
    def test_ui_glob_does_not_request_a_second_critique(self):
        from delivery import review
        from types import SimpleNamespace
        for marked in (True, False):
            with self.subTest(marked=marked), fixture() as area:
                git('switch','-qc','candidate')
                Path('ui').mkdir()
                head = change('ui/label','label')
                state = dict(repo='a/b',issue=4,revision='pack',policy=git('rev-parse','trunk'),branch='trunk')
                if marked:
                    state['visual'] = {'builder':'codex'}
                result = dict(report=dict(verdict='approve',findings=[],verification_limits=[]))
                with patch('delivery.provider',return_value=result) as provider, patch('delivery.gh',return_value={}):
                    review(area,state,config(SETTINGS),dict(number=8,headRefOid=head,body=''),SimpleNamespace(decisions=None))
                prompt = provider.call_args.args[1]
                self.assertEqual('Do not start design steps' in prompt, not marked)
                self.assertEqual('Picture advice is optional' in prompt, marked)


class LargeMarkTest(unittest.TestCase):
    def test_only_declared_large_mark_starts_comparison(self):
        with fixture(), patch('visual.probe'):
            declare()
            cfg = config(SETTINGS)
            table = Path(TRIAGE)
            base = table.read_text()
            def classify(*names):
                ticket = dict(labels=[dict(name=name) for name in names])
                return classification(preflight(cfg), ticket, 'codex')
            self.assertEqual(classify('visual-large'), {})
            for collision in ('', 'screen', 'ready-for-agent'):
                table.write_text(base + f'| visual-large | {collision} | New |\n')
                with self.assertRaisesRegex(ValueError, 'visual-large'):
                    preflight(cfg)
            table.write_text(base + '| visual-large | rebuild | New |\n')
            self.assertFalse(classify('screen')['visual']['large'])
            self.assertTrue(classify('rebuild')['visual']['large'])
            self.assertTrue(classify('screen','rebuild')['visual']['large'])
            self.assertEqual(classify('visual-large'), {})


class OptionTest(unittest.TestCase):
    def test_matrix_selection_and_required_rounds(self):
        from visual import reference, compare
        with tempfile.TemporaryDirectory() as tmp, patch('visual.render') as render, patch('pictures.rank') as rank:
            state = dict(visual=dict(builder='codex',workspace=tmp,adapter=adapter(),large=False))
            cfg = config(SETTINGS)
            with self.assertRaisesRegex(ValueError,'large'):
                compare(state,cfg)
            with self.assertRaisesRegex(ValueError,'option'):
                reference(state,'A')
            state['visual']['large'] = True
            with self.assertRaisesRegex(ValueError,'option'):
                reference(state,None)
            for letter in 'ABC':
                render.return_value = ([],dict(images=[letter+str(i) for i in range(8)]))
                for i in range(3):
                    with self.assertRaisesRegex(ValueError,'three times'):
                        compare(state,cfg)
                    self.assertEqual(reference(state,letter)['round'],i+1)
            with patch('evidence.pixels', side_effect=lambda area,record,i: record['images'][i].encode()):
                compare(state,cfg)
            self.assertEqual(rank.call_args.args[-1]['C'],[b'C0',b'C1'])
