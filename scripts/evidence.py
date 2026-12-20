"""Build a static document from pinned captures. Never embed app HTML or reviewer text."""
from base64 import b64encode
from hashlib import sha256
from pathlib import Path
import json
import re
import subprocess

from captures import views
from pack import git, need, read, save
from pictures import OPTIONS


def pixels(area, record, index, *, full=False):
    image = Path(record['images'][index])
    digest = record['digests'][index]
    prefix = 'view'
    if full:
        page = record['documents'][str(index)]
        need(Path(page['image']).parent == image.parent, 'Expected matching document and viewport')
        image, digest, prefix = Path(page['image']), page['digest'], 'document'
    need(image.resolve() == image and image.parent.parent == area.resolve()
         and image.name == f'{prefix}-{index+1}.png' and image.parent.name.startswith(record['stage']+'-'),
         'Expected original workspace capture')
    data = image.read_bytes()
    need(data.startswith(b'\x89PNG\r\n\x1a\n') and sha256(data).hexdigest() == digest,
         'Capture changed since rendering')
    return data


def normal_views(adapter):
    matrix = views(adapter)
    normal = [i for i,v in enumerate(matrix) if v['state'] is adapter['states']['normal']
              and v['theme'] == adapter['themes'][0]]
    ordered = sorted(normal, key=lambda i: matrix[i]['viewport'][0])
    return ordered[-1], ordered[0]


STYLE = """
*{box-sizing:border-box}body{max-width:1480px;margin:auto;padding:3vw;background:#f6f5f0;color:#153431;
font:16px/1.5 system-ui}h1,h2{font:normal clamp(30px,4vw,56px)/1.15 Georgia;margin:.4em 0}
h2{font-size:30px;margin-top:1.6em}section{display:grid;grid-template-columns:repeat(var(--n,2),1fr);gap:1.4vw}
figure{margin:0;min-width:0}img{width:100%;height:auto;border-radius:6px;vertical-align:top}
figcaption,small{font-size:14px;font-weight:600;letter-spacing:.025em;margin:.7em 0}
.chosen img{outline:3px solid #087357}.chosen{color:#075b45}details{margin:18px 0}
summary{cursor:pointer;padding:12px 0;border-top:1px solid #b1c8bb;font-weight:600}
@media(max-width:680px){section{display:block}figure{margin-bottom:20px}}
"""


def document(visual, head, final):
    area = Path(visual['workspace'])
    adapter = visual['adapter']
    need(adapter['data'] == 'invented-only' and final['head'] == head and not final['issues']
         and re.fullmatch('[a-f0-9]{40,64}',head), 'Expected checked invented captures on this head')
    first = read(area/'first.json')
    baseline = read(area/'baseline.json') if (area/'baseline.json').exists() else None
    def figure(record, index, label, chosen=False, full=False):
        data = b64encode(pixels(area,record,index,full=full)).decode('ascii')
        return (f'<figure class="{"chosen" if chosen else ""}"><figcaption>{label}</figcaption>'
                f'<img alt="{label}" src="data:image/png;base64,{data}"></figure>')
    html = ['<!doctype html><html lang="en"><meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            '<title>Screen comparison</title>',f'<style>{STYLE}</style>',
            f'<small>COMMIT {head[:12]} · INVENTED DATA</small><h1>Screen comparison</h1>']
    if visual.get('large'):
        selection = read(area/'selection.json')
        winner = selection['winner']
        count = selection['completed']
        need(winner in list(OPTIONS) and count in range(4), 'Invalid selection')
        caption = f'Option {winner} selected · {count} of 3 rankings' if count else 'Option A used · comparison unavailable'
        html.append(f'<h2>Design options</h2><p>{caption}</p>')
        for i in normal_views(adapter):
            html.append('<section style="--n:3">')
            for k in OPTIONS:
                label = f'Option {k}' + (' · Chosen' if k == winner else '')
                html.append(figure(read(area/f'reference-{k}.json'),i,label,k==winner))
            html.append('</section>')
    html.append('<h2>Built screen</h2>')
    if not baseline:
        html.append('<p>No earlier screen captured. The first build is shown before the picture review.</p>')
    for i,view in enumerate(views(adapter)):
        state = next(k for k,v in adapter['states'].items() if v is view['state'])
        number = list(adapter['states']).index(state)+1
        label = state.title() if state in ('normal','awkward') else f'State {number}'
        width,height = view['viewport']
        title = f"{label} · {view['theme'].title()} · {width} × {height}"
        cols = 3 if baseline else 2
        for full in ([False,True] if view['layout']=='document' else [False]):
            kind = ' · Full page' if full else ' · Viewport'
            html.append(f'<details{" open" if not i and not full else ""}><summary>{title}{kind}</summary>'
                        f'<section style="--n:{cols};max-width:{cols*width+50}px">')
            if baseline:
                html.append(figure(baseline,i,'Before ticket',full=full))
            html.extend([figure(first,i,'Before critique',full=full),figure(final,i,'Final build',full=full),
                         '</section></details>'])
    return ''.join(html)+'</html>'


def prepare(state):
    visual = state['visual']
    area = Path(visual['workspace'])
    head = git('rev-parse','HEAD')
    need(not git('status','--porcelain'), 'Commit the candidate before preparing evidence')
    final = read(area/'checked.json')
    body = document(visual,head,final)
    path = area/f'comparison-{head}.html'
    need(not path.is_symlink(), 'Invalid report destination')
    path.write_text(body)
    receipt = dict(head=head, digest=sha256(body.encode()).hexdigest())
    save(area/'evidence.json',receipt)
    return dict(**receipt, path=str(path))


def publish(state, pr):
    """Update a single commit-bound artifact. Publication failures are advisory."""
    area = Path(state['visual']['workspace'])
    head = pr['headRefOid']
    receipt = area/'publication.json'
    result = dict(head=head, number=pr['number'], published=False)
    try:
        prepared = read(area/'evidence.json')
        need(prepared['head'] == head == git('rev-parse','HEAD'), 'Prepare evidence on this head')
        body = document(state['visual'],head,read(area/'checked.json'))
        digest = sha256(body.encode()).hexdigest()
        need(prepared['digest'] == digest, 'Evidence changed after inspection')
        result.update(digest=digest)
        if receipt.exists() and read(receipt) == dict(result,published=True):
            return read(receipt)
        target = f"repos/{state['repo']}/pulls/{pr['number']}"
        current = json.loads(subprocess.run(['gh','api',target],capture_output=True,check=True,
                                            text=True,timeout=30).stdout)
        need(current['state'] == 'open' and current['head']['sha'] == head
             and current['base']['sha'] == pr['baseRefOid'], 'PR changed during capture')
        payload = dict(type='embedded_html',commit_oid=head,body=body)
        subprocess.run(['gh','api','--method','PUT',target+'/artifacts/screen-comparison','--input','-'],
                       input=json.dumps(payload),text=True,check=True,capture_output=True,timeout=60)
        result.update(published=True)
    except (ValueError, KeyError, TypeError, IndexError, OSError, subprocess.SubprocessError) as exc:
        result.update(reason=type(exc).__name__)
    save(receipt,result)
    return result
