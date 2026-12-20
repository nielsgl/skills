"""One advisory critique. Give the other provider pixels and fixed instructions only."""
from base64 import b64encode
import json
from pathlib import Path
import subprocess
import tempfile

from pack import ROOT, need, read, save
from reviewer_process import review_signals, run_reviewer

SCHEMA = {'type':'object', 'additionalProperties':False, 'required':['strength', 'weaknesses'],
          'properties':{'strength':{'type':'string'}, 'weaknesses':{'type':'array',
                         'items':{'type':'string'}, 'minItems':3, 'maxItems':3}}}


def request(name, settings, images, folder, timeout, prompt, schema):
    model, effort = settings['model'], settings['effort']
    if name == 'claude':
        content = [{'type':'text', 'text':prompt}]
        for image in images:
            content.append({'type':'image', 'source':{'type':'base64', 'media_type':'image/png',
                            'data':b64encode(image.read_bytes()).decode('ascii')}})
        prompt = json.dumps({'type':'user', 'message':{'role':'user','content':content}}) + '\n'
        args = ['claude','-p','--strict-mcp-config','--setting-sources','','--tools','',
                '--disable-slash-commands','--permission-mode','dontAsk','--no-session-persistence',
                '--input-format','stream-json','--verbose','--output-format','stream-json','--json-schema',json.dumps(schema)]
        if effort:
            args += ['--effort', effort]
    else:
        schema_file = folder/'format.json'
        save(schema_file, schema)
        args = ['codex','exec','--ephemeral','--ignore-user-config','--skip-git-repo-check',
                '--sandbox','read-only','--output-schema',str(schema_file),'-c','approval_policy="never"',
                '-c','features.shell_tool=false','-c','memories.use_memories=false']
        if effort:
            args += ['-c', 'model_reasoning_effort=' + json.dumps(effort)]
        for index, image in enumerate(images):
            picture = folder / f'{index}.png'
            picture.write_bytes(image.read_bytes())
            args.append(f'--image={picture}')
    if model:
        args += ['--model',model]
    if name == 'codex':
        args.append('-')
    with review_signals() as cancelled:
        proc = run_reviewer(args, input=prompt, timeout=timeout, scratch=folder,
                            stream_result=name == 'claude', cwd=folder, cancelled=cancelled)
    need(proc.returncode == 0, f'{name} exited with code {proc.returncode}')
    result = json.loads(proc.stdout.strip().splitlines()[-1] if name == 'claude' else proc.stdout)
    if name == 'claude':
        result = result['structured_output']
    return result


def critique(name, settings, images, folder, timeout):
    prompt = (ROOT/'skills/design-review/SKILL.md').read_text().split('## Picture review\n', 1)[1]
    result = request(name, settings, images, folder, timeout, prompt, SCHEMA)
    need(isinstance(result,dict) and set(result) == {'strength','weaknesses'}
         and isinstance(result['weaknesses'],list) and len(result['weaknesses']) == 3
         and all(isinstance(s,str) and s.strip() for s in [result['strength'], *result['weaknesses']]),
         'Expected one strength and three suggestions')
    return result


def once(area, builder, review, images):
    path = area/'picture-review.json'
    if path.exists():
        return read(path)
    name = {'codex':'claude','claude':'codex'}[builder]
    receipt = dict(provider=name, unavailable='interrupted before completion')
    save(path, receipt)
    if name not in review['reviewers']:
        receipt['unavailable'] = 'alternate provider not configured'
    else:
        try:
            with tempfile.TemporaryDirectory() as tmp:
                result = critique(name, review[name], images, Path(tmp).resolve(), review['timeout'])
            receipt = dict(provider=name, **result)
        except (ValueError, IndexError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
            receipt['unavailable'] = type(exc).__name__ + ' during picture review'
    save(path, receipt)
    return receipt


OPTIONS = 'ABC'
RANKING = {'type':'object', 'additionalProperties':False, 'required':['ranking','reason'],
           'properties':{'ranking':{'type':'string','enum':['123','132','213','231','312','321']},
                         'reason':{'type':'string'}}}


def rank(area, builder, review, pairs):
    """Rotate anonymous pairs to balance position bias. Resume without repeating a ballot."""
    receipt = area/'selection.json'
    if receipt.exists():
        return read(receipt)
    name = {'codex':'claude', 'claude':'codex'}[builder]
    prompt = (ROOT/'skills/design-review/SKILL.md').read_text().split('## Comparison\n')[1].split('## Picture review')[0]
    ballots = []
    for i in range(3):
        order = OPTIONS[i:] + OPTIONS[:i]
        path = area/f'ballot-{i}.json'
        if not path.exists():
            vote = dict(order=order, unavailable='interrupted')
            save(path, vote)
            if name in review['reviewers']:
                try:
                    images = [image for option in order for image in pairs[option]]
                    with tempfile.TemporaryDirectory() as tmp:
                        answer = request(name, review[name], images, Path(tmp).resolve(),
                                         review['timeout'], prompt, RANKING)
                    need(isinstance(answer,dict) and set(answer) == {'ranking','reason'}
                         and answer['ranking'] in RANKING['properties']['ranking']['enum']
                         and isinstance(answer['reason'],str) and answer['reason'].strip(), 'Invalid comparison')
                    vote = dict(order=order, ranking=''.join(order[int(n)-1] for n in answer['ranking']),
                                reason=answer['reason'])
                except (ValueError, IndexError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
                    vote['unavailable'] = type(exc).__name__
            else:
                vote['unavailable'] = 'alternate provider not configured'
            save(path, vote)
        ballots.append(read(path))
    rankings = [v['ranking'] for v in ballots if 'ranking' in v]
    # Lowest rank sum wins. Break ties by first choices, then stable option order.
    def key(option):
        return (sum(r.index(option) for r in rankings), -sum(r[0] == option for r in rankings))
    result = dict(provider=name, ballots=ballots, winner=min(OPTIONS, key=key), completed=len(rankings))
    save(receipt, result)
    return result
