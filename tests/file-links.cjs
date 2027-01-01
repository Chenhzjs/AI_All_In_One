'use strict';
// Isolated browser checks. Both Hub and workspace files are synthetic.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const root = path.resolve(__dirname, '../aihub/web'), origin='http://links.invalid';
const project='projects/alpha', nested=project+'/web';
const member={id:'m',agent:'codex',node:'mac',label:'GPT',handle:'GPT',kind:'tmux',session:'tmux:%3',state:'idle',readable:true};
const task={id:'T-0003',title:'Test',project:'alpha',status:'todo',activity:[],tags:[],checklist:[],acceptance:[]};
const links='**[打开 DemoApp](./DemoApp.html)**，无需安装。\n\n[运行说明](./README.md) · [检查](./界面%20清单.md)';
const bundle='Demo App.zip';
const archive={size:1048576,mtime:1000,truncated:false,entries:[
  {path:'Demo App',dir:true,size:0},{path:'Demo App/web',dir:true,size:0},
  {path:'Demo App/web/page/页面.js',size:2400},{path:'Demo App/web/<img onerror=alert(1)>.svg',size:0},
  {path:'Demo App/README.md',size:512},{path:'Demo App/'+'a'.repeat(180)+'.txt',size:20}
]};
const pageOf=text=>({messages:[{role:'assistant',ts:new Date().toISOString(),text}],total:1,first:0,has_more:false,state:'idle'});
const reference={id:'ref',title:'An earlier chat',source:'desktop',revision:'one',lineage:'x',mtime:Date.now()/1000};
const responses={
  '/api/nodes':[{name:'mac',workspace:'/my work',os:'macos',presets:[],tmux:true,codex_history:true,gui:[]}],
  '/api/hub':{network:false,desktop_apps:false,tracked_artifacts:true},'/api/tasks':[task],'/api/projects':[],
  '/api/tracked-artifacts':{items:[]},
  '/api/calls':{active:[],recent:[]},'/api/fs':{items:[],path:''},'/api/settings/translation':{enabled:false},
  '/api/tasks/T-0003/chats':{participants:[member],linked_chats:[reference]},
  '/api/tasks/T-0003/linked-chats':{items:[reference]},
  '/api/tasks/T-0003/linked-chats/ref':{...reference,...pageOf('[Other file](README.md)'),workspace_dir:'projects/other'},
  '/api/nodes/mac/sessions/tmux:%3':{...pageOf(links+' · [Bundle](./Demo%20App.zip)'),session:{cwd:'/my work/'+nested}},
};
const fixture={
  ['/fs/'+nested+'/DemoApp.html']:'<button onclick="this.textContent=\'Done\'">Test</button><script>try{parent.document.body.dataset.pwned=true}catch{};fetch("https://blocked.invalid").catch(()=>{})</script>',
  ['/fs/'+nested+'/README.md']:'# Read this\n\n[More](../more/中文 (2).md#details)',
  ['/fs/'+nested+'/界面 清单.md']:'## Checklist',
  ['/fs/'+project+'/more/中文 (2).md']:'# Details\n\nNested content',
  '/fs/projects/other/README.md':'# Correct directory',
  ['/fs/'+nested+'/Diagram.excalidraw']:JSON.stringify({type:'excalidraw',elements:[
    {type:'rectangle',x:0,y:0,width:180,height:80,strokeColor:'url(https://blocked.invalid)'},
    {type:'text',x:10,y:10,width:160,height:25,text:'测试<script>test</script>'},
    {type:'ellipse',x:28,y:20,width:12,height:12,isDeleted:true},
    {type:'arrow',x:180,y:40,width:120,height:0,points:[[0,0],[120,0]],endArrowhead:'arrow'},
    {type:'image',x:320,y:40,width:120,height:70}
  ]})
};
async function run(browser,phone){
  const context=await browser.newContext({serviceWorkers:'block',colorScheme:phone?'dark':'light',
    viewport:phone?{width:390,height:844}:{width:1440,height:900}});
  const page=await context.newPage(), errors=[], reads=[];
  page.setDefaultTimeout(5000);
  page.on('pageerror',e=>errors.push(e.message));
  await context.route('**/*',route=>{
    const u=new URL(route.request().url()), key=decodeURIComponent(u.pathname);
    if(u.origin===origin && route.request().method()==='HEAD' && ['/fs/broken.zip','/fs/other.bin'].includes(key)) {
      return route.fulfill({headers:{'Content-Length':'512','Content-Type':'application/octet-stream'}});
    }
    if(u.origin!==origin || route.request().method()!=='GET'){errors.push(key);return route.abort()}
    if(key==='/api/fs/archive'){
      const rel=u.searchParams.get('path');
      if(rel===nested+'/'+bundle)return route.fulfill({json:archive});
      if(rel==='empty.ZIP')return route.fulfill({json:{...archive,entries:[]}});
      if(rel==='broken.zip')return route.fulfill({status:400,json:{error:'Unreadable ZIP'}});
      if(rel==='more.zip')return route.fulfill({json:{...archive,truncated:true}});
      return route.fulfill({status:404,body:'missing'});
    }
    if(key in fixture){reads.push(key);return route.fulfill({body:fixture[key],contentType:'text/plain; charset=utf-8'})}
    if(key.startsWith('/fs/')){errors.push(key);return route.fulfill({status:404,body:'missing'})}
    if(key==='/api/changes'){
      if(u.searchParams.get('since')==='1')return;
      return route.fulfill({json:{rev:1}});
    }
    if(key.startsWith('/api/'))return route.fulfill({json:responses[key]||[]});
    const file=path.join(root,key==='/'?'index.html':key);
    return file.startsWith(root+'/')&&fs.existsSync(file)?route.fulfill({path:file}):route.fulfill({status:404});
  });
  const chat=page.locator('#tp-chat');
  const dialog=page.locator('dialog.file-preview[open]').last();
  const close=async()=>dialog.locator('[data-close]').click();
  try{
    await page.goto(origin+'/#t/T-0003',{waitUntil:'domcontentloaded'});
    await chat.getByText('打开 DemoApp',{exact:true}).click();
    const frame=dialog.frameLocator('iframe');
    await frame.getByText('Test').click(); await frame.getByText('Done').waitFor();
    assert(!await page.evaluate(()=>document.body.dataset.pwned));
    assert(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth));
    await dialog.locator('[data-source]').click();
    assert((await dialog.locator('pre').innerText()).includes('<button'));
    await dialog.locator('[data-source]').click();
    await frame.getByText('Done').waitFor();
    await close();
    await chat.getByText('运行说明').click();
    await dialog.getByText('Read this').waitFor();
    await dialog.getByText('More').click();
    await dialog.getByText('Nested content').waitFor();await close();await close();
    await chat.getByText('检查',{exact:true}).click();
    await dialog.getByText('Checklist').waitFor();await close();
    assert.deepEqual(reads,[0,1,3,2].map(i=>Object.keys(fixture)[i]));
    await chat.getByText('Bundle',{exact:true}).click();
    await dialog.getByText('ZIP archive · 1.0 MB · 4 files').waitFor();
    assert.equal(await dialog.locator('.zip-row').count(),3);
    assert.equal(await dialog.locator('a[download]').count(),1);
    assert.equal(await dialog.locator('a[download]').getAttribute('href'),'/fs/'+nested+'/Demo%20App.zip');
    assert.equal(await dialog.getByText('Open file').count(),0);
    assert(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth && el.offsetHeight < innerHeight*.7 &&
      Math.abs(el.getBoundingClientRect().bottom-el.querySelector('footer').getBoundingClientRect().bottom)<3));
    await dialog.getByText('web',{exact:true}).click();
    assert.equal(await dialog.locator('img,[onerror]').count(),0);
    await dialog.getByText('page',{exact:true}).click();
    await dialog.getByText('页面.js').waitFor();
    await dialog.locator('[data-up]').click();await dialog.locator('[data-up]').click();
    const search=dialog.getByRole('searchbox');
    await search.fill('页面');await dialog.getByText('web/page',{exact:true}).waitFor();
    await search.fill('no results');await dialog.getByText('No matching files').waitFor();
    await search.clear();await dialog.getByText('README.md',{exact:true}).waitFor();await close();
    for(const [file,label] of [['empty.ZIP','No files to show'],['broken.zip','can’t be listed'],
          ['more.zip','Partial listing'],['other.bin','BIN file · 512 B'],['missing.zip','File not found']]){
      await page.evaluate(rel=>openWorkspaceFile(rel),file);
      await dialog.getByText(label).waitFor();
      assert.equal(await dialog.locator('a[download]').count(),file==='missing.zip'?0:1);
      await close();
    }
    await page.evaluate(rel=>previewFile(rel),nested+'/'+bundle);
    await dialog.getByText('README.md',{exact:true}).waitFor();await close();
    await page.click('#tp-links');await page.locator('#tl-list [data-view]').first().click();
    await page.getByText('Other file',{exact:true}).click();
    await dialog.getByText('Correct directory').waitFor();await close();
    await page.click('#tl-back');await page.click('[data-member-view]');
    await page.locator('#tl-transcript').getByText('运行说明').click();
    await dialog.getByText('Read this').waitFor();await close();
    await page.click('#tl-close');
    const result=await page.evaluate(()=>{
      const el=document.createElement('div');
      el.innerHTML=md(['[官网](https://example.org/doc_(1)?a=1&b=2)，https://example.org/a。','',
        '[a](/my work/projects/alpha/a.txt) [b](file:///my%20work/projects/alpha/中文.md) [c](/fs/artifacts/a.json)',
        '[d](javascript:alert(1)) [e](data:text/html,hi) [f](//bad.test) [g](../../../secret) [h](%2e%2e/%2e%2e/%2e%2e/a)',
        '[i](/etc/passwd) [j](file:///etc/passwd) <img src=x onerror=alert(1)>',
        String.fromCharCode(96)+'[not a link](./code.html)'+String.fromCharCode(96),
        '> [Quote](./中文.txt)','- [List](./list.txt)'].join('\n'),'projects/alpha');
      return {raw:el.querySelectorAll('img,script,[onerror]').length,links:[...el.querySelectorAll('a')].map(a=>a.textContent)};
    });
    assert.equal(result.raw,0);
    assert.deepEqual(result.links,['官网','https://example.org/a','a','b','c','Quote','List']);
    const preview=await chat.getByText('运行说明').getAttribute('href');
    await page.goto(origin+'/'+preview);
    await dialog.getByText('Read this').waitFor();
    await close();
    await page.evaluate(rel=>previewFile(rel),nested+'/Diagram.excalidraw');
    const svg=dialog.getByRole('img',{name:'Excalidraw preview'});
    await svg.waitFor();
    assert.equal(await svg.locator('rect').count(),1);
    assert.equal(await svg.locator('script,ellipse,image,[stroke*="url"]').count(),0);
    assert.equal(await svg.locator('polyline').count(),2);
    assert.equal(await svg.locator('text').textContent(),'测试<script>test</script>');
    await dialog.getByText(/1 omitted/).waitFor();
    const width=async()=> (await svg.boundingBox()).width;
    const fit=await width();
    await dialog.getByRole('button',{name:'Zoom in'}).click();
    assert(await width()>fit && fit>0);
    await dialog.getByRole('button',{name:'Fit drawing'}).click();
    assert.equal(await width(),fit);
    await dialog.locator('[data-track-file]').click();
    await page.locator('#track-rel').waitFor();
    assert.equal(await page.locator('#track-rel').inputValue(),nested+'/Diagram.excalidraw');
    assert.deepEqual(errors,[]);
    console.log(phone?'mobile':'desktop','OK: ZIP, HTML sandbox, nested Markdown, Unicode, task, linked chat, safe URLs and deep links');
  }finally{await context.close()}
}
(async()=>{
  const browser=await chromium.launch({headless:true,chromiumSandbox:true,executablePath:process.env.CHROME_PATH});
  try{for(const phone of [false,true])await run(browser,phone)}finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
