'use strict';
// Task detail disclosures and drafts, with no live service.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://task-details.invalid';

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block',colorScheme:phone?'dark':'light',
    viewport:phone ? {width:390,height:844} : {width:1440,height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(6000);
  const errors = [];
  page.on('pageerror',e=>errors.push(e.message));
  const tasks = ['Prepare the preview','Review the copy'].map((title,i)=>({id:'T-000'+(i+1),title,
    project:'demo',status:'in_progress',priority:'medium',due:'',tags:[],activity:[],checklist:[],
    acceptance:[{text:'The preview fits on mobile.',state:''}],description:'Check the layout on small screens.'}));
  const session = {id:'tmux:%1',agent:'codex',node:'mac',kind:'tmux',is_agent:true,state:'idle',name:'Terminal'};
  const api = {
    '/api/hub':{network:false,desktop_apps:false},'/api/tasks':tasks,'/api/sessions':[session],
    '/api/projects':[{slug:'demo',title:'Preview',tasks:2,open:2,by_status:{in_progress:2}}],
    '/api/nodes':[{name:'mac',hostname:'test',workspace:'/demo',tmux:true,gui:[],presets:['codex']}],
    '/api/tasks/T-0001/chats':{participants:[{...session,id:'member',session:session.id,label:'Codex',handle:'@codex'}]},
    '/api/tasks/T-0002/chats':{participants:[]},'/api/calls':{active:[],recent:[]},
    '/api/fs':{items:[]},'/api/settings/translation':{enabled:false},'/api/handoffs':[],'/api/stats':[],
    '/api/history':[],'/api/shares':{spaces:[],nodes:[]},'/api/setup':{machines:[],nodes:[],spaces:[],connections:[]}
  };
  await context.route('**/*',route=>{
    const req = route.request(), url = new URL(req.url()), key = url.pathname;
    if (url.origin !== origin || req.method() !== 'GET') return route.abort();
    if (key === '/api/changes') return url.searchParams.get('since') === '1' ? undefined : route.fulfill({json:{rev:1}});
    if (Object.hasOwn(api,key)) return route.fulfill({json:api[key]});
    const file = path.join(root,key === '/' ? 'index.html' : key);
    return file.startsWith(root+'/') && fs.existsSync(file) ? route.fulfill({path:file}) : route.fulfill({status:404});
  });
  const panel = page.locator('#panel'), draft = panel.locator('#tq-message');
  const toggle = id => panel.locator('#t-'+id+' > summary').click();
  const layout = async open => {
    for (const id of ['properties','quick']) assert.equal(await panel.locator('#t-'+id).evaluate(el=>el.open),open);
    for (const id of ['t-prio','t-due','t-addtag','tq-message']) assert.equal(await panel.locator('#'+id).isVisible(),open,id);
    assert(await panel.evaluate(el=>el.scrollWidth <= el.clientWidth+1));
  };
  try {
    await page.goto(origin+'/#tasks',{waitUntil:'domcontentloaded'});
    await page.waitForFunction(()=>state.tasks.length===2 && document.querySelector('.page-tasks'));
    await page.evaluate(()=>openTask('T-0001'));
    await layout(false);
    assert.deepEqual(await panel.locator('#t-desc-v,#t-newacc,#t-newck,#t-properties,#t-quick')
      .evaluateAll(nodes=>nodes.slice(0,3).map(el=>el.id)),['t-desc-v','t-newacc','t-newck']);
    if (process.env.PANEL_SHOT) await page.screenshot({path:process.env.PANEL_SHOT+(phone?'-phone':'-desktop')+'.png'});
    await toggle('properties');
    await toggle('quick');
    await draft.fill('Keep this draft');
    await page.evaluate(()=>renderTaskPanel());
    await layout(true);
    await toggle('quick');
    await toggle('properties');
    await layout(false);
    await toggle('quick');
    await page.waitForFunction(()=>document.querySelector('#tq-message')?.value==='Keep this draft');
    await toggle('properties');
    await page.evaluate(()=>openTask('T-0002'));
    await layout(false);
    assert.deepEqual(errors,[]);
    console.log(phone?'Mobile':'Desktop','OK: task detail order, disclosures, drafts and task switch');
  } finally { if (errors.length) console.error(errors); await context.close(); }
}
(async()=>{
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH||undefined,chromiumSandbox:true,
    headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run','--disable-default-apps']});
  try { await run(browser,false); await run(browser,true); } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
