'use strict';
// Exercise the tracked products UI with a simulated hub and filesystem.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const root = path.resolve(__dirname,'../aihub/web');
const origin = 'http://artifacts.invalid';

async function run(browser, mobile) {
  const context = await browser.newContext({serviceWorkers:'block',colorScheme:mobile?'dark':'light',
    viewport:mobile?{width:390,height:844}:{width:1340,height:850}});
  const page = await context.newPage();
  page.setDefaultTimeout(6900);
  const now = Math.floor(Date.now()/1000);
  const source = 'projects/demo/草图 & Notes.excalidraw', name = path.basename(source);
  const target = '/api/tracked-artifacts', items = [], errors = [], writes = [];
  const guide='projects/demo/guide.txt', contents='Current sample guide.';
  let fail = true, reviews = 0, serial = 0, thumbReads = 0;
  const candidate = {rel:'projects/demo/report.pdf',name:'report.pdf',mtime:now,size:1200,project:'demo'};
  const files = {
    projects:[{dir:true,name:'demo'}], 'projects/demo':[{name,size:450},{name:'Other.json',size:120}],
    artifacts:[{name:'Other.pdf',size:124,mtime:now},{name:'Shared files',dir:true}],
    'artifacts/Shared files':[{name:'some.custom',size:81,mtime:now}]
  };
  const data = {
    '/api/hub':{network:false,desktop_apps:false,tracked_artifacts:true},
    '/api/sessions':[], '/api/nodes':[], '/api/tasks':[], '/api/settings/translation':{enabled:false},
    '/api/handoffs':[], '/api/stats':[], '/api/history':[], '/api/calls':{active:[],recent:[]},
    '/api/projects':[{slug:'demo',title:'Demo',tasks:0,open:0,by_status:{}}],
    '/api/shares':{spaces:[],nodes:[]}, '/api/memories':{items:[]}
  };
  page.on('pageerror',err=>errors.push(err.message));
  await context.route('**/*',async route=>{
    const req=route.request(), url=new URL(req.url()), key=decodeURIComponent(url.pathname);
    const reply = json => route.fulfill({json});
    if (url.origin!==origin) { errors.push(key); return route.abort(); }
    if (key.startsWith('/fs/projects/demo/') && key.endsWith('.excalidraw')) {
      thumbReads++;
      return reply({type:'excalidraw',elements:[
        {type:'rectangle',x:0,y:0,width:200,height:100,strokeColor:'#3366ff',backgroundColor:'#cfe2fc'},
        {type:'text',x:10,y:20,width:90,height:30,text:'<b>Demo</b>'},
        {type:'image',x:120,y:20,width:20,height:20,link:'https://remote.invalid/never.png'}]});
    }
    if (key==='/fs/'+guide && ['GET','HEAD'].includes(req.method()))
      return route.fulfill({contentType:'text/plain',body:req.method()==='GET'?contents:''});
    if (key==='/api/project-artifacts' || key==='/api/project-artifacts/review') {
      if (req.method()==='POST') reviews++;
      return reply({status:reviews?'ready':'unreviewed',total:3,items:reviews?[candidate]:[]});
    }
    if (req.method()==='POST' && (key===target || key===target+'/remove')) {
      const body=req.postDataJSON();
      writes.push(body);
      if (key.endsWith('/remove')) {
        items.splice(items.findIndex(x=>x.id===body.id),1);
        return reply({ok:true});
      }
      if (body.rel.includes('private')) return route.fulfill({status:400,json:{error:'Choose a public file.'}});
      let item=items.find(x=>x.id===body.id);
      if (!item) {
        item={id:'product'+(++serial),policy:'auto',revision:0,versions:[],size:450,mtime:now};
        items.push(item);
      }
      const changed=body.rel!==item.rel;
      Object.assign(item,body,{project:body.rel.startsWith('projects/')?'demo':'',name:path.basename(body.rel)});
      if (!item.title) item.title=item.name;
      if (changed) {
        item.revision++;
        item.versions.unshift({name:item.name,revision:item.revision,size:item.size,mtime:now});
      }
      if (item.policy==='latest') item.versions=[];
      item.stored_bytes=item.versions.length*item.size;
      return reply({item});
    }
    if (req.method()!=='GET') { errors.push(req.method()+' '+key); return route.abort(); }
    if (key===target) return fail ? route.fulfill({status:503,json:{error:'Offline'}}) : reply({items,limit_bytes:268435456});
    if (key==='/api/fs') return reply({items:files[url.searchParams.get('path')]||[]});
    if (key==='/api/changes') return url.searchParams.get('since')==='1' ? undefined : reply({rev:1});
    if (Object.hasOwn(data,key)) return reply(data[key]);
    const fname=path.join(root,key==='/'?'index.html':key);
    if (!key.startsWith('/api/') && fname.startsWith(root+path.sep) && fs.existsSync(fname)) return route.fulfill({path:fname});
    errors.push(key);
    return route.fulfill({status:404});
  });
  const view=page.locator('#artifacts-page'), dlg=page.locator('#track-dialog');
  const row=view.locator('[data-product=product1]'), review=view.locator('#artifact-review');
  const search=view.locator('input[type=search]');
  const fit=async el=>assert(await el.evaluate(e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth+1));
  const capture=async key=>{
    if (process.env.LIBRARY_SHOTS) await page.screenshot({path:path.join(process.env.LIBRARY_SHOTS,key+(mobile?'-mobile':'')+'.png')});
  };
  try {
    await page.goto(origin+'/#artifacts',{waitUntil:'domcontentloaded'});
    await view.getByText('Tracked files unavailable.',{exact:false}).waitFor();
    await view.getByText('Other.pdf').waitFor();
    fail=false;
    await view.getByRole('button',{name:'Retry'}).click();
    await view.getByText('No tracked files yet').waitFor();
    assert.equal(reviews,0);
    assert.equal(await view.getByText('Browse files').getAttribute('href'),'#files');
    await view.locator('#artifact-add').click();
    await dlg.locator('[data-entry=demo]').click();
    await dlg.locator('.track-search').fill('excalidraw');
    await dlg.getByText(name).waitFor();
    assert.equal(await dlg.locator('[data-entry]').count(),1);
    await fit(dlg);
    await capture('track-picker');
    await dlg.locator('[data-entry]').click();
    assert.equal(await dlg.locator('[name=rel]').inputValue(),source);
    await dlg.locator('[name=label]').fill('Example <drawing>');
    await dlg.locator('[type=submit]').click();
    await row.waitFor();
    await row.locator('.tracked-thumb svg rect').waitFor();
    await row.getByText('Snapshot 1',{exact:true}).first().waitFor();
    assert.equal(await row.locator('.tracked-thumb :is(b,image,script)').count(),0);
    await view.evaluate(el => el.reloadArtifacts());
    assert.equal(thumbReads,1);
    assert.equal(await row.locator('drawing').count(),0);
    assert.deepEqual(writes,[{rel:source,title:'Example <drawing>',policy:'auto'}]);
    assert.match(await row.innerText(),/450 B stored/);
    assert.equal(decodeURIComponent(await row.locator('.tracked-actions a').getAttribute('href')),'/fs/'+source);
    await fit(view); await fit(row);
    await row.locator('summary').click();
    await row.locator('[data-manage]').click();
    await dlg.locator('[name=rel]').fill('projects/demo/private.txt');
    await dlg.locator('[type=submit]').click();
    await dlg.getByText('Choose a public file.').waitFor();
    await dlg.locator('[name=rel]').fill('projects/demo/updated.excalidraw');
    await dlg.locator('[name=policy]').selectOption('history');
    await dlg.locator('[type=submit]').click();
    await row.getByText('2 saved versions').waitFor();
    await row.locator('.tracked-thumb svg rect').waitFor();
    assert.equal(writes.at(-1).id,'product1');
    assert.equal(await row.locator('.artifact-history a').last().getAttribute('href'),target+'/product1/versions/1');
    await fit(row);
    await capture('track-history');
    await search.fill('unknown');
    await view.getByText('No matching files.').waitFor();
    await search.fill('updated');
    await row.waitFor();
    await search.fill('');
    await row.locator('[data-manage]').click();
    await dlg.locator('[name=policy]').selectOption('latest');
    page.once('dialog',d=>d.dismiss());
    await dlg.locator('[type=submit]').click();
    assert.equal(writes.at(-1).policy,'history');
    page.once('dialog',d=>d.accept());
    await dlg.locator('[type=submit]').click();
    await row.getByText('Latest only',{exact:false}).waitFor();
    assert.equal(await row.locator('summary').count(),0);
    items[0].missing=true;
    await view.evaluate(el=>el.reloadArtifacts());
    await row.getByText('Source unavailable').waitFor();
    assert.equal(await row.locator('[data-preview]').count(),0);
    await row.locator('[data-manage]').click();
    page.once('dialog',d=>d.dismiss());
    await dlg.locator('[data-stop]').click();
    assert.equal(items.length,1);
    page.once('dialog',d=>d.accept());
    await dlg.locator('[data-stop]').click();
    await row.waitFor({state:'detached'});
    assert.deepEqual(writes.at(-1),{id:'product1'});
    assert.equal(reviews,0);
    await view.locator('#artifact-suggestions summary').click();
    await review.click();
    await view.locator('#suggested-items [data-track-file]').click();
    await view.locator('[data-product=product2]').waitFor();
    assert.deepEqual(writes.at(-1),{rel:candidate.rel});
    await view.locator('#shared-items [data-track-file]').click();
    await view.locator('[data-product=product3]').waitFor();
    assert.deepEqual(writes.at(-1),{rel:'artifacts/Other.pdf'});
    await view.getByText('Shared files',{exact:true}).click();
    await view.getByText('some.custom',{exact:true}).waitFor();
    assert.equal(reviews,1);

    // Check the actual dashboard card independently from the full Artifacts library.
    const title='示例指南 · '+'导航与布局检查记录'.repeat(12);
    const sample={...candidate,policy:'latest',versions:[],stored_bytes:0};
    data['/api/sessions']=['agy','codex','claude','codex'].map((agent,i)=>({
      id:'tmux:%'+i,kind:'tmux',is_agent:true,node:'demo',activity:now,agent,state:i===1?'busy':'idle'
    }));
    items.splice(0,items.length,
      {...sample,id:'guide',name:path.basename(guide),rel:guide,title,revision:137},
      {...sample,id:'drawing',name,rel:source,title:'Layout · Overview',revision:8},
      {...sample,id:'report',title:'Sample report',revision:2},
      {...sample,id:'missing',title:'Old notes',name:'old.md',rel:'projects/demo/old.md',revision:1,missing:true});
    await page.mouse.move(0,0);
    await page.goto(origin+'/?dashboard',{waitUntil:'domcontentloaded'});
    const dashboard=page.locator('#dashboard-products'), buttons=dashboard.getByRole('button');
    const file=buttons.filter({hasText:title}), label=file.getByText(title,{exact:true});
    const version=file.getByText(/^Rev 137$/);
    await version.waitFor();
    await dashboard.scrollIntoViewIfNeeded();
    await page.evaluate(()=>document.fonts.ready);
    assert.equal(await buttons.count(),4);
    assert.equal(await page.evaluate(()=>getComputedStyle(document.documentElement).colorScheme),mobile?'dark':'light');
    await fit(dashboard);
    for (const button of await buttons.all()) {
      const layout=await button.evaluate(el=>{
        const css=getComputedStyle(el), list=el.closest('#dashboard-products'), parent=getComputedStyle(list);
        const width=list.clientWidth-parseFloat(parent.paddingLeft)-parseFloat(parent.paddingRight);
        return {
          flat:css.backgroundColor==='rgba(0, 0, 0, 0)' || css.backgroundColor===getComputedStyle(el.closest('.card')).backgroundColor,
          border:['Top','Right','Bottom','Left'].every(side=>parseFloat(css['border'+side+'Width'])<=1 &&
            !['inset','outset','ridge','groove'].includes(css['border'+side+'Style'])),
          full:el.getBoundingClientRect().width>=width-1,
        };
      });
      assert.deepEqual(layout,{flat:true,border:true,full:true},'Dashboard artifacts should be full-width list rows');
    }
    assert(await label.evaluate(el=>el.scrollWidth>el.clientWidth && getComputedStyle(el).textOverflow==='ellipsis'),
      'Long artifact titles should truncate within their column');
    const [rowBox,titleBox,versionBox]=await Promise.all([file,label,version].map(el=>el.boundingBox()));
    if (!mobile) {
      const agent=await page.locator('.dash-lists .card').first().locator('.wi').first().boundingBox();
      assert(Math.abs(agent.y-rowBox.y)<1 && Math.abs(agent.height-rowBox.height)<1);
    }
    assert(versionBox.x>=titleBox.x+titleBox.width-1 && versionBox.x+versionBox.width<=rowBox.x+rowBox.width+1);
    assert(await version.evaluate(el=>el.clientWidth>=el.scrollWidth && el.getBoundingClientRect().right<=innerWidth));
    await capture('dashboard-artifacts');
    // A click in the far padding, outside the title, should open the current file.
    await file.click({position:{x:rowBox.width-5,y:rowBox.height/2}});
    await page.locator('#panel [data-live-content]').getByText(contents,{exact:true}).waitFor();
    await page.locator('#pn-x').click();
    await buttons.filter({hasText:'Old notes'}).press('Enter');
    await view.locator('[data-product=missing]').waitFor();
    assert.equal(new URL(page.url()).hash,'#artifacts');
    assert.deepEqual(errors,[]);
    console.log(mobile?'Mobile':'Desktop','OK: tracking, picker, retention, removal and dashboard artifact rows');
  } finally { if (errors.length) console.error(errors); await context.close(); }
}

(async()=>{
  const browser=await chromium.launch({executablePath:process.env.CHROME_PATH||undefined,chromiumSandbox:true,
    headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run','--disable-default-apps']});
  try { await run(browser,false); await run(browser,true); }
  finally { await browser.close(); }
})().catch(e=>{ console.error(e); process.exitCode=1; });
