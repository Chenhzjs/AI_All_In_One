'use strict';
// Local browser fixtures. All file changes use in-memory data.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname,'../aihub/web');
const origin = 'http://library.invalid';

async function run(browser, mobile) {
  const context = await browser.newContext({serviceWorkers:'block', colorScheme:mobile ? 'dark' : 'light',
    viewport:mobile ? {width:390,height:844} : {width:1340,height:850}});
  const page = await context.newPage();
  page.setDefaultTimeout(5500);
  let reviews = 0, replacements = 0, batches = 0;
  const now = Math.floor(Date.now()/1000), writes = [], errors = [];
  const task = {id:'T-0001', title:'Draft layout', project:'demo', status:'in_progress', tags:[], activity:[], checklist:[],
    summary:'Review <sample> text before sharing.', summary_at:now};
  const file = {name:'设计 brief.md', project:'demo', task:task.id, rel:'projects/demo/docs/设计 brief.md', size:125, mtime:now};
  const notes = new Map([['T-0001.md', '# Decisions\n\nKeep the existing note.']]);
  const data = {
    '/api/hub':{network:false,desktop_apps:false,tracked_artifacts:true}, '/api/sessions':[], '/api/nodes':[],
    '/api/memories':{items:[]}, '/api/tasks':[task, {...task, id:'T-0002', summary:'Excluded text', context_sharing:'off'}],
    '/api/projects':[{slug:'demo',title:'Demo',tasks:2,open:2,by_status:{in_progress:2}}],
    '/api/tracked-artifacts':{items:[],limit_bytes:268435456},
    '/api/project-artifacts':{status:'ready',total:5,items:[file,{...file,name:'Other.pdf',rel:'projects/other/Other.pdf',project:'other',task:''}]},
    '/api/settings/translation':{enabled:false}, '/api/handoffs':[], '/api/stats':[], '/api/history':[],
    '/api/calls':{active:[],recent:[]}, '/api/shares':{spaces:[],nodes:[]}
  };
  page.on('pageerror',err => errors.push(err.message));
  await context.route('**/*',async route => {
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    const json = body => route.fulfill({json:body});
    if (url.origin !== origin) { errors.push(key); return route.abort(); }
    if (req.method()==='POST' && key==='/api/fs/upload') {
      assert.equal(url.searchParams.get('path'),'artifacts');
      if (!url.searchParams.has('replace')) {
        if (!url.searchParams.has('confirm')) return route.fulfill({status:409,json:{
          error:'Confirm replacement',upload:{conflicts:['Shared.txt'],stamp:'version-a'}}});
        assert.equal(url.searchParams.get('confirm'),'version-a');
        batches++;
        return route.fulfill({status:207,json:{saved:['Shared.txt'],replaced:['Shared.txt'],failed:['Other.txt']}});
      }
      assert.equal(url.searchParams.get('replace'),'Shared.txt');
      assert.match(req.headers()['content-type'],/multipart\/form-data/);
      assert.match(req.postDataBuffer().toString(),/filename="Updated.txt"/);
      replacements++;
      return json({saved:['Shared.txt'],replaced:['Shared.txt']});
    }
    if (req.method()==='POST' && key==='/api/project-artifacts/review') {
      reviews++;
      assert.deepEqual(req.postDataJSON(),{});
      if (reviews===2) return route.fulfill({status:503,json:{error:'Unavailable'}});
      const index=data['/api/project-artifacts'];
      index.status = reviews===1 ? 'reviewing' : 'ready';
      return json(index);
    }
    if (req.method()==='PUT' && key.startsWith('/fs/memory/')) {
      const name = key.slice('/fs/memory/'.length);
      writes.push([name,req.headers()['if-none-match']]);
      if (notes.has(name)) return route.fulfill({status:400,json:{error:'A file with that name already exists.'}});
      notes.set(name,req.postData());
      return json({ok:true});
    }
    if (req.method()!=='GET') { errors.push(req.method()+' '+key); return route.abort(); }
    if (key.startsWith('/fs/memory/')) return route.fulfill({body:notes.get(path.basename(key)),contentType:'text/plain'});
    if (key==='/fs/'+file.rel) return route.fulfill({body:'# Layout\n\nProject preview.',contentType:'text/plain'});
    if (!key.startsWith('/api/')) {
      const fname = path.join(root,key==='/'?'index.html':key);
      return fname.startsWith(root+path.sep) && fs.existsSync(fname) ? route.fulfill({path:fname}) : route.fulfill({status:404});
    }
    if (key==='/api/changes') {
      if (url.searchParams.get('since')!=='1') return json({rev:1});
      return;
    }
    if (key==='/api/fs') return json({items:url.searchParams.get('path')==='memory'
      ? [...notes.keys()].map(name=>({name,mtime:now,size:48})) : [{name:'Shared.txt',size:batches ? 7 : replacements ? 3 : 12,mtime:now}]});
    if (Object.hasOwn(data,key)) return json(data[key]);
    errors.push(key);
    return route.fulfill({status:404});
  });
  const view = page.locator('#view .library'), search = view.locator('input[type=search]');
  const editor = page.locator('#dlg-edit'), save = editor.getByRole('button',{name:'Save'});
  const check = async name => {
    assert(await view.evaluate(el=>el.scrollWidth <= el.clientWidth + 1 && el.getBoundingClientRect().right <= innerWidth+1));
    assert.equal(await page.locator('.toast.bad').filter({hasNotText:'already exists'}).count(),0);
    if (process.env.LIBRARY_SHOTS) await page.locator('.toast').last().waitFor({state:'detached', timeout:7500});
    if (process.env.LIBRARY_SHOTS) await page.screenshot({path:path.join(process.env.LIBRARY_SHOTS,name+(mobile?'-mobile':'')+'.png')});
  };
  try {
    await page.goto(origin+'/#memory',{waitUntil:'domcontentloaded'});
    await view.getByText('No memories yet.',{exact:false}).waitFor();
    assert(!/Excluded text|Draft layout|Review <sample>/.test(await view.innerText()));
    assert.equal(await view.locator('sample').count(),0);
    await view.locator('#memory-notes summary').click();
    await view.getByRole('button',{name:'T-0001.md'}).click();
    await page.locator('#panel').getByText('Keep the existing note.').waitFor();
    await page.locator('#pv-edit').click();
    await editor.waitFor();
    assert((await editor.locator('textarea').inputValue()).includes('Keep the existing note.'));
    await editor.getByRole('button',{name:'Cancel'}).click();
    await page.locator('#pn-x').click();
    await view.getByRole('button',{name:'New note'}).click();
    assert(await editor.locator('#ed-share').isVisible());
    assert.deepEqual(writes,[]);
    await editor.locator('#ed-name').fill('T-0001.md');
    await editor.locator('textarea').fill('Reviewed text.');
    await save.click();
    await page.getByText('A file with that name already exists.').first().waitFor();
    assert(await editor.isVisible());
    await editor.locator('#ed-name').fill('排版 约定');
    await save.click();
    await page.locator('#panel').getByText('Reviewed text.').waitFor();
    assert.deepEqual(writes,[['T-0001.md','*'],['排版-约定.md','*']]);
    assert.equal(notes.get('排版-约定.md'),'Reviewed text.');
    assert(notes.get('T-0001.md').includes('Keep the existing note'));
    await page.locator('#pn-x').click();
    await page.evaluate(()=>{ state.project='demo'; location.hash='artifacts'; });
    const card = view.locator('article').filter({hasText:file.name});
    await card.waitFor();
    assert(!(await view.innerText()).includes('Other.pdf'));
    assert((await view.innerText()).includes('Shared.txt'));
    assert.equal(await view.locator('[data-act=upload]').getAttribute('data-dir'),'artifacts');
    assert(await view.getByRole('button',{name:'Upload'}).isVisible());
    const status=view.locator('#artifact-status'), review=view.getByRole('button',{name:'Review again'});
    assert.match(await view.innerText(),/Deliverables/);
    assert.match(await view.innerText(),/Codex quota/);
    assert.equal(reviews,0);
    await review.click();
    await status.filter({hasText:'reviewing project files'}).waitFor();
    assert(await review.isDisabled());
    assert(await card.isVisible());
    await search.fill('设计');
    data['/api/project-artifacts'].status='unavailable';
    await view.locator('#artifact-items').evaluate(el=>el.parentElement.reloadArtifacts());
    assert.equal(await search.inputValue(),'设计');
    assert(await review.isEnabled());
    assert.match(await status.innerText(),/unavailable/);
    await search.fill('');
    await review.click();
    await card.waitFor({state:'detached'});
    assert.match(await status.innerText(),/unavailable/);
    assert.match(await view.innerText(),/Shared.txt/);
    await review.click();
    await status.filter({hasText:'Review complete'}).waitFor();
    assert.equal(reviews,3);
    assert(!(await view.innerText()).includes('Other.pdf'));
    await check('artifacts');
    const shared = view.locator('article').filter({hasText:'Shared.txt'});
    assert.equal(await card.locator('[data-replace]').count(),0);
    for (const accept of [false, true]) {
      const picker = page.waitForEvent('filechooser');
      await shared.getByRole('button',{name:'Replace',exact:true}).click();
      const chooser = await picker;
      assert.equal(await chooser.element().getAttribute('accept'),'.txt');
      let prompt = '';
      page.once('dialog', async d => { prompt = d.message(); await (accept ? d.accept() : d.dismiss()); });
      await chooser.setFiles({name:'Updated.txt',mimeType:'text/plain',buffer:Buffer.from('new')});
      assert.match(prompt,/Shared\.txt.*Updated\.txt/);
      assert.match(prompt,/old version won’t be saved/);
      if (accept) await shared.getByText('3 B',{exact:false}).waitFor();
      assert.equal(replacements,Number(accept));
    }
    assert.equal(await shared.locator('a[download]').getAttribute('href'),'/fs/artifacts/Shared.txt');
    for (const accept of [false,true]) {
      const prompts=[];
      const handle=async d => {
        prompts.push(d.message());
        await (accept ? d.accept() : d.dismiss());
      };
      page.on('dialog',handle);
      await page.evaluate(()=>uploadTo('artifacts',[new File(['updated'],'Shared.txt'),new File(['new'],'Other.txt')]));
      page.off('dialog',handle);
      assert.match(prompts[0],/Shared\.txt/);
      assert.equal(batches,Number(accept));
      if (accept) {
        assert.match(prompts[1],/Not saved\nOther\.txt.*Saved\nShared\.txt/s);
        await shared.getByText('7 B',{exact:false}).waitFor();
      }
    }
    await search.fill('does not exist');
    await view.getByText('No matching files.').waitFor();
    await search.fill('设计');
    assert.equal(await view.locator('article:visible').count(),1);
    const link = card.locator('a[download]');
    assert.equal(decodeURIComponent(await link.getAttribute('href')),'/fs/'+file.rel);
    assert.equal(await card.locator('.library-task').getAttribute('href'),'#t/'+task.id);
    await card.getByRole('button',{name:'Preview',exact:true}).click();
    await page.locator('#panel').getByText('Project preview.').waitFor();
    assert.equal(writes.length,2);
    assert.deepEqual(errors,[]);
    console.log(mobile?'mobile':'desktop','OK: legacy notes, safe create, filters, artifact review, replace, preview and links');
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
})().catch(e=>{ console.error(e); process.exitCode=1; });
