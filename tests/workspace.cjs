'use strict';
// Synthetic shared folders and live indexes. No file writes, providers or live hub.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://workspace.invalid';

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block', colorScheme:phone ? 'dark' : 'light',
    viewport:phone ? {width:390,height:844} : {width:1340,height:850}});
  const page = await context.newPage();
  page.setDefaultTimeout(6000);
  const now = Math.floor(Date.now()/1000), errors = [], reads = [];
  const file = name => ({name,dir:false,size:128,mtime:now-30});
  const folder = name => ({name,dir:true,mtime:now-86400});
  const task = {id:'T-0001', project:'sample', rel:'projects/sample/tasks/T-0001.md', title:'Layout <sample>',
    status:'in_progress', tags:[], activity:[], checklist:[], acceptance:[]};
  const general = {...task, id:'T-0002', project:'', rel:'tasks/T-0002.md', title:'Shared task'};
  const report = {...file('报告 & notes.md'), rel:'projects/sample/docs/报告 & notes.md', project:task.project, task:task.id};
  const exchange = {id:'q000000000001', task:task.id, project:task.project, title:task.title, updated:now-10,
    from:'@reviewer', to:'@writer', direction:'reply', status:'delivered', detail:''};
  const memory = {id:'m1', text:'Prefer a short <sample> summary.', updated:now-60, created:now-60,
    status:'active', source:'manual', project:''};
  const dirs = {artifacts:[file(report.name),folder('drafts')], handoffs:[], memory:[], tasks:[file('T-0002.md')],
    projects:[folder('sample')], inbox:[]};
  const special = '折页 50% #1 & notes', nested = 'projects/sample/'+special;
  const folders = {'':Object.keys(dirs).map(folder), ...dirs, 'artifacts/drafts':[file('draft.md')],
    'projects/sample':[folder(special)], [nested]:[file('Design.md'),file('other.md')]};
  const stats = Object.entries(dirs).map(([name,items]) => {
    const linked = ['artifacts','handoffs','memory','tasks'].includes(name) ? 1 : 0;
    return {name,linked,items:items.length+linked};
  });
  const data = {
    '/api/hub':{network:false,desktop_apps:false}, '/api/nodes':[], '/api/sessions':[], '/api/stats':stats,
    '/api/projects':[{slug:'sample',title:'Sample',tasks:1,open:1,by_status:{in_progress:1}}],
    '/api/tasks':[task,general], '/api/project-artifacts':{items:[report],total:4,status:'ready'},
    '/api/memories':{items:[memory]}, '/api/task-exchanges':{items:[exchange]}, '/api/handoffs':[],
    '/api/calls':{active:[],recent:[]}, '/api/shares':{spaces:[],nodes:[]}, '/api/settings/translation':{enabled:false},
    '/api/history':[]
  };
  const detail = '/api/tasks/'+task.id+'/exchanges/'+exchange.id;
  const content = new Map([[report.rel,'Original project report.'], ['artifacts/'+report.name,'Shared namesake.'],
    [task.rel,'Project task file.'], [general.rel,'Shared task file.'],
    [nested+'/Design.md','Nested design file.'], ['handoffs/shared.md','Independent shared note.']]);
  let exchangesUnavailable = false;
  page.on('pageerror', err => errors.push(err.message));
  await context.route('**/*',async route => {
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    const json = body => route.fulfill({json:body});
    if (url.origin === origin && req.method() === 'POST' && key === '/api/project-artifacts/review') {
      reads.push(key);
      data['/api/project-artifacts'].status = 'ready';
      return json(data['/api/project-artifacts']);
    }
    if (url.origin !== origin || req.method() !== 'GET') {
      errors.push('Unexpected request '+req.method()+' '+key);
      return route.abort();
    }
    if (key === '/api/changes') return url.searchParams.get('since') === '1' ? undefined : json({rev:1});
    if (key === '/api/fs') {
      const dir = url.searchParams.get('path') || '';
      if (Object.hasOwn(folders,dir)) return json({path:dir,items:folders[dir]});
    }
    if (key === detail) {
      reads.push(key);
      if (url.search !== '?view=handoff') errors.push('Incorrect exchange scope');
      return json({question:'Check <img src=x> markup.',reply:'Review finished.',reason:''});
    }
    if (exchangesUnavailable && key === '/api/task-exchanges') {
      return route.fulfill({status:503,json:{error:'Activity unavailable.'}});
    }
    if (Object.hasOwn(data,key)) { reads.push(key); return json(data[key]); }
    if (key.startsWith('/fs/') && content.has(key.slice(4))) {
      return route.fulfill({contentType:'text/plain',body:content.get(key.slice(4))});
    }
    if (!key.startsWith('/api/') && !key.startsWith('/fs/')) {
      const asset = path.join(root,key==='/'?'index.html':key);
      if (asset.startsWith(root+path.sep) && fs.existsSync(asset)) return route.fulfill({path:asset});
    }
    errors.push(key);
    return route.fulfill({status:404});
  });

  const view = page.locator('#view');
  const workspace = view.locator('#workspace-page'), list = workspace.locator('.ws-files');
  const search = workspace.locator('input[type=search]');
  const dirRow = name => list.locator('[data-go="files/'+name.split('/').map(encodeURIComponent).join('/')+'"]');
  const original = rel => list.locator('[data-preview="'+rel+'"]');
  const back = async () => {
    await view.locator('a[href="#files"]').first().click();
    await dirRow('memory').waitFor();
  };
  const check = async (folder='') => {
    assert.equal(await workspace.locator('h1').innerText(),'Workspace');
    assert.equal(await view.locator('.library, #handoffs-page, #memory-page, #artifacts-page').count(),0);
    assert.equal(await list.count(),1);
    const controls = list.locator('[data-go], [data-preview], [data-exchange], [data-memory]');
    assert(await controls.evaluateAll(nodes => nodes.every(el => el.closest('.fs-row'))),folder+' has mixed layout');
    const upload = workspace.locator('[data-act=upload]').first();
    assert.equal(await upload.getAttribute('data-dir'),folder);
    if (folder) assert(await view.locator('a[href="#files"]').first().isVisible());
    assert.equal(await view.locator('sample, img[src=x]').count(),0);
    assert(await view.evaluate(v => [v,v.querySelector('.page')].every(box =>
      box.scrollWidth <= box.clientWidth+1 && box.getBoundingClientRect().right <= innerWidth+1)), folder+' overflow');
    if (process.env.WORKSPACE_SHOTS) {
      const name = 'workspace-'+(folder || 'root').replaceAll('/','-')+(phone?'-mobile':'')+'.png';
      await page.screenshot({path:path.join(process.env.WORKSPACE_SHOTS,name)});
    }
  };
  const preview = async rel => {
    await original(rel).first().click();
    await page.locator('#panel').getByText(content.get(rel)).waitFor();
    await page.locator('#pn-x').click();
  };
  try {
    await page.goto(origin+'/#files',{waitUntil:'domcontentloaded'});
    await dirRow('artifacts').waitFor();
    for (const {name,items} of stats.filter(x => x.linked)) {
      assert.match(await dirRow(name).innerText(),new RegExp('\\b'+items+'\\b'));
    }
    await check();
    assert(!reads.includes('/api/project-artifacts'), 'Opening the root must not start a model review');
    assert(!reads.includes('/api/memories'), 'The root only needs counts, not private memories');
    await dirRow('inbox').click();
    await list.getByText('This folder is empty.',{exact:true}).waitFor();
    await check('inbox');
    await back();
    await dirRow('projects').click();
    await dirRow('projects/sample').click();
    await dirRow(nested).click();
    await original(nested+'/Design.md').waitFor();
    assert.equal(decodeURIComponent(new URL(page.url()).hash.slice(1)), 'files/'+nested);
    await check(nested);
    await search.fill('design');
    await original(nested+'/other.md').waitFor({state:'hidden'});
    assert(await original(nested+'/Design.md').isVisible());
    await search.blur();
    folders[nested].push(file('design-update.md'));
    await page.evaluate(() => liveRedraw());
    await original(nested+'/design-update.md').waitFor();
    assert.equal(await search.inputValue(),'design');
    assert(!await original(nested+'/other.md').isVisible());
    await search.fill('');
    await original(nested+'/other.md').waitFor();
    await preview(nested+'/Design.md');
    await back();
    // A workspace folder shows the whole directory, even with a dashboard scope selected.
    await page.evaluate(() => { state.project = GENERAL; });
    await dirRow('artifacts').click();
    await original(report.rel).first().waitFor();
    await check('artifacts');
    assert.equal(await list.locator('.fs-row').first().locator('[data-go]').count(),1);
    await preview(report.rel);
    await preview('artifacts/'+report.name);
    data['/api/project-artifacts'].status = 'unavailable';
    await page.evaluate(() => liveRedraw());
    const review = list.getByRole('button',{name:'Review again'});
    await review.waitFor();
    assert(!reads.includes('/api/project-artifacts/review'));
    await review.click();
    await review.waitFor({state:'hidden'});
    assert.equal(reads.filter(k => k === '/api/project-artifacts/review').length,1);
    const reviews = () => reads.filter(k => k === '/api/project-artifacts').length;
    const count = reviews();
    await dirRow('artifacts/drafts').click();
    await original('artifacts/drafts/draft.md').waitFor();
    await check('artifacts/drafts');
    assert.equal(await original(report.rel).count(),0);
    assert.equal(reviews(),count);
    await back();

    await dirRow('handoffs').click();
    const exchangeButton = list.locator('[data-exchange]').first();
    await exchangeButton.waitFor();
    await check('handoffs');
    assert(!reads.includes(detail));
    await exchangeButton.click();
    const dialog = page.locator('dialog[open]');
    await dialog.getByText('Review finished.').waitFor();
    assert((await dialog.innerText()).includes('Check <img src=x> markup.'));
    assert.equal(await dialog.locator('img').count(),0);
    await page.keyboard.press('Escape');
    dirs.handoffs.push(file('shared.md'));
    await page.evaluate(() => liveRedraw());
    await original('handoffs/shared.md').waitFor();
    assert.equal(await view.locator('[data-exchange]').count(),1);
    exchangesUnavailable = true;
    await page.evaluate(() => liveRedraw());
    await workspace.locator('[role=alert]').first().waitFor();
    await preview('handoffs/shared.md');
    exchangesUnavailable = false;
    await page.evaluate(() => liveRedraw());
    await workspace.locator('[role=alert]').first().waitFor({state:'hidden'});
    await exchangeButton.waitFor();
    await back();

    await dirRow('memory').click();
    await list.locator('[data-memory]').filter({hasText:memory.text}).first().waitFor();
    await check('memory');
    await view.locator('#memory-add').click();
    await dialog.locator('textarea').waitFor();
    await page.keyboard.press('Escape');
    data['/api/memories'].items.push({...memory,id:'m2',text:'Write shorter reports.',status:'pending',
      source:'agent',replaces:memory.id,retire:false});
    await page.evaluate(() => liveRedraw());
    const change = list.locator('[data-memory=m2]');
    await change.waitFor();
    assert.equal(await change.locator('..').locator('[data-approve]').count(),0);
    await change.click();
    await dialog.getByText(memory.text,{exact:true}).waitFor();
    await dialog.getByText('Write shorter reports.',{exact:true}).waitFor();
    await dialog.getByRole('button',{name:'Approve update'}).waitFor();
    await page.keyboard.press('Escape');
    dirs.memory.push(file('manual.md'));
    data['/api/memories'].items = [];
    await page.evaluate(() => liveRedraw());
    await original('memory/manual.md').waitFor();
    assert.equal(await view.getByText(/No memories yet|This folder is empty/).count(),0);
    assert.equal(await view.locator('[data-memory]').count(),0);
    await back();

    await dirRow('tasks').click();
    await original(task.rel).first().waitFor();
    assert(await view.locator('a[href="#t/'+task.id+'"]').first().isVisible());
    assert.equal(await original(general.rel).count(),1);
    await check('tasks');
    await preview(task.rel);
    await preview(general.rel);
    assert.deepEqual(errors,[]);
    console.log(phone?'mobile':'desktop','OK: unified folders, search, live updates, errors, files, exchanges, memories and tasks');
  } finally {
    if (errors.length) console.error(errors);
    await context.close();
  }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined, chromiumSandbox:true,
    headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run','--disable-default-apps']});
  try { await run(browser,false); await run(browser,true); }
  finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode=1; });
