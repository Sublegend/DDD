#!/usr/bin/env node
/**
 * Browser E2E + Layout Guard for DDD Web UI (zero npm deps — Node 22+ native fetch/WebSocket + Edge/Chrome CDP).
 *
 * Spins up an isolated DinD container (`ddd-ui-e2e`) so real host containers are never touched.
 * Usage:
 *   docker build -t ddd:drill -f blood/Dockerfile blood
 *   node blood/drill/ui_e2e.mjs
 */
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const HOST_NAME = 'ddd-ui-e2e';
const PORT = 18094;
const CDP_PORT = 9341;
const BASE_URL = `http://127.0.0.1:${PORT}`;
const PASSWORD = 'e2e-test-password';
const IMAGE = process.env.DDD_IMAGE || 'ddd:drill';

const results = [];
const consoleErrors = [];
let signedIn = false; // a 401 is expected only while the login screen is due
const pageErrors = [];

function check(name, ok, detail = '') {
  results.push({ name, ok: !!ok });
  console.log((ok ? '  ok    ' : '  FAIL  ') + name + (ok ? '' : `   <- ${String(detail).slice(0, 400)}`));
}

function sh(cmd, args, opts = {}) {
  const r = spawnSync(cmd, args, { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024, ...opts });
  if (opts.check !== false && r.status !== 0) {
    throw new Error(`${cmd} ${args.join(' ')} failed (${r.status}): ${r.stdout || ''}${r.stderr || ''}`);
  }
  return (r.stdout || '').trim();
}

const dind = (...args) => sh('docker', ['exec', '-i', HOST_NAME, 'docker', ...args]);
const onHost = (...args) => sh('docker', ['exec', '-i', HOST_NAME, ...args]);
const sleep = ms => new Promise(r => setTimeout(r, ms));

async function waitFor(label, fn, timeoutMs = 45000) {
  const end = Date.now() + timeoutMs;
  let lastErr = '';
  while (Date.now() < end) {
    try {
      const v = await fn();
      if (v) return v;
    } catch (e) {
      lastErr = e.message;
    }
    await sleep(250);
  }
  throw new Error(`Timed out waiting for ${label}${lastErr ? ': ' + lastErr : ''}`);
}

function findBrowser() {
  if (process.env.DDD_BROWSER) return process.env.DDD_BROWSER;
  const candidates = process.platform === 'win32'
    ? [
        'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
        'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
        'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
      ]
    : ['google-chrome', 'microsoft-edge', 'chromium', 'chromium-browser'];
  for (const c of candidates) {
    if (process.platform === 'win32') {
      if (fs.existsSync(c)) return c;
    } else {
      const r = spawnSync('which', [c], { encoding: 'utf8' });
      if (r.status === 0 && r.stdout.trim()) return r.stdout.trim();
    }
  }
  throw new Error('No Chromium/Edge binary found for headless UI E2E');
}

function loadImageToDind(img) {
  if (img !== IMAGE && !sh('docker', ['images', '-q', img])) {
    sh('docker', ['pull', '-q', img]);
  }
  const save = spawn('docker', ['save', img], { stdio: ['ignore', 'pipe', 'pipe'] });
  const load = spawn('docker', ['exec', '-i', HOST_NAME, 'docker', 'load'], { stdio: ['pipe', 'pipe', 'pipe'] });
  save.stdout.pipe(load.stdin);
  return new Promise((resolve, reject) => {
    let err = '';
    load.stderr.on('data', d => { err += d; });
    save.stderr.on('data', d => { err += d; });
    load.on('close', code => code === 0 ? resolve() : reject(new Error(`load ${img}: ${err}`)));
  });
}

async function setupDind() {
  sh('docker', ['rm', '-fv', HOST_NAME], { check: false });
  sh('docker', [
    'run', '-d', '--privileged', '--name', HOST_NAME,
    '-p', `127.0.0.1:${PORT}:8080`,
    'docker:dind', 'dockerd', '--host=unix:///var/run/docker.sock',
  ]);
  await waitFor('dind dockerd', () => {
    try { return !!dind('version'); } catch { return false; }
  });
  await loadImageToDind(IMAGE);
  await loadImageToDind('alpine:3.19');

  // Generate an age key for encryption E2E
  const keygen = dind('run', '--rm', IMAGE, 'keygen');
  const secretKey = keygen.split(/\r?\n/).find(l => l.startsWith('AGE-SECRET-KEY-')).trim();

  // Start a standalone container and a 2-service compose stack inside DinD
  dind('run', '-d', '--name', 'app-one', '-v', 'app_one_data:/data', 'alpine:3.19', 'sleep', 'infinity');
  dind('exec', 'app-one', 'sh', '-c', 'mkdir -p /data/sub && echo hello-e2e > /data/hello.txt && echo deep-e2e > /data/sub/deep.txt');

  const stackCompose = `
name: demo-stack
services:
  web:
    image: alpine:3.19
    command: ["sleep", "infinity"]
    volumes: ["web_data:/data"]
  worker:
    image: alpine:3.19
    command: ["sleep", "infinity"]
    volumes: ["web_data:/data:ro"]
volumes: { web_data: {} }
`;
  sh('docker', ['exec', '-i', HOST_NAME, 'sh', '-c', 'mkdir -p /srv/demo-stack && cat > /srv/demo-stack/docker-compose.yml'], { input: stackCompose });
  dind('compose', '-f', '/srv/demo-stack/docker-compose.yml', 'up', '-d');
  dind('exec', 'demo-stack-web-1', 'sh', '-c', 'echo stack-ok > /data/stack.txt');

  // Names come from labels, so anyone who can start a container chooses them.
  dind('run', '-d', '--name', 'evil', '--label', 'com.docker.compose.project="><img src=x onerror=window.pwned=1>', '--label', 'com.docker.compose.service=evil', 'alpine:3.19', 'sleep', 'infinity');

  // Start DDD with password + encryption
  const startDdd = (password = PASSWORD) => {
    dind('rm', '-fv', 'ddd');
    dind('run', '-d', '--name', 'ddd', '-p', '8080:8080',
      '-v', '/var/run/docker.sock:/var/run/docker.sock',
      '-v', 'ddd_backups:/backups',
      ...(password ? ['-e', `DDD_PASSWORD=${password}`] : []),
      '-e', `DDD_ENCRYPTION_KEY=${secretKey}`,
      IMAGE);
  };
  startDdd();
  await waitFor('ddd health', async () => {
    const r = await fetch(`${BASE_URL}/api/health`);
    const j = await r.json();
    return j.ok && j.auth_enabled;
  });
  return { secretKey, restartDdd: async password => {
    startDdd(password);
    await waitFor('ddd restarted', async () => {
      const r = await fetch(`${BASE_URL}/api/health`);
      return (await r.json()).ok;
    });
  }};
}

