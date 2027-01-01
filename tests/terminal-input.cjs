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
  const desktop = {...session,id:'gui:other',kind:'gui',agent:'desktop',name:'Desktop'};
  const routeFor = s => '#s/mac/'+encodeURIComponent(s.id);
  const api = {
    '/api/hub':{network:false,desktop_apps:true},'/api/tasks':[],'/api/sessions':[session,desktop],'/api/projects':[],
    ['/api/nodes/mac/sessions/'+desktop.id]:{session:desktop,state:'idle',messages:[],first:0,total:0,has_more:false},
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
  const screen = page.locator('#screen');
  let x = 40;
  const interact = () => {
    const position = {x:x+=48,y:60};
    return phone ? screen.tap({position}) : screen.click({position});
  };
  const keysRequest = req=>req.method()==='POST' && decodeURIComponent(new URL(req.url()).pathname)===endpoint+'/keys';
  try {
    // A saved Chat selection must not re-open the obsolete tmux view. Desktop
    // sessions still have their own editor and must keep unsent drafts.
    await page.addInitScript(s=>sessionStorage.setItem('aihub.session-tab.'+JSON.stringify([s.node,s.id]),'chat'),session);
    await page.goto(origin+'/'+routeFor(desktop),{waitUntil:'domcontentloaded'});
    await page.fill('#input','Draft');
    const sidebarTerminal = async () => {
      if (phone) await page.click('#menu');
      await page.locator('#nav-running a[href="'+routeFor(session)+'"]').click();
      await page.waitForFunction(()=>state.tab==='screen' && state.read?.screen==='Ready for input');
    };
    await sidebarTerminal();
    await page.waitForFunction(()=>state.read?.screen==='Ready for input');
    assert.equal(await screen.isVisible(),true);
    for (const selector of ['#tabs','#chat','#session .dock','#keys','#btn-keys','#composer'])
      assert.equal(await page.locator(selector).isVisible(),false,selector);
    if (!phone) await focus('terminal-input');
    await interact();
    await focus('terminal-input');

    // Real Chromium composition updates. Inserting Chinese text directly skips preedit and cancellation.
    const cdp = await context.newCDPSession(page);
    const compose = text => cdp.send('Input.imeSetComposition',{text,selectionStart:text.length,selectionEnd:text.length});
    const ime = page.locator('#terminal-input');
    const collapsed = () => page.waitForFunction(()=>{
      const el = document.querySelector('#terminal-input');
      return !el.value && (getComputedStyle(el).opacity==='0' || el.clientHeight<10);
    });
    await compose('ni');
    await compose('nihao');
    assert.equal(await ime.inputValue(),'nihao');
    assert(await ime.evaluate(el=>{
      const style = getComputedStyle(el), box = el.getBoundingClientRect();
      return Number(style.opacity)>0 && style.visibility==='visible' && box.width>=64 &&
        box.height>=parseFloat(style.fontSize) && box.top>=0 && box.bottom<=innerHeight;
    }),'Pinyin should be visible while selecting a candidate');
    // The IME consumes the candidate keys. They must not reach tmux as terminal actions.
    for (const key of ['ArrowDown',' ','Enter'])
      await ime.dispatchEvent('keydown',{key,isComposing:true,keyCode:229,bubbles:true});
    await page.waitForTimeout(100);
    assert.deepEqual(sent,[]);
    const committed = page.waitForResponse(r=>keysRequest(r.request()) && r.request().postDataJSON().text==='你好');
    await cdp.send('Input.insertText',{text:'你好'});
    await collapsed();
    await committed; // No follow-up key should be needed to deliver the committed text.
    assert.deepEqual(sent,[{text:'你好'}]);
    await compose('cuo');
    await compose('');
    await collapsed();
    for (const text of ['中文','中文']) {
      await compose('zhongwen');
      await cdp.send('Input.insertText',{text});
      await collapsed();
    }
    await cdp.detach();
    await focus('terminal-input');
    const last = page.waitForResponse(r=>keysRequest(r.request()) && r.request().postDataJSON().keys?.includes('C-c'));
    await page.keyboard.type('abc');
    await page.keyboard.insertText('中文');
    const keys = [
      ['Enter','Enter'],['Escape','Escape'],['ArrowUp','Up'],['ArrowDown','Down'],['ArrowLeft','Left'],['ArrowRight','Right'],
      ['Tab','Tab'],['Shift+Tab','BTab'],['Backspace','BSpace'],['Delete','Delete'],['Home','Home'],['End','End'],
      ['PageUp','PageUp'],['PageDown','PageDown']
    ];
    for (const [key] of keys) {
      await page.keyboard.press(key);
      assert.equal(await page.evaluate(()=>document.activeElement.id),'terminal-input',key+' must stay in terminal');
    }
    for (const key of '12345yn ') await page.keyboard.press(key);
    for (const key of 'adeklortuw') await page.keyboard.press('Control+'+key);
    await page.keyboard.press('Control+c');
    await last;
    assert.deepEqual(sent.flatMap(row=>row.keys || [...row.text]),
      [...'你好中文中文abc中文',...keys.map(([,name])=>name),...'12345yn ',...[...'adeklortuw'].map(k=>'C-'+k),'C-c']);
    await page.keyboard.press('Control+Shift+F2');
    await focus('back');
    const count = sent.length;
    // Never send Enter ahead of the previous write or after a rejected write / session change.
    for (const fail of [true,false]) {
      await interact();
      await focus('terminal-input');
      let release;
      hold = new Promise(resolve=>{release=resolve;});
      const pending = page.waitForRequest(keysRequest);
      await page.keyboard.insertText('wait');
      await pending;
      await page.keyboard.press('Enter');
      if (!fail) {
        await page.evaluate(hash=>location.hash=hash,routeFor(desktop));
        await page.locator('#input').waitFor({state:'visible'});
      }
      const finished = page.waitForResponse(r=>keysRequest(r.request()) && r.request().postDataJSON().text==='wait');
      release(fail);
      await finished;
      hold = null;
      await page.waitForTimeout(150);
      assert.deepEqual(sent.slice(count),Array(fail ? 1 : 2).fill({text:'wait'}));
    }
    assert.equal(await page.inputValue('#input'),'Draft');
    // A separate chat is still available from Agents. Returning to the same
    // session via Open sessions must switch views without losing that draft.
    await page.evaluate(()=>location.hash='agents');
    const chat = page.locator('#view button[data-go="'+routeFor(session)+'?tab=chat"]');
    await chat.click();
    await page.fill('#input','Keep this text');
    await sidebarTerminal();
    await screen.waitFor();
    assert(await page.isHidden('#session .dock'));
    assert(await page.isHidden('#tabs'));
    await page.evaluate(()=>{
      const data = new DataTransfer();
      data.items.add(new File(['contents'],'hidden.txt',{type:'text/plain'}));
      document.querySelector('#screen').dispatchEvent(new DragEvent('drop',{bubbles:true,dataTransfer:data}));
      document.querySelector('#composer').requestSubmit();
    });
    await page.goBack();
    await page.locator('#input').waitFor();
    assert.equal(await page.inputValue('#input'),'Keep this text');
    assert.equal(await page.evaluate(()=>state.files.length),0);
    await sidebarTerminal();
    await interact();
    await focus('terminal-input');
    await page.evaluate(()=>{state.cur.isolation_id='a'.repeat(32);});
    const start = sent.length;
    const isolated = page.waitForResponse(r=>keysRequest(r.request()) && r.request().postDataJSON().keys?.includes('n'));
    for (const key of '123yn') await page.keyboard.press(key);
    await isolated;
    await page.keyboard.insertText('blocked');
    await page.waitForFunction(()=>document.activeElement?.id!=='terminal-input');
    assert.deepEqual(sent.slice(start),[...'123yn'].map(k=>({keys:[k]})));
    assert.deepEqual(errors,[]);
    console.log(phone?'Mobile':'Desktop','OK: terminal-only view, Chinese IME, focus, all former shortcuts, ordered input, draft and failed writes');
  } finally { if (errors.length) console.error(errors); await context.close(); }
}
(async()=>{
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH||undefined,chromiumSandbox:true,
    headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run','--disable-default-apps']});
  try { await run(browser,false); await run(browser,true); } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
