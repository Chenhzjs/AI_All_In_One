'use strict';
// Offline chat fixtures. Every HTTP request is intercepted.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://chat-scroll.invalid';

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block',colorScheme:phone ? 'dark' : 'light',
    viewport:phone ? {width:390,height:844} : {width:1360,height:840}});
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  const tasks = ['First','Second'].map((title,i) => ({id:'T-000'+(i+1),title,project:'demo',status:'in_progress',
    priority:'medium',tags:[],activity:[],checklist:[],acceptance:[],description:''}));
  const sessions = ['agy','codex'].map((agent,i) => ({id:'tmux:%'+(i+1),node:'mac',is_agent:true,kind:'tmux',
    name:'terminal-'+i,agent,state:'idle',cwd:'/test/demo',task_ids:['T-0001']}));
  const members = sessions.map(s => ({...s,id:s.agent,session:s.id,readable:true,label:s.agent,handle:'@'+s.agent}));
  members[1].role = '界面审核';
  const api = {
    '/api/hub':{network:false,desktop_apps:false},'/api/tasks':tasks,'/api/sessions':sessions,
    '/api/projects':[{slug:'demo',title:'Example',tasks:2,open:2,by_status:{in_progress:2}}],
    '/api/nodes':[{name:'mac',hostname:'test',workspace:'/test',tmux:true,gui:[],presets:sessions.map(s=>s.agent)}],
    '/api/tasks/T-0001/chats':{participants:members,linked_chats:[]},
    '/api/tasks/T-0002/chats':{participants:[],linked_chats:[]},'/api/calls':{active:[],recent:[]},
    '/api/fs':{items:[]},'/api/settings/translation':{enabled:false},'/api/handoffs':[],'/api/stats':[],
    '/api/history':[],'/api/shares':{spaces:[],nodes:[]},'/api/setup':{machines:[],nodes:[],spaces:[],connections:[]}
  };
  let stamp = 100;
  const reply = (text,role='assistant') => ({role,text,ts:++stamp});
  const rows = [Array.from({length:90},(_,i)=>reply('Answer '+i)),[]];
  rows[0][50].text = 'A long reply wraps differently in the narrow layout. '.repeat(30);
  let draft = '', revision = 1;
  const busy = value => { sessions[0].state = members[0].state = value ? 'busy' : 'idle'; };
  const errors = [];
  page.on('pageerror',e=>errors.push(e.message));
  await context.route('**/*',async route => {
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname), q = url.searchParams;
    const send = json => route.fulfill({json});
    if (url.origin !== origin || req.method() !== 'GET') return route.abort();
    if (!key.startsWith('/api/')) {
      const file = path.join(root,key === '/' ? 'index.html' : key);
      return file.startsWith(root+'/') && fs.existsSync(file) ? route.fulfill({path:file}) : route.fulfill({status:404});
    }
    if (key === '/api/changes') {
      if (Number(q.get('since')) !== 1) return send({rev:1});
      return;
    }
    const i = sessions.findIndex(s => key === '/api/nodes/mac/sessions/'+s.id);
    if (i >= 0) {
      const total = rows[i].length, session = sessions[i], end = q.has('before') ? Number(q.get('before')) : total;
      const first = q.has('since') ? Number(q.get('since')) : Math.max(0,end-80);
      return send({session,state:session.state,first,total,messages:rows[i].slice(first,end),has_more:first>0,
        transcript:'fixture'+i,messages_revision:i ? undefined : revision,draft:i ? '' : draft});
    }
    if (Object.hasOwn(api,key)) return send(api[key]);
    return route.fulfill({status:404});
  });
  const task = page.locator('#tp-chat'), chat = page.locator('#chat');
  const bubble = page.locator('.chat-unread:visible');
  const refresh = () => page.evaluate(() => state.route.startsWith('t/') ? pollTaskPage() : poll());
  const bottom = box => box.evaluate(el => el.scrollHeight - el.clientHeight - el.scrollTop < 3);
  const up = (box,delta) => box.evaluate((el,d) => { el.scrollTop = el.scrollHeight-el.clientHeight-d; return el.scrollTop; },delta);
  const visibleRow = box => box.evaluate(el => {
    const edge = el.getBoundingClientRect().top;
    const row = [...el.querySelectorAll('.turn')].find(r => r.getBoundingClientRect().bottom > edge);
    return [row.textContent, Math.round(row.getBoundingClientRect().top - edge)];
  });
  const resize = async size => {
    await page.setViewportSize(size);
    await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
  };
  const widths = [{width:390,height:844}, {width:1360,height:840}];
  const count = async n => {
    if (!n) return assert.equal(await bubble.count(),0);
    await bubble.waitFor();
    assert.equal(await bubble.textContent(),n+' 条新消息');
    assert(await bubble.evaluate(el => {
      const b=el.getBoundingClientRect(), a=el.previousElementSibling.getBoundingClientRect();
      return b.top>=a.top && b.bottom<=a.bottom && b.left>=a.left && b.right<=a.right;
    }));
  };
  try {
    await page.goto(origin+'/#t/T-0001',{waitUntil:'domcontentloaded'});
    await task.getByText('Answer 89',{exact:true}).waitFor();
    assert(await bottom(task));
    rows[0].push(reply('Auto follow'));
    await refresh();
    assert(await bottom(task));
    await count(0);
    if (!phone) for (const size of widths) {
      await resize(size);
      assert(await bottom(task),'The last reply should remain visible after resizing');
      await count(0);
    }
    const position = await up(task,42);
    const anchor = await visibleRow(task);
    busy(true);
    draft = 'Partial output';
    await refresh();
    draft += ' is still streaming';
    await refresh();
    await count(0);
    assert.equal(await task.evaluate(el => el.scrollTop),position);
    rows[0].push(reply('Reading data','tool'),reply('Complete answer'));
    rows[1].push(reply('Please review','user'),reply('Inspecting','tool'),reply('Second agent'));
    busy(false);
    draft='';
    await refresh();
    await refresh();
    await count(2);
    const speaker = task.locator('[data-participant="codex"] .msg-agent-name');
    assert.equal(await speaker.innerText(),'@codex · 界面审核');
    assert.equal(await speaker.locator('.agent-role').textContent(),' · 界面审核');
    assert.deepEqual(await visibleRow(task),anchor);
    if (!phone) for (const size of widths) {
      await resize(size);
      const [text,offset] = await visibleRow(task);
      assert.equal(text,anchor[0]);
      assert(Math.abs(offset-anchor[1])<=1,'Keep the visible message and its offset');
      await count(2);
    }
    if (process.env.UNREAD_SHOTS) await page.screenshot({path:path.join(process.env.UNREAD_SHOTS,phone?'phone.png':'desktop.png')});
    await bubble.click();
    await count(0);
    assert(await bottom(task));
    await up(task,200);
    rows[1].push(reply('One more'));
    await refresh();
    await count(1);
    await page.evaluate(()=>{ location.hash='t/T-0002'; });
    await page.waitForFunction(()=>TP.id==='T-0002');
    await count(0);
    await page.evaluate(id => { location.hash = sessHash('mac',id) + '?tab=chat'; },sessions[0].id);
    await chat.getByText('Complete answer',{exact:true}).waitFor();
    assert(await bottom(chat));
    const pos = await up(chat,55);
    rows[0].push(reply('Single chat'));
    await refresh();
    await count(1);
    assert.equal(await chat.evaluate(el=>el.scrollTop),pos);
    await page.evaluate(()=>loadEarlier());
    await count(1);
    await chat.getByText('Answer 0',{exact:true}).waitFor();
    await chat.evaluate(el=>{el.scrollTop=el.scrollHeight;});
    await bubble.waitFor({state:'hidden'});
    rows[0].push(reply('Follow again'));
    await refresh();
    assert(await bottom(chat));
    await count(0);
    await up(chat,400);
    rows[0].push(reply('Old scope'));
    await refresh();
    await count(1);
    await page.evaluate(id=>{ location.hash = sessHash('mac',id,'T-0001','agy'); },sessions[0].id);
    await page.waitForFunction(()=>activeTaskTimeline()?.history.snapshot().sources.every(s=>s.loaded));
    await chat.getByText('One more',{exact:true}).waitFor();
    await count(0);
    await up(chat,70);
    rows[0].push(reply('Merged 1'));
    rows[1].push(reply('Merged 2'));
    await refresh();
    await count(2);
    await page.evaluate(()=>loadEarlier());
    await count(2);
    await bubble.click();
    assert(await bottom(chat));
    await count(0);
    assert.deepEqual(errors,[]);
    console.log(phone ? 'Mobile' : 'Desktop','OK: reading position, new replies, stream, history, switch, and resume following');
  } finally { if (errors.length) console.error(errors); await context.close(); }
}
(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH||undefined,chromiumSandbox:true,
    headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run','--disable-default-apps']});
  try { await run(browser,false); await run(browser,true); } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
