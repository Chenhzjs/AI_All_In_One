'use strict';
// Mock the entire hub. No local history, native CLI or real network requests.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://aihub-linked-live.invalid';
const taskPath = '/api/tasks/T-0001', base = taskPath + '/linked-chats';
const session = '/api/nodes/mac/sessions/tmux:%1';

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block', colorScheme:phone ? 'dark' : 'light',
    viewport:phone ? {width:390,height:844} : {width:1440,height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(6000);
  const now = Date.now()/1000, errors = [], reads = [], writes = [];
  const chat = {id:'original', title:'Original desktop chat', source:'desktop', linked_at:now-54000,
    updated:now-68400, mtime:now-68400, revision:'one', lineage:'original'};
  const available = [chat, ...Array.from({length:15}, (_,i)=>({id:'id'+i,title:'CLI '+i,source:'cli',mtime:now-600-i}))];
  const links = [chat], member = {id:'gpt',node:'mac',handle:'GPT',agent:'codex',session:'tmux:%1',kind:'tmux',
    label:'GPT',readable:true,state:'idle'};
  const task = {id:'T-0001',project:'',title:'Demo',status:'in_progress',tags:[],activity:[],checklist:[],acceptance:[]};
  const note = text => ({role:'assistant',text,ts:new Date().toISOString()});
  const history = Array.from({length:41},(_,i)=>note('Reference '+i)), current = [note('Task reply')];
  const node = {name:'mac',os:'macos',hostname:'test',presets:[],tmux:true,codex_history:true,gui:[]};
  const responses = {
    '/api/nodes':[node], '/api/sessions':[], '/api/hub':{network:false,desktop_apps:false}, '/api/tasks':[task],
    '/api/projects':[], '/api/calls':{active:[],recent:[]}, '/api/fs':{items:[]}, '/api/settings/translation':{enabled:false},
    '/api/handoffs':[], '/api/stats':[], '/api/history':[], '/api/shares':{spaces:[],nodes:[]},
    [taskPath + '/chats']:{participants:[member],linked_chats:links}
  };
  let delayed = false, resume, fail = false, onOlder;
  page.on('pageerror', e=>errors.push(e.message));
  await context.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    if (url.origin !== origin) { errors.push(url.origin); return route.abort(); }
    if (!key.startsWith('/api/')) {
      const file = path.join(root, key === '/' ? 'index.html' : key);
      if (!file.startsWith(root + '/') || !fs.existsSync(file)) return route.fulfill({status:404});
      return route.fulfill({path:file});
    }
    const answer = json=>route.fulfill({json}), params = url.searchParams;
    if (key === '/api/changes') {
      if (Number(params.get('since')) !== 1) return answer({rev:1});
      return;
    }
    if (req.method() !== 'GET') {
      writes.push([key,req.postDataJSON()]);
      if (key === base+'/search') return answer({items:[{...chat,snippet:'Body match'}]});
    }
    if (Object.hasOwn(responses,key)) return answer(responses[key]);
    if (key === session) {
      assert.equal(params.get('participant'),member.id);
      assert.equal(params.get('task_id'),task.id);
      return answer({messages:current,first:0,total:current.length,has_more:false,state:member.state});
    }
    if (key === base && params.get('all') === '1') return answer({items:links,available});
    if (key === base+'/original') {
      reads.push(params.toString());
      if (delayed) await new Promise(resolve=>{resume=resolve});
      if (fail) return route.fulfill({status:503,json:{error:'Temporarily offline'}});
      if (params.has('before')) onOlder?.();
      const end = Number(params.get('before') || history.length);
      const first = Math.max(0,end-Number(params.get('limit')));
      return answer({...chat,messages:history.slice(first,end),first,total:history.length,has_more:first>0});
    }
    errors.push(req.method()+' '+key);
    return route.fulfill({status:404});
  });
  const poll = () => page.evaluate(()=>pollTaskPage());
  const transcript = page.locator('#tl-transcript');
  const bottom = () => transcript.evaluate(el=>el.scrollHeight-el.scrollTop-el.clientHeight);
  const message = text => page.locator('.tl-message').filter({hasText:text}).waitFor();
  const ref = page.locator('#tl-list [data-id="original"]');
  try {
    await page.goto(origin + '/#t/T-0001',{waitUntil:'domcontentloaded'});
    await page.click('#tp-links');
    await ref.filter({hasText:'19 h ago'}).waitFor();
    await page.locator('#tl-members').filter({hasText:'Updated just now'}).waitFor();
    await page.click('[data-linked-only]');
    assert(await page.isVisible('[data-member-view]'));
    await page.click('[data-member-view]');
    await message('Task reply');
    current.push(note('Latest task reply'));
    await poll();
    await message('Latest task reply');
    assert.equal(reads.length,0);
    await page.click('#tl-back');
    await page.click('[data-linked-only]');
    await page.fill('#tl-query','Unsubmitted');
    chat.revision = 'two';
    chat.updated = chat.mtime = now;
    await poll();
    await ref.filter({hasText:'Updated just now'}).waitFor();
    assert.equal(await page.inputValue('#tl-query'),'Unsubmitted');
    assert.equal(await page.evaluate(()=>document.activeElement.id),'tl-query');
    assert.equal(writes.length,0);
    await page.check('#tl-content');
    await page.press('#tl-query','Enter');
    await page.waitForSelector('.tl-snippet');
    chat.title = 'New original title';
    await poll();
    await ref.filter({hasText:chat.title}).waitFor();
    assert.equal(reads.length,0);
    await ref.locator('[data-view]').click();
    await message('Reference 40');
    assert(await bottom()<2);
    history.push(note('New <img src=x>'));
    chat.revision = 'three'; // timestamp unchanged
    await message('New <img src=x>'); // real 2.5s task timer
    assert.equal(await transcript.locator('img').count(),0);
    assert(await bottom()<2);
    await page.click('#tl-older');
    await message('Reference 0');
    await transcript.evaluate(el=>{el.scrollTop=120;el.focus();});
    fail = true;
    chat.revision = 'four';
    history.push(note('After retry'));
    await poll();
    await page.locator('#tl-status').filter({hasText:'Retrying'}).waitFor();
    fail = false;
    await poll();
    await message('After retry');
    assert.equal(await transcript.evaluate(el=>el.scrollTop),120);
    assert.equal(await page.evaluate(()=>document.activeElement.id),'tl-transcript');
    assert.equal(await page.locator('.tl-message').count(),history.length);
    chat.revision = 'after-sleep';
    for (let i=0; i<35; i++) history.push(note('While away '+i));
    await poll();
    await message('While away 34');
    assert.equal(await page.locator('.tl-message').count(),history.length);
    assert.equal(await transcript.evaluate(el=>el.scrollTop),120);
    assert.equal(await page.locator('#tp-link-dialog').evaluate(el=>el.scrollWidth-el.clientWidth),0);
    // Same thread and message count, new rollout. Even a matching revision cannot justify reusing offsets.
    chat.lineage = 'replacement';
    history.splice(0,history.length,...history.map((_,i)=>note('Replacement '+i)));
    await poll();
    await message('Replacement 77');
    assert.equal(await page.locator('.tl-message').count(),30);
    assert(!(await transcript.textContent()).includes('Reference'));
    await transcript.evaluate(el=>{el.scrollTop=100;});
    const calls = reads.length;
    await poll();
    assert.equal(reads.length,calls);
    assert.equal(await transcript.evaluate(el=>el.scrollTop),100);
    // Rollback reaches the read endpoint before the metadata poll. Never prepend a different history.
    onOlder = () => {
      onOlder = null;
      chat.lineage = 'rollback';
      history.splice(0,history.length,...history.map((_,i)=>note('Resumed '+i)));
    };
    await page.click('#tl-older');
    await message('Resumed 77');
    assert.equal(await page.locator('.tl-message').count(),30);
    assert(!(await transcript.textContent()).includes('Replacement'));
    await page.click('#tl-older');
    await message('Resumed 18');
    assert.equal(await page.locator('.tl-message').count(),60);
    delayed = true;
    chat.revision = 'five';
    await Promise.all([page.waitForRequest(req=>new URL(req.url()).pathname===base+'/original'),poll()]);
    links.pop();
    await poll();
    await page.waitForSelector('#tl-query');
    resume?.();
    assert.equal(await page.locator('.tl-message').count(),0);
    assert.equal(await page.inputValue('#tl-query'),'Unsubmitted');
    assert.deepEqual(writes,[[base+'/search',{query:'Unsubmitted',content:true}]]);
    await page.click('#tl-close');
    await page.locator('#tp-link-dialog').waitFor({state:'detached'});
    assert(await page.evaluate(()=>!TP.onLinks));
    assert.deepEqual(errors,[]);
    console.log(phone?'390px dark':'1440px light','OK: separate task/reference, live poll, paging, rollback, scroll, focus, retry, unlink');
  } finally { resume?.(); await context.close(); }
}
(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined,
    chromiumSandbox:true,headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { for (const phone of [false,true]) await run(browser,phone); }
  finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
