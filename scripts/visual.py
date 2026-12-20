"""Resolve a project's visual role and adapter before reserving any work."""
from fnmatch import fnmatchcase
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess

from captures import probe, relative, views
from pack import git, need

TRIAGE = 'docs/agents/triage-labels.md'


def project_file(path, revision, root):
    if revision:
        if not git('ls-tree', revision, '--', path):
            return ''
        return git('show', f'{revision}:{path}')
    file = root / path
    return file.read_text() if file.is_file() else ''


def preflight(c, revision=None, root=Path('.')):
    visual = c.get('visual', {})
    table = project_file(TRIAGE, revision, root)
    roles = {"visual": [], "visual-large": []}
    for line in table.splitlines():
        cells = [v.strip().strip('`') for v in line.strip().strip('|').split('|')]
        if len(cells) >= 2 and cells[0] in roles:
            roles[cells[0]].append(cells[1])
    labels, large = roles.values()
    if not labels and not large and not any(visual.values()):
        return None
    need(len(labels) == 1 and labels[0] and labels[0] not in c['labels'].values(),
         f'Visual preflight: declare one distinct visual role and GitHub label in {TRIAGE}')
    if large:
        need(len(large) == 1 and large[0] and large != labels and large[0] not in c['labels'].values(),
             f'Visual preflight: choose a distinct visual-large GitHub label in {TRIAGE}')
    need(visual.get('mechanical') == 'viewport',
         'Visual preflight: set [visual] mechanical = "viewport" for the built-in breakage check')
    path = visual.get('adapter')
    need(relative(path) and path.endswith('.json'), 'Visual preflight: declare a project-relative JSON capture adapter')
    need(visual.get('ui_paths') and all(relative(p) for p in visual['ui_paths']),
         'Visual preflight: declare project-relative ui_paths globs')
    try:
        raw = project_file(path, revision, root)
        need(raw, 'missing capture adapter')
        adapter = json.loads(raw)
        views(adapter)
        probe(adapter)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f'Visual preflight failed for {path}: {exc}') from exc
    return dict(label=labels[0], large_label=large[0] if large else None, adapter=adapter)


def classification(policy, issue, host):
    if not policy:
        return {}
    labels = {label['name'] for label in issue['labels']}
    large = bool(policy.get('large_label') and policy['large_label'] in labels)
    if not large and policy['label'] not in labels:
        return {}
    host = host or ('codex' if os.environ.get('CODEX_THREAD_ID') else
                    'claude' if os.environ.get('CLAUDE_SESSION_ID') else None)
    need(host in ('codex', 'claude'), 'Visual preflight: identify the builder with --host codex or --host claude')
    return {'visual': dict(policy, builder=host, large=large)}


def unmarked_note(state, config, head):
    paths = config.get('visual', {}).get('ui_paths')
    if not paths or state.get('visual'):
        return []
    base = f"refs/remotes/origin/{state['branch']}" if "branch" in state else state["policy"]
    diff = git('diff', '--name-only', '--no-renames', '-z', f"{base}...{head}")
    if any(fnmatchcase(name, pattern) for name in diff.split('\0') if name for pattern in paths):
        return ['[noted] visual change without a visual mark']
    return []


def render(state, stage, option=None):
    from captures import capture
    from pack import save
    import tempfile
    visual = state['visual']
    area = Path(visual['workspace'])
    area.mkdir(exist_ok=True)
    adapter = visual['adapter']
    source = Path(state['worktree']).resolve()
    root = source / adapter['root']
    if stage == 'reference':
        source, root = area, area/'reference'
        if option:
            root = root/option
        adapter = dict(adapter, entry='index.html')
    need(root.resolve() == root and root.is_dir(), f'Build the declared static directory first: {root}')
    need((root/adapter['entry']).is_file(), 'Missing static HTML entry')
    matrix = views(adapter)
    folder = Path(tempfile.mkdtemp(dir=area, prefix=stage+'-'))
    images, issues = capture(root, matrix, folder)
    record = dict(head=git('rev-parse','HEAD'), stage=stage, images=[str(p) for p in images],
                  digests=[sha256(p.read_bytes()).hexdigest() for p in images], issues=issues)
    for i,view in enumerate(matrix):
        if view['layout'] == 'document':
            path = folder/f'document-{i+1}.png'
            record.setdefault('documents', {})[str(i)] = dict(image=str(path),digest=sha256(path.read_bytes()).hexdigest())
    save(folder/'capture.json',record)
    return images, record


def reference(state, option):
    from pack import read, save
    visual = state['visual']
    area = Path(visual['workspace'])
    need(bool(option) == bool(visual.get('large')), 'Use --option A, B or C only for a large ticket')
    need(not (area/'selection.json').exists() and not any(area.glob('ballot-*.json')),
         'Comparison already started. Keep the options used for selection.')
    _, record = render(state, 'reference', option)
    path = area/f'reference-{option or "single"}.json'
    record['round'] = 1 + (read(path)['round'] if path.exists() else 0)
    save(path, record)
    return record


