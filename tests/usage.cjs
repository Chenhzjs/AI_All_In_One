'use strict';
// Synthetic, read-only traffic. No request reaches a running hub or a model.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://usage.invalid';

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block', timezoneId:'UTC',
    colorScheme:phone ? 'dark' : 'light', viewport:phone ? {width:390,height:844} : {width:1440,height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(8000);
  // Stay clear of local midnight even on machines in different time zones.
  const now = Date.UTC(2026, 4, 14, 12) / 1000, day = 86400;
  await page.clock.setFixedTime(now * 1000);
  const tasks = ['Review changes', 'Check the layout'].map((title,i) => ({
    id:'T-000'+(i+2), title, project:'demo', status:'in_progress', priority:'medium', tags:[],
    activity:[], checklist:[], acceptance:[], description:'', updated:'2026-05-14 10:00'}));
  const member = (agent, n, ids, calls) => ({id:'a'+n, agent, session:'tmux:%'+n,
    handle:'@'+agent, role:'', tasks:ids, calls});
  const codex = member('codex',1,['T-0002'],[
    [now-45*day,'model-a',30,6,3], [now-14*day,'model-a',70,14,8],
    [now-2*day,'model-b',100,0,10], [now-15,'model-a',900,900,30]]);
  const gemini = member('agy',2,['T-0003'],[[now-5,'model-c',200,100,12]]);
  const claude = member('claude',3,['T-0003'],[[now-4*day,'model-d',300,120,18]]);
  const usage = {as_of:now, sessions:[codex,gemini,claude], unavailable:0};
  const api = {
    '/api/hub':{token_usage:true, network:false, desktop_apps:false}, '/api/tasks':tasks,
    '/api/nodes':[{name:'mac',hostname:'test',workspace:'/test',tmux:true,gui:[],presets:['codex','agy','claude']}],
    '/api/sessions':[], '/api/projects':[{slug:'demo',title:'Preview',tasks:2,open:2,by_status:{in_progress:2}}],
    '/api/calls':{active:[],recent:[]}, '/api/fs':{items:[]}, '/api/settings/translation':{enabled:false},
    '/api/handoffs':[], '/api/stats':[], '/api/history':[], '/api/shares':{spaces:[],nodes:[]},
  };
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await context.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url()), key = url.pathname;
    if (url.origin !== origin || req.method() !== 'GET') { errors.push(req.url()); return route.abort(); }
    if (key === '/api/changes') return url.searchParams.get('since') === '1' ? undefined : route.fulfill({json:{rev:1}});
    if (key === '/api/usage') return route.fulfill({json:usage});
    if (Object.hasOwn(api,key)) return route.fulfill({json:api[key]});
    if (key.startsWith('/api/')) { errors.push(key); return route.abort(); }
    const file = path.join(root,key === '/' ? 'index.html' : key);
    return file.startsWith(root+'/') && fs.existsSync(file) ? route.fulfill({path:file}) : route.fulfill({status:404});
  });
  const panel = page.locator('#usage-page');
  const field = name => panel.locator('#usage-'+name);
  const select = (name,value) => field(name).selectOption(value);
  const group = name => panel.locator('button[data-group="'+name+'"]').click();
  const refresh = () => field('refresh').click();
  const layout = async () => assert(await panel.evaluate(el =>
    el.scrollWidth <= el.clientWidth+1 && el.getBoundingClientRect().right <= innerWidth+1 &&
    document.documentElement.scrollWidth <= innerWidth+1), 'Usage page overflows the viewport');
  const totals = async (input,cached,uncached,output,rate) => {
    await page.waitForFunction(expected => {
      const value = document.querySelector('#usage-input')?.innerText.replace(/[,\s]/g,'');
      return value === String(expected);
    },input);
    for (const [name,expected] of Object.entries({cached,uncached,output,rate})) {
      const text = (await field(name).innerText()).replace(/[,\s%]/g,'');
      assert(text.length > 0, name+' is blank');
      if (expected === null) assert.doesNotMatch(text,/\d|NaN|Infinity/,name);
      else assert.equal(Number(text),expected,name);
    }
  };
  const shot = async name => {
    if (!process.env.USAGE_SHOTS) return;
    fs.mkdirSync(process.env.USAGE_SHOTS,{recursive:true});
    await page.screenshot({path:path.join(process.env.USAGE_SHOTS,name+(phone?'-phone':'-desktop')+'.png')});
  };
  try {
    await page.goto(origin+'/#usage',{waitUntil:'domcontentloaded'});
    await field('table').waitFor();
    assert.equal(await field('range').inputValue(),'7');
    // Weighted by input volume. The four request percentages must not be averaged.
    await totals(1500,1120,380,70,74.67);
    await layout();
    await shot('usage');
    await group('model');
    assert.match(await field('table').innerText(),/model-b/);
    await group('task');
    assert.match(await field('table').innerText(),/T-0002|Review changes/);
    await group('agent');
    assert.match(await field('table').innerText(),/codex/i);
    await select('range','today');
    await totals(1100,1000,100,42,90.91);
    await select('range','30');
    await totals(1570,1134,436,78,72.23);
    await select('range','all');
    await totals(1600,1140,460,81,71.25);
    await select('range','7');
    await select('agent','a1');
    await totals(1000,900,100,40,90);
    await select('model','model-b');
    await totals(100,0,100,10,0);
    await select('model','');
    await select('agent','');
    await totals(1500,1120,380,70,74.67);
    await page.goto(origin+'/#usage/T-0002');
    await totals(1000,900,100,40,90);
    assert.equal(await field('task').inputValue(),'T-0002');
    codex.calls.push([now-2,'model-a',200,90,7]);
    await refresh();
    await totals(1200,990,210,47,82.5);
    assert.equal(await field('task').inputValue(),'T-0002');
    await select('task','');
    await totals(1700,1210,490,77,71.18);

    // One chat serves two tasks. The newest 20 requests span two sessions.
    codex.calls = Array.from({length:21},(_,i) => [now-40+i,'model-a',10,8,2]);
    claude.tasks = ['T-0002','T-0003'];
    claude.calls = [[now-5,'model-d',110,88,12]];
    usage.sessions = [claude,codex];
    await refresh();
    await totals(320,256,64,54,80);
    await select('range','20');
    await totals(300,240,60,50,80);
    await layout();
    await select('range','7');
    await totals(320,256,64,54,80);

    // Missing cache counters must not turn into cache misses.
    codex.calls = [[now-5,'model-a',200,100,12],[now-3,'',900,null,null]];
    usage.sessions = [codex];
    await refresh();
    await totals(1100,100,100,12,50);
    codex.calls = [[now-3,'',900,null,null]];
    await refresh();
    await totals(900,null,null,null,null);
    assert.doesNotMatch(await panel.innerText(),/NaN|Infinity|undefined/);
    await layout();
    usage.sessions = [];
    await refresh();
    await field('empty').waitFor();
    await layout();
    assert.deepEqual(errors,[]);
    console.log(phone?'Phone dark':'Desktop light','OK: usage filters, weighted rates, ranges, shared chats, missing data and refresh');
  } finally { await context.close(); }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH||undefined,
    chromiumSandbox:true,headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { for (const phone of [false,true]) await run(browser,phone); }
  finally { await browser.close(); }
})().catch(e => {console.error(e); process.exitCode=1;});
