'use strict';
// In-memory workspace. The chat, Hub revision and artifact history never change.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const root = path.resolve(__dirname,'../aihub/web'), origin = 'http://preview.invalid';
const dir = 'projects/alpha', drawing = dir+'/Diagram.excalidraw', note = dir+'/README.md', image = dir+'/Figure.svg';
const member = {id:'m',agent:'codex',node:'mac',label:'GPT',handle:'GPT',kind:'tmux',session:'tmux:%3',state:'idle',readable:true};
const task = {id:'T-0003',title:'Test',project:'alpha',status:'todo',activity:[],tags:[],checklist:[],acceptance:[]};
const text = '[查看图纸](./Diagram.excalidraw) · [查看图片](./Figure.svg)';
const responses = {
  '/api/nodes':[{name:'mac',workspace:'/my work',os:'macos',presets:[],tmux:true,codex_history:true,gui:[]}],
  '/api/hub':{network:false,desktop_apps:false,tracked_artifacts:true},'/api/tasks':[task],'/api/projects':[],
  '/api/calls':{active:[],recent:[]},'/api/fs':{items:[],path:''},'/api/settings/translation':{enabled:false},
  '/api/tasks/T-0003/chats':{participants:[member],linked_chats:[]},
  '/api/tasks/T-0003/linked-chats':{items:[]},
  '/api/nodes/mac/sessions/tmux:%3':{messages:[{role:'assistant',ts:new Date().toISOString(),text}],
    total:1,first:0,has_more:false,state:'idle',session:{cwd:'/my work/'+dir}},
  '/api/tracked-artifacts':{items:[{id:'old',rel:drawing,project:'alpha',name:'Diagram.excalidraw',title:'Archive',
    revision:1,size:100,versions:[{revision:1,size:100,name:'Diagram.excalidraw'}]}]}
};
const diagram = text => JSON.stringify({type:'excalidraw',elements:[{type:'text',x:0,y:0,width:160,height:25,text}]});
const figure = width => '<svg xmlns="http://www.w3.org/2000/svg" width="'+width+'" height="22"><rect width="100%" height="100%" fill="blue"/></svg>';

