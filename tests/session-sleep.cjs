'use strict';
// Synthetic task and saved transcript. No native node, CLI session or live request.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://session-sleep.invalid';
const chats = '/api/tasks/T-0001/chats';

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block', colorScheme:phone ? 'dark' : 'light',
    viewport:phone ? {width:390,height:844} : {width:1440,height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(5500);
  const task = {id:'T-0001', project:'', title:'Sample', status:'in_progress', tags:[], activity:[], checklist:[], acceptance:[]};
  const m = {id:'review', node:'mac', session:'tmux:%1', kind:'tmux', handle:'@review', label:'Review', role:'reviewer',
    agent:'codex', readable:true, state:'idle', can_sleep:true, previous_sessions:[]};
  const roster = {participants:[m], linked_chats:[]};
  const responses = {
    '/api/nodes':[{name:'mac', os:'macos', presets:['codex'], gui:[], tmux:true}],
    '/api/sessions':[], '/api/hub':{network:false, desktop_apps:false}, '/api/tasks':[task], [chats]:roster,
    '/api/projects':[], '/api/calls':{active:[], recent:[]}, '/api/fs':{items:[]}, '/api/settings/translation':{enabled:false},
    '/api/handoffs':[], '/api/stats':[], '/api/history':[], '/api/shares':{spaces:[],nodes:[]}
  };
  const errors = [], writes = [];
  let historyReads = 0, failWake = true;
  const sleep = () => Object.assign(m, {state:'changed', sleeping:true, can_sleep:false, history_available:true, resume_available:true});
  const log = () => ({session:{...m,id:m.session}, state:m.state, first:0, total:1, has_more:false,
    messages:[{role:'assistant', text:'Earlier review', ts:'2026-01-01T00:00:00Z'}]});
  page.on('pageerror', e=>errors.push(e.message));
  await context.route('**/*', async route=>{
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    if (url.origin !== origin) { errors.push(url.origin); return route.abort(); }
    if (!key.startsWith('/api/')) {
      const file = path.join(root, key === '/' ? 'index.html' : key);
      if (!file.startsWith(root+'/') || !fs.existsSync(file)) return route.fulfill({status:404});
      return route.fulfill({path:file});
    }
    const respond = json=>route.fulfill({json});
    if (req.method() === 'GET') {
      if (key === '/api/changes') {
        if (url.searchParams.get('since') !== '1') return respond({rev:1});
        return;
      }
      if (Object.hasOwn(responses,key)) return respond(responses[key]);
      if (key === chats+'/review/history' && m.history_available) {
        historyReads++;
        return respond(log());
      }
      if (key === '/api/nodes/mac/sessions/'+m.session && !m.history_available &&
          url.searchParams.get('participant') === m.id) return respond(log());
    }
    if (req.method() === 'POST' && [chats+'/review/sleep',chats+'/review/resume'].includes(key)) {
      writes.push(key.split('/').at(-1));
      assert.deepEqual(req.postDataJSON(), {});
      if (key.endsWith('/sleep')) sleep();
      else {
        if (failWake) return route.fulfill({status:409, json:{detail:'Not ready yet'}});
        m.previous_sessions.push(m.session);
        Object.assign(m, {state:'idle', session:'tmux:%'+(m.previous_sessions.length+1),
          can_sleep:true, sleeping:false, history_available:false, resume_available:false});
      }
      return respond(roster);
    }
    errors.push(req.method()+' '+key);
    return route.fulfill({status:404});
  });

  const summary = page.locator('[data-member="review"] summary');
  const close = page.locator('#tpm-sleep'), resume = page.locator('#tpm-resume'), wake = page.locator('[data-tp-wake]');
  const poll = () => page.evaluate(()=>pollTaskPage());
  const transcript = page.locator('#tp-chat').getByText('Earlier review');
  try {
    await page.goto(origin+'/#t/T-0001', {waitUntil:'domcontentloaded'});
    await transcript.waitFor();
    await page.fill('#tp-input','Unsent draft');
    await summary.click();
    await close.waitFor();
    assert(await close.isDisabled());
    await summary.click();
    await page.fill('#tp-input','');
    await summary.click();
    await page.locator('#tpm-sleep:enabled').waitFor();
    assert.match(await close.innerText(), /24 hours/);
    assert(await resume.isHidden());
    await page.fill('#tpm-role','different');
    assert(await close.isDisabled());
    await page.fill('#tpm-role','reviewer');
    for (const state of ['busy','attention','starting','reserved']) {
      m.state = state;
      await poll();
      assert(await close.isHidden());
    }
    m.state = 'idle';
    m.can_sleep = false;
    await poll();
    assert(await close.isHidden());
    m.can_sleep = true;
    await poll();
    assert(await close.isEnabled());
    assert(await close.evaluate(b => b.getBoundingClientRect().right <= innerWidth + 1));
    await close.evaluate(b => { b.click(); b.click(); });
    await wake.waitFor();
    await page.waitForFunction(()=>TP.pages.get('review')?.saved);
    assert(historyReads > 0);
    await transcript.waitFor();
    assert.match(await page.innerText('#tp-chat'), /Sleeping/);
    assert.doesNotMatch(await page.innerText('#tp-chat'), /Disconnected|unavailable/);
    assert.deepEqual(writes, ['sleep']);
    await page.reload({waitUntil:'domcontentloaded'});
    await wake.waitFor();
    await transcript.waitFor();
    await page.fill('#tp-input','Keep for later');
    assert(await page.isDisabled('#tp-send'));
    await wake.evaluate(b => { b.click(); b.click(); });
    await page.waitForFunction(()=>!document.querySelector('[data-tp-wake]').disabled);
    assert.deepEqual(writes, ['sleep','resume']);
    await transcript.waitFor();
    assert(await page.isDisabled('#tp-send'));
    failWake = false;
    await wake.click();
    await wake.waitFor({state:'detached'});
    await page.waitForFunction(()=>TP.members[0].session === 'tmux:%2' && !TP.pages.get('review')?.saved);
    assert.equal(await page.inputValue('#tp-input'),'Keep for later');
    assert(await page.isEnabled('#tp-send'));
    await transcript.waitFor();
    await page.fill('#tp-input','');
    sleep();
    await poll();
    await summary.click();
    assert(await close.isHidden());
    assert.equal(await resume.innerText(),'Wake session');
    assert.equal(await page.inputValue('#tpm-role'),'reviewer');
    await resume.click();
    await page.waitForFunction(()=>TP.members[0].session === 'tmux:%3');
    await transcript.waitFor();
    assert.deepEqual(writes, ['sleep','resume','resume','resume']);
    assert.deepEqual(errors, []);
    console.log(phone ? 'Mobile' : 'Desktop', 'OK: idle guards, sleep, saved chat, wake, automatic change, draft continuity');
  } finally { await context.close(); }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined, chromiumSandbox:true,
    headless:true, args:['--disable-background-networking','--disable-sync','--no-first-run','--disable-default-apps']});
  try { await run(browser, false); await run(browser, true); }
  finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode=1; });
