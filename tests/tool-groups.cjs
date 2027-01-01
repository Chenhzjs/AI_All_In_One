'use strict';
// Interleaved native tool logs from two distinct Codex participants. No live Hub.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://tool-groups.invalid';

async function run(browser, sessionView) {
  const context = await browser.newContext({serviceWorkers:'block', viewport:{width:1440,height:900}});
  const page = await context.newPage(), errors = [];
  page.setDefaultTimeout(8000);
  page.on('pageerror', error => errors.push(error.message));
  const task = {id:'T-0003', title:'检查导航', project:'demo', status:'in_progress',
    context_sharing:'on', tags:[], activity:[], checklist:[], acceptance:[]};
  const sessions = ['codex-a','codex-b'].map((name,i)=>({
    id:'tmux:%'+(i+1), node:'mac', name, kind:'tmux', agent:'codex', is_agent:true, state:'busy',
    cwd:'/workspace/projects/demo', task_ids:[task.id], conversation:'codex:example-'+i
  }));
  const members = sessions.map((s,i)=>({...s, id:String(i+1).repeat(32), session:s.id, label:s.name,
    handle:'@'+s.name, role:'coder'+(i+1), preset:'codex', readable:true, lead:i===0, followups:['steer','queue']}));
  const api = {
    '/api/hub':{network:false,desktop_apps:false}, '/api/tasks':[task], '/api/sessions':sessions,
    '/api/projects':[{slug:'demo',title:'Demo',tasks:1,open:1,by_status:{in_progress:1}}],
    '/api/nodes':[{name:'mac',hostname:'example',workspace:'/workspace',tmux:true,gui:[],presets:['codex']}],
    '/api/handoffs':[], '/api/stats':[], '/api/history':[], '/api/shares':{spaces:[],nodes:[]},
    '/api/calls':{active:[],recent:[]}, '/api/fs':{items:[]}, '/api/settings/translation':{enabled:false},
    '/api/tasks/T-0003/chats':{participants:members,linked_chats:[],collaboration:{exchanges:[],claims:[],conflicts:[]}}
  };
  const histories = [[],[]];
  let releaseUpdate, updateSent = false;
  const deployed = new Promise(resolve => { releaseUpdate = resolve; });
  let time = Date.now()-90000;
  function append(i,role,text) {
    histories[i].push({role,text,ts:new Date(time+=500).toISOString()});
  }
  const action = (i,n) => 'Read '+(i ? 'menu' : 'nav')+'-'+n+'.js\nline '+n+' <sample>';
  function pair(n, order=[0,1]) {
    for (const i of order) append(i,'tool',action(i,n));
  }
  append(0,'user','请分别检查菜单和导航。');
  append(0,'assistant',Array.from({length:34},(_,i)=>'检查项 '+(i+1)).join('\n\n'));
  pair(1);
  pair(2);
  await context.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    if (url.origin===origin && req.method()==='GET') {
      if (key==='/api/changes') {
        if (url.searchParams.get('since')!=='1') return route.fulfill({json:{rev:1,ui_revision:'one'}});
        if (updateSent || sessionView) return;
        updateSent = true;
        await deployed;
        return route.fulfill({json:{rev:1,ui_revision:'two'}});
      }
      if (Object.hasOwn(api,key)) return route.fulfill({json:api[key]});
      const i = sessions.findIndex(s=>key==='/api/nodes/mac/sessions/'+s.id);
      if (i!==-1) {
        const session = sessions[i], params = url.searchParams;
        if (params.get('task_id')!==task.id || params.get('participant')!==members[i].id)
          errors.push('Unexpected participant scope '+url.search);
        const first = params.has('since') ? Number(params.get('since')) : Math.max(0,histories[i].length-80);
        return route.fulfill({json:{session,state:session.state,messages:histories[i].slice(first),
          first,total:histories[i].length,has_more:false,screen:'Synthetic terminal',screen_hash:'demo'}});
      }
      const file = path.join(root,key==='/' ? 'index.html' : key);
      if (file.startsWith(root+path.sep) && fs.existsSync(file) && fs.statSync(file).isFile())
        return route.fulfill({path:file});
    }
    errors.push(req.method()+' '+key);
    return route.abort();
  });
  const view = sessionView ? 'session' : 'task', id = sessionView ? 'chat' : 'tp-chat';
  const chat = page.locator('#'+id), groups = chat.locator('details.tools[data-participant]');
  const badge = page.locator('.chat-unread[aria-controls="'+id+'"]');
  const waitForPair = n => Promise.all(members.map((_,i)=>
    groups.locator('summary .last').filter({hasText:action(i,n).split('\n')[0]}).waitFor({state:'attached'})));
  async function check(expected) {
    assert.deepEqual(await groups.evaluateAll(rows=>rows.map(row=>row.dataset.participant)),
      expected.map(([i])=>members[i].id),view+' must order rows by first action per participant in each block');
    for (const [index,[i,numbers]] of expected.entries()) {
      const row = groups.nth(index);
      assert.equal(await row.locator('.tool-owner').textContent(),members[i].handle+' · '+members[i].role+' ·');
      assert.deepEqual(await row.locator('ol li').allTextContents(),numbers.map(n=>action(i,n)));
      assert.equal(await row.locator('summary .last').textContent(),action(i,numbers.at(-1)).split('\n')[0]);
    }
  }
  try {
    const route = sessionView ? 's/mac/'+encodeURIComponent(sessions[0].id)+'?task='+task.id+'&participant='+members[0].id
      : 't/'+task.id;
    await page.goto(origin+'/#'+route,{waitUntil:'domcontentloaded'});
    await waitForPair(2);
    await check([[0,[1,2]],[1,[1,2]]]);
    const first = groups.first(), second = groups.nth(1);
    await first.locator('summary').click();
    const opened = await first.elementHandle(), collapsed = await second.elementHandle();
    await chat.evaluate(el=>{el.scrollTop = 0;});
    assert(await chat.evaluate(el=>el.scrollHeight-el.clientHeight-el.scrollTop>100));
    pair(3);
    await waitForPair(3);
    await check([[0,[1,2,3]],[1,[1,2,3]]]);
    assert(await first.evaluate((el,old)=>el===old && el.open,opened),view+' replaced or closed an expanded tool group');
    assert(await second.evaluate((el,old)=>el===old && !el.open,collapsed),view+' replaced the second tool group');
    assert(await badge.isHidden(),view+' counted tools as new messages');

    // A real answer splits the block for both agents. B acts first this time.
    const reply = '第一轮检查完成。';
    append(0,'assistant',reply);
    pair(4,[1,0]);
    pair(5);
    await waitForPair(5);
    await check([[0,[1,2,3]],[1,[1,2,3]],[1,[4,5]],[0,[4,5]]]);
    const sequence = await chat.locator('details.tools[data-participant], .turn.assistant[data-participant]')
      .evaluateAll(rows=>rows.map(row=>row.matches('details') ? row.dataset.participant : row.textContent));
    assert(sequence.at(-3).includes(reply),view+' moved a tool group across an answer');
    await badge.waitFor();
    assert.equal(await badge.locator('span').textContent(),'1 条新消息');
    pair(6);
    await waitForPair(6);
    await check([[0,[1,2,3]],[1,[1,2,3]],[1,[4,5,6]],[0,[4,5,6]]]);
    assert.equal(await badge.locator('span').textContent(),'1 条新消息');
    if (!sessionView) {
      await chat.evaluate(el=>{el.scrollTop = el.scrollHeight;});
      const tail = await groups.last().elementHandle();
      for (let n=7;n<=85;++n) pair(n);
      await waitForPair(85);
      assert(await groups.last().evaluate((el,old)=>el===old,tail),'Rolling history replaced an active group');
      for (const row of [groups.last(), groups.nth(-2)]) {
        assert.equal(await row.locator('ol li').count(),82);
        assert.equal(await row.locator('.tool-count').textContent(),'82 tool calls');
      }
      assert(await badge.isHidden());
      // A deploy may change the JS without changing the conversation revision.
      // Keep the open page running and preserve the draft until the user reloads.
      const draft=page.locator('#tp-input'), notice=page.locator('[data-ui-reload]');
      await draft.fill('先保留这条草稿');
      assert.equal(await notice.count(),0);
      releaseUpdate();
      await notice.waitFor();
      assert.equal(await draft.inputValue(),'先保留这条草稿');
      await page.locator('[data-ui-later]').click();
      assert.equal(await notice.count(),0);

      // Seven uneven bursts after a text boundary must stay in just two rows,
      // even when only one participant has new calls in each poll.
      append(0,'assistant','再检查一遍。');
      const counts=[0,0];
      for (const [i,size] of [[0,1],[1,5],[0,1],[1,1],[0,1],[1,1],[0,3]]) {
        for (let j=0;j<size;j++) append(i,'tool',action(i,100+(++counts[i])));
        const row = groups.locator('summary .last').filter({hasText:action(i,100+counts[i]).split('\n')[0]});
        await row.waitFor({state:'attached'});
        const block = chat.locator('.turn.assistant').last().locator('xpath=following-sibling::details[@data-call-group]');
        assert.deepEqual(await block.locator('.tool-count').allTextContents(),
          counts.filter(Boolean).map(n=>n+' tool call'+(n>1?'s':'')));
      }
      assert.equal(await draft.inputValue(),'先保留这条草稿');
    }
    assert.deepEqual(errors,[]);
    console.log(view+' OK: interleaved tools, stable details, message boundaries and unread counts');
  } finally {
    if (errors.length) console.error(errors);
    await context.close();
  }
}

(async()=>{
  const browser=await chromium.launch({executablePath:process.env.CHROME_PATH||undefined,chromiumSandbox:true,
    headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { await run(browser,false); await run(browser,true); }
  finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1;});
