'use strict';
// Run with Playwright and a local Chromium. Every request is intercepted.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://aihub-fast-test.invalid';
const taskPath = '/api/tasks/T-0001';
const defaultsPath = '/api/setup/nodes/mac/presets/codex/defaults';

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block', colorScheme:phone ? 'dark' : 'light',
    viewport:phone ? {width:390,height:844} : {width:1440,height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  const model = 'gpt-0.1-example', other = 'unsupported';
  const codex = {agent:'codex', models:[model,other], efforts:['high','ultra'], default_model:model,
    efforts_by_model:{[model]:['high','ultra'],[other]:['high']}, fast_models:[model], default_fast:true};
  const options = {codex, agy:{agent:'agy', models:['gemini-0-sample-high'], efforts:[]}};
  const node = {name:'mac', os:'macos', hostname:'test', workspace:'/test', tmux:true, gui:[],
    codex_start_permissions:true, codex_default_permissions:'full',
    start_permissions:{
      codex:{default:'full',modes:[{id:'',label:'CLI default'},{id:'full',label:'Full Access',hint:'No sandbox',warn:true},
        {id:'auto',label:'Approve for me'},{id:'never',label:'Never ask'},{id:'ask',label:'Ask for approval'}]},
      agy:{default:'full',modes:[{id:'',label:'CLI default'},{id:'plan',label:'Plan'},
        {id:'full',label:'Auto-approve tools',hint:'Auto-approve Gemini tools',warn:true}]}
    },
    presets:Object.keys(options), agent_options:options, cli_reload_mcp:true, mcp_tools:{codex:14,agy:14}};
  const task = {id:'T-0001', project:'a', title:'Fixture', status:'in_progress', tags:[], activity:[], checklist:[], acceptance:[]};
  const session = {id:'tmux:%1', node:'mac', agent:'codex', is_agent:true, kind:'tmux', name:'test',
    model, effort:'ultra', state:'idle', cwd:'/test/projects/a', fast_active:true};
  const member = {...session, id:'a', session:session.id, preset:'codex', handle:'GPT', label:'GPT', readable:true,
    fast:false, fast_active:false};
  const agents = Object.keys(options).map(agent=>({agent, presets:[agent], signed_in:true, mcp:true}));
  const responses = {
    '/api/nodes':[node], '/api/sessions':[session], '/api/hub':{network:false,desktop_apps:false}, '/api/tasks':[task],
    '/api/projects':[{title:'Sample',slug:'a',rel:'projects/a',tasks:1,open:1,by_status:{}}],
    '/api/task-exchanges':{items:[],total:0},
    '/api/calls':{active:[],recent:[]}, '/api/fs':{items:[]}, '/api/settings/translation':{enabled:false},
    '/api/handoffs':[], '/api/stats':[], '/api/history':[], '/api/shares':{spaces:[],nodes:[]},
    [taskPath + '/chats']:{participants:[member],linked_chats:[]},
    ['/api/nodes/mac/sessions/'+session.id]:{session,state:'idle',messages:[],total:0,first:0,has_more:false},
    '/api/setup':{machines:[{id:'mac1',platform:'macos',name:'Mock'}],spaces:[],connections:[],
      nodes:[{name:'mac',machine_id:'mac1',platform:'macos',online:true,local:true}]},
    '/api/setup/nodes/mac/agents':{agents, options:structuredClone(options), defaults:{codex:{permissions:'full'},agy:{permissions:'full'}}}
  };
  const errors = [], patches = [];
  const probes = [], catalog = {};
  let pause, release, stale = false, failed = false;
  const delayProbe = () => new Promise(resolve => { pause = resolve; });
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
    if (req.method() === 'GET' && Object.hasOwn(responses, key)) return answer(responses[key]);
    const probe = key.match(/^\/api\/nodes\/mac\/agent-options\/([^/]+)\/refresh$/);
    if (probe && req.method() === 'POST') {
      const preset = probe[1];
      probes.push(preset);
      assert.deepEqual(req.postDataJSON(),{});
      const opts = structuredClone(catalog[preset]);
      if (pause) await new Promise(resolve=>{release=resolve;pause();pause=null;});
      if (failed) return route.fulfill({status:503,json:{error:'Temporarily unavailable'}});
      const raw = preset === 'codex' ? {...opts,default_model:'fresh'} : opts;
      return answer({options:opts,raw_options:raw,stale});
    }
    if (key === '/api/launch') return answer(session);
    if (key === taskPath+'/chats/a') patches.push(req.postDataJSON());
    if (key === taskPath+'/members' || key === taskPath+'/chats/a') return answer({participants:[member]});
    if (key === defaultsPath) return answer({defaults:{codex:req.postDataJSON()}});
    errors.push(req.method()+' '+key);
    return route.fulfill({status:404});
  });
  const submit = async (button, endpoint, method='POST') => {
    const [res] = await Promise.all([page.waitForResponse(r=>new URL(r.url()).pathname===endpoint),page.click(button)]);
    assert.equal(res.status(),200);
    assert.equal(res.request().method(),method);
    return res.request().postDataJSON();
  };
  const check = async (row, on, inherited) => {
    const control = page.locator(row+' .fast-mode');
    await control.waitFor();
    assert.equal(await control.getByRole('switch', {name:'Fast mode'}).isChecked(),on);
    assert.equal(await control.locator('button').isVisible(),!inherited);
    assert((await control.textContent()).includes('quota'));
    assert(await control.evaluate(el => {
      const box = el.closest('dialog,.tp-member-card');
      const b = el.getBoundingClientRect();
      return b.left >= 0 && b.right <= innerWidth && box.scrollWidth <= box.clientWidth + 1;
    }), 'overflow in ' + row);
  };
  try {
    await page.goto(origin + '/#agents', {waitUntil:'domcontentloaded'});
    await page.waitForSelector('[data-start="mac|codex"]');
    assert.equal(await page.locator('.toast.bad').count(),0);
    await page.click('[data-start="mac|codex"]');
    await check('#new-opts',true,true);
    assert.equal(await page.inputValue('#new-permissions'),'default');
    assert.match(await page.textContent('#new-permissions-hint'), /No sandbox/);
    await page.selectOption('#new-permissions','ask');
    assert.doesNotMatch(await page.textContent('#new-permissions-hint'), /No sandbox/);
    await page.press('#new-opts [role=switch]','Space');
    await page.fill('#new-prompt','Unsaved text');
    // A refreshed catalog disables an invalid override without losing the user's choice or draft.
    codex.fast_models = [];
    await page.evaluate(()=>refresh());
    assert(await page.isDisabled('#new-opts [role=switch]'));
    codex.fast_models = [model];
    await page.evaluate(()=>refresh());
    await check('#new-opts',false,false);
    await page.selectOption('#new-model',other);
    assert(await page.isDisabled('#new-opts [role=switch]'));
    await page.selectOption('#new-model',model);
    await page.selectOption('#new-effort','ultra');
    const launch = await submit('#dlg-new button[value=ok]','/api/launch');
    assert.equal(launch.fast,false);
    assert.equal(launch.permissions,'ask');
    assert.equal(launch.prompt,'Unsaved text');
    assert.equal(launch.effort,'ultra');
    await page.waitForSelector('#s-state.idle');
    assert((await page.textContent('#s-meta')).includes('Fast'));

    await page.goto(origin + '/?task#t/T-0001', {waitUntil:'domcontentloaded'});
    await page.fill('#tp-input','Keep this draft');
    await page.click('.tp-member summary');
    await check('#tpm-opts',false,false);
    assert((await page.textContent('[data-member-status]')).includes('Fast off'));
    const reload = page.locator('#tpm-reload');
    assert.equal(await reload.count(),0); // Current or unmarked CLI. No redundant restart.
    member.mcp_reload_needed = true;
    await page.evaluate(()=>pollTaskPage());
    assert(await reload.isEnabled());
    await page.fill('#tpm-name','Editing');
    assert(await reload.isDisabled());
    member.mcp_reload_needed = false;
    await page.evaluate(()=>pollTaskPage());
    assert.equal(await reload.count(),0);
    assert.equal(await page.inputValue('#tpm-name'),'Editing');
    member.mcp_reload_needed = true;
    await page.evaluate(()=>pollTaskPage());
    assert(await reload.isDisabled());
    await page.fill('#tpm-name','GPT');
    for (const mode of ['busy','attention','idle']) {
      member.state = mode;
      await page.evaluate(()=>pollTaskPage());
      assert.equal(await reload.isEnabled(),mode==='idle');
    }
    page.once('dialog', d=>d.dismiss());
    await reload.click();
    assert.deepEqual(patches,[]);
    page.once('dialog', d=>d.accept());
    assert.deepEqual(await submit('#tpm-reload',taskPath+'/chats/a','PATCH'),{reload_mcp:true});
    await reload.waitFor({state:'hidden'});
    assert.equal(await page.inputValue('#tp-input'),'Keep this draft');
    await page.click('.tp-member summary');
    await page.click('#tpm-opts .fast-reset');
    await check('#tpm-opts',true,true);
    assert(await reload.isDisabled());
    assert.deepEqual(await submit('#tpm-save',taskPath+'/chats/a','PATCH'),{model,effort:'ultra',fast:null});
    await reload.waitFor({state:'hidden'});
    member.agent = member.preset = 'agy';
    delete member.fast;
    delete member.fast_active;
    member.model = options.agy.models[0];
    await page.evaluate(()=>pollTaskPage());
    await page.click('.tp-member summary');
    await reload.waitFor();
    assert(await reload.isEnabled());
    assert.equal(await page.locator('#tpm-opts .fast-mode').count(),0);
    member.mcp_reload_needed = false;
    await page.evaluate(()=>pollTaskPage());
    assert.equal(await reload.count(),0);
    await page.click('.tp-member summary');
    member.readable = false;
    await page.evaluate(()=>pollTaskPage());
    await page.click('.tp-member summary');
    await page.waitForSelector('#tpm-name');
    assert.equal(await reload.count(),0);
    await page.click('.tp-member summary');
    await page.click('#tp-add');
    await page.selectOption('#am-preset','agy');
    assert.equal(await page.locator('#am-opts .fast-mode').count(),0);
    assert.match(await page.textContent('#am-permissions-hint'),/Gemini/);
    await page.selectOption('#am-permissions','plan');
    const geminiLaunch = await submit('#am-go',taskPath+'/members');
    assert(!Object.hasOwn(geminiLaunch,'fast'));
    assert.equal(geminiLaunch.permissions,'plan');
    await page.click('#tp-add');
    codex.default_fast = false;
    await page.evaluate(()=>refresh());
    await check('#am-opts',false,true);
    await page.click('#am-opts [role=switch]');
    assert.equal(await page.inputValue('#am-permissions'),'default');
    await page.selectOption('#am-permissions','');
    const manual = await submit('#am-go',taskPath+'/members');
    assert.equal(manual.fast,true);
    assert.equal(manual.permissions,'');

    await page.goto(origin + '/?setup#setup', {waitUntil:'domcontentloaded'});
    await page.click('[data-node-configure="mac"]');
    assert.equal(await page.inputValue('#ac-permissions'),'full');
    assert.equal(await page.inputValue('#ac-permissions-agy'),'full');
    assert.match(await page.textContent('#ac-permissions-agy-hint'),/Gemini/);
    assert.match(await page.textContent('#ac-permissions-hint'),/resumed and automated/);
    await page.selectOption('#ac-permissions','auto');
    await check('.ac-defaults',true,true); // Setup follows the CLI even when the node overrides it.
    await page.click('.ac-defaults [role=switch]');
    await check('.ac-defaults',false,false);
    const saved = await submit('[data-ac-save="codex"]',defaultsPath);
    assert.equal(saved.fast,false);
    assert.equal(saved.permissions,'auto');
    await page.waitForFunction(()=>document.querySelector('#ac-permissions')?.value==='auto');
    codex.cli_default_fast = true;
    await page.evaluate(()=>refresh());
    await page.click('.ac-defaults .fast-reset');
    await check('.ac-defaults',true,true);
    assert.equal((await submit('[data-ac-save="codex"]',defaultsPath)).fast,null);
    assert.deepEqual(probes,[]); // Older nodes never receive a refresh request.

    // Only an explicit form open (or a preset change) probes the CLI. Slow replies must leave
    // drafts, speed overrides and a different preset's choices alone.
    node.model_refresh = true;
    options.claude = {agent:'claude',models:['cached'],efforts:['low']};
    options.aider = {agent:'aider',models:['other'],efforts:[]};
    node.presets = Object.keys(options);
    catalog.codex = {...codex,models:[model,other,'fresh']};
    catalog.claude = {agent:'claude',models:['opus','sonnet'],model_labels:{opus:'Opus Test',sonnet:'Sonnet Test'},
      efforts:['low','high','max'],efforts_by_model:{'':['low'],opus:['high','max'],sonnet:['high']}};
    catalog.agy = {agent:'agy',models:['gemini-0-sample-high','gemini-0-sample-low'],efforts:[]};
    const opened = async selector=>page.locator(selector).waitFor({state:'attached'});
    const values = selector=>page.locator(selector+' option').evaluateAll(items=>items.map(x=>x.value));
    const start = p=>'[data-start="mac|'+p+'"]';
    await page.goto(origin+'/?refresh#agents',{waitUntil:'domcontentloaded'});
    let waiting = delayProbe();
    await page.click(start('codex')); await waiting;
    await page.selectOption('#new-permissions','never');
    await page.fill('#new-prompt','Draft while loading');
    await page.selectOption('#new-model',model);
    await page.selectOption('#new-effort','ultra');
    await page.click('#new-opts [role=switch]');
    release();
    await opened('#new-model option[value=fresh]');
    await page.evaluate(()=>refresh());
    assert.equal(await page.inputValue('#new-prompt'),'Draft while loading');
    assert.equal(await page.inputValue('#new-model'),model);
    assert.equal(await page.inputValue('#new-effort'),'ultra');
    assert.equal(await page.inputValue('#new-permissions'),'never');
    assert(await page.isChecked('#new-opts [role=switch]'));
    assert.deepEqual(probes,['codex']);
    waiting = delayProbe();
    await page.click('#new-preset [data-v=claude]'); await waiting;
    await page.click('#new-preset [data-v=agy]');
    assert.equal(await page.inputValue('#new-permissions'),'default');
    assert.match(await page.textContent('#new-permissions-hint'),/Gemini/);
    await opened('#new-model option[value="gemini-0-sample-low"]');
    const late = page.waitForResponse(r=>r.url().endsWith('/agent-options/claude/refresh'));
    release(); await late;
    await page.evaluate(()=>refresh());
    assert.deepEqual(await values('#new-model'),['',...catalog.agy.models]);
    assert((await page.textContent('#new-model')).includes('Gemini 0 Sample High'));
    assert.equal(await page.locator('#new-effort').count(),0);
    await page.click('#new-preset [data-v=aider]');
    await page.click('#dlg-new button[value=cancel]');
    await page.click(start('claude'));
    await opened('#new-model option[value=opus]');
    assert((await page.textContent('#new-model')).includes('Opus Test'));
    assert.deepEqual(await values('#new-effort'),['','low']);
    await page.selectOption('#new-model','opus');
    assert.deepEqual(await values('#new-effort'),['','high','max']);
    await page.click('#dlg-new button[value=cancel]');
    assert.deepEqual(probes,['codex','claude','agy','claude']);
    for (const error of ['stale','http']) {
      stale = error === 'stale'; failed = !stale;
      await page.click(start('claude'));
      await page.waitForSelector('#new-opts [data-model-stale]');
      assert.deepEqual(await values('#new-model'),['','cached']);
      await page.click('#dlg-new button[value=cancel]');
    }
    stale = failed = false;
    member.readable = true;
    member.agent = member.preset = 'codex';
    member.model = model;
    await page.goto(origin+'/?task-refresh#t/T-0001',{waitUntil:'domcontentloaded'});
    await page.fill('#tp-input','Task draft');
    await page.click('.tp-member summary');
    await opened('#tpm-model option[value=fresh]');
    await page.fill('#tpm-name','Keep name');
    await page.evaluate(async()=>{await pollTaskPage(); await refresh();});
    assert.equal(await page.inputValue('#tpm-name'),'Keep name');
    assert.equal(await page.inputValue('#tp-input'),'Task draft');
    await page.click('.tp-member summary');
    await page.click('#tp-add');
    await opened('#am-model option[value=opus]');
    await page.selectOption('#am-model','opus');
    await page.selectOption('#am-effort','max');
    await page.fill('#am-text','Keep prompt');
    await page.click('[data-mode=link]');
    await page.click('[data-mode=new]');
    await opened('#am-model option[value=sonnet]');
    assert.equal(await page.inputValue('#am-model'),'opus');
    assert.equal(await page.inputValue('#am-effort'),'max');
    assert.equal(await page.inputValue('#am-text'),'Keep prompt');
    assert.deepEqual(probes.slice(6),['codex','claude','claude']);
    agents.push({agent:'claude',presets:['claude'],signed_in:true,mcp:true});
    responses['/api/setup/nodes/mac/agents'].options = structuredClone(options);
    await page.goto(origin+'/?setup-refresh#setup',{waitUntil:'domcontentloaded'});
    await page.click('[data-node-configure="mac"]');
    await opened('[data-ac-model=agy] option[value="gemini-0-sample-low"]');
    await opened('[data-ac-model=claude] option[value=opus]');
    await opened('[data-ac-model=codex] option[value=fresh]');
    assert.equal(await page.textContent('[data-ac-model=codex] option[value=""]'),'Default (fresh)');
    await submit('[data-ac-save=codex]',defaultsPath);
    await page.evaluate(()=>refresh());
    assert.deepEqual(probes.slice(9).sort(),['agy','claude','codex']);
    assert.deepEqual(errors,[]);
    console.log(phone ? '390px dark' : '1440px light','OK: Fast on/off, inherit, refresh, members, Setup, Gemini, MCP reload');
  } finally { await context.close(); }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined,
    chromiumSandbox:true, headless:true, args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { for (const phone of [false,true]) await run(browser,phone); }
  finally { await browser.close(); }
})().catch(e=>{ console.error(e); process.exitCode=1; });
