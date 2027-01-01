'use strict';
// Run with Playwright and a local Chromium. Every request is intercepted.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://aihub-running-test.invalid';
const taskPath = '/api/tasks/T-0001';
async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block', colorScheme:phone ? 'dark' : 'light',
    viewport:phone ? {width:390,height:844} : {width:1440,height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  const node = {name:'mac', os:'macos', hostname:'test', workspace:'/test', tmux:true, gui:[],resume_all_folders:true,
    presets:['codex','agy'], agent_options:{codex:{agent:'codex'},agy:{agent:'agy'}}};
  const task = {id:'T-0001', project:'a', title:'Fixture', status:'in_progress', tags:[], activity:[], checklist:[], acceptance:[]};
  const session = {id:'tmux:%3', node:'mac', agent:'codex', is_agent:true, kind:'tmux', name:'t-0001-codex-a84d:0.0',
    model:'gpt-0.1-example', effort:'ultra', state:'idle', cwd:'/test/projects/a', fast_active:true, activity:Date.now()/1000-120,
    transcript:'/private/fixture/log3.jsonl', prompt:'DO NOT RENDER'};
  const sessions = [
    {...session,id:'tmux:%0',name:'codex:0.0',transcript:null},
    {...session,id:'tmux:%2',name:'codex-resume-aaa:0.0',task_ids:['T-0002'],transcript:'/private/fixture/log2.jsonl',
      task_identities:{'T-0002':{role:'Designer',label:'Custom',handle:'@custom'}}},
    session,
    {...session,id:'tmux:%4',name:'Gemini',agent:'agy',model:'gemini-example',cwd:'/test/projects/'+ 'z'.repeat(160)},
  ];
  const responses = {
    '/api/nodes':[node], '/api/sessions':sessions, '/api/hub':{network:false,desktop_apps:false},
    '/api/tasks':[task,{...task,id:'T-0002',title:'Other <title>'}],
    '/api/projects':[{title:'Sample',slug:'a',rel:'projects/a',tasks:1,open:1,by_status:{}}],
    '/api/calls':{active:[],recent:[]}, '/api/fs':{items:[]}, '/api/settings/translation':{enabled:false},
    '/api/task-exchanges':{items:[{task:'T-0002',title:'Other <title>',from:'@editor',to:'@designer',status:'delivered'}]},
    '/api/handoffs':[], '/api/stats':[], '/api/history':[], '/api/shares':{spaces:[],nodes:[]},
    [taskPath + '/chats']:{participants:[],linked_chats:[]},
  };
  const errors = [], patches = [], resumes = [];
  const history = {node:'mac',agent:'codex',title:'Review existing work',project:'',task:'',external:true,cwd:'/outside/folder',
    path:'/private/fixture/log8.jsonl',conversation:'codex:00000000-0000-4000-8000-000000000001',resumable:true};
  page.on('pageerror', e=>errors.push(e.message));
  await context.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    if (url.origin !== origin) return route.abort();
    if (!key.startsWith('/api/')) {
      const file = path.join(root, key === '/' ? 'index.html' : key);
      if (!file.startsWith(root + '/') || !fs.existsSync(file)) return route.fulfill({status:404});
      return route.fulfill({path:file});
    }
    const answer = json => route.fulfill({json});
    if (key === '/api/changes') {
      if (Number(url.searchParams.get('since')) !== 1) return answer({rev:1});
      return;
    }
    if (key==='/api/history' && url.searchParams.get('resumable')==='1') {
      if (url.searchParams.get('scope')!=='all' || url.searchParams.has('project')) errors.push('Incorrect task resume scope');
      return answer([history]);
    }
    if (key==='/api/nodes/mac/resume' && req.method()==='POST') {
      resumes.push(req.postDataJSON());
      return answer({node:'mac',agent:'codex',id:'tmux:%8',transcript:history.path,conversation:history.conversation});
    }
    if (req.method() === 'GET' && Object.hasOwn(responses, key)) return answer(responses[key]);
    if (req.method()==='POST' && key===taskPath+'/chats') {
      patches.push(req.postDataJSON());
      return answer({participants:[]});
    }
    errors.push(req.method()+' '+key);
    return route.fulfill({status:404});
  });
  try {
    await page.goto(origin+'/#t/T-0001',{waitUntil:'domcontentloaded'});
    await page.click('#tp-add');
    await page.click('button[data-mode=link]');
    const rows=page.locator('.am-choice');
    await rows.first().waitFor();
    assert.equal(await rows.count(),4);
    const first=await rows.first().innerText();
    for (const value of ['Codex %3','T-0001','Fixture','Idle','GPT-0.1 Example','Ultra','Fast','2 min ago','projects/a']) assert(first.includes(value),value);
    assert((await rows.nth(1).innerText()).includes('T-0002 · Other <title>'));
    const pending=rows.filter({hasText:'Codex %0'});
    assert(await pending.locator('input').isDisabled());
    assert((await pending.innerText()).includes('Cannot link'));
    assert(!/DO NOT RENDER|\/private/.test(await page.locator('.tp-pick').innerHTML()));
    assert(await page.locator('.tp-dialog').evaluate(el=>el.scrollWidth<=el.clientWidth));
    await rows.first().click();
    sessions[0].transcript='new.jsonl';
    await pending.locator('input:enabled').waitFor({state:'attached'});
    assert(await rows.first().locator('input').isChecked());
    await page.click('#am-go');
    await page.locator('.tp-dialog').waitFor({state:'detached'});
    assert.deepEqual(patches,[{node:'mac',session:'tmux:%3'}]);
    await page.click('#tp-add');
    await page.fill('#am-text','A draft that must stay local');
    await page.click('button[data-mode=resume]');
    await page.locator('#am-history input[type=radio]').waitFor();
    assert(await page.isHidden('#am-text'));
    assert(await page.isDisabled('#am-go'));
    await page.click('button[data-mode=new]');
    assert.equal(await page.inputValue('#am-text'),'A draft that must stay local');
    await page.click('button[data-mode=resume]');
    await page.check('#am-history input[type=radio]');
    assert((await page.innerText('#am-history')).includes(history.cwd));
    assert((await page.innerText('#am-history')).includes('shares its history'));
    assert(await page.locator('.tp-dialog').evaluate(el=>el.scrollWidth<=el.clientWidth));
    await page.click('#am-go');
    await page.locator('.tp-dialog').waitFor({state:'detached'});
    assert.deepEqual(resumes,[{path:history.path,conversation:history.conversation}]);
    assert.deepEqual(patches[1],{node:'mac',session:'tmux:%8',conversation:history.conversation});
    await page.evaluate(()=>{location.hash='agents';});
    await page.locator('.gc[data-go]').first().waitFor();
    assert.equal(await page.locator('.gc[data-go]').count(),4);
    assert((await page.locator('.gc[data-go]').allTextContents()).some(t=>t.includes('T-0002 · Other <title>')));
    assert.equal(await page.locator('#nav-running').getByText('Codex %3',{exact:false}).count(),1);
    const nav=page.locator('#nav-running a').filter({hasText:'@custom'});
    assert.equal(await nav.locator('.running-primary').textContent(),'@custom · Designer');
    assert.equal(await nav.locator('small').textContent(),'T-0002 · Codex %2');
    const card=page.locator('.gc[data-go]').filter({hasText:'@custom'});
    assert.equal(await card.locator('.gh b').textContent(),'@custom · Designer');
    assert.match(await card.locator('.gh small').textContent(),/^Codex %2 · /);
    assert.deepEqual(await page.evaluate(()=>{
      const sample={agent:'codex',id:'tmux:%4',kind:'tmux',task_identities:{
        'T-0001':{handle:'@builder-mac',role:'coder1',label:'Builder'},
        'T-0002':{handle:'@builder',role:'coder2',label:'Builder'}}};
      const {route,sessionTaskId}=state;
      try {
        state.sessionTaskId='T-0002';
        return ['t/T-0001','discuss/T-0002','s/mac/tmux:%4','agents','t/T-0003'].map(r=>{
          state.route=r;
          return runningName(sample);
        });
      } finally { Object.assign(state,{route,sessionTaskId}); }
    }),['@builder-mac · coder1','@builder · coder2','@builder · coder2','Codex %4','Codex %4']);
    await page.locator('#recent-exchanges').getByText('@editor → @designer').waitFor();
    assert.equal(await page.locator('#recent-exchanges .wi').getAttribute('href'),'#t/T-0002');
    assert.match(await page.locator('#view').innerText(),/Direct calls · latest 12/i);
    assert.deepEqual(await page.evaluate(()=>[0,1].map(i=>memberName({agent:'agy',
      label:i ? 'agy-c3-aaa' : 'Gemini',session:'tmux:%'+i}))),['Gemini %0','Gemini %1']);
    assert(await page.evaluate(()=>document.body.scrollWidth<=window.innerWidth));
    assert.deepEqual(errors,[]);
    console.log(phone ? '390px dark' : '1440px light','OK: pane numbers, task identity, verification, selection and Agents');
  } finally { await context.close(); }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined,
    chromiumSandbox:true, headless:true, args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { for (const phone of [false,true]) await run(browser,phone); }
  finally { await browser.close(); }
})().catch(e=>{ console.error(e); process.exitCode=1; });
