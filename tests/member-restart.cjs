'use strict';
// Mock the entire hub. No local history, CLI or real network requests.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://aihub-member-restart.invalid';
const taskPath = '/api/tasks/T-0002', chats = taskPath + '/chats';
const link = n => '#s/mac/tmux%3A%25'+n+'?task=T-0002&participant=gpt';

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block',colorScheme:phone?'dark':'light',
    viewport:phone?{width:390,height:844}:{width:1440,height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(5500);
  const task = {id:'T-0002',project:'',title:'Demo',status:'in_progress',tags:[],activity:[],checklist:[],acceptance:[],
    assignee_node:'mac',assignee_session:'tmux:%1'};
  const member = {id:'gpt',node:'mac',session:task.assignee_session,kind:'tmux',handle:'GPT',label:'GPT',
    agent:'codex',readable:true,state:'idle',previous_sessions:[],mcp_reload_needed:true};
  const other = {...member,id:'other',session:'tmux:%9',handle:'Gemini',label:'Gemini',agent:'agy',previous_sessions:[]};
  const roster = {participants:[member,other],linked_chats:[]};
  let menus = 0;
  const errors = [], messages = ['Original text'], commands = [];
  const restarting = () => { member.state = 'changed'; member.delivery = {state:'pending'}; };
  const resume = n => {
    member.state = 'idle';
    delete member.delivery;
    member.previous_sessions.push(member.session);
    task.assignee_session = member.session = 'tmux:%'+n;
    messages.push('Reply '+n);
  };
  const responses = {
    '/api/nodes':[{name:'mac',os:'macos',presets:[],gui:[],tmux:true,cli_reload_mcp:true,codex_refresh_in_place:true,codex_history:true,
      mcp_tools:{codex:14,agy:14},codex_command_requests:true}],
    '/api/sessions':[], '/api/hub':{network:false,desktop_apps:false}, '/api/tasks':[task],
    '/api/projects':[], '/api/calls':{active:[],recent:[]}, '/api/fs':{items:[]}, '/api/settings/translation':{enabled:false},
    '/api/handoffs':[], '/api/stats':[], '/api/history':[], '/api/shares':{spaces:[],nodes:[]},
    [taskPath+'/linked-chats']:{items:[],available:[]}
  };
  page.on('pageerror',e=>errors.push(e.message));
  let holdRoster, release, failHistory = false, failResume = true;
  await context.route('**/*',async route=>{
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    if (url.origin !== origin) { errors.push(url.origin); return route.abort(); }
    if (!key.startsWith('/api/')) {
      const file = path.join(root,key === '/'?'index.html':key);
      if (!file.startsWith(root+'/') || !fs.existsSync(file)) return route.fulfill({status:404});
      return route.fulfill({path:file});
    }
    const answer = json=>route.fulfill({json}), params = url.searchParams;
    if (key === '/api/changes') {
      if (Number(params.get('since')) !== 1) return answer({rev:1});
      return;
    }
    if (key === chats+'/gpt' && req.method() === 'PATCH' && req.postDataJSON().reload_mcp) {
      resume(2);
      member.mcp_reload_needed = false;
      return answer(roster);
    }
    if (key === chats+'/gpt' && req.method() === 'PATCH' && req.postDataJSON().command_requests) {
      commands.push(req.postDataJSON());
      member.command_requests = true;
      resume(10);
      return answer(roster);
    }
    if (key === chats+'/gpt/history' && req.method() === 'GET' && member.history_available) {
      if (failHistory) return route.fulfill({status:503,json:{detail:'History temporarily unavailable'}});
      const end = Number(params.get('before') || messages.length), first = Math.max(0,end-Number(params.get('limit')));
      return answer({session:{...member,id:member.session},state:member.state,first,total:messages.length,has_more:first>0,
        messages:messages.slice(first,end).map(text=>({role:'assistant',text,ts:'2026-01-01T00:00:00Z'}))});
    }
    if (key === chats+'/gpt/resume' && req.method() === 'POST' && member.resume_available) {
      assert.deepEqual(req.postDataJSON(),{});
      if (failResume) return route.fulfill({status:409,json:{detail:'Cannot resume yet'}});
      delete member.history_available;
      delete member.resume_available;
      member.readable = true;
      resume(8);
      return answer(roster);
    }
    if (key === '/api/nodes/mac/sessions/tmux:%5/keys' && req.method() === 'POST') {
      assert.equal(params.get('participant'), 'gpt');
      assert.equal(params.get('task_id'), task.id);
      assert.deepEqual(req.postDataJSON(), {codex_permissions:true});
      menus++;
      return answer({ok:true});
    }
    if (key === chats) {
      const data = structuredClone(roster);
      if (holdRoster) await new Promise(resolve=>{release=resolve;holdRoster();holdRoster=null;});
      return answer(data);
    }
    if (Object.hasOwn(responses,key)) return answer(responses[key]);
    const m = roster.participants.find(x=>key === '/api/nodes/mac/sessions/'+x.session);
    if (m && params.get('task_id') === task.id && params.get('participant') === m.id && req.method() === 'GET') {
      if (m.history_available) errors.push('Read an unverified pane instead of saved history');
      const items = m === member ? messages : ['Other chat'];
      const first = Number(params.get('since')||0);
      return answer({session:{...m,id:m.session},state:m.state,first,total:items.length,has_more:false,screen:'Terminal '+m.session,
        messages:items.slice(first).map(text=>({role:'assistant',text,ts:'2026-01-01T00:00:00Z'}))});
    }
    errors.push(req.method()+' '+url.pathname+url.search);
    return route.fulfill({status:404});
  });
  const text = (box,hasText)=>page.locator(box).filter({hasText}).waitFor();
  const poll = ()=>page.evaluate(()=>pollTaskPage());
  const navigate = hash=>page.evaluate(h=>{location.hash=h;},hash);
  const expectRoute = async n=>{
    await page.waitForFunction(hash=>location.hash===hash && state.taskChatReady && state.sessionTaskMemberId==='gpt',link(n));
    assert.equal(await page.evaluate(()=>state.cur.id),'tmux:%'+n);
    await text('#chat','Original text');
    await text('#chat','Reply '+n);
  };
  const card = '[data-member="gpt"]';
  try {
    await page.goto(origin+'/#t/T-0002',{waitUntil:'domcontentloaded'});
    await text('#tp-chat','Original text');
    await page.fill('#tp-input','Keep this draft');
    await page.click(card+' summary');
    const enable = page.locator(card+' #tpm-commands');
    await enable.waitFor();
    assert(await enable.isDisabled());
    const held = new Promise(resolve=>{holdRoster=resolve;});
    const oldPoll = poll();
    await held;
    page.once('dialog',d=>{
      assert.match(d.message(),/in place/);
      assert.match(d.message(),/leave this chat open/);
      return d.accept();
    });
    await page.click('#tpm-reload');
    await text('#tp-chat','Reply 2');
    release(); await oldPoll;
    assert.equal(await page.inputValue('#tp-input'),'Keep this draft');
    await page.click(card+' summary');
    const open = page.locator(card+' a');
    assert.equal(await open.getAttribute('href'),link(2));
    await page.fill('#tpm-name','Edited name');
    resume(3); await poll();
    assert.equal(await open.getAttribute('href'),link(3));
    assert.equal(await page.inputValue('#tpm-name'),'Edited name');
    await page.click(card+' summary');
    await page.click('#tp-links');
    await page.click('#tl-members [data-id=gpt] [data-member-view]');
    await text('#tl-transcript','Reply 3');
    restarting(); await poll();
    await text('#tl-transcript','Reply 3');
    resume(4); await poll();
    await text('#tl-transcript','Reply 4');
    await page.click('#tl-close');

    // Explicit old bookmarks override a previously cached different recipient.
    await page.evaluate(h=>localStorage.setItem('aihub.task-recipient:'+JSON.stringify(['T-0002',h]),'other'),link(1));
    await navigate(link(1)); await expectRoute(4);
    await page.fill('#input','Draft in chat');
    restarting(); await page.evaluate(()=>loadTaskGroup('T-0002'));
    assert(await page.evaluate(()=>taskChatChanged()));
    await text('#chat','Original text');
    resume(5); await page.evaluate(()=>loadTaskGroup('T-0002')); await expectRoute(5);
    assert.equal(await page.inputValue('#input'),'Draft in chat');
    await page.click('#tabs [data-tab=screen]');
    await text('#screen','Terminal tmux:%5');
    await page.click('#codex-permissions');
    await page.waitForTimeout(150);
    assert.equal(menus,1);
    assert.equal(await page.inputValue('#input'),'Draft in chat');
    restarting(); await page.evaluate(async()=>{await loadTaskGroup('T-0002');await poll();});
    assert.equal(new URL(page.url()).hash,link(5));
    resume(6); await page.evaluate(()=>loadTaskGroup('T-0002'));
    await text('#screen','Terminal tmux:%6');
    assert.equal(new URL(page.url()).hash,link(6));
    await page.reload({waitUntil:'domcontentloaded'}); await expectRoute(6);
    await page.selectOption('#s-task-agent','other');
    const otherLink = link(9).replace('gpt','other');
    assert.equal(new URL(page.url()).hash,otherLink);
    await page.reload({waitUntil:'domcontentloaded'});
    await page.waitForFunction(()=>state.taskChatReady && state.sessionTaskMemberId==='other');
    await navigate(link(2).split('&')[0]); await expectRoute(6);

    // A replacement may retain the participant id. Its pane is not a verified continuation.
    task.assignee_session = member.session = 'tmux:%7';
    member.previous_sessions = [];
    messages.splice(0,messages.length,'Different conversation');
    await page.evaluate(()=>loadTaskGroup('T-0002'));
    await text('#tp-chat','Different conversation');
    assert.equal(new URL(page.url()).hash,'#t/T-0002');
    assert(!(await page.textContent('#tp-chat')).includes('Original text'));
    for (const stale of [link(6),link(6).split('&')[0],link(7).replace('mac','remote'),link(7).replace('gpt','other'),
                         otherLink.split('&')[0]]) {
      await navigate(stale);
      await page.waitForFunction(()=>location.hash==='#t/T-0002' && !!document.querySelector('#tp'));
    }
    // A vanished pane still has its own transcript. A transient read failure must not erase it
    // or silently redirect the user's draft to the other idle participant.
    await text('#tp-chat','Different conversation');
    await page.fill('#tp-input','Draft for GPT');
    member.state = 'changed';
    member.readable = false;
    member.history_available = member.resume_available = failHistory = true;
    await poll();
    await text('#tp-chat','Retrying');
    await text('#tp-chat','Different conversation');
    assert(await page.locator('#tp-send').isDisabled());
    await page.press('#tp-input','Control+Enter');
    assert.equal(await page.inputValue('#tp-input'),'Draft for GPT');
    roster.participants.splice(1);
    await navigate(link(7));
    await page.waitForFunction(()=>location.hash==='#t/T-0002' && !!document.querySelector('#tp'));
    await page.reload({waitUntil:'domcontentloaded'});
    await text('#tp-chat','Retrying');
    assert(!(await page.textContent('#tp-chat')).includes('Ready'));
    messages.splice(0,messages.length,...Array.from({length:86},(_,i)=>'Saved line '+i));
    failHistory = false;
    member.state = 'offline';
    await navigate(link(7));
    await page.waitForFunction(()=>location.hash==='#t/T-0002' && !!document.querySelector('#tp'));
    await text('#tp-chat','Saved line 85');
    await text('#tp-chat','Read only');
    await page.fill('#tp-input','Offline draft');
    assert(await page.locator('#tp-send').isDisabled());
    await page.click('#tp-links');
    await page.click('#tl-members [data-id=gpt] [data-member-view]');
    await text('#tl-info','Read only');
    await text('#tl-transcript','Saved line 85');
    await page.click('#tl-older');
    await text('#tl-transcript','Saved line 0');
    await page.click('#tl-close');
    await page.click('[data-tp-older]');
    await text('#tp-chat','Saved line 0');
    messages.push('Last reply after disconnect');
    await page.evaluate(() => { TP.pages.get('gpt').checkedAt = 0; });
    await poll();
    await text('#tp-chat','Last reply after disconnect');
    await text('#tp-chat','Saved line 0');
    await page.click(card+' summary');
    assert(await page.locator(card+' a').isHidden());
    assert(await enable.isHidden());
    await page.click('#tpm-resume');
    await page.locator(card+'[open]').waitFor({state:'detached'});
    await text('#tp-chat','Saved line 0');
    assert(await page.locator('#tp-send').isDisabled());
    failResume = false;
    await page.click(card+' summary');
    await page.click('#tpm-resume');
    await text('#tp-chat','Reply 8');
    assert.equal(await page.inputValue('#tp-input'),'Offline draft');
    assert(await page.locator('#tp-send').isEnabled());
    assert(!(await page.textContent('#tp-chat')).includes('Read only'));
    await page.fill('#tp-input','');
    await page.click(card+' summary');
    await enable.waitFor();
    assert(await enable.isEnabled());
    await page.fill('#tpm-name','Unsaved');
    assert(await enable.isDisabled());
    await page.fill('#tpm-name',member.label);
    member.state = 'busy';
    await poll();
    assert(await enable.isDisabled());
    member.state = 'idle';
    member.delivery = {state:'pending'};
    await poll();
    assert(await enable.isDisabled());
    delete member.delivery;
    await poll();
    assert(await enable.isEnabled());
    page.once('dialog',d=>{
      assert.match(d.message(), /restart this terminal and resume the same Codex chat/);
      assert.match(d.message(), /Docker outside the sandbox/);
      assert.match(d.message(), /does not approve any command automatically/);
      return d.dismiss();
    });
    await enable.click();
    assert.deepEqual(commands,[]);
    page.once('dialog',d=>d.accept());
    await enable.click();
    await text('#tp-chat','Reply 10');
    assert.deepEqual(commands,[{command_requests:true}]);
    await page.click(card+' summary');
    await page.waitForSelector('#tpm-name');
    assert(await enable.isHidden());
    assert.deepEqual(errors,[]);
    console.log(phone?'390px dark':'1440px light','OK: task resumes, old links, polling, drafts, replacement, offline history and command requests');
  } finally { await context.close(); }
}

(async()=>{
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined,
    chromiumSandbox:true,headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { for (const phone of [false,true]) await run(browser,phone); }
  finally { await browser.close(); }
})().catch(e=>{ console.error(e); process.exitCode=1; });
