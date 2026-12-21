'use strict';
// All requests are intercepted, including terminal routes. No real agent is started.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://startup.invalid';
const task = '/api/tasks/T-0001', launch = task + '/launch-prompts';
const folder = '/test/projects/<demo>/' + 'example'.repeat(9);
const trust = {id:'startup-a', agent:'codex', node:'mac', session:'tmux:%12', kind:'trust',
  screen:'Trust <img src=x> and continue?', folder, remember:true};
const other = {...trust,id:'startup-b',session:'tmux:%13',agent:'agy',kind:'attention',
  screen:'Trust folder? <sample> Review in Terminal.'};

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block', colorScheme:phone ? 'dark' : 'light',
    viewport:phone ? {width:390,height:844} : {width:1440,height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(6000);
  const tasks = ['T-0001','T-0002'].map(id => ({id,title:'Example '+id,project:'demo',status:'in_progress',
    tags:[],activity:[],checklist:[],acceptance:[]}));
  const session = {id:'tmux:%1',node:'mac',agent:'claude',is_agent:true,kind:'tmux',state:'idle',name:'example'};
  const member = {...session,session:session.id,id:'a',handle:'@claude',lead:true,readable:true};
  const discussion = {enabled:true,current:null};
  const startup = {launch_prompts:[],trusted_folder:''};
  const api = {
    '/api/hub':{network:false,desktop_apps:false},'/api/nodes':[{name:'mac',hostname:'test',os:'macos',
      tmux:true,workspace:'/test',gui:[],presets:['codex','agy']}],
    '/api/tasks':tasks,'/api/projects':[{slug:'demo',title:'Demo',tasks:2,open:2,by_status:{}}],
    '/api/sessions':[session],['/api/nodes/mac/sessions/'+session.id]:{session,state:'idle',messages:[],first:0,total:0},
    '/api/calls':{active:[],recent:[]},'/api/fs':{items:[]},'/api/settings/translation':{enabled:false},
    '/api/handoffs':[],'/api/stats':[],'/api/history':[],'/api/shares':{spaces:[],nodes:[]},
    '/api/tasks/T-0002/chats':{participants:[],linked_chats:[]},[launch]:startup
  };
  const actions = [], errors = [];
  let waiting, complete, reject, rejectOnce = true, checks = 0;
  page.on('pageerror', e => errors.push(e.message));
  await context.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    const json = body => route.fulfill({json:body});
    if (url.origin !== origin) { errors.push(url.origin); return route.abort(); }
    if (req.method() === 'GET') {
      if (key === '/api/changes') return url.searchParams.get('since') === '1' ? undefined : json({rev:1});
      if (key === task+'/chats') {
        // Simulate an in-flight roster read behind the launch. Only the lightweight
        // endpoint can surface a prompt before that request completes.
        const snapshot = {...startup,participants:[member],linked_chats:[],discussion};
        if (waiting) await waiting;
        return json(snapshot);
      }
      if (key === launch) ++checks;
      if (Object.hasOwn(api,key)) return json(api[key]);
      if (!key.startsWith('/api/')) {
        const file = path.join(root,key==='/'?'index.html':key);
        if (file.startsWith(root+path.sep) && fs.existsSync(file)) return route.fulfill({path:file});
      }
    }
    if (req.method() === 'POST' && (key === task+'/members' || key === task+'/discussion')) {
      const add = key === task+'/members';
      startup.launch_prompts = add ? [trust] : [{...trust,id:'startup-c',agent:'agy',remember:false}];
      waiting = new Promise(resolve => { complete = resolve; });
      await waiting;
      waiting = null;
      complete = null;
      if (add) return json({participants:[member]});
      discussion.current = {id:'d000000000001',topic:'Example',members:[member],host:member.id,
        rounds:2,round:1,state:'active',speaker:member.id,messages:[]};
      return json(discussion);
    }
    if (req.method() === 'POST' && key.startsWith(launch+'/')) {
      const body = req.postDataJSON();
      actions.push([key.slice(launch.length+1),body]);
      if (rejectOnce) {
        rejectOnce = false;
        startup.launch_prompts = [{...trust,screen:'Updated native prompt'}];
        await new Promise(resolve => { reject = resolve; });
        return route.fulfill({status:409,json:{error:'Please review and retry.'}});
      }
      startup.trusted_folder = body.action==='remember' ? folder : '';
      startup.launch_prompts = [];
      await json(startup);
      complete?.();
      return;
    }
    errors.push(req.method()+' '+key);
    return route.fulfill({status:404});
  });

  const list = page.locator('#tp-launch-prompts'), add = page.locator('#tp-add');
  const modal = page.locator('.tp-dialog:has(#am-go)'), setup = page.locator('#tp-discuss-setup');
  const remember = list.getByRole('button',{name:'Trust this project for future agents'});
  const once = list.getByRole('button',{name:'Trust folder',exact:true});
  const poll = () => page.evaluate(() => pollTaskPage());
  const fits = async box => assert(await box.evaluate(el => el.scrollWidth<=el.clientWidth+1 &&
    el.getBoundingClientRect().right<=innerWidth+1 && el.getBoundingClientRect().left>=-1));
  try {
    await page.goto(origin+'/#t/T-0001',{waitUntil:'domcontentloaded'});
    await page.locator('#tp-discuss').waitFor();
    await page.locator('#tp-input').fill('Keep my draft');
    await add.click();
    assert(!await page.locator('#am-trust').isVisible());
    await page.locator('#am-go').click();
    await remember.waitFor();
    assert(checks>0);
    assert(await modal.locator('form').evaluate(f => f.inert));
    assert.equal(await modal.locator('#tp-launch-prompts').count(),1);
    assert(await remember.evaluate(b => !b.closest('[inert]')));
    await fits(list); await fits(modal);
    await list.locator('summary').click();
    assert.equal(await list.locator('pre').textContent(),trust.screen);
    assert.equal(await list.locator('img').count(),0);
    assert.equal(await list.locator('code').textContent(),folder);
    assert.equal(await list.locator('a').getAttribute('href'),'#s/mac/tmux%3A%2512?tab=screen');
    assert.deepEqual(actions,[]);
    await remember.evaluate(b => { b.click(); b.click(); });
    await list.getByText('Updated native prompt').waitFor({state:'attached'});
    assert(await remember.isDisabled());
    reject();
    await list.getByText('Please review and retry.').waitFor();
    assert(await remember.isEnabled());
    assert.equal(actions.length,1);
    await remember.click();
    await modal.waitFor({state:'hidden'});
    await poll();
    assert.equal(await list.locator('article').count(),0);
    await add.click();
    const settings = page.locator('#am-trust');
    await settings.waitFor();
    assert.equal(await settings.locator('code').textContent(),folder);
    assert.match(await settings.textContent(),/individual CLIs/);
    await settings.getByRole('button',{name:'Forget folder trust'}).click();
    await settings.waitFor({state:'hidden'});
    await page.keyboard.press('Escape');
    await modal.waitFor({state:'hidden'});

    const prior = checks;
    await page.locator('#tp-discuss').click();
    await setup.locator('textarea').fill('Example');
    await setup.locator('[name=invite]').selectOption('agy');
    await setup.locator('button[type=submit]').click();
    await once.waitFor();
    assert(checks>prior);
    assert.equal(await setup.locator('#tp-launch-prompts').count(),1);
    assert.equal(await remember.count(),0);
    await fits(setup); await fits(list);
    await once.click();
    await setup.waitFor({state:'hidden'});
    await page.locator('#tp-discussion').waitFor();
    assert.equal(await page.locator('#tp-input').inputValue(),'Keep my draft');

    startup.launch_prompts = [other,trust];
    await poll();
    const attention = list.locator('[data-id=startup-b]');
    assert.equal(await attention.locator('pre').textContent(),other.screen);
    assert.equal(await attention.locator('button, sample').count(),0);
    assert.equal(await attention.locator('a').getAttribute('href'),'#s/mac/tmux%3A%2513?tab=screen');
    assert.equal(await list.locator('article').count(),2);
    await list.locator('summary').click();
    await poll();
    assert(await list.locator('details').evaluate(el => el.open));
    await fits(list);
    await page.evaluate(() => { location.hash='t/T-0002'; });
    await page.locator('#tp-name').getByText('Example T-0002').waitFor();
    await poll();
    assert.equal(await list.locator('article').count(),0);
    assert.deepEqual(actions,[['startup-a',{action:'remember'}],['startup-a',{action:'remember'}],
      ['project',{action:'forget',folder}],['startup-c',{action:'trust'}]]);
    assert.deepEqual(errors,[]);
    console.log(phone?'Mobile':'Desktop','OK: startup trust, retry, forget, modal polling, Terminal and cleanup');
  } catch (e) {
    console.error({phone,checks,actions,errors});
    throw e;
  } finally { reject?.(); complete?.(); await context.close(); }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined,chromiumSandbox:true,
    headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { for (const phone of [false,true]) await run(browser,phone); }
  finally { await browser.close(); }
})().catch(e=>{ console.error(e); process.exitCode=1; });