def compare(state, config):
    from pack import read
    from pictures import OPTIONS, rank
    visual = state['visual']
    need(visual.get('large'), 'Comparison requires the large visual mark')
    area = Path(visual['workspace'])
    if (area/'selection.json').exists():
        return read(area/'selection.json')
    adapter = visual['adapter']
    from evidence import normal_views, pixels
    indices = normal_views(adapter)
    records = {}
    for option in OPTIONS:
        path = area/f'reference-{option}.json'
        need(path.exists() and read(path)['round'] >= 3, f'Render and inspect option {option} at least three times')
        records[option] = read(path)
    # Recheck the exact bytes that leave this workspace, including on resume.
    pairs = {k:[pixels(area, record, i) for i in indices] for k,record in records.items()}
    return rank(area, visual['builder'], config['review'], pairs)


def picture(state, config):
    from pack import read, save
    from pictures import once
    visual = state['visual']
    area = Path(visual['workspace'])
    if (area/'picture-review.json').exists():
        return dict(capture=read(area/'first.json'), critique=read(area/'picture-review.json'))
    images, record = render(state,'first')
    save(area/'first.json',record)
    # Keep the first impression next to the complete document for the one critique.
    frames = []
    for i,image in enumerate(images):
        frames.append(image)
        page = record.get('documents', {}).get(str(i))
        if page:
            frames.append(Path(page['image']))
    critique = once(area,visual['builder'],config['review'],frames)
    return dict(capture=record,critique=critique)


def respond(area, decisions):
    from pack import read, save
    comments = read(area/'picture-review.json').get('weaknesses',[])
    need(comments and isinstance(decisions,list) and len(decisions) == len(comments),
         'Answer the three suggestions in order')
    for item in decisions:
        need(isinstance(item,dict) and set(item) == {'action','reason'} and
             item['action'] in ('fixed','declined') and isinstance(item['reason'],str)
             and item['reason'].strip(), 'Each answer requires fixed or declined and a reason')
    path = area/'answers.json'
    need(not path.exists() or read(path) == decisions, 'This ticket has already had its improvement round')
    save(path,decisions)
    return decisions


def open_notes(state):
    from pack import read
    from left_open import line
    area = Path(state['visual']['workspace'])
    notes = []
    if state['visual'].get('large'):
        path = area/'selection.json'
        count = read(path)['completed'] if path.exists() else 0
        if count < 3:
            notes.append(f'[noted] Design comparison received {count} of 3 rankings')
    review = read(area/'picture-review.json')
    if 'unavailable' in review:
        return notes + [f"[noted] Picture review unavailable ({review['provider']}) — {line(review['unavailable'])}"]
    answers = area/'answers.json'
    rows = read(answers) if answers.exists() else [dict(action='declined',reason='No response recorded')]*3
    return notes + [f'[noted] {line(comment)} — {line(row["reason"])}'
            for comment,row in zip(review['weaknesses'],rows) if row['action']=='declined']


def check(state):
    _, record = render(state,'checked')
    need(not record['issues'], 'Visual breakage in ' + str(Path(record['images'][0]).parent)
         + '\n' + '\n'.join(record['issues']))
    return record


def command(args):
    import argparse
    from pack import locked, read, storage, ticket
    parser = argparse.ArgumentParser(prog='visual')
    parser.add_argument('issue',type=int)
    parser.add_argument('stage',choices=['baseline','reference','compare','picture','respond','check','evidence','guide'])
    parser.add_argument('answers',nargs='?',type=Path)
    parser.add_argument('--option',choices=list('ABC'))
    parser.add_argument('--screen')
    opt = parser.parse_args(args)
    need((opt.stage == 'guide') == (opt.screen is not None), 'Only guide takes a required --screen slug')
    need(not opt.option or opt.stage == 'reference', 'Only reference takes an option')
    need((opt.stage == 'respond') == bool(opt.answers), 'Only respond takes an answers file')
    with locked(storage()/str(opt.issue)/'lock'):
        _, state, config = ticket(opt.issue)
        need('visual' in state and not state.get('released'), 'Expected an active marked ticket')
        need(Path.cwd().resolve() == Path(state['worktree']).resolve(), 'Use the dedicated ticket worktree')
        if opt.stage == 'guide':
            from guide import snapshot
            return snapshot(state,opt.screen)
        if opt.stage == 'baseline':
            from pack import save
            path = Path(state['visual']['workspace'])/'baseline.json'
            if path.exists():
                return read(path)
            need(git('rev-parse','HEAD') == state['policy'] and not git('status','--porcelain'),
                 'Take the baseline before editing the ticket checkout')
            record = render(state,'baseline')[1]
            save(path,record)
            return record
        if opt.stage == 'evidence':
            from evidence import prepare
            return prepare(state)
        if opt.stage == 'respond':
            return respond(Path(state['visual']['workspace']),read(opt.answers))
        if opt.stage == 'reference':
            return reference(state,opt.option)
        if opt.stage == 'compare':
            return compare(state,config)
        if opt.stage == 'picture':
            return picture(state,config)
        from pack import save
        record = check(state)
        save(Path(state['visual']['workspace'])/'checked.json',record)
        return record
