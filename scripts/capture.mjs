// Private DevTools pipe. Fulfil requests from the build and fixture map only.
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {readFileSync, realpathSync, writeFileSync} from 'node:fs';
import {extname, resolve, sep} from 'node:path';
import {setTimeout as wait} from 'node:timers/promises';
import {breakage} from './geometry.mjs';

if (process.argv.length !== 2) throw Error('Capture takes JSON on stdin only');
const {chrome, profile, root, output, views} = JSON.parse(readFileSync(0, 'utf8'));
const origin = 'https://capture.invalid';
const types = {'.html':'text/html', '.css':'text/css', '.js':'text/javascript', '.mjs':'text/javascript',
  '.json':'application/json', '.png':'image/png', '.jpg':'image/jpeg', '.svg':'image/svg+xml',
  '.webp':'image/webp', '.woff2':'font/woff2', '.wasm':'application/wasm'};
const browser = spawn(chrome, ['--headless=new','--remote-debugging-pipe','--no-first-run',
  // A disposable HOME has no login keychain. Keep macOS prompts out of headless captures.
  '--use-mock-keychain',
  '--disable-background-networking','--disable-sync','--disable-extensions','--disable-component-update',
  '--proxy-server=http://127.0.0.1:1','--proxy-bypass-list=<-loopback>',
  '--user-data-dir=' + profile, 'about:blank'], {stdio:['ignore','ignore','ignore','pipe','pipe']});
const exited = once(browser, 'exit');
let id = 0, pending = new Map(), buffer = '', current;
const send = (method, params = {}, sessionId) => new Promise((ok, fail) => {
  pending.set(++id, {ok, fail});
  browser.stdio[3].write(JSON.stringify({id, method, params, sessionId}) + '\0');
});
function reply(request) {
  const url = new URL(request.url);
  if (url.origin !== origin || request.method !== 'GET') throw Error('non-fixture request');
  if (Object.hasOwn(current.responses, url.pathname)) {
    const status = current.response_statuses?.[url.pathname] ?? 200;
    const body = [204, 205, 304].includes(status) ? '' : JSON.stringify(current.responses[url.pathname]);
    return ['application/json', Buffer.from(body), status];
  }
  const file = realpathSync(resolve(root, '.' + decodeURIComponent(url.pathname)));
  const type = types[extname(file)];
  if (!file.startsWith(root + sep) || !type) throw Error('outside static build');
  return [type, readFileSync(file)];
}
function handle({id, method, params, sessionId, error, result}) {
  if (method === 'Fetch.requestPaused') {
    const {requestId, request} = params;
    try {
      const [type, content, responseCode = 200] = reply(request);
      send('Fetch.fulfillRequest', {requestId, responseCode,
        responseHeaders:[{name:'Content-Type', value:type}], body:content.toString('base64')}, sessionId).catch(()=>{});
    } catch {
      send('Fetch.failRequest', {requestId, errorReason:'BlockedByClient'}, sessionId).catch(()=>{});
    }
  }
  if (!pending.has(id)) return;
  const {ok, fail} = pending.get(id);
  pending.delete(id);
  if (error) fail(Error(error.message)); else ok(result);
}
browser.stdio[4].setEncoding('utf8').on('data', chunk => {
  const parts = (buffer + chunk).split('\0');
  buffer = parts.pop();
  parts.forEach(item => handle(JSON.parse(item)));
});
browser.stdio[4].on('end', () => {
  for (const {fail} of pending.values()) fail(Error('Capture browser closed unexpectedly'));
});

function install(state) {
  const instant = Date.parse(state.clock);
  const Native = Date;
  window.Date = class extends Native {
    constructor(...args) { super(...(args.length ? args : [instant])); }
    static now() { return instant; }
  };
  window.captureFixture = state;
  for (const [k,v] of Object.entries(state.storage)) localStorage.setItem(k,v);
}
async function capture(view, index) {
  current = view.state;
  const {browserContextId} = await send('Target.createBrowserContext');
  const {targetId} = await send('Target.createTarget',{url:'about:blank',browserContextId});
  const {sessionId} = await send('Target.attachToTarget',{targetId,flatten:true});
  const call = (method, params) => send(method, params, sessionId);
  const evaluate = async expression => {
    const {result,exceptionDetails} = await call('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});
    if (exceptionDetails) throw Error('Capture setup or geometry evaluation failed');
    return result.value;
  };
  const [width,height] = view.viewport;
  await call('Emulation.setDeviceMetricsOverride',{width,height,mobile:false,deviceScaleFactor:1});
  await call('Emulation.setTimezoneOverride',{timezoneId:view.state.time_zone ?? 'UTC'});
  await call('Emulation.setEmulatedMedia',{features:[{name:'prefers-color-scheme',value:view.theme}]});
  await call('Fetch.enable',{patterns:[{urlPattern:'*'}]});
  await call('Page.enable');
  await call('Page.addScriptToEvaluateOnNewDocument',{source:`(${install})(${JSON.stringify(view.state)})`});
  const url = origin + '/' + view.entry;
  await call('Page.navigate',{url});
  const full = view.layout === 'document';
  const deadline = Date.now() + 5000;
  const ready = `location.href === ${JSON.stringify(url)} && document.readyState === 'complete' &&
    ${JSON.stringify(view.state.ready)}.every(s => {
      const el = document.querySelector(s);
      if (!el?.checkVisibility({opacityProperty:true,visibilityProperty:true})) return false;
      const r = el.getBoundingClientRect();
      const limit = (${full} ? document.scrollingElement.scrollHeight : innerHeight);
      return r.width > 0 && r.height > 0 && r.left < innerWidth && r.right > 0 && r.top < limit && r.bottom > 0;
    })`;
  while (!await evaluate(ready)) {
    if (Date.now() > deadline) throw Error('Expected fixture state absent in view ' + (index+1));
    await wait(50);
  }
  await evaluate('document.fonts.ready.then(() => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true)))))');
  if (!await evaluate(ready)) throw Error('Fixture state changed');
  const issues = await evaluate(`(${breakage})(${full})`);
  const {data} = await call('Page.captureScreenshot',{format:'png'});
  writeFileSync(resolve(output, `view-${index+1}.png`), Buffer.from(data, 'base64'));
  if (full) {
    // Capture beyond the fold without resizing the viewport or moving the user.
    const {cssContentSize} = await call('Page.getLayoutMetrics');
    const clip = {x:0, y:0, width, height:Math.max(height,Math.ceil(cssContentSize.height)), scale:1};
    const page = await call('Page.captureScreenshot',{format:'png',captureBeyondViewport:true,clip});
    writeFileSync(resolve(output, `document-${index+1}.png`), Buffer.from(page.data,'base64'));
  }
  await send('Target.disposeBrowserContext',{browserContextId});
  return issues;
}
try {
  const results = [];
  for (const [index,view] of views.entries()) results.push(await capture(view,index));
  console.log(JSON.stringify(results));
} finally {
  send('Browser.close').catch(()=>{});
  const timer = setTimeout(()=>browser.kill('SIGKILL'),3000);
  await exited;
  clearTimeout(timer);
}
