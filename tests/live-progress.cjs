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
  const keyPeer = '/api/nodes/mac/sessions/'+members[0].session;
  const live = api[keyAgy];
  const setState = value => { live.state = agy.state = sessions[1].state = value; };
  setState('busy');
  Object.assign(live,{transcript:'log',messages_revision:1,activity:'1 tool call · Read file',
    screen:'Should stay in terminal',draft:'',messages:[]});
  let fail = false, hold = false, release;
  let slowPeer, releasePeer, slowTail, releaseTail, rosterReads = 0, replaceSession = false;
  let peerReads = 0, unchangedTopics = 0;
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
        const first = !scoped && replaceSession ? 0 : Number(since);
        return answer({...live,first,total:live.messages.length,messages:live.messages.slice(first)});
      }
      if (Object.hasOwn(api,key)) {
        if (key === '/api/tasks/T-0002/chats') {
          ++rosterReads;
          if (api[key].discussion && url.searchParams.get('discussion_since') === 'test.12.1') {
            ++unchangedTopics;
            return answer({...api[key],discussion:{unchanged:true}});
          }
        }
        if (key === keyPeer && url.searchParams.has('task_id')) ++peerReads;
        if (key === keyPeer && slowPeer) await slowPeer;
        if (key === keyPeer && slowTail && url.searchParams.has('since')) await slowTail;
        else if (key.includes('/sessions/') && url.searchParams.has('since')) errors.push('Idle read '+key);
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
    // Reuse a verified idle peer, while still polling older nodes with no revision.
    const peer = members[0], peerPage = api[keyPeer], roster = api['/api/tasks/T-0002/chats'];
    peer.transcript_revision = 'a'.repeat(24);
    Object.assign(peerPage,{transcript:'peer-log',messages:[{role:'assistant',text:'Idle one',ts:201}],total:1});
    roster.discussion = {enabled:true,current:{id:'test',updated:'12',state:'done',topic:'Retained topic',
      members:[{id:peer.id,handle:peer.handle,agent:peer.agent}],messages:[],round:1}};
    await refresh();
    const baseline = peerReads;
    await refresh();
    assert.equal(peerReads,baseline);
    assert.ok(unchangedTopics);
    assert.equal(await page.locator('#tp-discuss-open b').innerText(),'Retained topic');
    peerPage.messages[0].text = 'Idle two';
    peer.transcript_revision = 'b'.repeat(24);
    await refresh();
    assert.equal(peerReads,baseline+1);
    assert.match(await page.innerText('#tp-chat'),/Idle two/);
    peer.delivery = {state:'pending'};
    await refresh();
    delete peer.delivery;
    await refresh();
    assert.equal(peerReads,baseline+3);
    peer.state = 'offline';
    await refresh();
    peer.state = 'idle';
    await refresh();
    assert.equal(peerReads,baseline+4);
    await page.evaluate(() => TP.pages.get('codex').checkedAt -= 20000);
    await refresh();
    assert.equal(peerReads,baseline+5);
    await page.evaluate(() => TP.readErrors.add('codex'));
    await refresh();
    assert.equal(peerReads,baseline+6);
    await page.evaluate(() => { TP.pages.get('codex').total++; });
    await refresh();
    assert.equal(peerReads,baseline+7);
    peer.state = peerPage.state = 'busy';
    await refresh();
    peer.state = peerPage.state = 'idle';
    await refresh();
    assert.equal(peerReads,baseline+9);
    await page.evaluate(() => { tpTask().status = 'done'; });
    await refresh();
    assert.equal(peerReads,baseline+10);
    await page.evaluate(() => { tpTask().status = 'in_progress'; });
    delete peer.transcript_revision;
    delete roster.discussion;
    Object.assign(peerPage,{messages:[],total:0});
    await refresh();
    await refresh();
    assert.equal(peerReads,baseline+12);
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
    // In-place edits with the same length, count, state and revision must repaint.
    live.messages.at(-1).text = 'New answer';
    await refresh();
    assert.match(await page.innerText('#tp-chat'),/New answer/);
    assert.doesNotMatch(await page.innerText('#tp-chat'),/New result/);
    // A slow peer must not block the first answer, or let a burst of changes
    // starve the next one. No manual poll after these notifications.
    slowPeer = new Promise(resolve => { releasePeer = resolve; });
    const before = rosterReads;
    live.messages.at(-1).text = 'First visible answer';
    await page.evaluate(() => { LIVE_PAGES.t(); });
    await page.waitForFunction(() => TP.pages.get('agy').messages.at(-1).text === 'First visible answer');
    live.messages.at(-1).text = 'Final visible answer';
    await page.evaluate(() => { for (let i=0; i<6; i++) LIVE_PAGES.t(); });
    await page.waitForFunction(() => document.querySelector('#tp-chat').textContent.includes('First visible answer'));
    assert.equal(rosterReads,before+1);
    assert.equal(await page.locator('#tp-chat').evaluate(chat => chat.scrollTop),80);
    releasePeer();
    await page.waitForFunction(() => document.querySelector('#tp-chat').textContent.includes('Final visible answer'));
    assert.equal(rosterReads,before+2);
    assert.doesNotMatch(await page.innerText('#tp-chat'),/First visible answer/);
    // Two working Gemini members use the incremental reader between roster
    // polls. A delayed tail must not swallow the other member's new message.
    slowTail = new Promise(resolve => { releaseTail = resolve; });
    setState('busy');
    members[0].agent = sessions[0].agent = 'agy';
    members[0].state = api[keyPeer].state = 'busy';
    await refresh();
    live.messages.push({role:'assistant',text:'Increment before slow tail',ts:205});
    await page.waitForFunction(() => document.querySelector('#tp-chat').textContent.includes('Increment before slow tail'));
    assert.equal(rosterReads,before+3);
    releaseTail();
    members[0].agent = sessions[0].agent = 'codex';
    members[0].state = api[keyPeer].state = 'idle';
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
    const request = page.waitForRequest(r => r.url().includes('since='+live.messages.length));
    await request;
    await page.evaluate(() => { location.hash = 't/T-0003'; });
    await page.waitForFunction(() => TP.id === 'T-0003');
    release();
    await clean('#tp-chat');
    assert.doesNotMatch(await page.innerText('#tp-chat'),/Only final|Final visible answer/);
    hold = false;
    await page.evaluate(id => { location.hash = sessHash('mac',id) + '?tab=chat'; },agy.session);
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
    replaceSession = true;
    live.messages.at(-1).text = 'Fixed text';
    await page.waitForFunction(() => document.querySelector('#chat').textContent.includes('Fixed text'));
    assert.doesNotMatch(await page.innerText('#chat'),/Next draft/);
    assert.deepEqual(errors,[]);
    console.log(phone?'390px dark':'1440px light','OK: scoped activity, text updates, preserved history, final, error, approval, switch, Agents');
  } finally { release(); releasePeer?.(); releaseTail?.(); await context.close(); }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH||undefined,
    chromiumSandbox:true,headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { for (const phone of [false,true]) await run(browser,phone); }
  finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode=1; });
