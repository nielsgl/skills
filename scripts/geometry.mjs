// Runs in the rendered document. Positive findings must identify actual content.
export function breakage(full = false) {
  const issues = new Set(), text = [];
  if (document.documentElement.scrollWidth > innerWidth + 1) issues.add('horizontal scrolling');
  const label = el => el.id ? '#' + el.id : el.localName;
  const root = document.scrollingElement;
  const clips = value => value === 'hidden' || value === 'clip';
  const rootOverflow = getComputedStyle(document.documentElement).overflowY;
  const pageOverflow = rootOverflow === 'visible' ? getComputedStyle(document.body).overflowY : rootOverflow;
  const bottom = full && !clips(pageOverflow) ? root.scrollHeight : innerHeight;

  function bounds(el, box) {
    let {left,right,top,bottom:edge} = box;
    let fixed = getComputedStyle(el).position === 'fixed';
    for (let parent = el.parentElement; parent && parent !== document.body; parent = parent.parentElement) {
      const style = getComputedStyle(parent);
      const x = ['auto','scroll'].includes(style.overflowX) && parent.scrollWidth > parent.clientWidth;
      const y = ['auto','scroll'].includes(style.overflowY) && parent.scrollHeight > parent.clientHeight;
      if (!full && (x || y)) return;
      if (!full) continue;
      const rect = parent.getBoundingClientRect();
      // A nested scroll region provides reach only along its own scroll axis.
      if (x) { left = rect.left; right = rect.right; }
      if (y) { top = rect.top; edge = rect.bottom; }
      if ((clips(style.overflowY) && (top < rect.top - 1 || edge > rect.bottom + 1)) ||
          (clips(style.overflowX) && (left < rect.left - 1 || right > rect.right + 1)))
        issues.add('clipped content: ' + label(el));
      fixed ||= style.position === 'fixed';
    }
    if (left < -1 || right > innerWidth + 1 || top < -1 || edge > (fixed ? innerHeight : bottom) + 1)
      issues.add('outside viewport: ' + label(el));
  }
  for (const el of document.body.querySelectorAll('*')) {
    if (!el.checkVisibility({opacityProperty: true, visibilityProperty: true})) continue;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 1 || rect.height <= 1) continue;
    if (el.matches('button,input,textarea,select,main,section,article,aside,nav,img,canvas,[role="dialog"]'))
      bounds(el, rect);
    for (const node of el.childNodes) {
      if (node.nodeType !== Node.TEXT_NODE || !node.data.trim()) continue;
      const range = document.createRange();
      range.selectNodeContents(node);
      for (const r of range.getClientRects()) {
        if (r.width <= 1 || r.height <= 1) continue;
        bounds(el, r);
        text.push({r, el});
      }
    }
  }
  text.sort((a,b) => a.r.top - b.r.top);
  for (let i = 0; i < text.length; i++) {
    const {r:a, el} = text[i];
    for (let j = i + 1; j < text.length && text[j].r.top < a.bottom; j++) {
      const {r:b, el:other} = text[j];
      if (Math.min(a.right,b.right) - Math.max(a.left,b.left) > 2 &&
          Math.min(a.bottom,b.bottom) - b.top > .25 * Math.min(a.height,b.height))
        issues.add('overlapping text: ' + label(el) + ' and ' + label(other));
    }
  }
  return [...issues];
}
