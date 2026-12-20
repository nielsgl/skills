// Runs in the rendered document. Positive findings must identify actual content.
export function breakage() {
  const issues = new Set(), text = [];
  if (document.documentElement.scrollWidth > innerWidth + 1) issues.add('horizontal scrolling');
  const label = el => el.id ? '#' + el.id : el.localName;
  function bounds(el, box) {
    for (let parent = el.parentElement; parent && parent !== document.body; parent = parent.parentElement) {
      const style = getComputedStyle(parent);
      // A local scroller can deliberately contain more than one screen.
      if (['auto', 'scroll'].includes(style.overflowX) && parent.scrollWidth > parent.clientWidth ||
          ['auto', 'scroll'].includes(style.overflowY) && parent.scrollHeight > parent.clientHeight) return;
    }
    if (box.left < -1 || box.right > innerWidth + 1 || box.top < -1 || box.bottom > innerHeight + 1)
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
