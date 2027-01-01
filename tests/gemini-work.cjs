'use strict';
// Use only a synthetic Gemini transcript. No agent, terminal or running server is involved.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://gemini-work.invalid';

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block', colorScheme:phone ? 'dark' : 'light',
    viewport:phone ? {width:390, height:844} : {width:1440, height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(8000);
  const tasks = ['DemoApp', 'Other task'].map((title,i) => ({id:'T-000'+(i+2), title, project:'demo',
    status:'in_progress', priority:'medium', tags:[], activity:[], checklist:[], acceptance:[],
    description:'Check the mobile layout', updated:'2026-12-17 14:42'}));
  const sessions = ['codex','agy'].map((agent,i) => ({id:'tmux:%'+(i+1), agent, node:'mac', is_agent:true,
    kind:'tmux', name:'terminal-'+i, state:'idle', cwd:'/test/projects/demo', task_ids:['T-0002']}));
  const members = sessions.map(s => ({...s, id:s.agent, session:s.id, readable:true, preset:s.agent,
    label:s.agent, handle:'@'+s.agent, lead:false, can_lead:true}));
  const agy = members[1];
  const api = {
    '/api/hub':{network:false,desktop_apps:false}, '/api/tasks':tasks, '/api/sessions':sessions,
    '/api/nodes':[{name:'mac',hostname:'test',workspace:'/test',tmux:true,gui:[],presets:sessions.map(s=>s.agent)}],
    '/api/projects':[{slug:'demo',title:'Preview',tasks:2,open:2,by_status:{in_progress:2}}],
    '/api/calls':{active:[],recent:[]}, '/api/fs':{items:[]}, '/api/settings/translation':{enabled:false},
    '/api/handoffs':[], '/api/stats':[], '/api/history':[], '/api/shares':{spaces:[],nodes:[]},
    '/api/tasks/T-0002/chats':{participants:members,linked_chats:[]},
    '/api/tasks/T-0003/chats':{participants:[],linked_chats:[]},
    '/api/nodes/mac/sessions/tmux:%1':{session:sessions[0],state:'idle',first:0,total:2,
      messages:[{role:'user',text:'Other agent',ts:100},{role:'assistant',text:'Later reply from Codex',ts:106}]}
  };
  const user = (text,ts) => ({role:'user', text, ts});
  const reply = (text,ts) => ({role:'assistant', text, ts});
  const action = (label,detail,status='done') => ({label, detail, status, ts:new Date(Date.now()-5000).toISOString()});
  const first = {id:'abc', at:2, count:3, failed:0, elapsed_s:74,
    steps:[{title:'审查页面',status:'done'}, {title:'复核样式',status:'done'}, {title:'验证 <img src=x>',status:'in_progress'}],
    actions:[action('Read file','page.js'), action('Read file','page.css'), action('Update plan','')]};
  const history = {id:'old', at:0, count:1, failed:0, steps:[], actions:[action('Read file','older.md')]};
  const logs = [user('Previous question',1),reply('Previous answer',2),user('检查手机布局',101)];
  const work = [history,first];
  const live = {session:sessions[1], transcript:'log', messages_revision:'v1', screen:null, draft:'正在核对测试结果。',
    activity:'Legacy activity'};
  const setState = v => { live.state = agy.state = sessions[1].state = v; };
  setState('busy');

  const errors = [];
  page.on('pageerror',e => errors.push(e.message));
  let onTail;  // Make changes only on an incremental read with no appended message.
  await context.route('**/*', async route => {
    const request = route.request(), url = new URL(request.url()), key = decodeURIComponent(url.pathname);
    const send = json => route.fulfill({json});
    if (url.origin !== origin || request.method() !== 'GET') { errors.push(request.url()); return route.abort(); }
    if (!key.startsWith('/api/')) {
      const file = path.join(root, key === '/' ? 'index.html' : key);
      if (!file.startsWith(root+'/') || !fs.existsSync(file)) return route.fulfill({status:404});
      return route.fulfill({path:file});
    }
    if (key === '/api/changes') {
      if (Number(url.searchParams.get('since')) !== 1) return send({rev:1});
      return;
    }
    if (key === '/api/nodes/mac/sessions/tmux:%1' && url.searchParams.get('since') === '2')
      return send({...api[key],first:2,messages:[]});
    if (key === '/api/nodes/mac/sessions/'+agy.session || key === '/api/nodes/mac/history') {
      const q = url.searchParams, since = q.get('since'), before = q.get('before');
      const start = before !== null ? 0 : since !== null ? Number(since) : 2;
      const end = before !== null ? Number(before) : logs.length;
      if (since !== null && start === end && onTail) { onTail(q); onTail = null; }
      const gemini_work_from = since !== null ? logs.findLastIndex(row => row.role === 'user') : undefined;
      const gemini_work = work.filter(row => row.at >= (gemini_work_from ?? start) && row.at < end);
      const preview = before === null ? live : {...live, draft:'', activity:''};
      return send({...preview, first:start, total:logs.length, has_more:start>0, messages:logs.slice(start,end), gemini_work, gemini_work_from});
    }
    if (Object.hasOwn(api,key)) return send(api[key]);
    errors.push(request.url());
    return route.fulfill({status:404});
  });
  const cards = sel => page.locator(sel+' details.tools.gemini-work');
  const visible = (el,str) => el.getByText(str, {exact:false}).filter({visible:true}).first().waitFor({state:'visible'});
  const refresh = () => page.evaluate(() => pollTaskPage());
  const task = cards('#tp-chat'), chat = cards('#chat');
  const progress = async (root, count, summary, merged=false) => {
    const line = page.locator(root+' .live-turn .live-activity');
    await line.filter({hasText:summary}).waitFor({state:'visible'});
    assert.match(await line.innerText(), new RegExp('\\b'+count+' tool calls?\\b','i'));
    const at = page.locator(root+' .live-turn time');
    assert.match(await at.innerText(), /^Last action (?:\d+m )?\d+s ago$/);
    if (merged) {
      // The original card is above another agent's reply. Progress must remain at the end.
      assert(await page.locator(root).evaluate(el => {
        const card = el.querySelector('.gw-live');
        const other = el.querySelector('[data-task-message="codex:1"]');
        const row = el.querySelector('.live-turn');
        return !!(card && other && row && card.compareDocumentPosition(other) & Node.DOCUMENT_POSITION_FOLLOWING
          && other.compareDocumentPosition(row) & Node.DOCUMENT_POSITION_FOLLOWING);
      }));
    }
  };
  const stopped = async root => {
    await page.locator(root+' .live-turn').waitFor({state:'detached'});
    assert.equal(await page.locator(root+' .gw-live').count(),0);
  };
  try {
    await page.goto(origin+'/#t/T-0002',{waitUntil:'domcontentloaded'});
    await task.waitFor();
    await progress('#tp-chat',3,'Update plan',true);
    assert.match(await task.locator('summary').innerText(), /2\s*\/\s*3 steps/i);
    await task.locator('summary').click();
    await visible(task,'page.css');
    await visible(task,'验证 <img src=x>');
    assert.equal(await task.locator('img').count(),0);
    assert.doesNotMatch(await page.innerText('#tp-chat'),/Legacy activity/);
    await visible(page.locator('#tp-chat .live-turn'),live.draft);
    onTail = q => {
      if (q.get('participant') !== agy.id || q.get('task_id') !== 'T-0002') errors.push('Unscoped task');
      first.count++;
      first.failed++;
      live.draft = '';
      first.actions.push({...action('Run command','npm test <script>danger()</script>','failed'),exit_code:1});
    };
    await visible(task,'npm test <script>danger()</script>');
    assert.equal(onTail,null);
    await progress('#tp-chat',4,'npm test',true);
    assert.match(await page.innerText('#tp-chat .live-activity'),/Failed/);
    assert.equal(await page.locator('#tp-chat .live-turn script').count(),0);
    assert.doesNotMatch(await page.innerText('#tp-chat .live-turn'),/正在核对测试结果|Legacy activity/);
    assert(await task.evaluate(el => el.open));
    assert.match(await task.locator('summary').innerText(), /4 tool calls/i);
    assert.match(await task.locator('summary').innerText(), /1 failed/i);
    assert.match(await task.innerText(), /exit\s+1/i);
    assert.equal(await task.locator('script').count(),0);
    assert(await page.locator('#tp-chat').evaluate(el => el.scrollWidth <= el.clientWidth+1));

    // Long action lists should stay put while the reader is browsing the middle.
    first.actions.push(...Array.from({length:24}, (_, i) => action('Read file', 'step'+i+'.md')));
    first.count = first.actions.length;
    await refresh();
    const list = task.locator('.gw-actions');
    await list.evaluate(el => { el.scrollTop = 28; });
    first.actions.push(action('Read file','step24.md'));
    first.count++;
    await refresh();
    assert.equal(await list.evaluate(el => el.scrollTop),28);
    first.steps[2].status = 'done';
    logs.push(reply('已定位标题高度限制。',102));
    live.draft = live.activity = '';
    setState('idle');
    await refresh();
    await stopped('#tp-chat');
    assert.equal(await task.count(),1);
    assert(await task.evaluate(el => el.open));
    const text = await page.innerText('#tp-chat');
    assert(text.indexOf('检查手机布局') < text.indexOf('page.js') && text.indexOf('page.js') < text.indexOf(logs[3].text));
    assert.doesNotMatch(text,/正在核对测试结果/);

    // A new relay has its own action list even within the same task.
    logs.push(user('[AIHub question q2 · T-0002 · @codex → @agy]\n再查一页。',103));
    const next = {id:'def', at:4, count:1, failed:0, steps:[], actions:[action('Read file','second.js')]};
    work.push(next);
    setState('busy');
    await refresh();
    assert.equal(await task.count(),2);
    await progress('#tp-chat',1,'second.js',true);
    await task.last().locator('summary').click();
    await visible(task.last(),'second.js');
    assert.doesNotMatch(await task.last().innerText(), /page.css/);
    assert.doesNotMatch(await task.first().innerText(), /second.js/);
    // An authoritative empty tail removes just its own card and falls back to activity.
    onTail = () => { work.pop(); live.activity = 'Starting again'; };
    await visible(page.locator('#tp-chat .live-turn'), 'Starting again');
    assert.doesNotMatch(await page.innerText('#tp-chat .live-turn'),/second\.js|tool calls?|Last action/);
    assert.equal(await task.count(),1);
    assert.equal(await page.locator('#tp-chat .gw-live').count(),0);
    work.push(next);
    live.activity = '';
    await page.evaluate(() => { location.hash = 't/T-0003'; });
    await page.waitForFunction(() => TP.id === 'T-0003');
    assert.equal(await task.count(),0);

    await page.evaluate(id => { location.hash = sessHash('mac',id) + '?tab=chat'; },agy.session);
    await chat.nth(1).waitFor();
    await progress('#chat',1,'second.js');
    if (!(await chat.last().evaluate(el => el.open))) await chat.last().locator('summary').click();
    onTail = () => { next.actions[0].detail = 'second.ts'; live.draft = '检查范围已更新。'; };
    await visible(chat.last(),'second.ts');
    assert.equal(onTail,null);
    await visible(page.locator('#chat .live-turn'),'检查范围已更新。');
    await progress('#chat',1,'second.ts');
    logs.push(reply('检查完毕。',104));
    live.draft = '';
    setState('idle');
    await visible(page.locator('#chat'),'检查完毕。');
    await stopped('#chat');
    assert.equal(await chat.count(),2);
    await page.evaluate(() => loadEarlier());
    assert.equal(await chat.count(),3);
    await chat.first().locator('summary').click();
    await visible(chat.first(),'older.md');
    assert.doesNotMatch(await chat.first().innerText(), /second.ts|page.js/);
    // A task-scoped Agents chat merges two timelines. Work-only refreshes don't
    // bump its message revision, and shouldn't rebuild other agents' messages.
    logs.push(user('再看一次。',105));
    const last = {id:'ghi',at:6,count:1,failed:0,steps:[],actions:[action('Read file','original.ts')]};
    work.push(last);
    setState('busy');
    await page.evaluate(id => { location.hash = sessHash('mac',id,'T-0002','agy'); },agy.session);
    await page.waitForFunction(() => !!activeTaskTimeline());
    await visible(page.locator('#chat'),'Other agent');
    await progress('#chat',1,'original.ts',true);
    if (!(await chat.last().evaluate(el => el.open))) await chat.last().locator('summary').click();
    const rev = await page.evaluate(() => activeTaskTimeline().history.revision);
    onTail = () => { last.actions[0].detail = 'updated.ts'; live.draft = '新的实时草稿。'; };
    await visible(chat.last(),'updated.ts');
    await progress('#chat',1,'updated.ts',true);
    await visible(page.locator('#chat .live-turn .reply-draft'),live.draft);
    assert.equal(await page.evaluate(() => activeTaskTimeline().history.revision),rev);
    await page.evaluate(() => loadEarlier());
    assert.equal(await chat.count(),4);
    await visible(chat.first(),'older.md');
    assert.equal(await page.innerText('#chat .live-turn .reply-draft'),live.draft);
    logs.push(reply('最后一次检查完毕。',107));
    live.draft = '';
    setState('idle');
    await visible(page.locator('#chat'),'最后一次检查完毕。');
    await stopped('#chat');
    assert.doesNotMatch(await page.innerText('#chat'),/新的实时草稿/);

    await page.evaluate(() => previewSession({node:'mac', agent:'agy', cwd:'/test', path:'/test/demo.log'}));
    const preview = cards('.pv-chat');
    assert.equal(await preview.count(),3);
    await visible(preview.last(),'updated.ts');
    await page.locator('#pv-earlier').click();
    await visible(preview.first(),'older.md');
    assert.equal(await preview.count(),4);
    assert.deepEqual(errors,[]);
    console.log(phone?'390px dark':'1440px light','OK: Gemini work, empty increments, steps, failures, escaped text, separate turns, earlier history');
  } finally { await context.close(); }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH||undefined,
    chromiumSandbox:true,headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { for (const phone of [false,true]) await run(browser,phone); }
  finally { await browser.close(); }
})().catch(e => {console.error(e); process.exitCode=1;});
