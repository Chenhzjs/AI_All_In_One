'use strict';
// All requests are intercepted, including file previews. No provider, hub or terminal is used.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://handoffs.invalid';

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block', colorScheme:phone ? 'dark' : 'light',
    viewport:phone ? {width:390,height:844} : {width:1340,height:850}});
  const page = await context.newPage();
  page.setDefaultTimeout(5500);
  const now = Math.floor(Date.now()/1000);
  const task = {id:'T-0001', title:'Preview layout', project:'sample', status:'in_progress',
    tags:[], activity:[], checklist:[], acceptance:[]};
  const exchange = {task:task.id, title:task.title, project:task.project, from:'@reviewer', to:'@writer',
    id:'q000000000001', status:'waiting', direction:'reply', updated:now-5, detail:''};
  const delivered = {...exchange, status:'delivered', id:'q000000000002', updated:now-90};
  const issue = {...exchange, status:'blocked', id:'q000000000003', updated:now-60,
    detail:'The reply could not reach the original chat.'};
  const note = {from:'codex', to:'claude', from_node:'mac', to_node:'lab', task:task.id,
    mtime:now-120, rel:'handoffs/demo.md', note:'Layout notes'};
  const data = {
    '/api/hub':{network:false, desktop_apps:false}, '/api/tasks':[task], '/api/sessions':[], '/api/nodes':[],
    '/api/projects':[{slug:task.project, title:'Sample', tasks:1, open:1, by_status:{in_progress:1}}],
    '/api/handoffs':[note], '/api/task-exchanges':{items:[delivered, issue, exchange]},
    '/api/calls':{active:[],recent:[]}, '/api/fs':{items:[]}, '/api/settings/translation':{enabled:false},
    '/api/history':[], '/api/stats':[], '/api/shares':{spaces:[],nodes:[]}
  };
  const errors = [], previews = [], details = '/api/tasks/'+task.id+'/exchanges/';
  let unavailable = false;
  page.on('pageerror', error => errors.push(error.message));
  await context.route('**/*', async route => {
    const request = route.request(), url = new URL(request.url()), key = decodeURIComponent(url.pathname);
    if (url.origin !== origin || request.method() !== 'GET') {
      errors.push('unexpected request '+key);
      return route.abort();
    }
    if (key==='/fs/'+note.rel) return route.fulfill({body:'Saved **note** content', contentType:'text/plain'});
    if (!key.startsWith('/api/')) {
      const file = path.join(root, key==='/' ? 'index.html' : key);
      return file.startsWith(root+path.sep) && fs.existsSync(file) ? route.fulfill({path:file}) : route.fulfill({status:404});
    }
    if (key==='/api/changes') {
      if (url.searchParams.get('since') !== '1') return route.fulfill({json:{rev:1}});
      return;
    }
    if (key.startsWith(details)) {
      previews.push(key.slice(details.length));
      if (url.search !== '?view=handoff') errors.push('wrong detail scope');
      if (key.endsWith(issue.id)) return route.fulfill({status:409,json:{error:'internal-example'}});
      return route.fulfill({json:{question:'Review the sample <img src=x>', reply:'Use a single column on mobile.',
        reason:'', token:'internal-example',can_retry:true}});
    }
    if (key==='/api/task-exchanges' && unavailable) return route.fulfill({status:503,json:{error:'internal-example'}});
    if (Object.hasOwn(data,key)) return route.fulfill({json:data[key]});
    errors.push(key);
    return route.fulfill({status:404});
  });
  const panel = page.locator('#handoffs-page'), rows = panel.locator('.ho-item');
  const dialog = panel.locator('dialog[open]'), filter = panel.getByLabel('Activity type');
  const search = panel.getByLabel('Filter handoffs');
  const layout = async el => assert(await el.evaluate(box => box.scrollWidth <= box.clientWidth + 1
    && box.getBoundingClientRect().right <= innerWidth + 1));
  try {
    await page.goto(origin+'/#handoffs',{waitUntil:'domcontentloaded'});
    await rows.nth(3).waitFor();
    assert.match(await rows.first().innerText(), /@reviewer → @writer/);
    assert.match(await rows.nth(2).innerText(), /@writer → @reviewer/);
    assert.equal(await rows.first().locator('a').getAttribute('href'), '#t/'+task.id);
    assert.deepEqual(previews, []);
    await layout(panel);
    if (process.env.HANDOFF_SHOTS) await page.screenshot({path:path.join(process.env.HANDOFF_SHOTS,phone?'handoffs-mobile.png':'handoffs.png')});
    await filter.selectOption('issues');
    assert.equal(await rows.count(),1);
    assert((await rows.innerText()).includes(issue.detail));
    await rows.getByRole('button').click();
    await dialog.getByText(/Couldn’t load/).waitFor();
    assert(!(await panel.innerHTML()).includes('internal-example'));
    await dialog.getByRole('button',{name:'Close'}).click();
    await filter.selectOption('delivered');
    await rows.getByRole('button').click();
    await dialog.getByText(/single column/).waitFor();
    assert((await dialog.innerText()).includes('Review the sample <img src=x>'));
    assert.equal(await dialog.locator('img').count(),0);
    assert(!/internal-example|Retry|Return reply/.test(await dialog.innerHTML()));
    assert.deepEqual(previews,[issue.id,delivered.id]);
    await layout(dialog);
    await page.keyboard.press('Escape');
    await filter.selectOption('all');
    await search.fill('no matches');
    assert.equal(await rows.count(),0);
    await search.fill('reviewer');
    assert.equal(await rows.count(),3);
    await filter.selectOption('active');
    assert.equal(await rows.count(),1);
    exchange.status = 'delivered';
    await panel.getByRole('button',{name:'Refresh'}).click();
    await panel.getByText('No matching activity.').waitFor();
    assert.equal(await search.inputValue(),'reviewer');
    await search.fill('');
    await filter.selectOption('all');
    unavailable = true;
    await panel.getByRole('button',{name:'Refresh'}).click();
    await panel.getByRole('alert').waitFor();
    assert.equal(await rows.count(),1);
    await rows.getByRole('button',{name:'Open note'}).click();
    await page.locator('#panel').getByText('Saved note content').waitFor();
    assert.deepEqual(errors, []);
    console.log(phone ? 'mobile' : 'desktop', 'OK: live exchanges, read-only previews, filters, saved notes');
  } finally {
    if (errors.length) console.error(errors);
    await context.close();
  }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined, chromiumSandbox:true,
    headless:true, args:['--disable-background-networking','--disable-sync','--no-first-run','--disable-default-apps']});
  try { await run(browser, false); await run(browser, true); }
  finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode=1; });
