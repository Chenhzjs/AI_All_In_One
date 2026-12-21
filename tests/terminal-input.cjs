'use strict';
// A simulated tmux screen. No requests reach a running hub or terminal.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://terminal-input.invalid';

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block',hasTouch:phone,
    viewport:phone ? {width:390,height:844} : {width:1440,height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(6000);
  const errors = [], sent = [];
  page.on('pageerror',e=>errors.push(e.message));
  const session = {id:'tmux:%1',agent:'codex',node:'mac',kind:'tmux',is_agent:true,state:'idle',name:'Terminal'};
  const endpoint = '/api/nodes/mac/sessions/'+session.id;
  const api = {
    '/api/hub':{network:false,desktop_apps:false},'/api/tasks':[],'/api/sessions':[session],'/api/projects':[],
    '/api/nodes':[{name:'mac',hostname:'test',workspace:'/demo',tmux:true,gui:[],presets:['codex']}],
    '/api/calls':{active:[],recent:[]},'/api/fs':{items:[]},'/api/settings/translation':{enabled:false},
    '/api/handoffs':[],'/api/stats':[],'/api/history':[],'/api/shares':{spaces:[],nodes:[]},
    '/api/setup':{machines:[],nodes:[],spaces:[],connections:[]}
  };
  let hold;
  await context.route('**/*',async route=>{
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    if (url.origin !== origin) return route.abort();
    if (req.method() === 'POST' && key === endpoint+'/keys') {
      const body = req.postDataJSON();
      sent.push(body);
      if (hold && body.text) {
        const fail = await hold;
        if (fail) return route.fulfill({status:409,json:{error:'Session changed'}});
      }
      return route.fulfill({json:{ok:true}});
    }
    if (req.method() !== 'GET') { errors.push('Unexpected write '+key); return route.abort(); }
    if (key === '/api/changes') return url.searchParams.get('since') === '1' ? undefined : route.fulfill({json:{rev:1}});
    if (key === endpoint) return route.fulfill({json:{session,state:'idle',transcript:'fixture',
      screen:'Ready for input',screen_hash:'abcdef123456',messages:[],first:0,total:0,has_more:false}});
    if (Object.hasOwn(api,key)) return route.fulfill({json:api[key]});
    const file = path.join(root,key === '/' ? 'index.html' : key);
    return file.startsWith(root+'/') && fs.existsSync(file) ? route.fulfill({path:file}) : route.fulfill({status:404});
  });
  const focus = id => page.waitForFunction(name=>document.activeElement?.id===name,id);
  const terminal = page.locator('#tabs [data-tab=screen]'), screen = page.locator('#screen');
  let x = 40;
  const interact = () => {
    const position = {x:x+=48,y:60};
    return phone ? screen.tap({position}) : screen.click({position});
  };
  const keysRequest = req=>req.method()==='POST' && decodeURIComponent(new URL(req.url()).pathname)===endpoint+'/keys';
  try {
    await page.goto(origin+'/#s/mac/'+encodeURIComponent(session.id),{waitUntil:'domcontentloaded'});
    await page.waitForFunction(()=>state.read?.screen==='Ready for input');
    await terminal.click();
    if (phone) await interact();
    await focus('terminal-input');
    const last = page.waitForResponse(r=>keysRequest(r.request()) && r.request().postDataJSON().keys?.includes('C-c'));
    await page.keyboard.type('abc');
    await page.keyboard.insertText('中文');
    for (const key of ['ArrowUp','Tab','Shift+Tab','Enter','Control+c']) await page.keyboard.press(key);
    await last;
    const firstKey = sent.findIndex(row=>row.keys);
    assert.equal(sent.slice(0,firstKey).map(row=>row.text).join(''),'abc中文');
    assert.deepEqual(sent.slice(firstKey).flatMap(row=>row.keys),['Up','Tab','BTab','Enter','C-c']);
    await page.keyboard.press('Control+Shift+F2');
    await focus('input');
    const count = sent.length;
    await page.keyboard.type('Draft');
    assert.equal(await page.inputValue('#input'),'Draft');
    // Never send Enter ahead of the previous write or after a rejected write / tab change.
    for (const fail of [true,false]) {
      await interact();
      await focus('terminal-input');
      let release;
      hold = new Promise(resolve=>{release=resolve;});
      const pending = page.waitForRequest(keysRequest);
      await page.keyboard.insertText('wait');
      await pending;
      await page.keyboard.press('Enter');
      if (!fail) await page.locator('#tabs [data-tab=chat]').click();
      const finished = page.waitForResponse(r=>keysRequest(r.request()) && r.request().postDataJSON().text==='wait');
      release(fail);
      await finished;
      hold = null;
      await page.waitForTimeout(150);
      assert.deepEqual(sent.slice(count),Array(fail ? 1 : 2).fill({text:'wait'}));
    }
    assert.equal(await page.inputValue('#input'),'Draft');
    assert.deepEqual(errors,[]);
    console.log(phone?'Mobile':'Desktop','OK: terminal focus, text, ordered keys, chat draft and failed writes');
  } finally { if (errors.length) console.error(errors); await context.close(); }
}
(async()=>{
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH||undefined,chromiumSandbox:true,
    headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run','--disable-default-apps']});
  try { await run(browser,false); await run(browser,true); } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
