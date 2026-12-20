"""Resolve a project's visual role and adapter before reserving any work."""
from fnmatch import fnmatchcase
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
    labels = []
    for line in table.splitlines():
        cells = [v.strip().strip('`') for v in line.strip().strip('|').split('|')]
        if len(cells) >= 2 and cells[0] == 'visual':
            labels.append(cells[1])
    if not labels and not any(visual.values()):
        return None
    need(len(labels) == 1 and labels[0] and labels[0] not in c['labels'].values(),
         f'Visual preflight: declare one distinct visual role and GitHub label in {TRIAGE}')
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
    return dict(label=labels[0], adapter=adapter)


def classification(policy, issue, host):
    if not policy or policy['label'] not in {label['name'] for label in issue['labels']}:
        return {}
    host = host or ('codex' if os.environ.get('CODEX_THREAD_ID') else
                    'claude' if os.environ.get('CLAUDE_SESSION_ID') else None)
    need(host in ('codex', 'claude'), 'Visual preflight: identify the builder with --host codex or --host claude')
    return {'visual': dict(policy, builder=host)}


def unmarked_note(state, config, head):
    paths = config.get('visual', {}).get('ui_paths')
    if not paths or state.get('visual'):
        return []
    base = f"refs/remotes/origin/{state['branch']}" if "branch" in state else state["policy"]
    diff = git('diff', '--name-only', '--no-renames', '-z', f"{base}...{head}")
    if any(fnmatchcase(name, pattern) for name in diff.split('\0') if name for pattern in paths):
        return ['[noted] visual change without a visual mark']
    return []
