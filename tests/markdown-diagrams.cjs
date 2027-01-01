'use strict';
// Exercise the shared Markdown renderer using a synthetic task, file and local web assets only.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const root = path.resolve(__dirname,'../aihub/web'), origin = 'http://diagrams.invalid';
const flow = 'flowchart LR\n  A["收集资料<br/>初步整理"] -->|"步骤一：校验"| B["复核"]\n  B -.->|"重新检查"| B';
const invalid = 'flowchart LR\n A --> [';
const fence = (lang, body) => '```'+lang+'\n'+body+'\n```';
const target = 'file:///example/brain/sample/review%20photo.png';
const imageLink = '/api/chat-image?name=review+photo.png&sig=example&v=1';
const text = ['2. 见 [review photo.png]('+target+')。','3. ![截图](./demo.png)',
  '![Remote](https://blocked.invalid/pixel.png)',fence('mermaid',flow),fence('mermaid',invalid),fence('text',flow),
  '[说明](./README.md)'].join('\n\n');
const member = {id:'m',agent:'agy',node:'mac',label:'Gemini',handle:'@gemini',kind:'tmux',
  session:'tmux:%3',state:'idle',readable:true};
const task = {id:'T-0003',title:'Test',project:'alpha',status:'todo',activity:[],tags:[],checklist:[],acceptance:[]};
const responses = {
  '/api/nodes':[{name:'mac',workspace:'/work',os:'macos',presets:[],tmux:true,gui:[]}],
  '/api/hub':{network:false,desktop_apps:false},'/api/tasks':[task],'/api/projects':[],
  '/api/calls':{active:[],recent:[]},'/api/fs':{items:[]},'/api/settings/translation':{enabled:false},
  '/api/tasks/T-0003/chats':{participants:[member],linked_chats:[]},
  '/api/nodes/mac/sessions/tmux:%3':{messages:[{role:'assistant',ts:100,text,chat_images:{[target]:imageLink}}],
    total:1,first:0,has_more:false,state:'idle',session:{cwd:'/work/projects/alpha'}}
};

async function run(browser,phone) {
  const context = await browser.newContext({serviceWorkers:'block',colorScheme:phone?'dark':'light',
    viewport:phone?{width:390,height:844}:{width:1440,height:900}});
  const page = await context.newPage(), errors = [];
  page.setDefaultTimeout(12000);
  page.on('pageerror',e=>errors.push(e.message));
  await context.route('**/*',route=>{
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    if (url.origin!==origin || !['HEAD','GET'].includes(req.method())) {
      errors.push(req.method()+' '+url.origin+key);
      return route.abort();
    }
    if (key==='/api/changes') {
      if (url.searchParams.get('since')==='1') return;
      return route.fulfill({json:{rev:1}});
    }
    if (key==='/api/chat-image' || key==='/fs/projects/alpha/demo.png') return route.fulfill({
      contentType:'image/png',headers:{'X-AIHub-File-Version':'v1'},
      body:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=','base64')});
    if (key.startsWith('/api/')) return route.fulfill({json:responses[key]||[]});
    if (key==='/fs/projects/alpha/README.md') return route.fulfill({
      contentType:'text/plain; charset=utf-8',headers:{'X-AIHub-File-Version':'v1'},
      body:fence('mermaid','sequenceDiagram\n  A->>B: 你好')});
    const file = path.join(root,key==='/'?'index.html':key);
    return file.startsWith(root+'/')&&fs.existsSync(file)?route.fulfill({path:file}):route.fulfill({status:404});
  });
  const rendered = async block => {
    await block.scrollIntoViewIfNeeded();
    const img = block.locator('img').first();
    await img.waitFor();
    assert(await img.evaluate(async el=>{ await el.decode(); return el.naturalWidth>0; }));
    assert(await block.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
  };
  try {
    await page.goto(origin+'/#t/T-0003',{waitUntil:'domcontentloaded'});
    const chat = page.locator('#tp-chat'), diagrams = chat.locator('.code.md-mermaid');
    const chart = diagrams.first(), source = chart.locator('button[data-diagram-source]');
    const link = chat.locator('a[data-chat-image]');
    await rendered(link);
    await rendered(chat.locator('.md-picture.embedded'));
    assert.equal(await link.getAttribute('href'),imageLink);
    assert.doesNotMatch(await chat.innerText(),/file:\/\/\//);
    assert.equal(await chat.locator('.md-picture').count(),2);
    await link.click();
    const preview = page.locator('dialog.file-preview[open]');
    await rendered(preview);
    assert.equal(await preview.locator('a[download]').getAttribute('href'),imageLink);
    assert.equal(await preview.locator('[data-track-file]').count(),0);
    await preview.locator('[data-close]').click();
    await rendered(chart);
    assert.equal(await diagrams.count(),2);
    assert(await chart.locator('pre').isHidden());
    await source.click();
    await chart.locator('pre').waitFor();
    responses['/api/nodes/mac/sessions/tmux:%3'].state = member.state = 'busy';
    await page.evaluate(() => pollTaskPage());
    assert(await chart.locator('pre').isVisible());
    responses['/api/nodes/mac/sessions/tmux:%3'].state = member.state = 'idle';
    await page.evaluate(() => pollTaskPage());
    assert.equal(await chart.locator('pre code').textContent(),flow);
    await page.evaluate(()=>{ window.copyText = value=>{window.lastCopied = value;}; });
    await chart.locator('[data-copy]').click();
    assert.equal(await page.evaluate(()=>window.lastCopied),flow);
    await source.click();
    await rendered(chart);
    await chart.locator('button[data-diagram-expand]').click();
    const full = page.locator('dialog.diagram-full[open]');
    await full.waitFor();
    await page.keyboard.press('Escape');
    await full.waitFor({state:'hidden'});
    await diagrams.last().scrollIntoViewIfNeeded();
    await diagrams.last().locator('pre').waitFor();
    assert.equal(await diagrams.last().locator('pre code').textContent(),invalid);
    assert.equal(await chat.locator('.code:not(.md-mermaid) pre code').innerText(),flow);
    await chat.getByText('说明',{exact:true}).click();
    await rendered(page.locator('dialog.file-preview[open] .md-mermaid'));
    assert.deepEqual(errors,[]);
    console.log(phone?'Mobile':'Desktop','OK: Mermaid chat and file preview, source, copy, expand, fallback, plain code');
  } finally { await context.close(); }
}

(async()=>{
  const browser = await chromium.launch({headless:true,chromiumSandbox:true,executablePath:process.env.CHROME_PATH});
  try { for (const phone of [false,true]) await run(browser,phone); }
  finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