async function run(browser) {
  const context = await browser.newContext({serviceWorkers:'block',viewport:{width:1440,height:900}});
  const page = await context.newPage(), errors = [], reads = [];
  const files = new Map([
    [drawing,{body:diagram('初稿'),version:'d1',type:'application/json'}],
    [note,{body:'# 初版',version:'m1',type:'text/plain; charset=utf-8'}],
    [image,{body:figure(32),version:'i1',type:'image/svg+xml'}]
  ]);
  page.setDefaultTimeout(7000);
  page.on('pageerror',e=>errors.push(e.message));
  await context.route('**/*',route=>{
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname), method = req.method();
    if (url.origin!==origin || !['HEAD','GET'].includes(method)) { errors.push(method+' '+key); return route.abort(); }
    if (key.startsWith('/fs/')) {
      const rel = key.slice(4), file = files.get(rel);
      reads.push({rel,method,v:url.searchParams.get('v'),version:file?.version});
      if (!file) return route.fulfill({status:404});
      const headers = {'Content-Type':file.type,'Content-Length':String(Buffer.byteLength(file.body)),
        'X-AIHub-File-Version':file.version,'Cache-Control':'private, max-age=3600'};
      return route.fulfill({headers,body:method==='HEAD'?undefined:file.body});
    }
    if (/^\/api\/tracked-artifacts\/[^/]+\/versions\b/.test(key)) {
      errors.push('Chat read archived content at '+key);
      return route.fulfill({body:diagram('历史快照'),contentType:'application/json'});
    }
    if (key==='/api/changes') {
      if (url.searchParams.get('since')==='1') return;
      return route.fulfill({json:{rev:1}});
    }
    if (key.startsWith('/api/')) return route.fulfill({json:responses[key]||[]});
    const file = path.join(root,key==='/'?'index.html':key);
    return file.startsWith(root+'/')&&fs.existsSync(file)?route.fulfill({path:file}):route.fulfill({status:404});
  });
  const chat = page.locator('#tp-chat'), dialog = page.locator('dialog.file-preview[open]').last();
  const open = label => chat.getByText(label,{exact:true}).click();
  const close = () => dialog.locator('[data-close]').click();
  const svg = dialog.getByRole('img',{name:'Excalidraw preview'});
  const displayed = async label => {
    await svg.locator('text').filter({hasText:label}).waitFor();
    assert.equal(await svg.locator('text').textContent(),label);
  };
  const expectWidth = width => page.waitForFunction(w=>{
    const img = document.querySelector('dialog.file-preview[open] .file-content img');
    return img?.complete && img.naturalWidth===w;
  },width);
  try {
    await page.goto(origin+'/#t/T-0003',{waitUntil:'domcontentloaded'});
    await open('查看图纸');
    await displayed('初稿');
    await dialog.getByRole('button',{name:'Zoom in'}).click();
    const zoom = dialog.getByRole('button',{name:'Fit drawing'});
    assert.equal(await zoom.textContent(),'150%');
    // Same byte length, different revision. No chat event or page reload.
    Object.assign(files.get(drawing),{body:diagram('新版'),version:'d2'});
    await displayed('新版');
    assert.equal(await zoom.textContent(),'150%');
    assert(reads.some(r=>r.rel===drawing && r.method==='HEAD' && r.version==='d2'));

    // Manual reload must read the file even if the version token did not change.
    files.get(drawing).body = diagram('手动');
    await dialog.locator('[data-file-refresh]').click();
    await displayed('手动');
    await close();
    Object.assign(files.get(drawing),{body:diagram('重开'),version:'d3'});
    await open('查看图纸');
    await displayed('重开');
    const original = files.get(drawing);
    files.delete(drawing);
    await svg.waitFor({state:'detached'});
    await dialog.locator('.file-content').filter({hasText:/not found|missing|unavailable|deleted|removed/i}).waitFor();
    assert.equal(await dialog.locator("a[download]").count(),0);
    files.set(drawing,{...original,body:diagram('恢复')});
    await displayed('恢复');
    await dialog.locator("a[download]").waitFor();
    await close();
    const drawingRequests = reads.filter(r=>r.rel===drawing).length;

    await open('查看图片');
    await expectWidth(32);
    Object.assign(files.get(image),{body:figure(64),version:'i2'});
    await expectWidth(64);
    await close();
    assert.equal(reads.filter(r=>r.rel===drawing).length,drawingRequests,'Closed drawings must stop polling');
    const urls = reads.filter(r=>r.rel===image && r.method==='GET').map(r=>r.v);
    assert(urls.length>=2 && urls.every(Boolean) && new Set(urls).size===urls.length,
      'Image GETs need unique v parameters: '+JSON.stringify(urls));

    await page.evaluate(rel=>previewFile(rel),note);
    const panel = page.locator('#panel .pv-body');
    await panel.getByText('初版',{exact:true}).waitFor();
    await Promise.all([
      page.waitForResponse(r=>r.request().method()==='HEAD' && r.url().includes('README.md')),
      page.evaluate(()=>window.dispatchEvent(new Event('focus')))
    ]);
    Object.assign(files.get(note),{body:'# 终版',version:'m2'});
    await panel.getByText('终版',{exact:true}).waitFor();
    assert.equal(await panel.getByText('初版',{exact:true}).count(),0);
    assert.equal(reads.filter(r=>r.rel===note && r.method==='GET').length,2,'Unchanged checks must not download Markdown');
    await page.locator('#panel #pn-x').click();
    assert.deepEqual(errors,[]);
    console.log('OK: live workspace previews, zoom, manual reload, reopen, deletion, image URLs and Markdown panel');
  } finally { await context.close(); }
}
(async()=>{
  const browser = await chromium.launch({headless:true,chromiumSandbox:true,executablePath:process.env.CHROME_PATH});
  try { await run(browser); } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
