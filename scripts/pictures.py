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


def critique(name, settings, images, folder, timeout):
    prompt = (ROOT/'skills/design-review/SKILL.md').read_text().split('## Picture review\n', 1)[1]
    model, effort = settings['model'], settings['effort']
    if name == 'claude':
        content = [{'type':'text', 'text':prompt}]
        for image in images:
            content.append({'type':'image', 'source':{'type':'base64', 'media_type':'image/png',
                            'data':b64encode(image.read_bytes()).decode('ascii')}})
        prompt = json.dumps({'type':'user', 'message':{'role':'user','content':content}}) + '\n'
        args = ['claude','-p','--strict-mcp-config','--setting-sources','','--tools','',
                '--disable-slash-commands','--permission-mode','dontAsk','--no-session-persistence',
                '--input-format','stream-json','--verbose','--output-format','stream-json','--json-schema',json.dumps(SCHEMA)]
        if effort:
            args += ['--effort', effort]
    else:
        schema = folder/'format.json'
        save(schema, SCHEMA)
        args = ['codex','exec','--ephemeral','--ignore-user-config','--skip-git-repo-check',
                '--sandbox','read-only','--output-schema',str(schema),'-c','approval_policy="never"',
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
