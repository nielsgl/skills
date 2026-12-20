"""Static build capture protocol. The project supplies data, never a launcher."""
import itertools
import json
from datetime import datetime
import os
from pathlib import Path
import shutil
import re
import tempfile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pack import ROOT, need
from reviewer_process import run_reviewer, review_signals


def relative(value):
    return (isinstance(value, str) and value and not Path(value).is_absolute()
            and value == Path(value).as_posix() and '..' not in Path(value).parts and value != '.')


def views(adapter):
    need(isinstance(adapter, dict) and set(adapter) - {'layout'} == {'root', 'entry', 'data', 'states', 'themes', 'viewports'},
         'Expected root, entry, data, states, themes and viewports')
    layout = adapter.get('layout', 'viewport')
    need(layout in ('viewport','document'), 'Use viewport or document layout')
    need(adapter['data'] == 'invented-only', 'Declare invented-only capture data')
    need(relative(adapter['root']) and relative(adapter['entry']) and adapter['entry'].endswith('.html'),
         'Use a dedicated build directory and relative HTML entry')
    need(re.fullmatch(r'[a-zA-Z0-9_./-]+', adapter['entry']), 'Use a local HTML entry path')
    themes, sizes, states = adapter['themes'], adapter['viewports'], adapter['states']
    need(themes in (['dark','light'], ['light','dark']), 'Declare both themes')
    need(isinstance(sizes, list) and all(isinstance(s, list) and len(s) == 2 and
         all(type(n) is int and 100 <= n <= 4096 for n in s) for s in sizes)
         and len({s[0] for s in sizes}) >= 2, 'Declare narrow and wide viewport pairs')
    need(isinstance(states, dict) and {'normal','awkward'} <= states.keys(), 'Declare normal and awkward states')
    # Fail before loading a browser. Do not copy suspect values into exceptions.
    need(not re.search(r'(?i)bearer +[a-z0-9._-]{12,}|-----BEGIN [A-Z ]*PRIVATE KEY|'
                       r'github_pat_|gh[pousr]_[a-z0-9]{20,}|sk-[a-z0-9_-]{20,}',
                       json.dumps(states)), 'Remove credential-like values from invented fixtures')
    for state in states.values():
        need(isinstance(state, dict) and set(state) - {'time_zone','response_statuses','layout'} == {'clock','pairing','ready','storage','responses'},
             'Specify clock, pairing, ready, storage and responses for each invented fixture')
        need(isinstance(state['clock'], str) and re.fullmatch(
            r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z', state['clock']), 'Use a fixed UTC clock')
        datetime.fromisoformat(state['clock'])
        need(state.get('layout',layout) in ('viewport','document'), 'Use viewport or document layout')
        zone = state.get('time_zone', 'UTC')
        need(isinstance(zone, str) and bool(zone), 'Declare an IANA time_zone or UTC')
        try:
            ZoneInfo(zone)
        except (ValueError, ZoneInfoNotFoundError, OSError) as exc:
            raise ValueError('Unknown capture time_zone. Use an IANA name or UTC') from exc
        need(isinstance(state['pairing'], str) and state['pairing'].strip(), 'Declare pairing state')
        need(isinstance(state['storage'], dict) and all(isinstance(v, str) for v in state['storage'].values())
             and isinstance(state['responses'], dict) and all(k.startswith('/') and not k.startswith('//')
             for k in state['responses']), 'Only local fixture paths and string storage values are allowed')
        statuses = state.get('response_statuses', {})
        need(isinstance(statuses, dict) and statuses.keys() <= state['responses'].keys(),
             'Declare response_statuses only for stubbed GET paths')
        for path, code in statuses.items():
            need(type(code) is int and 200 <= code <= 599, 'Use an integer HTTP status from 200 to 599')
            need(code not in (204, 205, 304) or state['responses'][path] is None,
                 'Use a null fixture for HTTP 204, 205 or 304')
        need('/' + adapter['entry'] not in state['responses'], 'Fixture responses cannot replace the entry')
        need(isinstance(state['ready'], list) and state['ready'] and all(isinstance(s, str) and s.strip()
             for s in state['ready']), 'Supply visible CSS selectors proving the expected state')
    return [dict(entry=adapter['entry'], theme=t, viewport=size, state=state, layout=state.get('layout',layout))
            for state,t,size in itertools.product(states.values(), themes, sizes)]


def capture(root, matrix, output):
    chrome = next((p for p in (shutil.which('google-chrome'), shutil.which('chromium'),
                  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
                   if p and os.access(p, os.X_OK)), None)
    node = shutil.which('node')
    need(node and chrome, 'Install Node and Chrome or Chromium for isolated captures')
    with tempfile.TemporaryDirectory() as tmp, review_signals() as cancelled:
        home = Path(tmp).resolve()
        payload = dict(chrome=chrome, profile=str(home/'profile'), root=str(root.resolve()),
                       output=str(output.resolve()), views=matrix)
        proc = run_reviewer([node, str(ROOT/'scripts/capture.mjs')], input=json.dumps(payload),
                            timeout=30+8*len(matrix), scratch=home, stream_result=False, cancelled=cancelled,
                            cwd=home, env={'HOME':str(home),'TMPDIR':str(home),'PATH':os.environ['PATH']})
    need(proc.returncode == 0, 'Isolated capture failed: ' + proc.stderr[-850:])
    issues = json.loads(proc.stdout)
    need(isinstance(issues, list) and len(issues) == len(matrix)
         and all(isinstance(row, list) and all(isinstance(m, str) for m in row) for row in issues),
         'Invalid mechanical result')
    images = [output/f'view-{i+1}.png' for i in range(len(matrix))]
    documents = [output/f'document-{i+1}.png' for i,v in enumerate(matrix) if v['layout']=='document']
    need(all(p.read_bytes().startswith(b'\x89PNG\r\n\x1a\n') for p in images + documents), 'Invalid captures')
    return images, [f'view {i}: {issue}' for i, row in enumerate(issues, 1) for issue in row]


def probe(adapter):
    matrix = views(adapter)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        selectors = [s for fixture in adapter['states'].values() for s in fixture['ready']]
        encoded = json.dumps(selectors).replace('<', r'\u003c')
        (root/'probe.html').write_text(
            '<!doctype html><body><span>Clear text</span><script>'
            f'for(const s of {encoded}) document.querySelector(s);'
            'document.body.id="ok"</script>')
        (root/'broken.html').write_text(
            '<!doctype html><body><section style="width:5000px">Overflow</section>'
            '<p style="position:absolute;top:50px">One</p><p style="position:absolute;top:50px">Two</p>')
        checks = [dict(matrix[0], entry=entry, state=dict(matrix[0]['state'], ready=[selector], responses={}, response_statuses={}))
                  for entry,selector in [('probe.html','#ok'),('broken.html','section')]]
        # Exercise every declared zone in the browser before claiming a ticket.
        zones = {s.get('time_zone','UTC') for s in adapter['states'].values()}
        for zone in sorted(zones - {checks[0]['state'].get('time_zone','UTC')}):
            checks.append(dict(checks[0], state=dict(checks[0]['state'], time_zone=zone)))
        if any(v['layout']=='document' for v in matrix):
            (root/'long.html').write_text('<!doctype html><body style="margin:0"><main style="height:4400px">'
                                          '<button style="margin-top:4250px">More</button></main>')
            checks.append(dict(checks[0],entry='long.html',layout='document',
                               state=dict(checks[0]['state'],ready=['button'])))
        _, issues = capture(root, checks, root)
        need(all(i.startswith('view 2:') for i in issues), 'Clean layout failed mechanical self-test')
        required = ('outside viewport','horizontal scrolling','overlapping text')
        need(all(any(i.startswith('view 2: ' + k) for i in issues) for k in required),
             'Mechanical self-test must accept a clean layout and catch all three failures')
