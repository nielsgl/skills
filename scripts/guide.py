"""Portable one-page guide and a single current picture per screen."""
from pathlib import Path
import re

from pack import git, need, read


GUIDE = Path('docs/agents/design.md')
TEMPLATE = """# Product design

## Scale

Record existing type sizes, colours by theme, radii and spacing. Link the source tokens.
Explain exceptions where the product already needs them.

## Reusable parts

Link components and their real uses. Note recurring wording, interaction and awkward states.

## Approved screens

[Current pictures](design/) use invented data. Use the versions on the default branch
as shipped references. Keep one current picture per screen. Proposed changes become
references when their ticket lands. An incomplete guide never blocks a ticket.
"""


def destination(path):
    absolute = Path.cwd()/path
    need(absolute.resolve() == absolute, 'Avoid linked guide destinations')
    absolute.parent.mkdir(parents=True,exist_ok=True)
    return absolute


def setup():
    path = destination(GUIDE)
    if path.exists():
        return dict(guide=str(GUIDE),created=False)
    with path.open('x') as out:
        out.write(TEMPLATE)
    return dict(guide=str(GUIDE),created=True)


def snapshot(state, screen):
    from evidence import normal_views, pixels
    need(re.fullmatch('[a-z0-9][a-z0-9-]{0,62}',screen), 'Use a stable lowercase screen slug')
    visual = state['visual']
    area = Path(visual['workspace'])
    adapter = visual['adapter']
    record = read(area/'checked.json')
    need(adapter['data'] == 'invented-only' and not record['issues'] and record['head'] == git('rev-parse','HEAD'),
         'Check the current build with invented data first')
    data = pixels(area,record,normal_views(adapter)[0])
    path = GUIDE.with_suffix('')/(screen+'.png')
    target = destination(path)
    if target.exists() and target.read_bytes() == data:
        return dict(picture=str(path),changed=False)
    need(not git('status','--porcelain','--',str(path)), 'Preserve pending changes to this screen picture')
    target.write_bytes(data)
    return dict(picture=str(path),changed=True)