async function launchBrowser() {
  const bin = findBrowser();
  const prof = fs.mkdtempSync(path.join(os.tmpdir(), 'ddd-ui-e2e-'));
  const proc = spawn(bin, [
    '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
    // Edge would sign in with the Windows account of whoever runs this, and bring their extensions.
    '--disable-sync', '--disable-extensions', '--disable-features=msImplicitSignIn,msAccountConsistency',
    // A CI computer is thrown away afterwards, and may not let the browser build its sandbox. Everywhere else it stays on.
    ...(process.env.CI ? ['--no-sandbox'] : []),
    `--user-data-dir=${prof}`, `--remote-debugging-port=${CDP_PORT}`, 'about:blank',
  ], { stdio: ['ignore', 'ignore', 'pipe'] });
  let said = '', gone = '';
  proc.stderr.on('data', d => { said = (said + d).slice(-4000); });
  proc.on('error', e => { gone = e.message; });
  proc.on('exit', (code, signal) => { if (code || signal) gone = `ended with ${code ?? signal}`; });

  const wsUrl = await waitFor('CDP websocket', async () => {
    if (gone) return 'gone';
    const list = await (await fetch(`http://127.0.0.1:${CDP_PORT}/json/list`)).json();
    const page = list.find(t => t.type === 'page');
    return page && page.webSocketDebuggerUrl;
  }, process.env.CI ? 45000 : 15000).catch(e => { gone = e.message; });
  if (gone) {
    proc.kill();
    throw new Error(`${bin} did not start: ${gone}\n${said}`);
  }

  const ws = new WebSocket(wsUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  let seq = 0;
  const pending = new Map();
  ws.onmessage = ev => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) {
      pending.get(m.id)(m);
      pending.delete(m.id);
    } else if (m.method === 'Runtime.exceptionThrown') {
      const d = m.params?.exceptionDetails;
      pageErrors.push(d?.exception?.description || d?.text || 'page exception');
    } else if (m.method === 'Runtime.consoleAPICalled' && m.params?.type === 'error') {
      const txt = (m.params.args || []).map(a => a.value ?? a.description ?? '').join(' ');
      if (signedIn || !/401|Unauthorized/.test(txt)) consoleErrors.push(txt);
    }
  };
  const send = (method, params = {}) => new Promise((res, rej) => {
    const id = ++seq;
    pending.set(id, m => m.error ? rej(new Error(`${method}: ${m.error.message}`)) : res(m.result));
    ws.send(JSON.stringify({ id, method, params }));
  });
  await send('Page.enable');
  await send('Runtime.enable');

  const evalJs = async expr => {
    const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
    return r.result?.value;
  };
  const setViewport = (width, height, mobile = false) =>
    send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 2, mobile });
  const shot = async name => {
    if (!process.env.DDD_SHOTS) return;
    await sleep(500);
    fs.writeFileSync(path.join(process.env.DDD_SHOTS, name + '.png'), Buffer.from((await send('Page.captureScreenshot', { format: 'png' })).data, 'base64'));
  };
  // A real key and a real mouse: el.click() also works on what is inert.
  const key = async (k, code = 0) => { for (const type of ['keyDown', 'keyUp']) await send('Input.dispatchKeyEvent', { type, key: k, code: k, windowsVirtualKeyCode: code, ...(k === 'Enter' && type === 'keyDown' ? { text: '\r' } : {}) }); };
  // Until nothing slides or changes its size any more. How long that takes depends on how busy the computer is.
  const calm = () => evalJs(`new Promise(done => {
    const end = performance.now() + 5000;
    const slides = a => a instanceof CSSTransition && a.playState === 'running' && !a.effect.pseudoElement && !a.effect.target.closest('.ic, .track, .up-track')
      && /^(transform|font-size|(max-|min-)?(width|height)|(margin|padding).*)$/.test(a.transitionProperty);
    const look = () => { if (performance.now() > end || !document.getAnimations().some(slides)) done(); else setTimeout(look, 16); };
    look();
  })`);
  const settle = async () => { await sleep(450); await calm(); };
  // In the middle, or so many pixels from its left and top edge.
  // What is below the mouse can move away, or be drawn again, between looking for it and letting the button go. Such a press
  // reaches nobody, so it is repeated. One that lands on something else from the start, as on what is inert or covered, is not.
  const press = async (selector, dx, dy) => {
    for (let tries = 0; tries < 3; tries++) {
      await calm();
      const at = await evalJs(`(() => {
        const e = document.querySelector(${JSON.stringify(selector)});
        if (!e) throw new Error('Nothing to press: ' + ${JSON.stringify(selector)});
        e.scrollIntoView({ block: 'center' });
        const r = e.getBoundingClientRect(), x = r.left + ${dx ?? 'r.width / 2'}, y = r.top + ${dy ?? 'r.height / 2'}, hit = document.elementFromPoint(x, y);
        const got = window.__press = { mousedown: false, mouseup: false };
        for (const type of Object.keys(got)) window.addEventListener(type, ev => { got[type] = ev.target === hit; }, { capture: true, once: true });
        return { x, y };
      })()`);
      // Both at once: nothing waits for an answer while the button is down.
      await Promise.all(['mousePressed', 'mouseReleased'].map(type => send('Input.dispatchMouseEvent', { type, ...at, button: 'left', clickCount: 1 })));
      if (await evalJs(`__press.mousedown && __press.mouseup`)) return;
      console.log(`  note  the page moved below the mouse, pressing again: ${selector}`);
    }
    throw new Error(`The page keeps moving below the mouse: ${selector}`);
  };
  // `go` leads to a new page. Until that is there, the old one still answers, and may look just like it.
  const load = async (label, go, ready) => {
    await evalJs(`window.__oldPage = true`);
    await go();
    return waitFor(label, async () => await evalJs(`!window.__oldPage && document.readyState === 'complete'`) && ready(), 20000);
  };
  const click = selector => evalJs(`(() => {
    const el = document.querySelector(${JSON.stringify(selector)});
    if (!el) throw new Error('Missing element: ' + ${JSON.stringify(selector)});
    el.click();
    return true;
  })()`);
  const hover = async selector => {
    // Scrolling hides a tooltip, and its event comes a frame later. So it has to be over before the mouse arrives.
    await evalJs(`document.querySelector(${JSON.stringify(selector)})?.scrollIntoView({ block: 'center' })`);
    await sleep(150);
    await calm();
    const box = await evalJs(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)});
      if (!el) throw new Error('Missing hover target: ' + ${JSON.stringify(selector)});
      const r = el.getBoundingClientRect();
      return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
    })()`);
    await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: box.x, y: box.y });
    await sleep(120);
  };

  return {
    send, evalJs, setViewport, click, press, key, hover, shot, settle, load,
    close: async () => {
      try { await Promise.race([send('Browser.close'), sleep(2000)]); } catch {}
      try { ws.close(); } catch {}
      try { proc.kill(); } catch {}
      await sleep(300);
      try { fs.rmSync(prof, { recursive: true, force: true }); } catch {}
    },
  };
}

async function main() {
  let browser = null;
  try {
    console.log('== UI E2E + Layout Guard (DinD) ==');
    const env = await setupDind();
    browser = await launchBrowser();
    await browser.setViewport(1280, 800, false);
    await browser.send('Page.navigate', { url: BASE_URL });

    // 1. Auth flow: login screen visible, wrong password rejected, valid password signs in
    await waitFor('login screen', () => browser.evalJs(`!document.getElementById('login').hidden`));
    check('login screen shown when DDD_PASSWORD is set', true);
    const blockUp = `(() => { const at = s => document.querySelector('#login ' + s).getBoundingClientRect(); return Math.round(at('.logo-slot').bottom - at('.logo-block').bottom); })()`;
    check('the block of the logo waits above its slot', await browser.evalJs(blockUp) > 10 && await browser.evalJs(`document.querySelector('#login h1 svg').getAttribute('aria-label')`) === 'DDD');
    await browser.evalJs(`document.getElementById('loginPassword').value = 'wrong-pw'; document.getElementById('loginForm').requestSubmit();`);
    const badMsg = await waitFor('login error', () => browser.evalJs(`!document.getElementById('loginErr').hidden && document.getElementById('loginErr').textContent`));
    check('wrong password shows inline error', /invalid/i.test(badMsg), badMsg);
    await browser.evalJs(`document.getElementById('loginPassword').value = ${JSON.stringify(PASSWORD)}; document.getElementById('loginForm').requestSubmit();`);
    await waitFor('app signed in', () => browser.evalJs(`document.getElementById('login').hidden && document.querySelectorAll('#dockerList .r').length >= 3`));
    signedIn = true;
    const landing = await browser.evalJs(`(async () => {
      const seen = [], login = document.getElementById('login'), up = () => ${blockUp};
      const enter = () => { login.hidden = false; login.classList.add('in'); landed = performance.now() + 640; hideLogin(); };
      enter(); await new Promise(r => setTimeout(r, 430)); seen.push(up());
      showLogin(); await new Promise(r => setTimeout(r, 700)); const back = !login.hidden && !login.inert && up() > 10 && document.getElementById('app').inert;
      enter(); await new Promise(r => setTimeout(r, 750));
      return { seen, back, gone: login.hidden && !login.classList.contains('in') && !document.getElementById('app').inert };
    })()`);
    check('signing in drops the block into place, and then the login is gone', Math.abs(landing.seen[0]) <= 1 && landing.gone, JSON.stringify(landing));
    check('a session that ends meanwhile gets a login that stays', landing.back, JSON.stringify(landing));
    const authUi = await browser.evalJs(`({ unlockedHidden: document.getElementById('unlocked').hidden, signOutVisible: !document.getElementById('signOut').hidden })`);
    check('signed in hides unlocked warning and shows Sign out', authUi.unlockedHidden && authUi.signOutVisible, JSON.stringify(authUi));

    // 2. End-to-end backup #1 of app-one from Docker tab (also verifies async mount sizes!)
    await browser.click('button[data-act="backup"][data-name="app-one"]');
    await waitFor('backup pane open', () => browser.evalJs(`sel.docker === 'container:app-one' && !document.getElementById('p-docker').inert && !drawer && !!document.querySelector('button[data-act="start-backup"]')`));
    const mountSizeTxt = await waitFor('async mount size', () => browser.evalJs(`(() => { const el = document.querySelector('#pdBody [data-msize]'); return el && /\\d+\\s*(B|KiB|MiB|GiB)/.test(el.textContent) ? el.textContent.trim() : ''; })()`), 15000);
    check('backup pane asynchronously displays mount size', /\d+\s*(B|KiB|MiB|GiB)/.test(mountSizeTxt), mountSizeTxt);
    await browser.click('button[data-act="start-backup"]');
    await waitFor('backup #1 done', () => browser.evalJs(`/backed up and verified/i.test(document.getElementById('pdBody').textContent)`), 30000);
    const arc1 = await browser.evalJs(`document.getElementById('pdBody').textContent`);
    check('backup #1 completed encrypted and verified', /\.tar\.gz\.age/.test(arc1), arc1.slice(0, 200));
    await browser.click('#pdHead button[data-act="close-pane"]');

    // 3. Restart DDD while browser tab stays open -> re-login -> backup #2 must NOT freeze at 5%
    signedIn = false;
    await env.restartDdd();
    await browser.click('#signOut');
    await waitFor('login after restart', () => browser.evalJs(`!document.getElementById('login').hidden`));
    await browser.evalJs(`document.getElementById('loginPassword').value = ${JSON.stringify(PASSWORD)}; document.getElementById('loginForm').requestSubmit();`);
    await waitFor('re-signed in', () => browser.evalJs(`document.getElementById('login').hidden && document.querySelectorAll('#dockerList .r').length >= 3`));
    signedIn = true;
    await browser.click('button[data-act="backup"][data-name="app-one"]');
    await waitFor('backup pane #2 open', () => browser.evalJs(`!!document.querySelector('button[data-act="start-backup"]')`));
    await browser.click('button[data-act="start-backup"]');
    await waitFor('backup #2 done after restart', () => browser.evalJs(`/backed up and verified/i.test(document.getElementById('pdBody').textContent)`), 30000);
    check('backup #2 settles cleanly after server restart (no job_1 freeze)', true);
    await browser.click('#pdHead button[data-act="close-pane"]');

    // 4. Backups tab: target-first grouping, no filename clutter, hover tip, click-anywhere older row -> Inspect
    await browser.click('button[data-act="tab"][data-view="backups"]');
    await waitFor('grouped app-one row', () => browser.evalJs(`!!document.querySelector('.r.grp button[data-act="b-fold"][data-key="container:app-one"]')`));
    const grpCheck = await browser.evalJs(`(() => {
      const row = document.querySelector('.r.grp');
      const pill = (row.querySelector('.tag.act')?.textContent || '').replace(/\\s+/g, ' ').trim();
      return { pill, hasTarInMeta: /\.tar(\.gz)?/.test(row.innerText), meta: row.innerText };
    })()`);
    check('target-first group shows "2 backups" pill and omits raw filename from subtitle', grpCheck.pill === '2 backups' && !grpCheck.hasTarInMeta, JSON.stringify(grpCheck));

    // Hover name shows filename tooltip inside viewport
    await browser.hover('.r.grp .name-btn');
    const tipState = await browser.evalJs(`(() => {
      const t = document.querySelector('.tip-pop');
      const r = t.getBoundingClientRect();
      return { visible: !t.hidden, text: t.textContent, inBounds: r.left >= 0 && r.right <= window.innerWidth && r.top >= 0 && r.bottom <= window.innerHeight };
    })()`);
    check('hovering backup name shows .tar.gz.age tooltip within viewport', tipState.visible && /\.tar\.gz\.age$/.test(tipState.text) && tipState.inBounds, JSON.stringify(tipState));

    const top = await browser.evalJs(`(async () => {
      const row = document.querySelector('.r.grp:has([data-key="container:app-one"])'), del = row.querySelector('[data-act="delete"]'), real = confirmBox, asked = [];
      confirmBox = async (...a) => { asked.push(a); return false; };
      await deleteArchive(del.dataset.file);
      const first = state.backups.filter(b => b.target_name === 'app-one').at(-1);
      await deleteArchive(first.filename);
      confirmBox = real;
      return { says: row.innerText, tip: [...row.querySelectorAll('.acts [title]')].map(b => b.title), asked, solo: [...document.querySelectorAll('.r.solo')].filter(r => /latest/.test(r.innerText + r.querySelector('.acts').innerHTML)).length };
    })()`);
    check('a closed group says that its buttons are only about the latest backup', /latest, /.test(top.says) && top.tip.length === 3 && top.tip.every(t => /latest/.test(t)) && !top.solo, JSON.stringify(top));
    check('deleting says which backup goes, in few words', top.asked[0][0] === 'Delete the latest backup of app-one?' && top.asked[1][0] === 'Delete this backup of app-one?' && top.asked.every(a => /^app-one_\S+\n.*20\d\d.{0,40}$/.test(a[1]) && a[2] === 'Delete'), JSON.stringify(top.asked));

    // Expand group, click middle of a row -> opens Inspect on Files tab
    await browser.click('.r.grp .fold-btn[data-key="container:app-one"]');
    await waitFor('rows of the group visible', () => browser.evalJs(`!!document.querySelector('#backupList .r.in')`));
    const opened = await browser.evalJs(`(() => {
      const head = document.querySelector('.r.grp:has([data-key="container:app-one"])'), rows = [...document.querySelectorAll('#backupList .r.in')];
      const files = rows.map(r => r.querySelector('[data-act="restore"]').dataset.file), at = files.map(f => state.backups.find(b => b.filename === f).modified_epoch);
      return { files: new Set(files).size, newestFirst: at[0] >= at[1], latest: rows.map(r => /Latest/.test(r.innerText)), acts: [...head.querySelectorAll('.acts [data-act]')].map(e => e.dataset.act).join() };
    })()`);
    check('an open group lists every backup, the newest first, below a heading that is only about all of them', opened.files === 2 && opened.newestFirst && opened.latest.join() === 'true,false' && opened.acts === 'delete-all', JSON.stringify(opened));
    await browser.click('#backupList .r.in .c:nth-child(2)');
    await waitFor('Inspect Files loaded', () => browser.evalJs(`!!sel.backups && !drawer && !document.getElementById('p-backups').inert && !!document.querySelector('.ftree button[data-act="ins-fold"]')`), 20000);
    check('clicking middle of nested backup row opens Inspect on Files tab', true);
    const glance = await browser.evalJs(`({ text: document.getElementById('pbBody').innerText, full: !!ins.full, last: ins.last, manifest: !!ins.scan.manifest_json })`);
    check('a backup opens without being checked again, and says when it was', !glance.full && glance.last.ok === true && glance.last.epoch > 0 && /Verified .*\d/.test(glance.text) && glance.manifest, JSON.stringify(glance));
    await browser.click('#insVerify');
    await waitFor('the check asked for', () => browser.evalJs(`!!ins.full && !ins.checking && /SHA-256 verified, \\d+ of \\d+ files match/.test(document.getElementById('pbBody').innerText)`), 20000);
    check('Verify checks every file and keeps the list open', await browser.evalJs(`!!document.querySelector('.ftree button[data-act="ins-fold"]')`));

    // 5. Selective file restore: single primary button invariant + the archive stays open behind the question where to
    await browser.click('.ftree button[data-act="ins-fold"]');
    await waitFor('hello.txt listed', () => browser.evalJs(`!!document.querySelector('input[data-pick$="/hello.txt"]')`), 15000);
    await browser.click('input[data-pick$="/hello.txt"]');
    await waitFor('button for the chosen file', () => browser.evalJs(`!!document.getElementById('insAsk')`));
    const buttons = () => browser.evalJs(`(() => {
      const seen = document.getElementById('pbFoot').getBoundingClientRect();
      return { primaries: [...document.querySelectorAll('#p-backups .btn.primary')].map(b => b.textContent.trim()), whole: !!document.querySelector('#pbFoot button[data-act="restore"]'), inView: seen.bottom <= innerHeight + 1 };
    })()`);
    const chosen = await buttons();
    check('with a file chosen, the one main button is about that file and always in view',
      chosen.primaries.length === 1 && chosen.primaries[0] === 'Restore 1 item…' && !chosen.whole && chosen.inView, JSON.stringify(chosen));
    await browser.click('#insAsk');
    await waitFor('where the file goes', () => browser.evalJs(`!!document.getElementById('insGo')`));
    const where = await browser.evalJs(`({ over: drawer === 'files', tree: !!document.querySelector('#pbBody .ftree'), behind: document.getElementById('app').inert, home: document.querySelector('input[name=insTo][value=""]').checked, text: document.getElementById('dBody').textContent })`);
    check('the next step opens over the archive and asks where the file goes', where.over && where.tree && where.behind && where.home && where.text.includes('hello.txt'), JSON.stringify(where));
    await browser.click('[data-act="ins-back"]');
    check('going back keeps the choice', await browser.evalJs(`!drawer && !!document.querySelector('input[data-pick$="/hello.txt"]:checked') && !!document.getElementById('insAsk') && !document.getElementById('app').inert`));
    // A search can be answered before the list of the folders is there
    await browser.evalJs(`(() => { ins.roots = []; ins.nodes = {}; searchFiles('hello'); })()`);
    await waitFor('search result', () => browser.evalJs(`!!(ins.nodes['?'] && document.querySelector('input[data-pick$="/hello.txt"]'))`), 15000);
    check('a search alone also knows which folder a file is from', await browser.evalJs(`(() => { openFiles(); const way = !noWayBack(); closeDrawer(); return way && !!rootOf(document.querySelector('input[data-pick$="/hello.txt"]').dataset.pick); })()`));
    const leftover = await browser.evalJs(`(() => {
      const load = loadFolder, was = { services: ins.services, svc: ins.svc, pick: new Map(ins.pick), roots: ins.roots };
      window.loadFolder = () => {};
      Object.assign(ins, { services: ['', 'b'], typed: 'hello' });
      renderInspect();
      const sel = document.getElementById('insSvc');
      sel.value = 'b';
      sel.dispatchEvent(new Event('change', { bubbles: true }));
      const left = document.getElementById('insSearch').value;
      window.loadFolder = load;
      Object.assign(ins, was);
      return left;
    })()`);
    check('another service starts with an empty search', leftover === '', leftover);
    await browser.evalJs(`(async () => { await loadFolder(ins, ''); toggleFolder(ins.roots[0].path); })()`);
    await waitFor('hello.txt listed again', () => browser.evalJs(`!!document.querySelector('.ftree input[data-pick$="/hello.txt"]:checked')`), 15000);
    // The files of a database only work together, so they cannot be chosen
    const dbFiles = await browser.evalJs(`(() => {
      const root = ins.roots.find(r => rootOf([...ins.pick.keys()][0]) === r), was = root.database;
      const boxes = () => [...document.querySelectorAll('input[data-pick]')].filter(b => rootOf(b.dataset.pick) === root).length;
      const before = boxes();
      root.database = 'postgres';
      renderInspect();
      const after = boxes(), listed = !!document.querySelector('.ftree .fname[title="hello.txt"]'), named = document.querySelector('.ftree').textContent.includes('Postgres database');
      root.database = was;
      renderInspect();
      return { before, after, listed, named };
    })()`);
    check('files of a database are listed but cannot be chosen', dbFiles.before > 1 && dbFiles.after === 0 && dbFiles.listed && dbFiles.named, JSON.stringify(dbFiles));
    await browser.click('#insAsk');
    await waitFor('where the file goes', () => browser.evalJs(`!!document.getElementById('insGo')`));

    // Overwrite restore -> confirm dialog -> back to the archive with success message
    await browser.click('#insOver');
    await browser.click('#insGo');
    await waitFor('confirm dialog', () => browser.evalJs(`!document.getElementById('dialog').hidden`));
    await browser.click('#dlgYes');
    await waitFor('file restore success in Inspect', () => browser.evalJs(`/put back into/i.test(document.getElementById('pbBody').textContent)`), 25000);
    const stillInspect = await browser.evalJs(`!drawer && !!sel.backups && !!document.getElementById('it-files') && !ins.pick.size`);
    check('file restore finishes cleanly in the archive it is from (never jumps to clone wizard)', stillInspect);
    await browser.click('#pbHead button[data-act="close-pane"]');

    // 6. Create a job (so Job column is active) + back up demo-stack + restore safe clone + verify column alignment + remove clone
    await browser.click('button[data-act="tab"][data-view="jobs"]');
    await browser.click('#schAdd');
    await browser.click('#schList');
    const evil = await browser.evalJs(`({ shown: document.getElementById('schTargets').textContent.includes('onerror'), images: document.querySelectorAll('#schTargets img').length, odd: (() => { state.madeBy.x = 'odd'; state.schedules.push({ id: 'odd', name: '<img src=x onerror=window.pwned=2>' }); const h = backupMeta({ filename: 'x', modified_epoch: 1, size_bytes: 1 }); state.schedules.pop(); delete state.madeBy.x; return h; })() })`);
    await sleep(300);
    check('a stack name from a label cannot put HTML into the job form', evil.shown && !evil.images && !(await browser.evalJs('window.pwned || 0')), JSON.stringify(evil));
    check('a job name cannot put HTML into the backups table', evil.odd.includes('&lt;img') && !evil.odd.includes('<img'), evil.odd);
    await browser.click('#schAll');
    // Everything is backed up by default. Media is pointed out once, and the answer is kept with the stack.
    const withMedia = `(() => {
      const mount = destination => ({ mount_type: 'bind', source: '/srv' + destination, destination, looks_like_media: destination !== '/config' }), c = (name, stack_name, ...m) => ({ name, stack_name, image: 'x', state: 'running', db_type: '', mount_details: m.map(mount), volumes: [], binds: [], ports: [] });
      state.discovery = { stacks: [{ name: 'arr', containers: [c('sonarr', 'arr', '/config', '/tv'), c('radarr', 'arr', '/config', '/movies')] }], standalone: [c('player', '', '/config', '/music')] };
      renderTargets();
      return { asks: [...document.querySelectorAll('.ask')].map(a => a.innerText.replace(/\\s+/g, ' ')), rows: document.getElementById('schTargets').innerText, off: ed().d.exclude.length };
    })()`;
    const asked = await browser.evalJs(withMedia);
    check('A job includes everything and points out media once per stack', asked.asks.length === 2 && asked.asks[0].includes('/tv, /movies') && asked.off === 0 && !asked.rows.includes('skips'), JSON.stringify(asked));
    if (process.env.DDD_SHOTS) { await browser.evalJs(`document.getElementById('schTargets').scrollIntoView()`); fs.writeFileSync(path.join(process.env.DDD_SHOTS, 'job.png'), Buffer.from((await browser.send('Page.captureScreenshot', { format: 'png' })).data, 'base64')); }
    await browser.click('[data-act="media-skip"][data-target="stack:arr"]');
    await waitFor('the answer for arr', () => browser.evalJs(`!!ownOf('stack:arr')`));
    await browser.evalJs(withMedia);
    await browser.click('[data-act="media-keep"][data-target="container:player"]');
    await waitFor('the answer for player', () => browser.evalJs(`!!ownOf('container:player')`));
    const tagged = await browser.evalJs(`(() => {
      const before = state.discovery, m = (destination, more) => ({ mount_type: 'volume', source: 'v' + destination, destination, ...more });
      state.discovery = { stacks: [], standalone: [{ name: 'photos', stack_name: '', image: 'x', state: 'running', db_type: '', volumes: [], binds: [], ports: [], mount_details: [m('/cache', { looks_like_cache: true }), m('/library', { on_network: true }), m('/data')] }] };
      renderTargets();
      const out = { asks: [...document.querySelectorAll('.ask')].map(a => a.innerText.replace(/\\s+/g, ' ')), tags: before && state.discovery.standalone[0].mount_details.map(mountTags) };
      state.discovery = before; renderTargets();
      return out;
    })()`);
    check('Caches and network drives are pointed out too', tagged.asks.length === 1 && tagged.asks[0].includes('/cache, /library') && !tagged.asks[0].includes('/data') && tagged.tags.join('|') === 'cache|network drive|', JSON.stringify(tagged));
    const told = await browser.evalJs(`(() => { const r = ${withMedia}; return { ...r, arr: ownOf('stack:arr').exclude, keep: ownOf('container:player') }; })()`);
    check('The answers are kept and not asked for again', told.asks.length === 0 && told.arr.join() === 'sonarr:/tv,radarr:/movies' && told.keep.media_ok && !told.keep.exclude.length && told.rows.includes('skips 2 folders'), JSON.stringify(told));
    if (process.env.DDD_SHOTS) fs.writeFileSync(path.join(process.env.DDD_SHOTS, 'job2.png'), Buffer.from((await browser.send('Page.captureScreenshot', { format: 'png' })).data, 'base64'));
    const cleared = await browser.evalJs(`(async () => { ed().d.exclude = ['web:/x']; renderScheduleItems(); const shown = document.getElementById('schItems').innerText; document.querySelector('[data-act="sch-own-clear"]').click(); for (const t of ['stack:arr', 'container:player']) await post('/api/container-settings', { target: t }); await loadContainers(); return { shown, left: ed().d.exclude.length, hidden: document.getElementById('schItems').hidden }; })()`);
    check('What an older job leaves out by itself is shown and can be included again', cleared.shown.includes('web:/x') && cleared.left === 0 && cleared.hidden, JSON.stringify(cleared));
    await browser.evalJs(`(() => { const n = document.getElementById('schName'); n.value = 'Nightly'; n.dispatchEvent(new Event('input', { bubbles: true })); })()`);
    // Not every day, as suggested: a job that never ran is due at once, and would start by itself in the middle of what follows.
    await browser.evalJs(`for (const [id, value] of [['schEvery', 'custom'], ['schExpr', '0 3 1 1 *']]) { const e = document.getElementById(id); e.value = value; for (const type of ['input', 'change']) e.dispatchEvent(new Event(type, { bubbles: true })); }`);
    check('a job that is not saved yet has its own row, marked', await browser.evalJs(`/Nightly\\s*Unsaved/.test(document.querySelector('#schedules .r.on').innerText) && document.getElementById('schSave').textContent === 'Create job'`));
    await browser.click('#schSave');
    await waitFor('Nightly job saved', () => browser.evalJs(`state.schedules.some(s => s.name === 'Nightly') && sel.jobs === state.schedules.find(s => s.name === 'Nightly').id`));
    check('after it is saved, the new job stays open with nothing left to save', await browser.evalJs(`document.getElementById('schSave').disabled && !document.querySelector('#schedules .edited') && document.querySelectorAll('#schedules .r').length === 1`));

    await browser.click('button[data-act="tab"][data-view="docker"]');
    await browser.click('button[data-act="backup-stack"][data-name="demo-stack"]');
    await waitFor('stack backup btn', () => browser.evalJs(`!!document.querySelector('button[data-act="start-backup"]')`));
    await browser.click('button[data-act="start-backup"]');
    await waitFor('stack backup done', () => browser.evalJs(`/backed up and verified/i.test(document.getElementById('pdBody').textContent)`), 30000);
    await browser.click('#pdFoot button[data-act="view-backups"]');
    await waitFor('the new backup', () => browser.evalJs(`state.view === 'backups' && ins?.item.target_name === 'demo-stack'`));
    await browser.click('#pbHead [data-act="close-pane"]');

    await waitFor('demo-stack backup row', () => browser.evalJs(`!!document.querySelector('button[data-act="restore"][aria-label="Restore demo-stack"]')`));
    await browser.click('button[data-act="restore"][aria-label="Restore demo-stack"]');
    check('Restore in the table opens the archive and the restore above it', await browser.evalJs(`drawer === 'restore' && sel.backups === rs.file && !document.getElementById('drawer').inert && document.getElementById('app').inert && document.getElementById('pbHead').textContent.includes('demo-stack')`));
    await waitFor('restore start ready', () => browser.evalJs(`(() => { const b = document.getElementById('rStart'); return b && !b.disabled; })()`), 20000);
    await browser.click('#rStart');
    // Nobody waits for it: the line at the top says how it went, and leads to the result.
    await browser.evalJs(`closeDrawer()`);
    check('a restore that is hidden goes on in the line at the top', await browser.evalJs(`!drawer && !document.getElementById('jobbar').hidden && /Restoring|Restore finished/.test(document.getElementById('jobbar').innerText)`));
    await browser.evalJs(`switchView('jobs'); editJob(state.schedules[0].id)`);
    const told2 = await waitFor('the result of the hidden restore', () => browser.evalJs(`!document.getElementById('jobDone').hidden && document.getElementById('jobDone').innerText.replace(/\\s+/g, ' ')`), 45000);
    check('when it is done, it does not get in the way of what is open', /demo-stack Restore finished Show/.test(told2) && await browser.evalJs(`!drawer && state.view === 'jobs' && !document.getElementById('p-jobs').inert`), told2);
    await browser.click('#jobDone [data-act="show-done"]');
    check('Show opens the result, and the line is gone', await browser.evalJs(`drawer === 'restore' && document.getElementById('jobDone').hidden`));
    await waitFor('stack clone running', () => browser.evalJs(`/running in Docker/i.test(document.getElementById('dBody').textContent)`), 45000);
    const hasRmInFooter = await browser.evalJs(`!!document.querySelector('#dFoot button[data-act="rm-sandbox"]')`);
    check('Restore result offers Remove clone button for sandbox clone', hasRmInFooter);
    await browser.click('#dFoot button[data-act="view-docker"]');
    check('the way to the clone leads to the full table of Docker', await browser.evalJs(`state.view === 'docker' && !drawer && !sel.docker && !rs`));
    await waitFor('clone row in Docker', () => browser.evalJs(`!!document.querySelector('#dockerList button[data-act="rm-sandbox"]')`), 15000);

    // Desktop column alignment invariant with clone trash icon present!
    const align = await browser.evalJs(`(() => {
      const rows = [...document.querySelectorAll('#dockerList .r')], heads = [...document.getElementById('dockerCols').children].map(e => Math.round(e.getBoundingClientRect().left));
      const spread = xs => Math.max(...xs) - Math.min(...xs), cols = [1, 2, 3, 4].map(n => rows.map(r => Math.round(r.children[n].getBoundingClientRect().left)));
      return { rowCount: rows.length, spreads: cols.map(spread), heads: cols.map((c, n) => Math.abs(c[0] - heads[n + 1])), acts: spread(rows.map(r => Math.round(r.querySelector('.acts').getBoundingClientRect().right))) };
    })()`);
    check('desktop Docker columns stay aligned when sandbox clone adds trash icon',
      align.rowCount >= 4 && align.spreads.every(d => d <= 1) && align.heads.every(d => d <= 2) && align.acts <= 1,
      JSON.stringify(align));

    // Remove clone via UI trash button
    await browser.click('#dockerList button[data-act="rm-sandbox"]');
    await waitFor('remove clone confirm', () => browser.evalJs(`!document.getElementById('dialog').hidden`));
    await browser.click('#dlgYes');
    await waitFor('clone removed from Docker list', () => browser.evalJs(`!document.querySelector('#dockerList button[data-act="rm-sandbox"]')`), 15000);
    check('Remove clone button cleanly removes stack clone from UI and Docker', !dind('ps', '-aq', '-f', 'name=demo-stack-.*-restored'));

    // What the page says when only some services of a stack came back
    // A backup of another kind of computer: one place for the app, and only what has none here is asked for.
    const places = await browser.evalJs(`(() => {
      const f = (source, rest) => ({ source, host: source, used_by: ['web:' + source.slice(source.lastIndexOf('/'))], is_file: false, archived: true, state: 'missing', plan: 'volume', note: '', lost: true, in_app: source.startsWith('/home/me/shed/'), needs_volume: false, machine: false, ...rest });
      rs = { file: 'stack_shed_1700000000.tar', item: { filename: 'stack_shed_1700000000.tar', target_name: 'shed', kind: 'stack' }, isStack: true, phase: 'config', mode: 'direct', name: '', suffix: '', net: '', svcOff: new Set(), binds: {}, beside: {}, drives: {}, app: undefined, inside: false, replace: false, dbSource: 'auto', plans: {}, error: '', verified: true,
        data: { services: [{ name: 'web', image: 'x', verified: true, files_verified: 1, volumes: ['films -> /films', 'own -> /own'] }], guide: { same_host: 'no', source_host: 'a', this_host: 'b', windows: true, app_folder: '/home/me/shed', app_suggested: '/run/desktop/mnt/host/c/Docker/shed', app_lost: true, app_state: 'missing', compose_dir: '/home/me/shed', images: [], databases: [],
          folders: [f('/home/me/shed/conf'), f('/home/me/shed/db', { needs_volume: true }), f('/mnt/x/conf'), f('/etc/localtime', { machine: true, lost: false, plan: 'as_is' })],
          drives: [{ name: 'films', address: '//nas/films', used_by: ['web:/films'], needs_login: true, windows_share: true, here: false }] } } };
      openDrawer('restore', 'Restore shed', 'Compose stack');
      renderRestore();
      const type = (id, v) => { $(id).value = v; $(id).dispatchEvent(new Event('input', { bubbles: true })); };
      const at = () => placeable(rs).map(x => placeOf(rs, x)), out = { app: $('rApp').value, first: at(), ask: $('rNote').textContent, vols: $('rVols').innerText, off: $('rStart').disabled };
      document.querySelector('[data-act="folder-beside"]').click();
      out.beside = at()[2]; out.login = $('rNote').textContent;
      type('rd-user-0', 'me'); type('rd-password-0', 'pw');
      out.ready = !$('rStart').disabled;
      type('rApp', 'D:\\\\Apps\\\\shed');
      const tv = { ...f('/run/desktop/mnt/host/e/tv'), archived: false, lost: false, state: 'empty', plan: 'as_is' };
      rs.data.guide.folders.push(tv);
      out.tv = [placeable(rs).includes(tv), folderChip(rs, tv)[1]];
      rs.binds[tv.source] = 'E:\\\\shows'; out.tv.push(folderChip(rs, tv)[1]);
      rs.data.guide.folders.pop(); delete rs.binds[tv.source];
      rs.data.guide.not_saved = [{ name: 'cache', used_by: ['web:/cache'], here: true }, { name: 'logs', used_by: ['web:/logs'], here: false }, { name: 'far', used_by: ['other:/far'], here: true }];
      renderRestore();
      out.saved = $('dBody').innerText;
      out.moved = at(); out.shown = $('rb-0').value;
      rs.mode = 'sandbox'; out.copy = placeOf(rs, placeable(rs)[2]); rs.mode = 'direct';
      out.wsl = pathProblem(rs, '/run/desktop/mnt/host/wsl/docker-desktop-bind-mounts/Ubuntu/ab12/app');
      type('rApp', 'shed'); out.bad = $('rStart').disabled;
      type('rApp', 'D:\\\\Apps\\\\shed');
      document.querySelector('[data-act="folder-volume"]').click();
      out.volume = [$('rb-2').value, $('rb-2').placeholder];
      const look = i => ({ red: $('rb-' + i).classList.contains('bad'), text: $('rc-' + i).textContent, off: $('rStart').disabled, note: $('rNote').textContent });
      type('rb-2', 'sdfg afg'); out.typed = look(2);
      type('rb-2', '/srv/x'); out.memory = look(2);
      type('rb-2', 'E:\\\\conf'); out.good = look(2);
      type('rb-0', 'E:\\\\taken'); $('rInside').open = false; rs.inside = false;
      rs.result = { ok: false, error: '/run/desktop/mnt/host/e/taken is a file on this host, but /conf needs a folder. Remove it or choose another folder' };
      rs.mode = 'direct'; keepAnswers(rs, rs); renderRestore(); showWrong(rs);
      out.back = { ...look(0), open: $('rInside').open, at: document.activeElement.id, other: look(2).red };
      type('rb-0', 'E:\\\\taken2'); out.fixed = look(0);
      closeDrawer(); rs = null;
      return out;
    })()`);
    check('A restore on another kind of computer suggests one folder for the app', places.app === 'C:\\Docker\\shed' && places.first[0] === 'C:\\Docker\\shed\\conf' && places.first[1] === '', JSON.stringify(places));
    check('It asks for a folder that has no place here, and one click puts it beside the others', places.off && places.ask.includes('/mnt/x/conf') && places.beside === 'C:\\Docker\\shed\\conf-2', JSON.stringify(places));
    check('It asks for the missing login of a network drive, and does not list it as restored', places.login.includes('login of films') && places.ready && /own/.test(places.vols) && !/films/.test(places.vols), JSON.stringify(places));
    check('It says what is not in the backup, and what becomes of it', /used as it is: cache\n/.test(places.saved) && places.saved.includes('this volume starts empty: logs') && !places.saved.includes('far'), places.saved);
    check('All folders follow the folder of the app', places.moved[0] === 'D:\\Apps\\shed\\conf' && places.moved[2] === 'D:\\Apps\\shed\\conf-2' && places.shown === places.moved[0] && places.bad, JSON.stringify(places));

    check('A folder that is not in the backup and empty here can be chosen again', places.tv[0] && /empty here/.test(places.tv[1]) && /used as it is/.test(places.tv[2]), JSON.stringify(places.tv));
    check('A place chosen for the original is not used for a copy', !places.copy.includes('conf-2'), places.copy);
    check('A folder of a Linux on Windows can be used', places.wsl === '', places.wsl);
    check('A folder that goes into a Docker volume says so in its field', places.volume[0] === '' && places.volume[1] === 'Docker volume', JSON.stringify(places.volume));
    check('A path that cannot work is marked before the restore can start', places.typed.red && places.typed.off && /full path/.test(places.typed.text) && /conf/.test(places.typed.note) && places.memory.red && !places.good.red && !places.good.off, JSON.stringify([places.typed, places.memory, places.good]));
    check('After a refusal the form leads to the field and says why, until it is changed', places.back.red && places.back.open && places.back.at === 'rb-0' && /is a file/.test(places.back.text) && !places.back.other && !places.fixed.red, JSON.stringify([places.back, places.fixed]));

    const show = r => browser.evalJs(`(() => {
      openDrawer('restore', 'Restore shop', 'Compose stack');
      rs = { phase: 'failed', isStack: true, mode: 'direct', svcOff: new Set(), result: ${JSON.stringify(r)} };
      renderRestoreResult();
      return document.getElementById('dBody').innerText;
    })()`);
    const db = { ok: true, restored_container_name: 'shop-db' }, web = { ok: false, restored_container_name: '', error: 'no such <image>' };
    const part = await show({ ok: false, stack_name: 'shop', error: 'shop-web: no such <image>', logs: [], restored_services: [db, web] });
    check('a partly restored stack says what is back and what is not', /Only part of shop is restored/.test(part) && /1 of 2/.test(part) && /shop-db/.test(part) && /no such <image>/.test(part), part);
    const undone = await show({ ok: false, undone: true, stack_name: 'shop', error: 'shop-web: no such <image>. The whole stack was put back as it was before', logs: [], restored_services: [] });
    check('a stack that was put back says so', /shop is not restored/.test(undone) && /put back as it was/.test(undone), undone);
    await browser.evalJs(`closeDrawer()`);

    // Typing into the search: spaces stay, and the caret does not jump
    await browser.evalJs(`openInspect(state.backups.find(b => b.target_name === 'app-one').filename)`);
    await waitFor('the search for files', () => browser.evalJs(`!!document.getElementById('insSearch') && !!ins.nodes['']?.ok`));
    const typed = await browser.evalJs(`(() => {
      openInspect(state.backups.find(b => b.target_name === 'app-one').filename);
      const type = (text, at) => { const i = document.getElementById('insSearch'); i.focus(); i.value = text; i.setSelectionRange(at, at); i.dispatchEvent(new Event('input', { bubbles: true })); return document.getElementById('insSearch'); };
      const first = type('Tax ', 4).value, i = type('Tax Return', 2);
      const out = { first, second: i.value, caret: i.selectionStart, focused: document.activeElement === i };
      clearTimeout(insTimer);
      closePane();
      looks.clear();
      switchView('docker');
      return out;
    })()`);
    check('file search keeps spaces and the caret', typed.first === 'Tax ' && typed.second === 'Tax Return' && typed.caret === 2 && typed.focused, JSON.stringify(typed));

    const found = await browser.evalJs(`(async () => {
      const real = api;
      api = async () => ({ jobs: [{ id: 'job_e2e', kind: 'backup', target: 'app-one', status: 'running', progress_pct: 40 }, { id: 'job_old', kind: 'backup', target: 'app-one', status: 'complete' }] });
      await findJobs();
      api = real;
      const out = { running: !!state.jobs.job_e2e, bar: document.getElementById('jobbar').innerText, old: !!state.jobs.job_old };
      delete state.jobs.job_e2e;
      renderJobbar();
      return out;
    })()`);
    check('a job that began before the page was open is shown', found.running && /app-one/.test(found.bar) && !found.old, JSON.stringify(found));

    const bar = await browser.evalJs(`(async () => {
      const el = document.getElementById('jobbar'), job = more => ({ id: 'job_bar', kind: 'drill', target: 'app-one', status: 'running', progress_pct: 30, stage: 'Restoring a copy', started_epoch: Math.floor(Date.now() / 1000) - 125, ...more });
      onJob(job());
      const first = el.querySelector('.track'), text = el.innerText;
      onJob(job());
      const out = { text, moves: first.classList.contains('indet'), same: el.querySelector('.track') === first };
      setConn(false); tickSince();
      out.lost = el.innerText; out.held = getComputedStyle(el.querySelector('.track i')).animationPlayState;
      setConn(true); tickSince();
      out.back = el.innerText;
      delete state.jobs.job_bar; dropStep('job_bar');
      onJob(job({ kind: 'offsite_fetch', progress_pct: 42 }));
      out.fetch = el.innerText; out.width = el.querySelector('.track i').style.width;
      delete state.jobs.job_bar; dropStep('job_bar');
      renderJobbar();
      return out;
    })()`);
    check('a running job shows how long it runs, not a made-up percentage', /2 min \d+ s/.test(bar.text) && !/%/.test(bar.text) && bar.moves, JSON.stringify(bar));
    check('the moving bar does not start over with every message', bar.same, JSON.stringify(bar));
    check('the bar stands still while the connection is gone', /Reconnecting/.test(bar.lost) && bar.held === 'paused' && /2 min/.test(bar.back), JSON.stringify(bar));
    check('bringing a copy back shows its real percentage', /42%/.test(bar.fetch) && bar.width === '42%', JSON.stringify(bar));

    // What a backup does right now, in the only bar it has
    const step = await browser.evalJs(`(async () => {
      const el = document.getElementById('jobbar'), sub = document.getElementById('jobStep'), wait = ms => new Promise(r => setTimeout(r, ms));
      const job = more => ({ id: 'job_step', kind: 'backup', target: 'app-one', status: 'running', progress_pct: 30, stage: 'x', started_epoch: Math.floor(Date.now() / 1000) - 125, step: 'Getting ready', step_detail: '', step_done: 0, step_total: 0, ...more });
      const real = api, asked = { ...job() };
      api = (path, ...more) => path === '/api/jobs' ? Promise.resolve({ jobs: [asked] }) : real(path, ...more);
      const send = more => { Object.assign(asked, job(more)); onJob(job(more)); };
      const see = () => ({ text: sub.innerText.trim(), indet: sub.querySelector('.track').classList.contains('indet'), width: sub.querySelector('.track i').style.width, hidden: sub.hidden });
      const out = {};
      onJob(job());
      const shown = () => [...el.querySelectorAll('.track')].filter(t => t.offsetParent).length;
      out.first = see();
      out.one = shown();
      send({ step: 'Copying files' });
      send({ step: 'Checking the backup', step_done: 1, step_total: 100 });
      out.soon = see();
      send({ step: 'Copying files', step_done: 220200960, step_detail: '2 of 5 services' });
      await wait(700);
      out.bytes = see();
      const small = sub.querySelector('.track i'), said = sub.querySelector('[role=status]').firstChild;
      send({ step: 'Copying files', step_done: 230686720, step_detail: '2 of 5 services' });
      out.more = see();
      out.still = sub.querySelector('.track i') === small && sub.querySelector('[role=status]').firstChild === said;
      send({ step: 'Checking the backup', step_done: 42, step_total: 100 });
      await wait(700);
      out.share = see();
      send({ step: 'Checking the backup', step_done: 40, step_total: 100 });
      out.back = see();
      out.oneLater = shown();
      send({ step: '' });
      out.none = { bars: shown(), slides: document.querySelector('#jobMain .track').classList.contains('indet'), step: sub.hidden };
      send({ step: 'Checking the backup', step_done: 42, step_total: 100 });
      out.mainText = document.getElementById('jobMain').innerText;
      out.live = [...el.querySelectorAll('[role=status], [aria-live]')].filter(x => x.contains(sub.querySelector('.num'))).length + (el.matches('[role=status]') ? 1 : 0);
      // The same in the pane of this container, which finds the backup that runs and hides the bar at the top
      openBackup('container', 'app-one');
      out.found = bk.phase === 'running' && bk.jobId === 'job_step';
      const foot = document.getElementById('bkStep'), footBar = foot.querySelector('.track i');
      out.footBars = document.querySelectorAll('#pdFoot .track').length;
      out.foot = foot.innerText.trim(); out.top = el.hidden;
      send({ step: 'Checking the backup', step_done: 77, step_total: 100 });
      out.footLater = foot.innerText.trim(); out.footSame = document.getElementById('bkStep') === foot && foot.querySelector('.track i') === footBar;
      closePane(); out.hidden = !el.hidden;
      bks.clear();
      send({ step: '' });
      out.gone = sub.hidden;
      // The next target of a job does not inherit the step of the last one, nor one that was about to show.
      const part = (stage, more) => send({ kind: 'backup_job', target: 'Nightly', stage, ...more });
      part('1 of 4: app-a', { step: 'Copying files', step_done: 220200960 });
      part('1 of 4: app-a', { step: 'Finishing' });
      part('2 of 4: app-b', { step: 'Getting ready' });
      const top = document.querySelector('#jobMain .track');
      out.next = { main: document.getElementById('jobMain').innerText, ...see() };
      out.two = { bars: shown(), slides: top.classList.contains('indet'), width: top.firstChild.style.width, label: document.querySelector('#jobMain .part').innerText, said: top.getAttribute('aria-valuenow') + '/' + top.getAttribute('aria-valuemax'), thin: [top.offsetHeight, sub.querySelector('.track').offsetHeight], above: top.getBoundingClientRect().bottom < sub.querySelector('.track').getBoundingClientRect().top };
      await wait(700);
      out.nextLater = see();
      part('2 of 4: app-b', { step: 'Checking the backup', step_done: 90, step_total: 100 });
      await wait(700);
      out.twoSame = document.querySelector('#jobMain .track') === top;
      part('3 of 4: app-c', { step: 'Checking the backup', step_done: 5, step_total: 100 });
      out.third = see();
      part('1 of 4: app-a', { step: 'Getting ready' });
      out.zero = document.querySelector('#jobMain .track i').style.width;
      part('1 of 1: app-a', { step: 'Getting ready' });
      out.single = { bars: shown(), main: document.getElementById('jobMain').innerText };
      api = real;
      delete state.jobs.job_step; dropStep('job_step'); renderJobbar();
      return out;
    })()`);
    check('the small bar names the step at once', step.first.text === 'Getting ready' && step.first.indet && !step.first.hidden, JSON.stringify(step));
    check('steps that take no time do not flicker by', step.soon.text === 'Getting ready', JSON.stringify(step));
    check('without a known size it counts bytes and moves', step.bytes.text === 'Copying files · 2 of 5 services · 210.0 MiB' && step.bytes.indet && !step.bytes.width && /220\.0 MiB/.test(step.more.text), JSON.stringify(step));
    check('with a known size it shows the real share, and never goes back', step.share.text === 'Checking the backup · 42%' && !step.share.indet && step.share.width === '42%' && step.back.width === '42%', JSON.stringify(step));
    check('new numbers leave the bar and the announced step alone', step.still && !/%/.test(step.mainText) && step.live === 0, JSON.stringify(step));
    check('a single backup has one bar, that of its step', step.one === 1 && step.oneLater === 1 && step.footBars === 1, JSON.stringify(step));
    check('without a step, one bar just moves', step.none.bars === 1 && step.none.slides && step.none.step, JSON.stringify(step));
    check('a job with several targets has two: those behind it, and the step of this one', step.two.bars === 2 && !step.two.slides && step.two.width === '25%' && step.two.label === '2 of 4' && step.two.said === '1/4' && step.two.above && step.two.thin[1] < step.two.thin[0] && step.twoSame && !/%/.test(step.next.main), JSON.stringify(step));
    check('none behind it is an empty bar, and one target alone needs no second', step.zero === '0%' && step.single.bars === 1 && /app-a/.test(step.single.main) && !/1 of 1/.test(step.single.main), JSON.stringify(step));
    check('the next target of a job starts with its own step at once', /app-b/.test(step.next.main) && step.next.text === 'Getting ready' && step.nextLater.text === 'Getting ready' && step.third.text === 'Checking the backup · 5%' && step.third.width === '5%', JSON.stringify(step));
    check('the pane of a container shows the backup that runs, with the same step', step.found && step.hidden && step.foot === 'Checking the backup · 42%' && step.footLater === 'Checking the backup · 77%' && step.footSame && step.top && step.gone, JSON.stringify(step));

    // Several jobs at once: how many run and wait, and on request which
    const open = await browser.evalJs(`(async () => {
      const el = document.getElementById('jobbar'), more = document.getElementById('jobMore'), list = document.getElementById('jobList'), wait = ms => new Promise(r => setTimeout(r, ms));
      const evil = '<img src=x onerror=window.pwned=2>';
      const all = [
        { id: 'many_q1', kind: 'backup', target: 'queued-one', status: 'queued' },
        { id: 'many_r1', kind: 'backup', target: 'runs-first', status: 'running', step: 'Copying files', step_done: 1048576, step_total: 0 },
        { id: 'many_r2', kind: 'backup_job', target: 'Nightly', status: 'running', stage: '2 of 4: app-b', step: 'Checking the backup', step_done: 50, step_total: 100 },
        { id: 'many_w1', kind: 'backup', target: evil, status: 'running', step: 'Waiting for another job' },
        { id: 'many_d1', kind: 'drill', target: 'drilled', status: 'queued' },
      ];
      const real = api, realAsk = confirmBox, asked = [];
      api = (path, opts) => path === '/api/jobs' ? Promise.resolve({ jobs: all.map(j => ({ ...j })) }) : path.endsWith('/cancel') ? (asked.push(path), Promise.resolve({ ok: true })) : real(path, opts);
      const tick = () => all.forEach(j => onJob({ ...j }));
      // While the question is open, messages go on.
      confirmBox = async () => { tick(); return true; };
      const rows = () => [...list.children].map(li => li.innerText.replace(/\\s+/g, ' ').trim());
      const out = {};
      tick();
      out.main = document.getElementById('jobMain').innerText; out.count = more.innerText.trim(); out.shut = list.hidden && more.getAttribute('aria-expanded') === 'false';
      more.focus(); more.click();
      out.rows = rows(); out.expanded = more.getAttribute('aria-expanded') === 'true' && !list.hidden;
      const cancel = list.querySelector('[data-id="many_q1"]'), nodes = [...list.children];
      out.names = [...list.querySelectorAll('button')].map(b => b.getAttribute('aria-label'));
      cancel.focus();
      all[2].step_done = 60;
      tick(); await pollJobs(); tickSince();
      out.later = rows(); out.kept = !list.hidden && nodes.every((n, i) => list.children[i] === n) && document.activeElement === cancel;
      cancel.click();
      await wait(50);
      tick();
      out.asked = asked; out.cancelling = rows().find(r => r.includes('queued-one')); out.off = list.querySelector('[data-id="many_q1"]').disabled;
      const gone = all.shift();
      out.pwned = window.pwned === 2 || !!list.querySelector('img');
      state.jobs[gone.id].settled = true; delete state.jobs[gone.id]; renderJobbar();
      out.after = more.innerText.trim(); out.left = list.children.length;
      more.click();
      out.closed = list.hidden && list.children.length === 0;
      for (const j of all) { delete state.jobs[j.id]; dropStep(j.id); }
      onJob({ id: 'many_a', kind: 'backup', target: 'a', status: 'queued' }); onJob({ id: 'many_b', kind: 'backup', target: 'b', status: 'queued' });
      out.allWait = { main: document.getElementById('jobMain').innerText, slides: document.querySelector('#jobMain .track').classList.contains('indet'), count: more.innerText.trim() };
      delete state.jobs.many_b; renderJobbar();
      out.alone = document.getElementById('jobRest').hidden;
      delete state.jobs.many_a;
      onJob({ id: 'many_a', kind: 'restore', target: 'a', status: 'running' });
      out.restore = { bars: el.querySelectorAll('.track').length - document.querySelectorAll('#jobStep .track').length, slides: document.querySelector('#jobMain .track').classList.contains('indet') };
      delete state.jobs.many_a; renderJobbar();
      api = real; confirmBox = realAsk;
      return out;
    })()`);
    check('several jobs: one that works is at the top, the others are counted', /runs-first/.test(open.main) && open.count === '1 more running, 3 waiting' && open.shut, JSON.stringify(open));
    check('the count opens a list with what each one does', open.expanded && open.rows.length === 4 && /Nightly.*2 of 4 · Checking the backup · 50%/.test(open.rows[0]) && /queued-one.*Waiting/.test(open.rows[1]) && /Waiting for another job/.test(open.rows[2]) && !open.pwned, JSON.stringify(open));
    check('the list stays open, with the same rows and the focus, while numbers change', open.kept && /60%/.test(open.later[0]), JSON.stringify(open));
    check('each job has its own Cancel, also for a screen reader', open.names.length === 3 && open.names.includes('Cancel queued-one') && open.asked.join() === '/api/jobs/many_q1/cancel' && /Cancelling…/.test(open.cancelling) && open.off, JSON.stringify(open));
    check('the count follows, and nothing is left of a list that is shut', open.after === '1 more running, 2 waiting' && open.left === 3 && open.closed && open.alone, JSON.stringify(open));
    check('a job that waits, and a restore, have one bar that just moves', open.allWait.slides && /Waiting/.test(open.allWait.main) && open.allWait.count === '1 more waiting' && open.restore.bars === 1 && open.restore.slides, JSON.stringify(open));

    await browser.setViewport(390, 738, true);
    await browser.send('Emulation.setSafeAreaInsetsOverride', { insets: { bottom: 34 } });
    const many = await browser.evalJs(`(() => {
      const jobs = [['many_1', 'a-container-with-a-really-long-name-that-goes-on', 'running'], ['many_2', 'another-container-with-a-really-long-name', 'running'], ...[3, 4, 5, 6, 7, 8, 9].map(n => ['many_' + n, 'waits-' + n, 'queued'])].map(([id, target, status]) => ({ id, kind: 'backup', target, status, ...(status === 'running' ? { step: 'Copying files', step_detail: '2 of 5 services', step_done: 220200960 } : {}) }));
      jobs[1].cancelling = true; // its button is the widest
      jobs.forEach(onJob);
      document.getElementById('jobMore').click();
      const bar = document.getElementById('jobbar').getBoundingClientRect(), box = document.getElementById('jobList');
      const out = { wide: document.documentElement.scrollWidth, tall: bar.height, scrolls: box.scrollHeight > box.clientHeight, over: box.scrollWidth - box.clientWidth, buttons: [...box.querySelectorAll('button')].map(b => { const r = b.getBoundingClientRect(), n = b.closest('li').firstChild.getBoundingClientRect(); return r.right <= 390 && n.right <= r.left && Math.abs((n.top + n.bottom) / 2 - (r.top + r.bottom) / 2) < 6; }) };
      document.getElementById('jobMore').click();
      for (const j of jobs) { delete state.jobs[j.id]; dropStep(j.id); }
      renderJobbar();
      return out;
    })()`);
    check('on a phone the list of jobs fits, scrolls by itself and leaves room for the page', many.wide <= 390 && many.over <= 0 && many.tall < 738 * 0.6 && many.scrolls && many.buttons.length === 8 && many.buttons.every(Boolean), JSON.stringify(many));
    // This browser does not always draw, so a panel is where it belongs when it is there, and not after some time.
    // DDD has to know the made-up job too, or the page takes it for one that ended with a restart.
    await browser.evalJs(`(() => {
      const job = { id: 'job_bar', kind: 'backup', target: 'a-container-with-a-long-name', status: 'running', started_epoch: Math.floor(Date.now() / 1000) - 4000, step: 'Moving to your backup folder', step_done: 1, step_total: 3 };
      const real = window.__api = api;
      api = (path, ...more) => path === '/api/jobs' ? Promise.resolve({ jobs: [job] }) : real(path, ...more);
      onJob(job);
      openBackup('container', 'app-one');
      bk.phase = 'running'; bk.jobId = 'job_bar';
      renderBackup(); renderJobbar(); tickSince();
    })()`);
    await waitFor('the panel', () => browser.evalJs(`document.getElementById('p-docker').getBoundingClientRect().left === 0`));
    const narrow = await browser.evalJs(`(() => {
      const at = e => { const r = e.getBoundingClientRect(); return { l: Math.round(r.left), r: Math.round(r.right), t: Math.round(r.top), b: Math.round(r.bottom) }; };
      const parts = (el, name) => ({ name: at(el.querySelector(name)), time: at(el.querySelector('.num')), track: at(el.querySelector('.track')), bars: [...el.querySelectorAll('.track')].filter(t => t.offsetParent).length, buttons: [...el.querySelectorAll('button')].map(at), cut: el.querySelector(name).scrollHeight > el.querySelector(name).clientHeight + 1 });
      const small = id => { const e = document.getElementById(id); return { text: e.innerText.trim(), line: at(e.firstChild), track: at(e.querySelector('.track')) }; };
      const out = { foot: parts(document.getElementById('pdFoot'), '.progress span'), footStep: small('bkStep') };
      closePane(); bks.clear(); tickSince();
      out.bar = parts(document.getElementById('jobbar'), '.trunc');
      out.barStep = small('jobStep');
      api = window.__api;
      delete state.jobs.job_bar; dropStep('job_bar'); renderJobbar();
      return out;
    })()`);
    await waitFor('the panel is gone', () => browser.evalJs(`getComputedStyle(document.getElementById('p-docker')).visibility === 'hidden'`));
    const oneLine = x => x.time.b - x.time.t < 26 && !x.cut && x.track.t >= x.name.b && x.track.t >= x.time.b && x.track.r - x.track.l > 340;
    check('on a phone the bar shows the whole name, the time in one line and the track below', oneLine(narrow.bar), JSON.stringify(narrow.bar));
    check('so does the panel, with its buttons below', oneLine(narrow.foot) && narrow.foot.buttons.length === 2 && narrow.foot.buttons.every(x => x.t > narrow.foot.track.b && x.l >= 0 && x.r <= 390), JSON.stringify(narrow.foot));
    const below = (x, step) => step.text === 'Moving to your backup folder · 33%' && x.bars === 1 && step.line.b - step.line.t < 22 && step.line.t >= x.name.b && step.line.t >= x.time.b && step.track.t >= step.line.b && step.track.r - step.track.l > 340;
    check('on a phone the step has a line of its own, and the only bar', below(narrow.bar, narrow.barStep) && below(narrow.foot, narrow.footStep) && narrow.foot.buttons.every(x => x.t > narrow.footStep.track.b), JSON.stringify(narrow));
    check('its buttons keep clear of the round corners of a phone', narrow.foot.buttons.every(x => x.b <= 738 - 34), JSON.stringify(narrow.foot));
    await browser.send('Emulation.setSafeAreaInsetsOverride', { insets: {} });
    await browser.setViewport(1280, 800, false);

    const locked = await browser.evalJs(`(() => {
      const kept = state.jobs;
      showLogin(true);
      const out = { text: document.getElementById('login').innerText, field: document.getElementById('loginPassword').offsetParent !== null };
      showLogin();
      hideLogin();
      state.jobs = kept;
      connectSSE();
      return out;
    })()`);
    check('with access tokens only, no password is asked for', /DDD_PASSWORD/.test(locked.text) && !locked.field, JSON.stringify(locked));

    // The layers: a table that becomes a rail, the pane beside it, and a drawer above both
    const { settle } = browser;
    const at = () => browser.evalJs(`({ view: state.view, open: sel[state.view], drawer, focus: document.activeElement.closest('.r')?.dataset.key || document.activeElement.id || document.activeElement.dataset.act || document.activeElement.tagName })`);
    await browser.evalJs(`document.activeElement.blur(); switchView('docker'); dView.open.clear(); renderDocker()`);
    await settle();
    const seenRail = `(() => {
      const shown = s => [...document.querySelectorAll('#v-docker ' + s)].filter(e => e.offsetParent && getComputedStyle(e).visibility !== 'hidden').length, list = document.querySelector('#v-docker .list').getBoundingClientRect(), pane = document.getElementById('p-docker').getBoundingClientRect();
      const name = document.querySelector('#dockerList .r[data-key="stack:demo-stack"] .name-btn').getBoundingClientRect();
      return { left: Math.round(name.left), list: [list.left, list.right].map(Math.round), pane: [pane.left, pane.right].map(Math.round), sort: shown('.sort'), filter: shown('#cFilter'), acts: shown('.r .acts'), quick: shown('.r > .q'), kids: shown('.r.in') };
    })()`;
    const table = await browser.evalJs(seenRail);
    // The name of a stack folds it, and the rest of its row opens it
    const stackRow = '#dockerList .r[data-key="stack:demo-stack"]', groupRow = '#backupList .r[data-key="g:container:app-one"]';
    const tree = row => browser.evalJs(`(() => { const r = document.querySelector('${row}'), next = r.nextElementSibling; return { open: sel[state.view], kids: next && next.classList.contains('in') ? 1 : 0, says: [...new Set([...r.querySelectorAll('[aria-expanded]')].map(e => e.getAttribute('aria-expanded')))].join(), focus: document.activeElement.className }; })()`);
    const zones = async (row, more = []) => {
      const seen = [];
      for (const at of [[row, 3, 3], [row + ' .name-btn'], [row + ' .two', 60], [row + ' .c:nth-child(2)', -5], [row + ' .fold-btn'], ...more]) { await browser.press(...at); await sleep(60); seen.push(await tree(row)); }
      return seen;
    };
    const folds = (seen, open = '') => seen.every((x, i) => x.open === open && (x.kids > 0) === (i % 2 === 0) && x.says === String(i % 2 === 0));
    const byMouse = await zones(stackRow, [[stackRow + ' .name-btn']]);
    check('the whole name of a stack folds it, up to the next column, and opens no pane', folds(byMouse), JSON.stringify(byMouse));
    const byKey = [];
    await browser.evalJs(`document.querySelector('${stackRow} .name-btn').focus()`);
    for (const k of [['Enter', 13], [' ', 32]]) { await browser.key(...k); await sleep(60); byKey.push(await tree(stackRow)); }
    check('Enter and Space on the name do the same, and the focus stays on it', folds(byKey) && byKey.every(x => /name-btn/.test(x.focus)), JSON.stringify(byKey));
    await browser.evalJs(`(() => { const q = document.getElementById('cSearch'); q.value = 'demo-stack'; q.dispatchEvent(new Event('input', { bubbles: true })); })()`);
    const sought = [await tree(stackRow)];
    for (let i = 0; i < 2; i++) { await browser.press(stackRow + ' .name-btn'); await sleep(60); sought.push(await tree(stackRow)); }
    await browser.evalJs(`(() => { const q = document.getElementById('cSearch'); q.value = ''; q.dispatchEvent(new Event('input', { bubbles: true })); document.activeElement.blur(); })()`);
    check('a stack that a search opened can be folded too, and is closed again after the search', folds(sought) && !(await tree(stackRow)).kids, JSON.stringify(sought));
    await browser.press('#dockerList .r[data-key="stack:demo-stack"] .c:nth-child(2)');
    await settle();
    const rail = await browser.evalJs(seenRail);
    check('a row opens its pane, and the table becomes a rail without sorting, filters and buttons', table.sort === 1 && table.filter === 1 && table.acts >= 4 && !table.quick && !rail.sort && !rail.filter && !rail.acts && rail.quick >= 4 && (await at()).open === 'stack:demo-stack', JSON.stringify({ table, rail }));
    check('the names stay where they are in the list, and both parts stand in the middle', Math.abs((rail.left - rail.list[0]) - (table.left - table.list[0])) <= 1 && rail.pane[0] >= rail.list[1] && Math.abs((rail.list[0] + rail.pane[1]) / 2 - 640) <= 12 && Math.abs((table.list[0] + table.list[1]) / 2 - 640) <= 12, JSON.stringify({ table, rail }));
    check('opening a stack does not unfold it', table.kids === 0 && rail.kids === 0);
    await browser.press('#dockerList .r[data-key="stack:demo-stack"] .fold-btn');
    await settle();
    await browser.press('#dockerList .r.in[data-key="container:demo-stack-web-1"] .name-btn');
    await settle();
    check('a container of a stack has a pane of its own, and its row says so', await browser.evalJs(`sel.docker === 'container:demo-stack-web-1' && document.querySelector('#dockerList .r.on').dataset.key === sel.docker && document.querySelectorAll('#dockerList [aria-current]').length === 1 && document.getElementById('pdHead').innerText.includes('In stack demo-stack')`));
    const inRail = [];
    for (const at of [[stackRow + ' .fold-btn'], [stackRow + ' .name-btn'], [stackRow + ' .name-btn'], [stackRow, 3, 3]]) { await browser.press(...at); await settle(); inRail.push(await tree(stackRow)); }
    check('in the rail the arrow only folds', inRail[0].open === 'container:demo-stack-web-1' && !inRail[0].kids, JSON.stringify(inRail));
    check('the name leads from a container back to its stack and unfolds it, and then folds it', inRail.slice(1).every((x, i) => x.open === 'stack:demo-stack' && (x.kids > 0) === (i !== 1)), JSON.stringify(inRail));
    await browser.press('#dockerList .r[data-key="container:app-one"]', 100);
    await settle();
    await browser.press(stackRow + ' .two', 60);
    await settle();
    const fromOther = await tree(stackRow);
    check('coming from another container it stays unfolded', fromOther.open === 'stack:demo-stack' && fromOther.kids > 0, JSON.stringify(fromOther));
    await browser.evalJs(`openBackup('stack', 'demo-stack')`);
    const ticks = () => browser.evalJs(`[...document.querySelectorAll('#pdBody input[type=checkbox]')].map(e => e.checked).join()`);
    const wasTicked = await ticks();
    await browser.evalJs(`document.querySelector('#pdBody [data-act="own-deep"]').focus()`);
    await browser.press('#pdBody [data-act="own-deep"]');
    await settle();
    const deep = await browser.evalJs(`(() => { const ids = [...document.querySelectorAll('[id]')].map(e => e.id); return { drawer, which: dOwn?.target, twice: ids.filter((x, i) => ids.indexOf(x) !== i), behind: document.getElementById('app').inert, own: [...document.querySelectorAll('#dBody [id]')].every(e => e.id.startsWith('d-')) }; })()`);
    check('the sliders of a service open its settings above the backup of the stack', deep.drawer === 'own' && /^container:demo-stack-/.test(deep.which) && deep.behind && deep.own && !deep.twice.length && await ticks() === wasTicked, JSON.stringify(deep));
    await browser.shot('docker-drawer');
    await browser.evalJs(`(() => { const q = document.getElementById('d-ownQuiesce'); q.value = 'pause'; q.dispatchEvent(new Event('change', { bubbles: true })); document.getElementById('d-ownQuiesce').focus(); })()`);
    await browser.evalJs(`(async () => { await loadContainers(); await loadSchedules(); })()`);
    check('what is changed in the drawer stays while the page keeps up with DDD', await browser.evalJs(`document.getElementById('d-ownQuiesce').value === 'pause' && document.activeElement.id === 'd-ownQuiesce'`));
    const peeled = [];
    for (let i = 0; i < 2; i++) { await browser.key('Escape', 27); await sleep(80); peeled.push(await browser.evalJs(`({ asks: !document.getElementById('dialog').hidden, drawer, open: sel.docker })`)); }
    await browser.key('Escape', 27); await sleep(80);
    await browser.click('#dlgYes');
    await settle();
    peeled.push({ ...(await at()) });
    await browser.key('Escape', 27); await settle();
    peeled.push({ ...(await at()) });
    check('Esc takes away one layer at a time: question, drawer, pane', peeled[0].asks && peeled[0].drawer === 'own' && !peeled[1].asks && peeled[1].drawer === 'own' && peeled[1].open && !peeled[2].drawer && peeled[2].open === 'stack:demo-stack' && !peeled[3].open, JSON.stringify(peeled));
    check('and the focus goes back to what opened it', peeled[2].focus === 'own-deep' && peeled[3].focus === 'stack:demo-stack', JSON.stringify(peeled));
    await browser.key('ArrowDown', 40);
    const down = (await at()).focus;
    await browser.key('Enter', 13);
    await settle();
    check('the arrow keys go through the rows, and Enter opens one', down === 'container:demo-stack-web-1' || /demo-stack/.test(down), down);
    await browser.click('.tab[data-view="docker"]');
    check('the tab that is open already leads back to the full table', !(await at()).open);
    await browser.evalJs(`dMode = 'backup'; dView.open.clear(); renderDocker()`);

    // Backups: the rail shows the same tree
    await browser.evalJs(`switchView('backups'); bView.open.clear(); renderBackups()`);
    const groupByMouse = await zones(groupRow, [[groupRow + ' .tag.act']]);
    check('the whole name of a group folds it, and opens no backup', folds(groupByMouse), JSON.stringify(groupByMouse));
    await browser.press('#backupList .r.grp .c:nth-child(2)');
    await settle();
    const newest = await browser.evalJs(`({ right: sel.backups === groupOf('container:app-one')[0].filename, kids: document.querySelectorAll('#backupList .r.in').length, on: document.querySelector('#backupList .r.on').className })`);
    check('a group opens its latest backup, and stays closed', newest.right && !newest.kids && /grp/.test(newest.on), JSON.stringify(newest));
    await browser.press('#backupList .r.grp .fold-btn');
    await sleep(300);
    const older = await browser.evalJs(`[...document.querySelectorAll('#backupList .r.in')].map(r => r.innerText.replace(/\\s+/g, ' '))`);
    check('the arrow shows the older ones in the rail, with date and size', older.length === 2 && older.every(t => /\d.*(B|KiB|MiB)/.test(t)) && await browser.evalJs(`document.querySelector('#backupList .r.on').classList.contains('in')`), JSON.stringify(older));
    await settle();
    await browser.press('#backupList .r.in + .r.in .name-btn');
    await settle();
    check('an older one opens from there', await browser.evalJs(`sel.backups === groupOf('container:app-one')[1].filename && document.getElementById('pbHead').innerText.includes(sel.backups)`));
    const was = await browser.evalJs('sel.backups'), railFolds = [];
    for (const at of [[groupRow + ' .name-btn'], [groupRow, 3, 3]]) { await browser.press(...at); await settle(); railFolds.push(await tree(groupRow)); }
    check('in the rail the name of a group folds it, and the open backup stays', railFolds.every((x, i) => x.open === was && (x.kids > 0) === (i === 1)), JSON.stringify(railFolds));
    await browser.shot('backups-tree');
    await browser.evalJs(`document.getElementById('insRestore').focus()`);
    await browser.click('#insRestore');
    await waitFor('the restore above the archive', () => browser.evalJs(`drawer === 'restore' && rs.phase === 'config' && !!document.getElementById('rStart')`), 20000);
    await browser.shot('backups-restore');
    check('the archive is still there below the restore', await browser.evalJs(`!!ins && !!document.querySelector('#pbBody .ftree') && (() => { const ids = [...document.querySelectorAll('[id]')].map(e => e.id); return new Set(ids).size === ids.length; })()`));
    await browser.key('Escape', 27); await settle();
    check('Esc leads back to the archive', JSON.stringify(await at()).includes('"drawer":"","focus":"insRestore"'), JSON.stringify(await at()));
    await browser.evalJs(`closePane(); bView.open.clear(); renderBackups()`);

    // Offsite copies can be looked through from two places. The storage is made up.
    const away = await browser.evalJs(`(async () => {
      const real = api, was = state.offsite, evil = '<img src=x onerror=window.pwned=3>', out = {};
      const made = { set: true, place: 's3://made-up', copied: [], problem: '', error: '' };
      api = (path, ...more) => path === '/api/offsite' ? Promise.resolve({ offsite: made }) : path.startsWith('/api/offsite/') ? Promise.resolve({ ok: true, archives: [{ name: evil + '_1700000000.tar.gz', size: 5, epoch: 1700000000 }] }) : real(path, ...more);
      state.offsite = made; renderBackups(); renderOffsite();
      const b = document.getElementById('bOffsite');
      out.button = !b.hidden && !!b.offsetParent; b.focus(); b.click();
      await new Promise(r => setTimeout(r, 100));
      out.fromBackups = drawer === 'offsite' && !sel.backups;
      closeDrawer(); out.back = document.activeElement === b;
      switchView('settings'); openPane('settings', 'storage');
      document.getElementById('offShow').click();
      await new Promise(r => setTimeout(r, 100));
      out.fromSettings = drawer === 'offsite' && sel.settings === 'storage'; out.html = !document.querySelector('#dBody img') && document.getElementById('dBody').innerText.includes('<img');
      closeDrawer(); closePane();
      api = real; state.offsite = was; renderBackups(); renderOffsite();
      return out;
    })()`);
    check('Browse offsite opens from Backups and from Settings', away.button && away.fromBackups && away.back && away.fromSettings && away.html && !(await browser.evalJs(`window.pwned === 3`)), JSON.stringify(away));

    // Jobs: what is typed stays until it is saved or discarded
    const type = (id, text) => browser.evalJs(`(() => { const e = document.getElementById(${JSON.stringify(id)}); e.focus(); e.value = ${JSON.stringify(text)}; e.dispatchEvent(new Event(e.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true })); })()`);
    await browser.evalJs(`switchView('jobs')`);
    await browser.press('#schedules .r .name-btn');
    await settle();
    await type('schName', 'Nightly, but later');
    await browser.evalJs(`(async () => { await loadSchedules(); await loadContainers(); await loadSettings(); })()`);
    const kept1 = await browser.evalJs(`({ name: document.getElementById('schName').value, focus: document.activeElement.id, mark: document.querySelectorAll('#schedules .r.on .edited').length, dirty: !document.getElementById('schDirty').hidden })`);
    check('what was typed into a job survives a refresh, with the focus', kept1.name === 'Nightly, but later' && kept1.focus === 'schName' && kept1.mark === 1 && kept1.dirty, JSON.stringify(kept1));
    await browser.evalJs(`document.querySelector('#schTargets [data-act="own-deep"]').focus()`);
    await browser.press('#schTargets [data-act="own-deep"]');
    await settle();
    const over = await browser.evalJs(`({ drawer, name: document.getElementById('schName').value, back: document.getElementById('dBack').textContent })`);
    await type('d-ownLeave', 'cache/');
    await browser.click('#dFoot [data-act="own-save"]');
    await waitFor('the settings of the target are saved', () => browser.evalJs(`!drawer && state.own.some(s => (s.leave_out || []).includes('cache/'))`));
    await sleep(200);
    check('the settings of a target open above the job and leave it as it is', over.drawer === 'own' && over.name === 'Nightly, but later' && /Nightly, but later/.test(over.back) && await browser.evalJs(`document.getElementById('schName').value === 'Nightly, but later' && !document.getElementById('schDirty').hidden`), JSON.stringify(over));
    await browser.evalJs(`Promise.all(state.own.map(s => post('/api/container-settings', { target: s.target }))).then(loadContainers)`);
    await browser.click('.tab[data-view="docker"]');
    await browser.click('.tab[data-view="jobs"]');
    await browser.key('Escape', 27); await settle();
    const listed = await browser.evalJs(`({ open: sel.jobs, row: document.querySelector('#schedules .r').innerText })`);
    check('a job with changes is marked in the table too', !listed.open && /Unsaved/.test(listed.row), JSON.stringify(listed));
    await browser.press('#schedules .r .name-btn');
    await settle();
    const again1 = await browser.evalJs(`document.getElementById('schName').value`);
    await browser.click('#schDrop');
    check('it is still there when the job is opened again, and Discard takes it back', again1 === 'Nightly, but later' && await browser.evalJs(`document.getElementById('schName').value === 'Nightly' && !document.querySelector('#schedules .edited') && document.getElementById('schSave').disabled`), again1);
    await browser.evalJs(`closePane()`);

    // Settings: four groups, one button to save in each that has fields
    await browser.evalJs(`switchView('settings')`);
    const groups = await browser.evalJs(`[...document.querySelectorAll('#setRows .r')].map(r => r.querySelector('.name-btn').textContent)`);
    const bars = [];
    for (const g of ['storage', 'backups', 'security', 'system']) {
      await browser.press(`#setRows [data-group="${g}"] .name-btn`);
      await settle();
      bars.push(await browser.evalJs(`({ parts: [...document.querySelectorAll('#psBody h3')].filter(h => h.offsetParent).map(h => h.textContent).join(', '), save: !!document.getElementById('setSave').offsetParent })`));
      await browser.shot('settings-' + g);
    }
    check('Settings have four groups with everything in its place', groups.join('|') === 'Storage & offsite|Backups & alerts|Security & access|System & activity' && bars.map(b => b.parts).join('|') === 'Storage, Offsite, Config backup|Defaults, Notifications, Verification & restore tests|Password & access, Encryption|System, Recent jobs, Audit log', JSON.stringify({ groups, bars }));
    check('only groups with something to save have a button for it', bars.map(b => b.save).join() === 'true,true,false,false', JSON.stringify(bars));
    await browser.evalJs(`openPane('settings', 'backups')`);
    await type('notUrl', 'https://ntfy.invalid/draft');
    await type('setKeep', '9');
    await browser.evalJs(`(async () => { await loadSettings(); switchView('docker'); switchView('settings'); await loadSettings(); })()`);
    const draft = await browser.evalJs(`({ url: document.getElementById('notUrl').value, keep: document.getElementById('setKeep').value, row: document.querySelector('#setRows .r.on').innerText, save: !document.getElementById('setSave').disabled })`);
    check('what was typed into Settings survives other tabs and a refresh', draft.url === 'https://ntfy.invalid/draft' && draft.keep === '9' && /Unsaved/.test(draft.row) && draft.save, JSON.stringify(draft));
    await browser.evalJs(`(() => { const was = window.fetch; window.sent = []; window.fetch = (u, o = {}) => { if (o.method === 'POST') sent.push([String(u), o.body]); return was(u, o); }; window.fetchWas = was; })()`);
    await browser.click('#notTest');
    await waitFor('the test message was tried', () => browser.evalJs(`sent.some(x => x[0].endsWith('/test-notify')) && !document.getElementById('notTest').disabled`), 60000);
    const tested = await browser.evalJs(`({ sent, keep: document.getElementById('setKeep').value, dirty: !document.getElementById('setDirty').hidden })`);
    check('Send test saves the fields of the message first, and nothing else', tested.sent.map(x => x[0]).join() === '/api/settings,/api/settings/test-notify' && tested.sent[0][1] === '{"notify_url":"https://ntfy.invalid/draft"}' && tested.keep === '9' && tested.dirty, JSON.stringify(tested));
    await browser.press('#setSave');
    await waitFor('the settings are saved', () => browser.evalJs(`document.getElementById('setDirty').hidden && !document.getElementById('setSaved').hidden`));
    const stored = await browser.evalJs(`(async () => { const s = (await api('/api/settings')).settings; window.fetch = fetchWas; return { keep: s.default_keep_last, url: s.notify_url, last: sent.at(-1)[1] }; })()`);
    check('Save sends what was changed', stored.keep === 9 && stored.url === 'https://ntfy.invalid/draft' && stored.last === '{"default_keep_last":9}', JSON.stringify(stored));
    await type('setKeep', '12');
    await browser.click('#setDrop');
    check('Discard brings back what is saved', await browser.evalJs(`document.getElementById('setKeep').value === '9' && document.getElementById('setDirty').hidden`));
    await browser.evalJs(`post('/api/settings', { notify_url: '', default_keep_last: 7 }).then(loadSettings).then(() => closePane())`);

    // Five numbers of a retention by age next to the rail of a small desktop
    await browser.setViewport(900, 700, false);
    await browser.evalJs(`switchView('jobs'); editJob(state.schedules[0].id)`);
    await type('schKeepHow', 'ages');
    await settle();
    const ages = await browser.evalJs(`[...document.querySelectorAll('#schAges label')].map(l => { const r = document.createRange(); r.selectNodeContents(l.firstChild); return { name: l.firstChild.textContent, text: Math.ceil(r.getBoundingClientRect().width), room: l.clientWidth }; })`);
    check('the names of a retention by age fit above their numbers', ages.length === 5 && ages.every(a => a.room >= a.text + 4), JSON.stringify(ages));
    await browser.shot('small-desktop-ages');
    await browser.evalJs(`dropDraft(); closePane()`);
    await browser.setViewport(1280, 800, false);

    // Files that are back while DDD has not yet answered to the start of a whole restore
    const race = await browser.evalJs(`(() => {
      const item = state.backups[0], j = { id: 'job_race', kind: 'files_restore', target: item.target_name, status: 'done', result_json: '{"ok":true,"files":1,"restored_to":["/data"]}' };
      rs = { file: item.filename, item, phase: 'running', jobId: '', svcOff: new Set() };
      fr = { file: item.filename, item, pick: new Map(), jobId: 'job_race', unseen: '' };
      onJob(j);
      const out = { files: fr.unseen, waits: fr.jobId, whole: rs.phase };
      rs = fr = null; delete state.jobs.job_race; renderJobbar();
      return out;
    })()`);
    check('a file restore that ends while a whole one starts is not lost', race.files === 'done' && !race.waits && race.whole === 'running', JSON.stringify(race));

    // The same settings on one page: the same fields, so nothing that was typed is lost on the way
    await browser.evalJs(`switchView('settings'); openPane('settings', 'backups')`);
    await type('setKeep', '11');
    await browser.evalJs(`document.querySelector('#setView [data-show="all"]').focus()`);
    await browser.press('#setView [data-show="all"]');
    await settle();
    const page = () => browser.evalJs(`(() => { const ids = [...document.querySelectorAll('[id]')].map(e => e.id), box = document.getElementById('setAll'), foot = document.getElementById('psFoot').getBoundingClientRect(); return { shown: !!box.offsetParent, parts: [...document.querySelectorAll('#setAll h3')].filter(h => h.offsetParent).length, rows: !!document.getElementById('setRows').offsetParent, open: sel.settings, keep: document.getElementById('setKeep').value, dirty: !document.getElementById('setDirty').hidden, save: !document.getElementById('setSave').disabled, twice: ids.filter((x, i) => ids.indexOf(x) !== i), focus: document.activeElement.dataset.show, stored: localStorage.getItem('ddd-settings'), foot: foot.bottom <= innerHeight + 1 && foot.height > 30, kept: [...document.querySelectorAll('#v-settings .lh .sum')].length }; })()`);
    const one = await page();
    check('All shows every section of Settings on one page, without the list', one.shown && one.parts === 11 && !one.rows && !one.open && one.foot && !one.twice.length && !one.kept && one.stored === 'all', JSON.stringify(one));
    check('what was typed in a group is still there, and so is the focus', one.keep === '11' && one.dirty && one.save && one.focus === 'all', JSON.stringify(one));
    await browser.shot('settings-all');
    await type('careDrill', '30');
    await type('offCfg', '');
    await browser.evalJs(`loadSettings()`);
    await browser.press('#setView [data-show="groups"]');
    await settle();
    const split = await browser.evalJs(`({ rows: [...document.querySelectorAll('#setRows .r')].map(r => !!r.querySelector('.edited')).join(), all: !!document.getElementById('setAll').offsetParent, left: document.getElementById('setAll').children.length, stored: localStorage.getItem('ddd-settings'), drill: document.getElementById('careDrill').value, keep: document.getElementById('setKeep').value })`);
    check('back in groups, each one with changes is marked', split.rows === 'true,true,false,false' && !split.all && !split.left && split.stored === 'groups' && split.drill === '30' && split.keep === '11', JSON.stringify(split));
    await browser.press('#setView [data-show="all"]');
    await browser.evalJs(`window.sentAll = []; window.fetchWas = window.fetch; window.fetch = (u, o = {}) => { if (o.method === 'POST') sentAll.push([String(u), o.body]); return fetchWas(u, o); };`);
    await type('notUrl', 'https://ntfy.invalid/all');
    await browser.click('#notTest');
    await waitFor('the test message was tried again', () => browser.evalJs(`sentAll.some(x => x[0].endsWith('/test-notify')) && !document.getElementById('notTest').disabled`), 60000);
    await browser.press('#setSave');
    await waitFor('all settings are saved', () => browser.evalJs(`document.getElementById('setDirty').hidden`));
    const sentAll = await browser.evalJs(`(window.fetch = fetchWas, sentAll)`);
    check('Send test and the one Save work there, each with its own fields', sentAll.length === 3 && sentAll[0][1] === '{"notify_url":"https://ntfy.invalid/all"}' && sentAll[1][0].endsWith('/test-notify') && Object.keys(JSON.parse(sentAll[2][1])).sort().join() === 'default_keep_last,drill_every_days,offsite_config', JSON.stringify(sentAll));
    await type('setKeep', '12');
    await browser.click('#setDrop');
    check('Discard too', await browser.evalJs(`document.getElementById('setKeep').value === '11' && document.getElementById('setDirty').hidden`));
    // The button for it is there only when DDD holds the password itself, and for copies when there is a storage.
    for (const [open, kind] of [['openPassword()', 'password'], ['openOffsite()', 'offsite']]) {
      await browser.evalJs(`document.getElementById('setKeep').focus(); ${open}`);
      await settle();
      const up = await at();
      await browser.key('Escape', 27); await settle();
      const back = await at();
      await browser.key('Escape', 27);
      check(`the drawer (${kind}) opens above it, and Esc closes only that`, up.drawer === kind && !back.drawer && back.view === 'settings' && back.focus === 'setKeep' && (await page()).shown, JSON.stringify({ up, back }));
    }
    await browser.load('the page after a reload', () => browser.send('Page.reload'), () => browser.evalJs(`typeof setAll !== 'undefined' && document.getElementById('login').hidden && state.view === 'settings' && document.getElementById('setKeep').value === '11'`));
    const stays = await page();
    check('the choice is still there after a reload', stays.shown && stays.parts === 11 && !stays.dirty && !stays.twice.length, JSON.stringify(stays));
    const wholePage = async (mode, label) => {
      await browser.evalJs(`switchView('settings'); showSettings(true)`);
      await settle();
      const m = await browser.evalJs(`(() => { const s = narrow.matches ? document.getElementById('page') : document.getElementById('setAll'), b = document.getElementById('setAll'), v = document.getElementById('setView').getBoundingClientRect(); s.scrollTop = 1e6; const last = document.getElementById('audit').getBoundingClientRect(), f = document.getElementById('psFoot').getBoundingClientRect(), end = s.getBoundingClientRect(), out = { sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth, box: [b.scrollWidth, b.clientWidth], toggle: v.right <= innerWidth && v.height < 34, moved: s.scrollTop > 100, clear: last.bottom <= f.top + 1, foot: f.bottom <= end.bottom + (narrow.matches ? 1 : f.height + 2) }; s.scrollTop = 0; return out; })()`);
      check(`${mode}all settings fit and scroll to their end at ${label}`, m.sw <= m.cw && m.box[0] <= m.box[1] + 1 && m.toggle && m.moved && m.clear && m.foot, JSON.stringify(m));
      await browser.shot(`${mode ? 'blood-' : ''}${label.replace(' ', '-')}-settings-all`);
      await browser.evalJs(`showSettings(false)`);
    };
    await browser.evalJs(`post('/api/settings', { notify_url: '', default_keep_last: 7, drill_every_days: 0, offsite_config: true }).then(loadSettings).then(() => showSettings(false))`);

    // On a phone the pane covers the page, and Esc or its cross leads back to the same row
    await browser.setViewport(390, 844, true);
    await browser.evalJs(`switchView('docker')`);
    await browser.press('#dockerList .r[data-key="container:app-one"] .name-btn');
    await waitFor('the pane covers the page', () => browser.evalJs(`document.getElementById('p-docker').getBoundingClientRect().left === 0`));
    const cover = await browser.evalJs(`({ bar: document.querySelector('.bar').inert, list: document.querySelector('#v-docker .list').inert, top: document.elementFromPoint(195, 20).closest('#p-docker') !== null, in: document.getElementById('p-docker').contains(document.activeElement) })`);
    await browser.key('Escape', 27);
    await waitFor('the pane is gone', () => browser.evalJs(`getComputedStyle(document.getElementById('p-docker')).visibility === 'hidden'`));
    const freed = await browser.evalJs(`({ bar: document.querySelector('.bar').inert, list: document.querySelector('#v-docker .list').inert, focus: document.activeElement.closest('.r')?.dataset.key })`);
    check('on a phone a pane covers the page and gives it back', cover.bar && cover.list && cover.top && cover.in && !freed.bar && !freed.list && freed.focus === 'container:app-one', JSON.stringify({ cover, freed }));
    await browser.setViewport(1280, 800, false);
    await browser.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
    const calmed = await browser.evalJs(`(() => { openBackup('container', 'app-one'); const moving = document.getAnimations().filter(a => a.playState === 'running' && a.effect.getComputedTiming().duration > 20).length, there = document.getElementById('p-docker').getBoundingClientRect(); closePane(); return { moving, width: there.width }; })()`);
    check('nothing slides when less motion is asked for', !calmed.moving && calmed.width > 400, JSON.stringify(calmed));
    await browser.send('Emulation.setEmulatedMedia', { features: [] });

    // 7. Settings tooltips + Responsive Layout Guard across Desktop / Tablet / Phone
    await browser.click('button[data-act="tab"][data-view="settings"]');
    await browser.click('#setRows [data-group="security"] .name-btn');
    await waitFor('the encryption key', () => browser.evalJs(`/age1/.test(document.getElementById('encInfo').innerText)`));
    await waitFor('the pane is in its place', () => browser.evalJs(`getComputedStyle(document.getElementById('p-settings')).transform === 'none'`));
    await browser.hover('#encInfo .tip');
    const sysTip = await browser.evalJs(`(() => {
      const t = document.querySelector('.tip-pop'), r = t.getBoundingClientRect();
      return { visible: !t.hidden, text: t.textContent, inBounds: r.left >= 0 && r.right <= window.innerWidth };
    })()`);
    // Another list that scrolls leaves it alone, and the one it is in takes it away.
    const tipStays = await browser.evalJs(`(() => {
      const t = document.querySelector('.tip-pop'), from = id => { document.getElementById(id).dispatchEvent(new Event('scroll')); return !t.hidden; };
      return [from('setRows'), from('psBody')];
    })()`);
    check('a tooltip goes only when the place it points at moves', tipStays.join() === 'true,false', JSON.stringify(tipStays));
    const said = await browser.evalJs(`(() => {
      const kept = state.drills, b = state.backups.find(b => b.target_name === 'app-one'), text = 'This backup is encrypted. Set DDD_ENCRYPTION_KEY to open it. ' + 'And a long reason. '.repeat(12);
      state.drills = [{ kind: b.kind, target: b.target_name, archive_name: b.filename, ok: false, message: text, at_epoch: 1 }];
      openPane('settings', 'backups');
      renderDrills();
      const el = [...document.querySelectorAll('#drills td div')].find(d => d.textContent.includes('encrypted')), out = { all: !!el && el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight, wide: document.documentElement.scrollWidth > innerWidth };
      state.drills = kept;
      renderDrills();
      return out;
    })()`);
    check('why a restore test failed can be read in full', said.all && !said.wide, JSON.stringify(said));
    check('Settings ? tooltip renders inside viewport', sysTip.visible && sysTip.text.length > 10 && sysTip.inBounds, JSON.stringify(sysTip));

    // Each tab as a full table, and with something open in it
    const OPEN = { docker: `openBackup('stack', 'demo-stack')`, backups: `openInspect(state.backups.find(b => b.target_name === 'app-one').filename)`, jobs: `editJob(state.schedules[0].id)`, settings: `openPane('settings', 'backups')` };
    const overflow = `(() => {
      const all = x => [...document.querySelectorAll('#v-' + state.view + ' ' + x)], open = !!sel[state.view], list = all('.list')[0], rail = open && !narrow.matches;
      // The rows of a rail keep the width of the table and are cut off. What can be used in it has to be whole.
      const boxes = [...(rail ? [] : ['.list', '.rows']), ...(open ? ['.pane', '.p-head', '.p-body', '.p-foot'] : [])].flatMap(all), edge = list.getBoundingClientRect().right;
      const cut = rail ? all('.lh .search, .lh .tools > .btn, .r .name, .r > .q').filter(e => e.offsetParent && e.getBoundingClientRect().right > edge) : [];
      const tall = narrow.matches ? [] : all('.r').filter(r => r.offsetHeight > 76);
      return { sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth, over: boxes.filter(e => e.scrollWidth > e.clientWidth + 1).concat(rail && (list.scrollLeft || all('.rows')[0].scrollLeft) ? [list] : [], cut, tall).map(e => (e.id || e.className) + ' ' + e.scrollWidth + '>' + e.clientWidth + ' ' + e.offsetHeight) };
    })()`;
    const tight = async (what, view) => {
      for (const open of [false, true]) {
        await browser.evalJs(open ? OPEN[view] : `switchView(${JSON.stringify(view)}); closePane()`);
        await settle();
        const m = await browser.evalJs(overflow);
        check(`${what[0]}no horizontal overflow on ${view}${open ? ' with its pane' : ''} at ${what[1]}`, m.sw <= m.cw && !m.over.length, JSON.stringify(m));
        await browser.shot(`${what[2]}-${view}${open ? '-open' : ''}`);
      }
      await browser.evalJs(`closePane()`);
    };
    for (const [label, w, h, mob] of [['desktop', 1280, 800, false], ['small desktop', 900, 700, false], ['tablet', 820, 800, false], ['phone', 390, 844, true]]) {
      await browser.setViewport(w, h, mob);
      for (const view of ['docker', 'backups', 'jobs', 'settings']) await tight(['', `${label} (${w}x${h})`, label.replace(' ', '-')], view);
      await wholePage('', label);
      if (mob) {
        await browser.evalJs(`switchView('backups')`);
        await sleep(150);
        const bNames = await browser.evalJs(`[...document.querySelectorAll('#backupList .name-btn')].map(b => ({ t: b.textContent.trim(), w: Math.round(b.getBoundingClientRect().width), trunc: b.scrollWidth > b.clientWidth + 1 }))`);
        check('mobile Backups target names are readable (not squeezed below 80px)', bNames.length > 0 && bNames.every(x => !x.trunc || x.w >= 80), JSON.stringify(bNames));
        await browser.evalJs(`switchView('docker')`);
        await sleep(150);
        const dWidths = await browser.evalJs(`[...document.querySelectorAll('#dockerList .r .c-name')].map(e => Math.round(e.getBoundingClientRect().width))`);
        const phone = [];
        await browser.evalJs(`dView.open.clear(); renderDocker()`);
        for (const at of [[stackRow + ' .name-btn'], [stackRow + ' .two', 60]]) { await browser.press(...at); await sleep(60); phone.push(await tree(stackRow)); }
        await browser.press(stackRow + ' .acts .btn'); await settle();
        check('on a phone the name folds a stack, and its button opens it', folds(phone) && (await tree(stackRow)).open === 'stack:demo-stack', JSON.stringify(phone));
        await browser.evalJs(`closePane()`);
        await settle();
        check('mobile Docker container names have readable width (>= 140px)', dWidths.length > 0 && Math.min(...dWidths) >= 140, JSON.stringify(dWidths));
      }
    }

    // Where DDD keeps its things, and a list of backups that can be read again
    await browser.setViewport(1280, 800, false);
    await browser.evalJs(`switchView('settings'); openPane('settings', 'storage')`);
    const storage = await browser.evalJs(`document.getElementById('storage').innerText`);
    check('Settings show each storage folder with its free space', ['Data', 'Staging', 'Backups', '/backups', 'free'].every(t => storage.includes(t)), storage);
    check('No banner about older backups without any', await browser.evalJs(`document.getElementById('leftovers').hidden`));
    await browser.evalJs(`switchView('backups')`);
    await browser.evalJs(`(() => { const was = window.fetch; window.asked = []; window.fetch = (u, ...r) => { asked.push(String(u)); return was(u, ...r); }; })()`);
    await browser.click('#bRefresh');
    await waitFor('the list is read again', () => browser.evalJs(`asked.some(u => u.includes('/api/backups?refresh=1'))`), 10000);
    check('Refresh reads the backup folder again', true);

    // 8. Blood mode toggle: artifact strip, 4x8 synth pads, 2D gravity tray, Chaos Levels 1-4, responsive layout, clean return to Calm
    await browser.setViewport(1280, 800, false);
    await browser.evalJs(`closePane('settings'); switchView('docker')`);
    await browser.click('#bloodToggle');
    await sleep(200);
    const bloodOn = await browser.evalJs(`({
      attr: document.documentElement.dataset.blood,
      strip: !document.getElementById('bloodStrip').hidden,
      seq: !document.getElementById('bloodSeqTray').hidden,
      phys: !document.getElementById('bloodPhysDock').hidden,
      pads: document.querySelectorAll('#bloodSeqGrid .blood-seq-pad').length,
      bricks: blood.bricks.length,
      radioOn: blood.radioOn,
      playTxt: document.getElementById('bloodPlay').textContent,
      bumperSub: document.getElementById('bloodBumperSub').textContent,
      bumperSubHidden: document.getElementById('bloodBumperSub').hidden
    })`);
    check('Blood mode toggle activates theme, 3D oracle strip, 32 synth pads, gravity tray, music, and title-only bumper',
      bloodOn.attr === '1' && bloodOn.strip && bloodOn.seq && bloodOn.phys && bloodOn.pads === 32 && bloodOn.bricks >= 2
      && bloodOn.radioOn && bloodOn.playTxt.includes('STOP') && bloodOn.bumperSub === '' && bloodOn.bumperSubHidden,
      JSON.stringify(bloodOn));

    // Colours that say something stay apart, also on the row below the mouse
    const tones = `(() => { const s = getComputedStyle(document.querySelector('#dockerList .r')); return ['--ok', '--warn', '--err'].map(v => s.getPropertyValue(v).trim()).concat(s.backgroundColor); })()`;
    // The bar of a running job moves the rows away from the mouse when it comes or goes.
    await waitFor('no job runs', () => browser.evalJs(`!Object.values(state.jobs).some(jobActive)`), 30000);
    await sleep(400);
    await browser.hover('#dockerList .r .name');
    await sleep(400);
    const hovered = await browser.evalJs(tones);
    const plain = await browser.evalJs(`(() => { const s = getComputedStyle(document.documentElement); return ['--ok', '--warn', '--err'].map(v => s.getPropertyValue(v).trim()); })()`);
    check('Blood mode: ok, warning and error have colours of their own', new Set(plain).size === 3 && plain[0] !== '#dc1f3a', JSON.stringify(plain));
    check('Blood mode: they can be seen on the row below the mouse', hovered[3] === 'rgb(233, 255, 79)' && new Set(hovered.slice(0, 3)).size === 3 && !hovered.includes('#e9ff4f'), JSON.stringify(hovered));
    await browser.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
    check('Blood mode: the logo is red', await browser.evalJs(`getComputedStyle(document.querySelector('.brand .logo-block')).fill`) === 'rgb(220, 31, 58)');
    check('Blood mode: nothing flashes when less motion is asked for', await browser.evalJs(`getComputedStyle(document.querySelector('.brand .logo-block')).animationName`) === 'none');
    await browser.send('Emulation.setEmulatedMedia', { features: [] });
    // It is still on after a reload, and the lists are filled as always
    await browser.load('page after a reload', () => browser.send('Page.reload'), () => browser.evalJs(`typeof blood !== 'undefined' && document.querySelectorAll('#dockerList .r').length > 0`));
    const again = await browser.evalJs(`({ on: blood.on, strip: !document.getElementById('bloodStrip').hidden, bricks: blood.bricks.length, live: !!blood.raf })`);
    check('Blood mode is still on after a reload', again.on && again.strip && again.bricks > 0 && again.live, JSON.stringify(again));
    await browser.send('Page.bringToFront');
    let drawn = null;
    for (let i = 0; i < 40 && !(drawn && drawn.oracle && drawn.tray); i++) {
      await sleep(100);
      drawn = await browser.evalJs(`(() => { const ink = id => { const c = document.getElementById(id); return c.getContext('2d').getImageData(0, 0, c.width, c.height).data.some(v => v > 0); }; return { oracle: ink('bloodMonolith'), tray: ink('bloodPhysCv'), hidden: document.hidden, frames: blood.raf }; })()`);
    }
    check('Blood mode: the Oracle and the tray are drawn after a reload', drawn.oracle && drawn.tray, JSON.stringify(drawn));
    // Cycle DO NOT PRESS through Chaos Levels 1..4 and reset (5th press)
    const chaosSeq = [];
    for (let i = 0; i < 5; i++) {
      await browser.click('#bloodDnp');
      await sleep(100);
      chaosSeq.push(await browser.evalJs(`({ c: blood.chaos, crook: !!document.documentElement.dataset.bloodCrooked, weird: blood.weird, zine: !!document.documentElement.dataset.bloodZine })`));
    }
    check('DO NOT PRESS cycles crooked -> honest statuses -> avalanche -> xerox zine -> reset',
      chaosSeq[0].crook && chaosSeq[1].weird && chaosSeq[2].c === 3 && chaosSeq[3].zine && chaosSeq[4].c === 0 && !chaosSeq[4].zine && !chaosSeq[4].crook,
      JSON.stringify(chaosSeq));

    for (const [label, w, h, mob] of [['desktop', 1280, 800, false], ['phone', 390, 844, true]]) {
      await browser.setViewport(w, h, mob);
      for (const view of ['docker', 'backups', 'jobs', 'settings']) await tight(['Blood mode: ', label, 'blood-' + label], view);
      await wholePage('Blood mode: ', label);
    }
    // Crooked turns the page, but not what covers the screen of a phone.
    await browser.evalJs(`switchView('docker'); document.getElementById('bloodDnp').click(); openBackup('container', 'app-one')`);
    await settle();
    const crooked = await browser.evalJs(`(() => { const p = document.getElementById('p-docker').getBoundingClientRect(), f = document.getElementById('pdFoot').getBoundingClientRect(), b = document.getElementById('pdBody'); return { on: !!document.documentElement.dataset.bloodCrooked, box: [p.left, p.top, p.right, p.bottom].map(Math.round), foot: Math.round(f.bottom), scrolls: b.scrollHeight >= b.clientHeight && getComputedStyle(b).overflowY }; })()`);
    check('Blood mode: crooked leaves a pane on a phone straight and whole', crooked.on && crooked.box.join() === '0,0,390,844' && crooked.foot <= 844 && crooked.scrolls === 'auto', JSON.stringify(crooked));
    await browser.evalJs(`closePane(); for (let i = 0; i < 4; i++) document.getElementById('bloodDnp').click();`);
    await browser.setViewport(1280, 800, false);
    await browser.evalJs(OPEN.docker);
    await settle();
    const bloodRail = await browser.evalJs(`(() => { const l = document.getElementById('dockerList'), g = document.getElementById('bloodPhysDock').getBoundingClientRect(), pads = document.getElementById('bloodSeqTray').getBoundingClientRect(), p = document.getElementById('p-docker').getBoundingClientRect(); return { strip: document.getElementById('bloodStrip').getBoundingClientRect().height > 20, rail: l.getBoundingClientRect().height, pane: p.height, clear: p.top >= pads.bottom - 1 && p.bottom <= g.top + 1 }; })()`);
    check('Blood mode: the strip, the pads and the tray leave room for the rail and the pane', bloodRail.strip && bloodRail.rail > 120 && bloodRail.pane > 200 && bloodRail.clear, JSON.stringify(bloodRail));
    await browser.evalJs(`closePane()`);
    await browser.click('#bloodToggle');
    await sleep(150);
    const bloodOff = await browser.evalJs(`({ attr: document.documentElement.dataset.blood || '', stripHidden: document.getElementById('bloodStrip').hidden, physHidden: document.getElementById('bloodPhysDock').hidden, radioOn: blood.radioOn })`);
    check('toggling Blood mode off cleanly restores Calm Utility UI', !bloodOff.attr && bloodOff.stripHidden && bloodOff.physHidden && !bloodOff.radioOn, JSON.stringify(bloodOff));

    await browser.setViewport(1280, 800, false);

    // Upload: how far it is, what is wrong with the file, and what to do with it
    const sending = await browser.evalJs(`(async () => {
      const real = XMLHttpRequest, seen = { aborted: 0 }, win = document.getElementById('upWin'), label = document.getElementById('uploadLabel');
      let x;
      window.XMLHttpRequest = class { constructor() { x = this; this.upload = {}; } open() {} send() {} abort() { seen.aborted++; } };
      window.pick = (name, data) => { const d = new DataTransfer(); d.items.add(new File([data], name)); const i = document.getElementById('uploadInput'); i.files = d.files; i.dispatchEvent(new Event('change', { bubbles: true })); };
      pick('big_1700000100.tar.gz', 'x');
      up.at -= 10000;
      x.upload.onprogress({ loaded: 400 * 1048576, total: 1000 * 1048576, lengthComputable: true });
      seen.bar = document.getElementById('upBar').style.width; seen.text = document.getElementById('upBody').innerText;
      document.querySelector('[data-act="up-close"]').click();
      seen.hidden = win.hidden; seen.label = label.textContent; seen.usable = !document.getElementById('app').inert;
      document.getElementById('uploadBtn').click();
      seen.again = !win.hidden;
      document.querySelector('[data-act="up-stop"]').click();
      seen.gone = win.hidden && up === null; seen.after = label.textContent;
      window.XMLHttpRequest = real;
      return seen;
    })()`);
    check('the upload window shows how far it is', sending.bar === '40%' && /400\.0 MiB of 1000\.0 MiB/.test(sending.text) && /40%/.test(sending.text) && /left/.test(sending.text), JSON.stringify(sending));
    check('it can be hidden, shown again and cancelled', sending.hidden && sending.usable && sending.label === 'Uploading 40%' && sending.again && sending.aborted === 1 && sending.gone && sending.after === 'Upload', JSON.stringify(sending));
    const upReady = () => waitFor('the upload is checked', () => browser.evalJs(`!!up && up.phase === 'ready'`), 20000);
    const upText = () => browser.evalJs(`document.getElementById('upWin').innerText`);
    await browser.evalJs(`(async () => { const f = state.backups.find(b => b.target_name === 'app-one').filename; window.blob1 = await (await fetch('/api/backups/' + encodeURIComponent(f) + '/download')).blob(); pick('app-one_1700000100.tar.gz.age', blob1); })()`);
    await upReady();
    const good = await upText();
    check('an uploaded backup is checked, and can be restored, looked into or kept', /app-one is uploaded/.test(good) && /intact/.test(good) && /Just keep it/.test(good) && /Look inside/.test(good) && /Restore/.test(good), good);
    await browser.click('[data-act="up-restore"]');
    check('Restore leads to the restore of that backup', await browser.evalJs(`drawer === 'restore' && rs.file === 'app-one_1700000100.tar.gz.age' && sel.backups === rs.file && document.getElementById('upWin').hidden && !document.getElementById('drawer').inert`));
    await browser.evalJs(`closeDrawer()`);
    await browser.evalJs(`pick('app-one_1700000100.tar.gz.age', blob1)`);
    const twice = await upText();
    check('a backup that is here already is not sent again', /already here/.test(twice) && await browser.evalJs(`!up.xhr`), twice);
    const clash = await browser.evalJs(`(async () => {
      const keep = up, d = new DataTransfer(), i = document.getElementById('uploadInput');
      for (const n of ['app-one_1700000100.tar.gz.age', 'other_1700000100.tar.gz']) d.items.add(new File(['x'], n));
      i.files = d.files; i.dispatchEvent(new Event('change', { bubbles: true }));
      const said = document.getElementById('upWin').innerText;
      up = keep; showUpload();
      return said;
    })()`);
    check('another file under the name of a backup that is here is not passed over in silence', /Upload failed/.test(clash) && /app-one_1700000100\.tar\.gz\.age is already here/.test(clash), clash);
    await browser.click('[data-act="up-look"]');
    check('Look inside opens the files', await browser.evalJs(`!drawer && state.view === 'backups' && sel.backups === 'app-one_1700000100.tar.gz.age' && ins.file === sel.backups`));
    await browser.evalJs(`closePane(); pick('junk_1700000100.tar.gz', 'this is no archive')`);
    await upReady();
    const junk = await upText();
    check('a file that is no backup is called that at once', /can’t be restored/.test(junk) && /Delete it/.test(junk) && !/Look inside/.test(junk), junk);
    const lost = await browser.evalJs(`(() => { up.item = { ...up.item, kind: 'container', base: 'junk_1600000000.tar.gz' }; up.scan = { ok: false, error: 'x' }; renderUpload(); return document.getElementById('upWin').innerText; })()`);
    check('without its full backup a small one asks for that', /junk_1600000000/.test(lost) && /Upload full backup/.test(lost), lost);
    const word = await browser.evalJs(`(() => { const f = 'junk_1700000100.tar.gz', b = state.backups.find(x => x.filename === f), was = state.verified[f]; delete state.notArchive[f]; state.verified[f] = false; const plain = integrity(f); b.base = 'junk_1600000000.tar.gz'; const gone = integrity(f); b.base = ''; state.verified[f] = was; return { plain, gone }; })()`);
    check('and the list does not call it damaged', /Damaged/.test(word.plain) && /Full backup missing/.test(word.gone) && !/Damaged/.test(word.gone), JSON.stringify(word));
    await browser.click('[data-act="up-close"]');
    await browser.evalJs(`(async () => { for (const f of ['junk_1700000100.tar.gz', 'app-one_1700000100.tar.gz.age']) await api('/api/backups/' + f, { method: 'DELETE' }); await loadBackups(); })()`);

    // Incremental backups: what belongs together travels together, and the day that was meant is the one that is offered
    const ddd = (...args) => dind('exec', 'ddd', '/ddd', ...args);
    for (const word of ['monday', 'tuesday']) {
      dind('exec', 'app-one', 'sh', '-c', `echo ${word} > /data/day.txt`);
      ddd('backup', 'app-one', '--changes');
      await sleep(1100);
    }
    await browser.evalJs(`(async () => { await loadBackups(); switchView('backups'); bView.open.add('container:app-one'); renderBackups(); })()`);
    const kin = await browser.evalJs(`(() => { const s = state.backups.filter(b => b.target_name === 'app-one' && b.base); return { small: s.map(b => b.filename), full: s[0].base, meta: [...document.querySelectorAll('#backupList .r.in')].find(r => r.innerHTML.includes(s[0].filename)).textContent }; })()`);
    const [tue, mon] = kin.small;
    check('an incremental backup says which full one it needs', kin.small.length === 2 && /Incremental/.test(kin.meta) && /needs /.test(kin.meta), JSON.stringify(kin));
    const packed = await browser.evalJs(`(async () => {
      const seen = {}, box = f => [...document.querySelectorAll('[data-pack]')].find(e => e.dataset.pack === f), go = document.getElementById('packGo');
      const on = () => [...document.querySelectorAll('[data-pack]')].filter(e => e.checked).map(e => e.dataset.pack);
      openPack(${JSON.stringify(kin.full)}); seen.full = on(); seen.fullUrl = packUrl(); closePack();
      document.querySelector('[data-act="pack"][data-file="${mon}"]').click();
      seen.open = !document.getElementById('packWin').hidden && document.getElementById('app').inert;
      seen.mon = on(); seen.monUrl = packUrl(); seen.locked = box(${JSON.stringify(kin.full)}).disabled;
      document.getElementById('packAll').click();
      seen.all = on(); seen.allUrl = packUrl(); seen.text = document.getElementById('packWin').innerText;
      window.monBlob = await (await fetch(seen.monUrl)).blob();
      const r = await fetch(seen.allUrl); window.allBlob = await r.blob();
      seen.name = r.headers.get('content-disposition'); seen.size = allBlob.size; seen.monSize = monBlob.size;
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
      seen.closed = document.getElementById('packWin').hidden && !document.getElementById('app').inert;
      for (const f of ${JSON.stringify([kin.full, mon, tue])}) window['b' + f] = await (await fetch('/api/backups/' + encodeURIComponent(f) + '/download')).blob();
      return seen;
    })()`);
    check('a full backup can be downloaded by itself', packed.full.length === 1 && !packed.fullUrl.includes('include'), JSON.stringify(packed));
    check('an incremental one always comes with its full one', packed.open && packed.locked && packed.mon.join() === [kin.full, mon].join() && packed.monSize > 0 && packed.monSize < packed.size, JSON.stringify(packed));
    check('or with all that build on it', packed.all.length === 3 && /3 backups in one file/.test(packed.text) && /backups_app-one_\d{4}-\d\d-\d\d\.tar/.test(packed.name) && packed.closed, JSON.stringify(packed));

    const clearKin = () => browser.evalJs(`(async () => { closeUpload(); await api('/api/backups/' + encodeURIComponent(${JSON.stringify(kin.full)}) + '?dependents=1', { method: 'DELETE' }); await loadBackups(); })()`);
    const upState = () => browser.evalJs(`({ title: document.getElementById('upTitle').textContent, text: document.getElementById('upWin').innerText, name: up.name, days: [...document.querySelectorAll('#upDay option')].map(o => o.value), chosen: document.getElementById('upDay')?.value || '' })`);
    const pickAll = list => browser.evalJs(`(() => { const d = new DataTransfer(); for (const [name, key] of ${JSON.stringify(list)}) d.items.add(new File([window[key]], name)); const i = document.getElementById('uploadInput'); i.files = d.files; i.dispatchEvent(new Event('change', { bubbles: true })); })()`);
    await clearKin();
    await pickAll([['backups_app-one_2026-12-28 (1).tar', 'allBlob']]);
    await upReady();
    const three = await upState();
    check('the file is taken apart, and the newest backup in it is suggested', three.days.join() === [tue, mon, kin.full].join() && three.chosen === tue && /Which backup/.test(three.title) && /full backup is intact/.test(three.text), JSON.stringify(three));
    const whole = () => browser.evalJs(`({ said: document.getElementById('upSet').innerText, ok: ${JSON.stringify([kin.full, mon, tue])}.map(f => state.verified[f]) })`);
    const checked = await waitFor('all of them are checked', async () => { const w = await whole(); return /full backup and its 2 incremental ones are verified/.test(w.said) && w; }, 20000);
    check('all backups in the file are checked, not only the chosen one', checked.ok.every(v => v === true), JSON.stringify(checked));
    const says = await browser.evalJs(`(() => {
      const f = ${JSON.stringify([kin.full, mon, tue])}, keep = { ...state.verified }, set = more => ({ names: f, done: new Set([f[2]]), ...more }), line = s => { const d = document.createElement('div'); d.innerHTML = setLine(s, f[2]); return d.innerText.trim(); };
      const seen = { earlier: line(set({ over: true })) };
      state.verified[f[1]] = false; seen.bad = line(set({ over: true })); seen.day = fullTime(state.backups.find(b => b.filename === f[1]).modified_epoch);
      delete state.verified[f[0]]; delete state.verified[f[1]]; seen.busy = line(set());
      state.verified = keep; seen.gone = damagedOf(['gone_1.tar.gz']).length;
      return seen;
    })()`);
    check('how the others are is said in plain words, with the day', says.busy === 'Checking 2 others that belong to it… You can restore this one now.' && says.bad === `Another backup is damaged: ${says.day}. You can still restore this one.` && says.earlier === 'The 2 others that belong to it passed an earlier check' && says.gone === 0, JSON.stringify(says));
    await browser.evalJs(`(() => { const d = document.getElementById('upDay'); d.value = ${JSON.stringify(mon)}; d.dispatchEvent(new Event('change', { bubbles: true })); })()`);
    await upReady();
    await browser.click('[data-act="up-restore"]');
    check('an older one can be chosen, and Restore is about that one', await browser.evalJs(`drawer === 'restore' && rs.file === ${JSON.stringify(mon)}`));
    await browser.evalJs(`closeDrawer()`);

    await clearKin();
    await pickAll([[mon, 'b' + mon]]);
    await upReady();
    const alone = await upState();
    check('an incremental backup without its full one asks for it by name', alone.text.includes(kin.full) && /Upload full backup/.test(alone.text) && !alone.days.length, JSON.stringify(alone));
    await pickAll([[tue, 'b' + tue]]);
    await upReady();
    const wrong = await upState();
    check('another file is not taken for it', wrong.name === mon && wrong.text.includes(`${tue} is not the full backup it needs`), JSON.stringify(wrong));
    await pickAll([[kin.full.replace('.tar', ' (1).tar'), 'b' + kin.full]]);
    await upReady();
    const back = await upState();
    check('then the window is about the incremental one again, not the full one', back.name === mon && back.chosen === mon && /app-one can be restored now/.test(back.title), JSON.stringify(back));
    await browser.click('[data-act="up-restore"]');
    check('and Restore restores that day', await browser.evalJs(`drawer === 'restore' && rs.file === ${JSON.stringify(mon)}`));
    await browser.evalJs(`closeDrawer()`);

    await clearKin();
    await pickAll([[tue, 'b' + tue], [mon, 'b' + mon], [kin.full, 'b' + kin.full]]);
    await upReady();
    const loose = await upState();
    check('single files can be uploaded together', loose.days.length === 3 && loose.chosen === tue, JSON.stringify(loose));
    await browser.evalJs(`closeUpload()`);

    // The same file, copied into the backup folder
    const setName = ddd('download', mon, '--all', '--to', '/backups').split('/').pop();
    await clearKin();
    const notice = await browser.evalJs(`document.getElementById('setList').innerText`);
    check('such a file in the backup folder is noticed', notice.includes(setName) && /3 backups/.test(notice) && /Unpack/.test(notice), notice);
    await browser.evalJs(`openInspect(state.backups[0].filename)`);
    await settle();
    const short = await browser.evalJs(`({ line: document.getElementById('backupLine').innerText.trim(), full: document.getElementById('setList').offsetParent !== null })`);
    await browser.press('#backupLine');
    check('beside the rail it is one line, which leads back to it', /1 file with several backups/.test(short.line) && !short.full && await browser.evalJs(`!sel.backups && document.getElementById('setList').offsetParent !== null`), JSON.stringify(short));
    await browser.click('[data-act="unpack"]');
    await waitFor('the file is unpacked', () => browser.evalJs(`!!up && up.phase === 'ready' && !state.sets.length`), 20000);
    const unpacked = await upState();
    check('it can be unpacked there, and is gone then', unpacked.days.length === 3 && unpacked.chosen === tue, JSON.stringify(unpacked));
    await waitFor('the unpacked ones are checked', async () => /full backup and its 2 incremental ones are verified/.test((await whole()).said), 20000);
    await browser.evalJs(`closeUpload()`);
    // Deleted and brought back, a file is another one: what was known about the old one does not count.
    const list = '/var/lib/docker/volumes/ddd_backups/_data';
    sh('docker', ['exec', HOST_NAME, 'touch', `${list}/${kin.full}`]);
    await browser.evalJs(`loadBackups()`);
    const stale = await browser.evalJs(`${JSON.stringify([kin.full, mon, tue])}.map(f => state.verified[f] ?? null)`);
    await browser.evalJs(`openInspect(${JSON.stringify(mon)})`);
    await waitFor('the button to verify', () => browser.evalJs(`!!document.getElementById('insVerify')`));
    await browser.click('#insVerify');
    const set = await waitFor('the set is verified', () => browser.evalJs(`/full backup and its 2 incremental ones are verified/.test(document.getElementById('insSet')?.innerText || '') && ${JSON.stringify([kin.full, mon, tue])}.map(f => state.verified[f])`), 20000);
    check('Verify covers everything that belongs together', stale.every(v => v === null) && set.every(v => v === true), JSON.stringify({ stale, set }));
    await browser.evalJs(`closePane()`);
    // Nobody asks this time, and the time of the last check is a minute old.
    sh('docker', ['exec', HOST_NAME, 'touch', `${list}/${kin.full}`]);
    const cared = await waitFor('the regular check', async () => { await browser.evalJs(`loadBackups()`); const v = await browser.evalJs(`state.verified[${JSON.stringify(kin.full)}] ?? null`); return v; }, 120000);
    check('a file that was replaced is checked again soon by itself', cared === true, String(cared));
    const readme = await waitFor('the README', () => { try { return sh('docker', ['exec', HOST_NAME, 'cat', '/var/lib/docker/volumes/ddd_backups/_data/README.txt']); } catch { return ''; } }, 60000);
    check('a README in the backup folder says what belongs together', readme.includes(mon) && readme.includes(`needs ${kin.full}`) && !/demo-stack/.test(readme), readme);

    const wide = [];
    for (const w of [390, 375, 360, 320]) {
      await browser.setViewport(w, 720, true);
      wide.push(await browser.evalJs(`(() => { const r = document.getElementById('signOut').getBoundingClientRect(), t = [...document.querySelectorAll('.tab')].pop().getBoundingClientRect(), b = document.getElementById('bloodToggle').getBoundingClientRect(); return { w: ${w}, right: Math.round(r.right), over: document.querySelector('.bar').scrollWidth - innerWidth, gap: Math.round(b.left - t.right) }; })()`));
    }
    await browser.send('Emulation.setTouchEmulationEnabled', { enabled: true });
    const fields = `[...document.querySelectorAll('input, select, textarea')].filter(e => !/checkbox|radio|file/.test(e.type)).map(e => [e.id, parseFloat(getComputedStyle(e).fontSize)])`;
    const touch = await browser.evalJs(`({ coarse: matchMedia('(pointer: coarse)').matches, all: ${fields}.length, small: ${fields}.filter(x => x[1] < 16) })`);
    check('no field makes an iPhone zoom in', touch.coarse && touch.all > 20 && !touch.small.length, JSON.stringify(touch));
    await browser.setViewport(390, 738, true);
    const snap = `(async () => {
      const out = [], wait = ms => new Promise(r => setTimeout(r, ms));
      for (const [view, form] of [['settings', null], ['jobs', 'schForm']]) {
        switchView(view);
        if (form) { editJob('new'); document.querySelectorAll('#schForm details').forEach(d => d.open = true); } else openPane('settings', 'backups');
        await wait(500);
        const box = document.querySelector('#v-' + view + ' .p-body');
        for (const e of box.querySelectorAll('input.input, textarea')) {
          if (!e.offsetParent) continue;
          document.activeElement.blur();
          box.scrollTop = 0;
          e.focus({ preventScroll: true });
          await wait(30);
          const r = e.getBoundingClientRect();
          out.push([e.id, Math.round(r.top), Math.round(r.bottom)]);
        }
      }
      document.activeElement.blur();
      await wait(600);
      return { out, typing: document.documentElement.classList.contains('typing') };
    })()`;
    const up = await browser.evalJs(snap);
    check('a field moves above the keyboard of a phone, also the last one', up.out.length > 5 && up.out.every(x => x[1] >= 70 && x[2] < 370) && !up.typing, JSON.stringify(up));
    await browser.send('Emulation.setTouchEmulationEnabled', { enabled: false });
    const still = await browser.evalJs(snap);
    check('and stays where it is with a mouse', still.out.some(x => x[2] > 738), JSON.stringify(still));
    await browser.evalJs(`dropDraft(); closePane('settings')`);
    check('on a phone everything in the header is in reach', wide.every(x => x.right <= x.w && x.over <= 0 && x.gap >= 4), JSON.stringify(wide));
    await browser.setViewport(1280, 800, false);

    const link = await browser.evalJs(`(() => { const a = document.querySelector('.brand a'); return { to: a.href, text: a.textContent, expected: 'v' + (state.health.version || ''), tab: a.target, rel: a.rel, asked: performance.getEntriesByType('resource').map(r => r.name).filter(n => !n.startsWith(location.origin) && /^http/.test(n)) }; })()`);
    check('the version leads to the releases, and the page itself asks no other server', link.to === 'https://github.com/Sublegend/DDD/releases' && link.expected.length > 1 && link.text === link.expected && link.tab === '_blank' && /noreferrer/.test(link.rel) && !link.asked.length, JSON.stringify(link));

    const sums = await browser.evalJs(`(() => { renderDocker(); renderBackups(); return ['dockerSum', 'backupSum'].map(i => { const e = document.getElementById(i); return { text: e.textContent, bold: [...e.querySelectorAll('b')].map(b => b.textContent) }; }); })()`);
    check('the lines below the headings look alike, and each is about its own page', /^\d+ running/.test(sums[0].text) && !/backup|Docker/.test(sums[0].text) && /^\d+ backups/.test(sums[1].text) && sums[0].bold.length >= 1 && sums[1].bold.length === 2 && sums.every(s => s.bold.every(b => /^[\d.,]+$/.test(b))), JSON.stringify(sums));

    // Delete a whole group: not while a search hides some of it, not after Cancel, and then really
    // No job may add one to it meanwhile.
    await browser.evalJs(`(async () => { for (const s of (await api('/api/schedules')).schedules) await api('/api/schedules/' + encodeURIComponent(s.id), { method: 'DELETE' }); })()`);
    await waitFor('no job runs', () => browser.evalJs(`api('/api/jobs').then(r => !r.jobs.some(jobActive))`), 30000);
    await browser.evalJs(`(async () => { await loadSchedules(); await loadBackups(); switchView('backups'); closePane(); bView.open.add('container:app-one'); renderBackups(); })()`);
    await settle(); // the table takes its place again
    const wipe = 'button[data-act="delete-all"][data-key="container:app-one"]';
    const before = await browser.evalJs(`(() => {
      const mine = groupOf('container:app-one'), s = document.getElementById('bSearch'), has = () => !!document.querySelector('${wipe}');
      const out = { n: mine.length, all: has() };
      s.value = mine[0].filename; renderBackups(); out.searched = has();
      s.value = ''; renderBackups();
      return out;
    })()`);
    check('a whole group can be deleted only while all of it is shown', before.n >= 2 && before.all && !before.searched, JSON.stringify(before));
    const line = await browser.evalJs(`(() => {
      const mid = e => { const r = e.getBoundingClientRect(); return r.left + r.width / 2; }, all = document.querySelector('${wipe}'), row = document.querySelector('#backupList .r.in');
      return [mid(all.firstElementChild) - mid(row.querySelector('[data-act="delete"]')), mid(all.lastElementChild) - mid(row.querySelector('[data-act="restore"]'))];
    })()`);
    check('Delete all is in line with the buttons below it', line.every(d => Math.abs(d) < 1), JSON.stringify(line));
    await browser.click(wipe);
    const wiped = await browser.evalJs(`({ title: document.getElementById('dlgTitle').textContent, text: document.getElementById('dlgText').textContent, yes: document.getElementById('dlgYes').textContent, open: !!document.querySelector('#backupList .r.in') })`);
    await browser.click('#dlgNo');
    await sleep(200);
    const kept = await browser.evalJs(`api('/api/backups').then(r => r.archives.filter(a => a.target_name === 'app-one').length)`);
    check('it asks first, and Cancel keeps every backup', wiped.title === `Delete all ${before.n} backups of app-one?` && wiped.yes === `Delete all ${before.n}` && wiped.open && kept === before.n, JSON.stringify({ wiped, kept }));
    const others = await browser.evalJs(`state.backups.length`) - before.n;
    await browser.click(wipe);
    await browser.click('#dlgYes');
    await waitFor('the group is gone', () => browser.evalJs(`!groupOf('container:app-one').length`));
    const left = await browser.evalJs(`api('/api/backups').then(r => ({ mine: r.archives.filter(a => a.target_name === 'app-one').length, all: r.archives.length }))`);
    check('Delete all removes this group and nothing else', left.mine === 0 && left.all === others && others > 0, JSON.stringify({ left, others }));

    // What is still open after setting DDD up, for the command line and agents
    await browser.evalJs(`post('/api/settings', { notify_url: '' }).then(() => post('/api/schedules', { id: 'only-one', target_kind: 'container', target_name: 'app-one', schedule: '0 3 1 1 *' }))`);
    const checkupSays = dind('exec', 'ddd', '/ddd', 'checkup');
    check('ddd checkup lists what is still to set up', /Nobody gets a message when a backup fails/.test(checkupSays) && /ddd alerts set/.test(checkupSays), checkupSays);
    check('and names what no job covers, but not DDD itself or what one covers', /No backup job covers/.test(checkupSays) && !/container:(ddd|app-one)\b/.test(checkupSays), checkupSays);

    // A backup that runs locks its own pane and nothing else, also after Hide.
    // A command before the backup holds it for as long as this needs.
    await browser.evalJs(`closePane('backups'); switchView('docker')`);
    await browser.evalJs(`post('/api/container-settings', { target: 'container:app-one', pre_exec: 'until [ -e /tmp/go ]; do sleep 0.2; done', exec_timeout_s: 300 }).then(r => { if (!r.ok) throw new Error(r.error); return loadContainers(); })`);
    await waitFor('backup button of app-one', () => browser.evalJs(`!!document.querySelector('button[data-act="backup"][data-name="app-one"]')`));
    await browser.click('button[data-act="backup"][data-name="app-one"]');
    await browser.click('button[data-act="start-backup"]');
    await waitFor('the held backup', () => browser.evalJs(`bk?.phase === 'running' && !!bk.jobId && state.jobs[bk.jobId]?.status === 'running'`));
    const bodyLocked = () => browser.evalJs(`document.getElementById('pdBody').inert`);
    const barSays = () => browser.evalJs(`!document.getElementById('jobbar').hidden && /app-one/.test(document.getElementById('jobbar').innerText)`);
    check('the options of a running backup are locked', await bodyLocked());
    check('while its progress is on the screen, the line at the top does not repeat it', !await barSays());
    const seenAt = {};
    await browser.click('#dm-own');
    seenAt.mode = [await barSays(), await bodyLocked()];
    await browser.click('#dm-backup');
    seenAt.back = [await barSays(), await bodyLocked()];
    await browser.evalJs(`openDocker('stack:demo-stack')`);
    seenAt.row = [await barSays(), await bodyLocked()];
    await browser.evalJs(`openDocker('container:app-one')`);
    seenAt.again = [await barSays(), await bodyLocked()];
    for (const v of ['backups', 'jobs', 'settings']) { await browser.click(`.tab[data-view="${v}"]`); seenAt[v] = [await barSays()]; }
    await browser.click('.tab[data-view="docker"]');
    seenAt.tab = [await barSays(), await bodyLocked()];
    await browser.click('#pdFoot button[data-act="close-pane"]');
    seenAt.hidden = [await barSays()];
    const expected = { mode: [true, false], back: [false, true], row: [true, false], again: [false, true], backups: [true], jobs: [true], settings: [true], tab: [false, true], hidden: [true] };
    check('everywhere else it is at the top, and what is open there can be used', JSON.stringify(seenAt) === JSON.stringify(expected), JSON.stringify(seenAt));
    const usable = async when => {
      await browser.evalJs(`openOwn('container:app-one')`);
      await settle(); // the pane slides in
      const box = '#pdBody input[data-own]', ticked = () => browser.evalJs(`document.querySelector('${box}').checked`);
      const was = await ticked();
      await browser.press(box);
      const own = { inert: await bodyLocked(), toggled: await ticked() !== was };
      check(`Backup settings can be used ${when}`, !own.inert && own.toggled, JSON.stringify(own));
      await browser.click('#pdFoot [data-act="own-drop"]');
      await browser.evalJs(`closePane(); openInspect(state.backups[0].filename)`);
      const file = '#pbBody .ftree input[data-pick]';
      await waitFor('the files of the backup', () => browser.evalJs(`!!document.querySelector('${file}')`), 20000);
      await settle();
      await browser.press(file);
      const files = { inert: await browser.evalJs(`document.getElementById('pbBody').inert`), picked: await browser.evalJs(`ins.pick.size`) };
      check(`files can be picked from a backup ${when}`, !files.inert && files.picked === 1, JSON.stringify(files));
      await browser.evalJs(`ins.pick.clear(); closePane(); switchView('docker')`);
    };
    await usable('while a hidden backup runs');
    check('that backup was still running', await browser.evalJs(`(j => j?.status === 'running')(backingUp('container:app-one'))`));
    await browser.evalJs(`openBackup('container', 'app-one')`);
    check('whoever opens the container again sees the backup that runs, locked', await bodyLocked() && !await barSays() && await browser.evalJs(`!!document.querySelector('#pdFoot .track')`));
    await browser.shot('docker-running');
    await browser.click('#pdFoot button[data-act="close-pane"]');
    dind('exec', 'app-one', 'touch', '/tmp/go');
    await waitFor('the hidden backup is done', () => browser.evalJs(`!bks.has('container:app-one') && state.backups.some(b => b.target_name === 'app-one')`), 30000);
    await usable('after the hidden backup is done');

    // 9. Nobody has chosen a password yet: the first visit asks for one, and Settings changes it
    await env.restartDdd('');
    dind('exec', 'ddd', '/ddd', 'password', 'reset');
    const form = () => browser.evalJs(`(() => { const on = id => document.getElementById(id).offsetParent !== null; return { up: !document.getElementById('login').hidden, pw: on('loginPassword'), again: on('loginAgain'), not: on('loginNot'), go: document.getElementById('loginGo').textContent, err: on('loginErr') ? document.getElementById('loginErr').textContent : '' }; })()`);
    const fill = (pw, again) => browser.evalJs(`document.getElementById('loginPassword').value = ${JSON.stringify(pw)}; document.getElementById('loginAgain').value = ${JSON.stringify(again)}; document.getElementById('loginForm').requestSubmit();`);
    const first = await browser.load('the first visit', () => browser.send('Page.navigate', { url: BASE_URL }), async () => { const f = await form(); return f?.up && f.again && f; });
    check('the first visit asks for a new password, twice', first.pw && !first.not && first.go === 'Set password' && !first.err, JSON.stringify(first));
    await browser.setViewport(390, 844, true);
    const fits = await browser.evalJs(`(() => { const r = document.getElementById('loginForm').getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight; })()`);
    check('its form fits on a phone', fits);
    await browser.send('Emulation.setTouchEmulationEnabled', { enabled: true });
    const low = await browser.evalJs(`document.getElementById('loginAgain').getBoundingClientRect().bottom`);
    check('and the keyboard does not cover its fields', low > 0 && low < 370, String(low));
    await browser.send('Emulation.setTouchEmulationEnabled', { enabled: false });
    await browser.setViewport(1280, 800, false);
    await fill('first password', 'frist password');
    check('two different ones are not taken', /not the same/.test((await form()).err));
    await fill('short', 'short');
    check('nor is a short one', /8 characters/.test(await waitFor('the reason', async () => { const e = (await form()).err; return /character/.test(e) && e; })));
    await fill('first password', 'first password');
    await waitFor('the page behind it', () => browser.evalJs(`document.getElementById('login').hidden && document.querySelectorAll('#dockerList .r').length >= 3`));
    check('whoever chose it is signed in, without a warning', await browser.evalJs(`document.getElementById('unlocked').hidden && !document.getElementById('signOut').hidden`));
    await browser.click('button[data-act="tab"][data-view="settings"]');
    await browser.click('#setRows [data-group="security"] .name-btn');
    await waitFor('the button for another password', () => browser.evalJs(`!!document.querySelector('#accessInfo [data-act="change-password"]')`));
    await browser.evalJs(`document.querySelector('#accessInfo [data-act="change-password"]').focus()`);
    await browser.click('#accessInfo [data-act="change-password"]');
    const other = await browser.evalJs(`({ over: drawer === 'password' && document.getElementById('login').hidden, fields: [...document.querySelectorAll('#dBody input')].map(e => e.id).join(), at: document.activeElement.id, go: document.getElementById('pwGo').textContent })`);
    check('Settings asks for the current password too, in the drawer', other.over && other.fields === 'pwNow,pwNew,pwAgain' && other.at === 'pwNow' && other.go === 'Change password', JSON.stringify(other));
    await browser.click('#dFoot [data-act="close-drawer"]');
    check('Cancel goes back to the button, and the group is still open', await browser.evalJs(`!drawer && sel.settings === 'security' && document.activeElement.dataset.act === 'change-password'`));
    await browser.click('#accessInfo [data-act="change-password"]');
    const change = (now, pw, again) => browser.evalJs(`document.getElementById('pwNow').value = ${JSON.stringify(now)}; document.getElementById('pwNew').value = ${JSON.stringify(pw)}; document.getElementById('pwAgain').value = ${JSON.stringify(again)}; document.getElementById('pwForm').requestSubmit();`);
    const why = () => browser.evalJs(`document.getElementById('pwErr')?.textContent`);
    await change('first password', 'second password', 'secnod password');
    check('here too, two different ones are not taken', /not the same/.test(await why()));
    await change('wrong', 'second password', 'second password');
    check('a wrong current one is told', /current password is wrong/.test(await waitFor('the reason', async () => { const w = await why(); return /wrong/.test(w) && w; })));
    await change('first password', 'second password', 'second password');
    await waitFor('the page again', () => browser.evalJs(`!drawer`));
    const now = await browser.evalJs(`fetch('/api/auth/status').then(r => r.json())`);
    check('the new password counts, and this page stays signed in', now.authenticated && now.password_from === 'page', JSON.stringify(now));
    const next = await browser.load('the sign-in', () => browser.evalJs(`fetch('/api/auth/logout', { method: 'POST' }).then(() => location.reload())`), async () => { const f = await form(); return f?.up && f.go === 'Sign in' && f; });
    check('the next visit only asks to sign in', next.pw && !next.again && !next.not, JSON.stringify(next));

    check('zero uncaught JS page errors during full E2E session', pageErrors.length === 0, pageErrors.join(' | '));
    check('zero JS console.error messages during full E2E session', consoleErrors.length === 0, consoleErrors.join(' | '));
  } finally {
    if (browser) await browser.close();
    sh('docker', ['rm', '-fv', HOST_NAME], { check: false });
  }

  const bad = results.filter(r => !r.ok);
  console.log(`\n${results.length - bad.length} of ${results.length} UI E2E checks passed`);
  process.exit(bad.length ? 1 : 0);
}

main().catch(e => {
  console.error('FATAL:', e);
  sh('docker', ['rm', '-fv', HOST_NAME], { check: false });
  process.exit(1);
});
