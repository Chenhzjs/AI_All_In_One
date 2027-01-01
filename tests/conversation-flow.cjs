'use strict';
// The flow must reuse the current task's roster and pages. No real requests, chat logs or terminals.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://conversation-flow.invalid';

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block', colorScheme:phone ? 'dark' : 'light',
    viewport:phone ? {width:390,height:844} : {width:1440,height:900}});
  const page = await context.newPage(), errors = [];
  page.setDefaultTimeout(6000);
  page.on('pageerror', err => errors.push(err.message));
  const now = Math.floor(Date.now()/1000)-120;
  const note = {task:'T-0003', from:'codex', to:'agy', from_node:'mac', to_node:'mac',
    rel:'handoffs/example.md', note:'移交页面设计', title:'设计交接', mtime:now+25};
  const task = {id:note.task, project:'example', title:'移动端布局', status:'in_progress', context_sharing:'on',
    tags:[], activity:[{kind:'handoff', text:'Handoff codex@mac → agy@mac ('+note.rel+')'}], checklist:[], acceptance:[]};
  const members = ['leader','reviewer','gemini'].map((label,i) => ({
    id:'member-'+i, session:'tmux:%'+(i+1), kind:'tmux', node:'mac', readable:true, state:'idle',
    agent:i===2 ? 'agy' : 'codex', label, handle:'@'+label, role:['coder1','coder2',''][i], lead:!i
  }));
  const sessions = members.map(m => ({node:m.node, agent:m.agent, id:m.session, name:m.label, kind:m.kind,
    is_agent:true, state:m.state, task_ids:[task.id], cwd:'/example/projects/example'}));
  const relay = {id:'q000000000001', from:members[0].handle, to:members[1].handle, status:'delivered',
    sender_id:members[0].id, recipient_id:members[1].id, sender_agent:'codex', recipient_agent:'codex',
    direction:'reply', created:now+5, updated:now+10, detail:'', dismissed:false};
  const msg = (sec,role,text,extra={}) => ({ts:new Date((now+sec)*1000).toISOString(),role,text,...extra});
  const relayMessage = (sec,kind,route,text) => msg(sec,'user',
    `[AIHub ${kind} ${relay.id} · ${task.id} · ${route}]\n${text}\n\n[AIHub relay] synthetic-routing-footer`);
  const answer = '已核对按钮位置';
  const logs = [
    [msg(1,'user','检查页面排版 <img src=x onerror="document.body.dataset.injected=1">'),
     msg(2,'assistant','synthetic-progress',{phase:'commentary'}), msg(3,'tool','synthetic-tool-output'),
     relayMessage(10,'reply','@reviewer → @leader',answer), msg(12,'assistant','排版检查完成')],
    [relayMessage(5,'question','@leader → @reviewer','复核按钮位置'), msg(9,'assistant',answer),
     msg(15,'user','单独检查字号'), msg(18,'assistant','字号符合要求')],
    [msg(20,'user','画一张示意图'), msg(22,'assistant','示意图已生成\n\n'+'这是一段用于测试定位的长正文。\n\n'.repeat(35))]
  ];
  const api = {
    '/api/hub':{network:false,desktop_apps:false}, '/api/tasks':[task], '/api/sessions':sessions,
    '/api/projects':[{slug:'example',title:'Example',tasks:1,open:1,by_status:{in_progress:1}}],
    '/api/nodes':[{name:'mac',hostname:'example',workspace:'/example',tmux:true,gui:[],presets:['codex','agy']}],
    '/api/handoffs':[note,{...note,task:'T-0004',rel:'handoffs/other.md',title:'other-task',note:'other-task'}],
    '/api/calls':{active:[],recent:[]}, '/api/settings/translation':{enabled:false}, '/api/fs':{items:[]},
    '/api/history':[], '/api/stats':[], '/api/shares':{spaces:[],nodes:[]},
    '/api/tasks/T-0003/chats':{participants:members,linked_chats:[],
      collaboration:{exchanges:[relay],flow_exchanges:[relay],claims:[],conflicts:[]}}
  };
  const logPath = i => '/api/nodes/mac/sessions/'+members[i].session;
  function update(i) {
    api[logPath(i)] = {session:sessions[i],state:'idle',messages:logs[i],first:0,total:logs[i].length,has_more:false};
  }
  members.forEach((_,i) => update(i));
  await context.route('**/*', route => {
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    if (url.origin === origin && req.method()==='GET') {
      if (key==='/api/changes') {
        if (url.searchParams.get('since')==='1') return;
        return route.fulfill({json:{rev:1}});
      }
      if (Object.hasOwn(api,key)) {
        const i = members.findIndex((_,index) => key===logPath(index));
        if (i>=0 && (url.searchParams.get('task_id')!==task.id || url.searchParams.get('participant')!==members[i].id))
          errors.push('out-of-scope read: '+key);
        return route.fulfill({json:api[key]});
      }
      const file = path.join(root,key==='/' ? 'index.html' : key);
      if (file.startsWith(root+path.sep) && fs.existsSync(file) && fs.statSync(file).isFile()) return route.fulfill({path:file});
    }
    errors.push(req.method()+' '+key);
    return route.abort();
  });

  const panel = page.locator('#tp-flow'), toggle = page.locator('#tp-flow-toggle'), close = page.locator('#tp-flow-close');
  const rows = kind => panel.locator('.flow-row[data-kind="'+kind+'"]');
  const chat = page.locator('#tp-chat'), first = chat.locator('[data-task-message="member-0:0"]');
  const inView = () => first.evaluate(el => {
    const viewport = el.closest('#tp-chat').getBoundingClientRect(), rect = el.getBoundingClientRect();
    return rect.top < viewport.bottom && rect.bottom > viewport.top;
  });
  const expanded = async open => {
    await panel.waitFor({state:open ? 'visible' : 'hidden'});
    assert.equal(await toggle.getAttribute('aria-expanded'),String(open));
  };
  try {
    await page.goto(origin+'/#t/'+task.id,{waitUntil:'domcontentloaded'});
    await first.waitFor();
    assert.deepEqual(await page.locator('#tp-chat .tp-exchange summary b').allTextContents(),
      ['Question · @leader · coder1 → @reviewer · coder2','Reply · @reviewer · coder2 → @leader · coder1']);
    assert.equal(await page.locator('#tp-relay .tp-relay-row b').first().textContent(),'@reviewer · coder2 → @leader · coder1');
    await expanded(!phone);
    if (phone) { await toggle.click(); await expanded(true); }
    await rows('direct').nth(2).waitFor();
    const check = async () => {
      assert.equal(await rows('direct').count(),3);
      for (const text of ['检查页面排版','单独检查字号','画一张示意图'])
        assert.equal(await rows('direct').filter({hasText:text}).count(),1);
      assert.equal(await rows('question').count(),1);
      assert.match(await rows('question').innerText(),/复核按钮位置/);
      assert.equal(await rows('question').locator('.flow-line strong').textContent(),'@leader · coder1 → @reviewer · coder2');
      assert.match(await rows('question').getAttribute('title'),/^@leader · coder1 → @reviewer · coder2 · Assignment/);
      assert.equal(await rows('question').locator('.agent-role').count(),2);
      assert.equal(await panel.locator('[data-lane="member:member-0"]').getAttribute('title'),'@leader · coder1 · Codex %1');
      assert.equal((await panel.locator('[data-lane="member:member-2"]').textContent()).trim(),'@gemini');
      assert.equal(await rows('reply').count(),1);
      assert.equal(await rows('reply').locator('.flow-line strong').textContent(),'@reviewer · coder2 → @leader · coder1');
      assert.equal(await rows('answer').filter({hasText:'字号符合要求'}).count(),1);
      assert.equal(await rows('handoff').count(),1);
      assert.equal(await rows('handoff').locator('.flow-line strong').textContent(),'Codex → Gemini');
      assert.doesNotMatch(await panel.innerText(),/other-task|synthetic-progress|synthetic-tool-output|synthetic-routing-footer/);
      assert.equal(await panel.locator('script,[onerror]').count(),0);
      assert(!await page.evaluate(() => document.body.dataset.injected));
      assert(await panel.evaluate(el => el.getBoundingClientRect().right<=innerWidth+1
        && el.getBoundingClientRect().left>=-1 && document.documentElement.scrollWidth<=innerWidth+1));
      if (!phone) assert((await chat.boundingBox()).x+(await chat.boundingBox()).width <= (await panel.boundingBox()).x+1);
    };
    await check();
    const branch = async kind => rows(kind).first().evaluate(row=>{
      const line=row.querySelector(".flow-branch");
      const start=line.getPointAtLength(0), end=line.getPointAtLength(line.getTotalLength());
      return {a:start.x,b:end.x,color:line.getAttribute("stroke"),down:end.y>start.y,
        joins:Math.abs(end.x-Number(row.querySelector(".flow-node").getAttribute("cx")))<0.01};
    });
    const ask=await branch('question'), returnPath=await branch('reply');
    assert(ask.down && ask.joins && returnPath.down && returnPath.joins);
    assert(ask.a===returnPath.b && ask.b===returnPath.a && ask.color!==returnPath.color);
    await rows('question').click();
    if (await toggle.getAttribute('aria-expanded')==='false') await toggle.click();
    assert(await rows('reply').evaluate(el=>el.classList.contains('flow-related')));
    await panel.locator('[data-mode=mine]').click();
    assert.equal(await rows('direct').count(),3);
    assert.equal(await rows('question').count(),0);
    await panel.locator('[data-mode=team]').click();
    assert.equal(await rows('direct').count(),0);
    assert.equal(await rows('question').count(),1);
    assert.equal((await branch('question')).color,ask.color);
    await panel.locator('[data-mode=all]').click();
    await panel.locator('[data-lane="member:member-1"]').click();
    assert.equal((await panel.locator('.flow-filter button').textContent()).trim(),'@reviewer · coder2');
    assert.equal(await rows('direct').count(),1);
    assert.equal(await rows('reply').count(),1);
    await panel.locator('.flow-filter button').click();
    await page.evaluate(() => pollTaskPage());
    await check();
    if (process.env.FLOW_SHOTS)
      await page.screenshot({path:path.join(process.env.FLOW_SHOTS,phone ? 'flow-mobile.png' : 'flow.png')});
    await chat.evaluate(el => { el.scrollTop = el.scrollHeight; });
    assert(!await inView());
    await rows('direct').filter({hasText:'检查页面排版'}).click();
    await page.waitForFunction(() => {
      const chat = document.querySelector('#tp-chat');
      const row = chat.querySelector('[data-task-message="member-0:0"]');
      return row.getBoundingClientRect().top < chat.getBoundingClientRect().bottom;
    });
    assert(await inView());
    if (await toggle.getAttribute('aria-expanded')==='false') await toggle.click();
    await expanded(true);
    logs[2].push(msg(30,'user','核对颜色对比度'));
    update(2);
    await page.evaluate(() => pollTaskPage());
    await rows('direct').filter({hasText:'核对颜色对比度'}).waitFor();
    assert.equal(await rows('direct').count(),4);
    // The direction of an unconfirmed return must not turn into a second assignment.
    const graph = await page.evaluate(() => {
      const [lead,reviewer,gemini] = TP.members;
      const task=tpTask(), pages=new Map();
      const source=(m,messages)=>pages.set(m.id,{first:0,messages:messages.map(([role,text],i)=>({ts:i+5,role,text}))});
      source(reviewer,[
        ['user','[AIHub question q123 · T-0003 · @leader → @reviewer]\ncheck the tests'],
        ['assistant','draft answer'],
        ['user','[AIHub question q456 · T-9999 · @leader → @reviewer]\nother task'],
        ['assistant','other task answer'],
        ['user','[AIHub guidance a1] Continue the same task T-0003.\n\nreview the chart'],
        ['assistant','chart reviewed']
      ]);
      source(gemini,[
        ['user','[AIHub task T-0003] [t-0003-agy-1234]\n\nTask file: demo.md\nScope: 限本项目及本次委派。\n\nverify the report\n\n[AIHub task context: T-0003] gemini | leader 委派\nReturn address hidden.'],
        ['user','[AIHub discussion dabcdef123456-1 · T-0003 · gemini]\nTopic'],
        ['assistant','table answer']
      ]);
      const routes = [{id:'q123',from:'@leader',to:'@reviewer',direction:'reply',status:'blocked',
        sender_id:lead.id,recipient_id:reviewer.id,created:5,updated:6}];
      const discussion = {id:'dabcdef123456',members:[gemini],messages:[
        {author:gemini.id,ts:11,text:'table answer'},
        {author:'user',ts:12,text:'review the chart',context:true},
        {author:'user',ts:13,text:'table comment'}]};
      const events = t=>conversationFlow(t,TP.members,pages,routes,discussion,[]).rows.map(r=>
        [r.kind,r.from.name,r.to?.name,r.text]);
      const aliases = [{...lead,default_label:'Writer',handle:'@writer-mac'},{...reviewer,default_label:'Writer',handle:'@writer'},gemini];
      const history = new Map([[gemini.id,{messages:[
        {ts:1,role:'user',text:'[AIHub question q123 · T-0003 · writer → gemini]\ncheck'},
        {ts:2,role:'user',text:'[AIHub question q456 · T-0003 · former → gemini]\ncheck again'}
      ]}]]);
      const named = conversationFlow(task,aliases,history,[],null,[]).rows.map(r=>[r.from.name,r.to.name]);
      return [events(task),events({...task,context_sharing:'off'}),named];
    });
    assert.deepEqual(graph[0].filter(x=>x[0]==='question'),[
      ['question','@leader · coder1','@reviewer · coder2','check the tests'],['question','@leader · coder1','@gemini','verify the report']]);
    assert.equal(graph[0].filter(x=>x[0]==='discussion').length,2);
    assert(!graph[0].some(x=>x[0]==='reply'||/other task|hidden/.test(x[3])));
    assert.deepEqual(graph[1].map(x=>x[0]),['direct','answer']);
    assert.deepEqual(graph[2],[['@writer · coder2','@gemini'],['@former','@gemini']]);
    // Role changes refresh the filter, rows and tooltip without changing the selected member.
    const lane = panel.locator('[data-lane="member:member-1"]');
    await lane.click();
    members[1].role = 'frontend';
    await page.evaluate(()=>pollTaskPage());
    await panel.locator('.flow-filter button').filter({hasText:'@reviewer · frontend'}).waitFor();
    assert.equal(await lane.getAttribute('title'),'@reviewer · frontend · Codex %2');
    assert.equal(await rows('reply').locator('.flow-line strong').textContent(),'@reviewer · frontend → @leader · coder1');
    await panel.locator('.flow-filter button').click();
    // Prepend one scoped history page, keep it across a normal tail refresh,
    // and preserve the reader's position while another reply arrives.
    const list=panel.locator('.flow-list');
    const tail=api[logPath(1)];
    api[logPath(1)]={...tail,first:2,total:tail.total+2,has_more:true};
    await page.route('**/api/nodes/mac/sessions/**',route=>{
      const url=new URL(route.request().url());
      if(decodeURIComponent(url.pathname)!==logPath(1)||!url.searchParams.has('before'))return route.fallback();
      assert.equal(url.searchParams.get('before'),'2');
      return route.fulfill({json:{...tail,total:tail.total+2,first:0,has_more:false,
        messages:[msg(-20,'user','先检查字体'),msg(-10,'assistant','字体已核对')]}});
    });
    await page.evaluate(()=>pollTaskPage());
    await panel.locator('.flow-earlier').click();
    await rows('direct').filter({hasText:'先检查字体'}).waitFor();
    await list.evaluate(el=>el.scrollTop=0);
    logs[2].push(msg(34,'assistant','颜色检查完成'));
    update(2);
    await page.evaluate(()=>pollTaskPage());
    assert.equal(await rows('direct').filter({hasText:'先检查字体'}).count(),1);
    assert.equal(await list.evaluate(el=>el.scrollTop),0);
    await panel.locator('.flow-latest').click();
    await close.click();
    await expanded(false);
    await page.reload({waitUntil:'domcontentloaded'});
    await first.waitFor();
    await expanded(false);
    await toggle.click();
    await expanded(true);
    await rows('direct').filter({hasText:'核对颜色对比度'}).waitFor();
    assert.deepEqual(errors,[]);
    console.log(phone ? 'mobile' : 'desktop','OK: direct messages, relay, answers, task scope, live refresh, navigation and collapse');
  } finally {
    if (errors.length) console.error(errors);
    await context.close();
  }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined,chromiumSandbox:true,
    headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { for (const phone of [false,true]) await run(browser,phone); }
  finally { await browser.close(); }
})().catch(e => {console.error(e);process.exitCode=1;});
