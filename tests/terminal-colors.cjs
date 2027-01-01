'use strict';
// Only fixture traffic. Exercise the real session poller and terminal renderer together.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname,'../aihub/web');
const origin = 'http://terminal-colors.invalid';
const session = {id:'tmux:%1',agent:'codex',node:'mac',kind:'tmux',is_agent:true,state:'idle',name:'Terminal'};
const endpoint = '/api/nodes/mac/sessions/'+session.id;
const api = {
  '/api/hub':{network:false,desktop_apps:false},'/api/tasks':[],'/api/sessions':[session],'/api/projects':[],
  '/api/nodes':[{name:'mac',hostname:'test',workspace:'/demo',tmux:true,gui:[],presets:['codex']}],
  '/api/calls':{active:[],recent:[]},'/api/fs':{items:[]},'/api/settings/translation':{enabled:false},
  '/api/handoffs':[],'/api/stats':[],'/api/history':[],'/api/shares':{spaces:[],nodes:[]},
  '/api/setup':{machines:[],nodes:[],spaces:[],connections:[]}
};
const literal = '<img src="fixture.png" onerror="window.executed=true"> & 中文';
const plain = 'plain red bright indexed heavy regular\nnormal reverse restored reset\n'+literal;
const colored = 'plain \x1b[31mred \x1b[91mbright \x1b[38;5;46mindexed \x1b[1mheavy \x1b[22mregular\n'+
  '\x1b[38;2;11;22;33;48;2;181;182;183mnormal \x1b[7mreverse \x1b[27mrestored \x1b[0mreset\n'+literal;

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block',hasTouch:phone,colorScheme:phone?'dark':'light',
    viewport:phone ? {width:390,height:844} : {width:1440,height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(6000);
  const errors = [], reads = [];
  let frame = {screen:plain,screen_hash:'abcdef123456',screen_ansi:colored,ansi_hash:'abcdef000001'};
  page.on('pageerror',e=>errors.push(e.message));
  await context.route('**/*',async route=>{
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    if (url.origin !== origin) return route.abort();
    if (req.method() !== 'GET') { errors.push('Unexpected write '+key); return route.abort(); }
    if (key === '/api/changes') return url.searchParams.get('since') === '1' ? undefined : route.fulfill({json:{rev:1}});
    if (key === endpoint) {
      reads.push(Object.fromEntries(url.searchParams));
      return route.fulfill({json:{session,state:'idle',transcript:'fixture',messages:[],first:0,total:0,has_more:false,...frame}});
    }
    if (Object.hasOwn(api,key)) return route.fulfill({json:api[key]});
    const file = path.join(root,key === '/' ? 'index.html' : key);
    return file.startsWith(root+'/') && fs.existsSync(file) ? route.fulfill({path:file}) : route.fulfill({status:404});
  });
  const screen = page.locator('#screen');
  const styles = () => screen.evaluate(el=>{
    // Locate each token by text offset, independent of span grouping or class names.
    const walker = document.createTreeWalker(el,NodeFilter.SHOW_TEXT);
    const samples = {};
    let node, offset = 0;
    while ((node=walker.nextNode())) {
      const css = getComputedStyle(node.parentElement);
      for (const match of el.textContent.matchAll(/\b[a-z]+\b/g)) {
        if (offset <= match.index && match.index < offset+node.length)
          samples[match[0]] = {fg:css.color,bg:css.backgroundColor,weight:Number(css.fontWeight)};
      }
      offset += node.length;
    }
    return samples;
  });
  const pollFrame = async next=>{
    const previous = frame;
    frame = {...frame,screen:null,screen_ansi:null,...next};
    assert(await page.evaluate(async()=>{ const ok = await poll(); clearTimeout(state.poll); return ok; }));
    assert.equal(reads.at(-1).ansi_hash,previous.ansi_hash);
    assert.equal(reads.at(-1).screen_hash,previous.screen_hash);
    assert.equal(await screen.textContent(),frame.screen ?? plain);
  };
  try {
    await page.goto(origin+'/#s/mac/'+encodeURIComponent(session.id),{waitUntil:'domcontentloaded'});
    await page.waitForFunction(()=>state.tab==='screen' && state.read?.screen_hash==='abcdef123456');
    await page.evaluate(()=>clearTimeout(state.poll));
    await screen.waitFor();
    const bounds = await screen.boundingBox();
    assert(page.viewportSize().height - bounds.y - bounds.height < 64, 'Terminal must fill the available height');
    if (process.env.TERMINAL_SHOTS)
      await page.screenshot({path:path.join(process.env.TERMINAL_SHOTS,phone?'terminal-phone.png':'terminal-desktop.png')});
    assert.equal(await screen.textContent(),plain);
    assert.equal(await screen.locator('img').count(),0);
    assert.equal(await page.evaluate(()=>window.executed),undefined);
    const s = await styles();
    assert.equal(new Set([s.plain.fg,s.red.fg,s.bright.fg,s.indexed.fg]).size,4);
    assert(s.heavy.weight>s.plain.weight);
    assert.equal(s.regular.weight,s.plain.weight);
    assert.equal(s.normal.fg,'rgb(11, 22, 33)');
    assert.equal(s.normal.bg,'rgb(181, 182, 183)');
    assert.equal(s.reverse.fg,s.normal.bg);
    assert.equal(s.reverse.bg,s.normal.fg);
    assert.deepEqual(s.restored,s.normal);
    assert.equal(s.reset.fg,s.plain.fg);
    assert.equal(s.reset.weight,s.plain.weight);

    // An empty delta must not rebuild the DOM or disturb an active copy selection.
    const original = await screen.evaluateHandle(el=>{
      const range = document.createRange();
      range.selectNodeContents(el);
      const selection = getSelection();
      selection.removeAllRanges(); selection.addRange(range);
      return el.firstChild;
    });
    assert.equal(await page.evaluate(()=>getSelection().toString()),plain);
    await pollFrame({});
    assert(await screen.evaluate((el,first)=>el.firstChild===first,original));
    assert.equal(await page.evaluate(()=>getSelection().toString()),plain);
    await page.evaluate(()=>getSelection().removeAllRanges());
    await original.dispose();

    // Style changes do not require a new text snapshot.
    await pollFrame({screen_ansi:colored.replace('[31m','[34m'),ansi_hash:'abcdef000002'});
    const blue = (await styles()).red.fg;
    assert.notEqual(blue,s.red.fg);
    assert.notEqual(blue,s.plain.fg);
    await pollFrame({ansi_hash:'abcdef000003'});
    assert.equal((await styles()).red.fg,s.plain.fg);
    await pollFrame({screen_ansi:colored,ansi_hash:'abcdef000004'});
    assert.equal((await styles()).red.fg,s.red.fg);
    await pollFrame({screen:plain,screen_ansi:colored+'extra',ansi_hash:'abcdef000005'});
    assert.equal((await styles()).red.fg,s.plain.fg);
    await pollFrame({screen:'Plain output',screen_hash:'abcdef123457',ansi_hash:'abcdef000006'});
    assert.equal(await screen.locator('img').count(),0);
    assert(reads.every(q=>q.screen==='1' && q.ansi==='1'));
    assert.deepEqual(errors,[]);
    console.log(phone?'Mobile':'Desktop','OK: terminal colors, SGR styles, safe text, selection and color-only polling');
  } finally { if (errors.length) console.error(errors); await context.close(); }
}
(async()=>{
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH||undefined,chromiumSandbox:true,
    headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run','--disable-default-apps']});
  try { await run(browser,false); await run(browser,true); } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
