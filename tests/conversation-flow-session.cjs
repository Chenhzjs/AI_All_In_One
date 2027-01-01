'use strict';
// Exercise task-scoped session tabs with a synthetic Hub. No real session or network access.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://session-flow.invalid';

async function run(browser) {
  const context = await browser.newContext({serviceWorkers:'block', viewport:{width:1440,height:900}});
  const page = await context.newPage(), errors = [];
  page.setDefaultTimeout(6000);
  page.on('pageerror', e => errors.push(e.message));
  const now = Math.floor(Date.now()/1000)-100;
  const tasks = ['布局检查','文案检查'].map((title,i) => ({
    id:'T-000'+(i+3), title, project:'demo', status:'in_progress', context_sharing:'on',
    tags:[], activity:[], checklist:[], acceptance:[]
  }));
  const sessions = ['codex','agy','claude'].map((agent,i) => ({
    id:'tmux:%'+(i+1), node:'mac', name:agent, kind:'tmux', agent, is_agent:true, state:'idle',
    cwd:'/test/projects/demo', task_ids:[tasks[i===2 ? 1 : 0].id]
  }));
  const members = sessions.map(s => ({...s, id:'member-'+s.agent, session:s.id, label:s.name,
    handle:'@'+s.name, preset:s.agent, readable:true}));
  const prefix = '@sample-team-example-verylongsharedprefix';
  Object.assign(members[0],{handle:prefix+'-a',role:'coder1'});
  Object.assign(members[1],{handle:prefix+'-b',role:'coder2'});
  const texts = ['检查页面排版','核对移动端字号','完善标题用词'];
  const histories = texts.map((text,i) => [
    {role:'user',text,ts:new Date((now+i*10)*1000).toISOString()},
    {role:'assistant',text:'已完成'+text,ts:new Date((now+i*10+1)*1000).toISOString()}
  ]);
  // This delivered exchange predates the loaded messages. Only the routing index can provide it.
  const exchange = {id:'q000000000001', from:members[0].handle, to:members[1].handle,
    sender_id:members[0].id, recipient_id:members[1].id, sender_agent:'codex', recipient_agent:'agy',
    created:now-30, updated:now-10, status:'delivered', direction:'reply', detail:'', dismissed:false};
  const api = {
    '/api/hub':{network:false,desktop_apps:false}, '/api/tasks':tasks, '/api/sessions':sessions,
    '/api/projects':[{slug:'demo',title:'Demo',tasks:2,open:2,by_status:{in_progress:2}}],
    '/api/nodes':[{name:'mac',hostname:'example',workspace:'/test',tmux:true,gui:[],presets:sessions.map(s=>s.agent)}],
    '/api/handoffs':[], '/api/stats':[], '/api/history':[], '/api/shares':{spaces:[],nodes:[]},
    '/api/calls':{active:[],recent:[]}, '/api/fs':{items:[]}, '/api/settings/translation':{enabled:false},
    '/api/tasks/T-0003/chats':{participants:members.slice(0,2),linked_chats:[],
      collaboration:{exchanges:[exchange],claims:[],conflicts:[]}},
    '/api/tasks/T-0004/chats':{participants:members.slice(2),linked_chats:[],
      collaboration:{exchanges:[],claims:[],conflicts:[]}}
  };
  await context.route('**/*', route => {
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    if (url.origin===origin && req.method()==='GET') {
      if (key==='/api/changes') {
        if (url.searchParams.get('since')==='1') return;
        return route.fulfill({json:{rev:1}});
      }
      if (Object.hasOwn(api,key)) return route.fulfill({json:api[key]});
      const i = sessions.findIndex(s => key==='/api/nodes/mac/sessions/'+s.id);
      if (i!==-1) {
        const session = sessions[i], params = url.searchParams;
        if (params.get('task_id')!==session.task_ids[0] || params.get('participant')!==members[i].id)
          errors.push('Unexpected session scope: '+url.search);
        const first = Number(params.get('since')||0);
        return route.fulfill({json:{session, state:'idle', messages:histories[i].slice(first), first,
          total:histories[i].length,has_more:false,screen:'Synthetic terminal',screen_hash:'demo'}});
      }
      const file = path.join(root,key==='/' ? 'index.html' : key);
      if (file.startsWith(root+path.sep) && fs.existsSync(file) && fs.statSync(file).isFile()) return route.fulfill({path:file});
    }
    errors.push(req.method()+' '+key);
    return route.abort();
  });
  const panel = page.locator('#s-flow'), toggle = page.locator('#s-flow-toggle');
  const rows = kind => panel.locator('.flow-row[data-kind="'+kind+'"]');
  const openTask = async i => {
    const s = sessions[i];
    await page.goto(origin+'/#s/mac/'+encodeURIComponent(s.id)+'?task='+s.task_ids[0]+'&participant='+members[i].id,
      {waitUntil:'domcontentloaded'});
    await page.locator('#chat').getByText(texts[i],{exact:true}).first().waitFor();
    await toggle.waitFor();
    if (await toggle.getAttribute('aria-expanded')==='false') await toggle.click();
    await panel.waitFor();
    await rows('direct').filter({hasText:texts[i]}).waitFor();
  };
  const checkFirst = async () => {
    await rows('direct').filter({hasText:texts[1]}).waitFor();
    assert.equal(await rows('direct').count(),2);
    assert.equal(await rows('question').count(),1);
    assert.equal(await rows('reply').count(),1);
    assert.equal(await rows('reply').locator('.flow-line strong').textContent(),prefix+'-b · coder2 → '+prefix+'-a · coder1');
    for (const m of members.slice(0,2)) {
      const lane = panel.locator('[data-lane="member:'+m.id+'"]');
      assert.equal((await lane.textContent()).trim(),m.handle+' · '+m.role);
      assert((await lane.getAttribute('title')).startsWith(m.handle+' · '+m.role+' · '));
    }
    // Long identities can wrap, including the distinguishing suffix. No ellipsis or cropped lines.
    assert(await panel.locator('[data-lane]>span:last-child, .flow-line strong, .flow-line strong>span').evaluateAll(els =>
      els.every(el => el.scrollWidth<=el.clientWidth+1 && el.scrollHeight<=el.clientHeight+1)));
    assert.equal(await toggle.getAttribute('aria-expanded'),'true');
    assert(!(await panel.innerText()).includes(texts[2]));
  };
  try {
    await openTask(0);
    await checkFirst();
    // Exercise the toggle explicitly even if the wide layout initially opened the flow.
    await toggle.click();
    await panel.waitFor({state:'hidden'});
    await toggle.click();
    await checkFirst();
    await page.locator('#tabs [data-tab="screen"]').click();
    await page.locator('#screen-wrap').waitFor();
    await toggle.waitFor({state:'hidden'});
    await panel.waitFor({state:'hidden'});
    await page.locator('#tabs [data-tab="chat"]').click();
    await toggle.waitFor();
    await panel.waitFor();
    await checkFirst();
    await openTask(2);
    assert.equal(await rows('direct').count(),1);
    assert.equal(await rows('question').count(),0);
    assert.equal(await rows('reply').count(),0);
    for (const text of texts.slice(0,2)) assert(!(await panel.textContent()).includes(text));
    assert.deepEqual(errors,[]);
    console.log('desktop OK: scoped session flow, multi-agent messages, exchanges, terminal tabs and task changes');
  } finally {
    if (errors.length) console.error(errors);
    await context.close();
  }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined, chromiumSandbox:true,
    headless:true, args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { await run(browser); }
  finally { await browser.close(); }
})().catch(e => {console.error(e);process.exitCode=1;});
