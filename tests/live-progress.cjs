'use strict';
// Intercept all requests. Never attach to a real agent or send a prompt to a live hub.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname,'../aihub/web');
const origin = 'http://aihub-live.invalid';

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block',colorScheme:phone?'dark':'light',
    viewport:phone ? {width:390,height:844} : {width:1440,height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(6500);
  const tasks = ['DemoApp','Other task'].map((title,i) => ({id:'T-000'+(i+2),title,
    project:'demo',status:'in_progress',priority:'medium',tags:[],activity:[],checklist:[],acceptance:[],
    description:'Review the demo page',updated:'2026-12-17 14:42'}));
  const sessions = ['codex','agy'].map((agent,i) => ({id:'tmux:%'+(i+1),agent,node:'mac',is_agent:true,
    kind:'tmux',name:'terminal-'+i,state:'idle',cwd:'/test/projects/demo',task_ids:['T-0002']}));
  const members = sessions.map(s => ({...s,id:s.agent,session:s.id,readable:true,preset:s.agent,
    label:s.agent,handle:'@'+s.agent,lead:s.agent==='codex',can_lead:s.agent!=='agy'}));
  const agy = members[1];
  const api = {
    '/api/hub':{network:false,desktop_apps:false}, '/api/tasks':tasks, '/api/sessions':sessions,
    '/api/nodes':[{name:'mac',hostname:'test',workspace:'/test',tmux:true,gui:[],presets:sessions.map(s=>s.agent)}],
    '/api/projects':[{slug:'demo',title:'Preview',tasks:2,open:2,by_status:{in_progress:2}}],
    '/api/calls':{active:[],recent:[]}, '/api/fs':{items:[]}, '/api/settings/translation':{enabled:false},
    '/api/handoffs':[], '/api/stats':[], '/api/history':[], '/api/shares':{spaces:[],nodes:[]},
    '/api/tasks/T-0002/chats':{participants:members,linked_chats:[]},
    '/api/tasks/T-0003/chats':{participants:[],linked_chats:[]}
  };
  for (const session of sessions) {
    api['/api/nodes/mac/sessions/'+session.id] = {session,state:'idle',messages:[],first:0,total:0};
  }
  const errors = [], increments = [];
  const keyAgy = '/api/nodes/mac/sessions/'+agy.session;
  const live = api[keyAgy];
  const setState = value => { live.state = agy.state = sessions[1].state = value; };
  setState('busy');
  Object.assign(live,{transcript:'log',messages_revision:1,activity:'1 tool call · Read file',
    screen:'Should stay in terminal',draft:'',messages:[]});
  let fail = false, hold = false, release;
  const pending = new Promise(resolve => { release = resolve; });
  page.on('pageerror',e => errors.push(e.message));
  await context.route('**/*',async route => {
    const request = route.request(), url = new URL(request.url()), key = decodeURIComponent(url.pathname);
    const answer = json => route.fulfill({json});
    if (url.origin !== origin) { errors.push(url.origin); return route.abort(); }
    if (!key.startsWith('/api/')) {
      const file = path.join(root,key==='/'?'index.html':key);
      if (!file.startsWith(root+'/') || !fs.existsSync(file)) return route.fulfill({status:404});
      return route.fulfill({path:file});
    }
    if (request.method()==='GET') {
      if (key==='/api/changes') {
        if (Number(url.searchParams.get('since'))!==1) return answer({rev:1});
        return;
      }
      if (key === keyAgy) {
        const scoped = url.searchParams.has('task_id'), since = url.searchParams.get('since');
        if (fail) return route.fulfill({status:409,json:{error:'Changed'}});
        if (scoped && since !== null) {
          assert.equal(url.searchParams.get('task_id'),'T-0002');
          assert.equal(url.searchParams.get('participant'),agy.id);
          assert.equal(url.searchParams.get('screen'),'0');
          increments.push(Number(since));
          if (hold) await pending;
        }
        const first = Number(since);
        return answer({...live,first,total:live.messages.length,messages:live.messages.slice(first)});
      }
      if (Object.hasOwn(api,key)) {
        if (key.includes('/sessions/') && url.searchParams.has('since')) errors.push('Idle read '+key);
        return answer(api[key]);
      }
    }
    errors.push(request.method()+' '+key);
    return route.fulfill({status:404});
  });
  const refresh = () => page.evaluate(() => pollTaskPage());
  const assertText = (sel,text) => page.waitForFunction(([s,t]) => document.querySelector(s)?.textContent === t,[sel,text]);
  const clean = async sel => assert.equal(await page.locator(sel+' .live-turn').count(),0);
  try {
    await page.goto(origin+'/#t/T-0002',{waitUntil:'domcontentloaded'});
    await assertText('#tp-chat .live-activity',live.activity);
    assert.doesNotMatch(await page.innerText('#tp-chat'),/Ready|Should stay/);
    live.messages = Array.from({length:36},(_,i)=>({role:'user',text:'hello '+i,ts:100+i}));
    live.draft = '第一句 <img src=x> '+ 'x'.repeat(1400);
    await assertText('#tp-chat .reply-draft',live.draft);
    assert.equal(increments[0],0);
    assert.equal(await page.locator('.reply-draft img').count(),0);
    assert(await page.evaluate(() => {
      const chat = document.querySelector('#tp-chat');
      window.keep = chat.querySelector('[data-task-message]');
      const fit = chat.scrollWidth <= chat.clientWidth+1 && nearBottom(chat);
      chat.scrollTop = 80;
      return fit;
    }));
    live.draft = live.draft.replace('第一句','第二句');
    live.activity = '2 tool calls · Read file → Run command';
    await assertText('#tp-chat .reply-draft',live.draft);
    await assertText('#tp-chat .live-activity',live.activity);
    assert(await page.evaluate(() => keep.isConnected && document.querySelector('#tp-chat').scrollTop === 80));
    assert(increments.includes(36));
    live.draft = 'Only final';
    live.messages.push({role:'assistant',text:live.draft,ts:200});
    await page.waitForSelector('#tp-chat .turn.assistant:not(.live-turn)');
    assert.equal(await page.locator('#tp-chat .reply-draft').innerText(),'');
    assert.equal((await page.innerText('#tp-chat')).split(live.draft).length,2);
    live.messages.at(-1).text = 'New result';
    live.messages_revision++;
    setState('idle');
    await refresh();
    await clean('#tp-chat');
    assert.match(await page.innerText('#tp-chat'),/New result/);
    setState('attention');
    await refresh();
    await clean('#tp-chat');
    await page.waitForSelector('#tp-chat .tp-approval');
    setState('busy');
    await refresh();
    await assertText('#tp-chat .reply-draft',live.draft);
    await page.evaluate(() => Object.defineProperty(document,'hidden',{configurable:true,value:true}));
    const beforeHide = increments.length;
    await page.waitForTimeout(900);
    assert.equal(increments.length,beforeHide);
    await page.evaluate(() => { delete document.hidden; });
    agy.readable = false;
    await refresh();
    await clean('#tp-chat');
    assert.doesNotMatch(await page.innerText('#tp-chat'),/Should stay/);
    agy.readable = true;
    fail = true;
    await refresh();
    await clean('#tp-chat');
    assert.match(await page.innerText('#tp-chat'),/Retrying/);
    fail = false;
    hold = true;
    await refresh();
    const request = page.waitForRequest(r => r.url().includes('since=37'));
    await request;
    await page.evaluate(() => { location.hash = 't/T-0003'; });
    await page.waitForFunction(() => TP.id === 'T-0003');
    release();
    await clean('#tp-chat');
    assert.doesNotMatch(await page.innerText('#tp-chat'),/Only final|New result/);
    hold = false;
    await page.evaluate(id => { location.hash=sessHash('mac',id); },agy.session);
    await assertText('#chat .live-activity',live.activity);
    await assertText('#chat .reply-draft',live.draft);
    await page.evaluate(() => { window.keep = document.querySelector('#chat .turn.user'); });
    live.draft = 'Next draft';
    live.activity = '3 tool calls · Run command ×2 → Read file';
    await assertText('#chat .reply-draft',live.draft);
    assert(await page.evaluate(() => keep.isConnected));
    await assertText('#chat .live-activity',live.activity);
    live.messages.push({role:'assistant',text:live.draft,ts:210});
    setState('idle');
    await page.waitForSelector('#chat .live-turn',{state:'detached'});
    assert.equal((await page.innerText('#chat')).split(live.draft).length,2);
    assert.deepEqual(errors,[]);
    console.log(phone?'390px dark':'1440px light','OK: scoped activity, text updates, preserved history, final, error, approval, switch, Agents');
  } finally { release(); await context.close(); }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH||undefined,
    chromiumSandbox:true,headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { for (const phone of [false,true]) await run(browser,phone); }
  finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode=1; });
