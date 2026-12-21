'use strict';
// Synthetic memories and tasks. No request leaves this test.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname,'../aihub/web');
const origin = 'http://memory.invalid';

async function run(browser, mobile) {
  const context = await browser.newContext({serviceWorkers:'block', colorScheme:mobile?'dark':'light',
    viewport:mobile?{width:390,height:844}:{width:1360,height:850}});
  const page = await context.newPage();
  page.setDefaultTimeout(6000);
  const now = Math.floor(Date.now()/1000);
  const item = (id, text, source, project='', status='active') => ({id,text,project,status,source,created:now-600,updated:now-500});
  const memories = [item('m1','Keep replies short.','explicit'),item('m2','Use bilingual titles.','observed','demo'),
    item('m3','Preview in <sample> before publishing.','agent','demo','pending'),
    item('m4','Only for another project.','manual','other')];
  const projects = ['demo','other'].map(slug=>({slug,title:slug==='demo'?'Demo':'Other',tasks:0,open:0,by_status:{}}));
  const data = {'/api/hub':{desktop_apps:false,network:false},'/api/sessions':[],'/api/nodes':[],
    '/api/tasks':[], '/api/projects':projects, '/api/fs':{items:[]}, '/api/settings/translation':{enabled:false},
    '/api/handoffs':[],'/api/stats':[{name:'memory',items:4,linked:4,pending:1}],'/api/history':[],'/api/calls':{active:[],recent:[]},'/api/shares':{spaces:[],nodes:[]}};
  const errors = [], writes = [];
  page.on('pageerror',e=>errors.push(e.message));
  await context.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url()), key=url.pathname;
    const json = result => route.fulfill({json:result});
    if (url.origin !== origin) return route.abort();
    if (key==='/api/memories' && req.method()==='GET') return json({items:memories});
    if (key==='/api/memories' || key.startsWith('/api/memories/')) {
      const id = key.split('/')[3], method=req.method(), body=req.postDataJSON();
      writes.push([method,id,body]);
      if (method==='POST') {
        if (body.text==='duplicate') return route.fulfill({status:409,json:{error:'Memory already exists.'}});
        const saved=Object.assign(item('new',body.text,'manual',body.project),body);
        memories.push(saved);
        return json(saved);
      }
      const i=memories.findIndex(m=>m.id===id);
      if (method==='PATCH' && body.status==='active' && memories[i]?.replaces) {
        const [proposal]=memories.splice(i,1);
        const original=memories.find(m=>m.id===proposal.replaces);
        if (proposal.retire) {
          memories.splice(memories.indexOf(original),1);
          return json({status:'retired'});
        }
        return json(Object.assign(original,{text:proposal.text,kind:proposal.kind,isolated:false}));
      }
      if (i>=0 && method==='PATCH') return json(Object.assign(memories[i],body));
      if (i>=0 && method==='DELETE') { memories.splice(i,1); return json({ok:true}); }
    }
    if (req.method()!=='GET') { errors.push(key); return route.abort(); }
    if (Object.hasOwn(data,key)) return json(data[key]);
    if (key==='/api/changes') return url.searchParams.get('since')==='1' ? undefined : json({rev:1});
    const file = path.join(root,key==='/'?'index.html':key);
    return file.startsWith(root+'/') && fs.existsSync(file) ? route.fulfill({path:file}) : route.fulfill({status:404});
  });
  const panel = page.locator('#memory-page'), dialog = panel.getByRole('dialog');
  const scope = panel.locator('#memory-scope'), search=panel.locator('input[type=search]');
  const kind = panel.locator('#memory-kind'), project = dialog.locator('[name=project]');
  const grant = dialog.locator('[name=isolated]'), dialogType = dialog.locator('[name=kind]');
  const row = id => panel.locator('[data-memory="'+id+'"]');
  const click = (el,name) => el.getByRole('button',{name,exact:true}).click();
  const layout = async () => assert(await panel.evaluate(el=>el.scrollWidth<=el.clientWidth+1 &&
    el.getBoundingClientRect().right<=innerWidth+1 && [...el.querySelectorAll('.mem-row')].every(r=>r.scrollWidth<=r.clientWidth+1)));
  try {
    await page.goto(origin+'/#memory',{waitUntil:'domcontentloaded'});
    await row('m4').waitFor();
    await panel.locator('[data-scope=global] [data-memory=m1]').waitFor();
    assert.equal(await page.locator('#n-memory').textContent(),'1');
    await panel.locator('[data-scope=project] [data-memory=m2]').waitFor();
    assert.equal(await panel.locator('sample').count(),0);
    assert.equal(await panel.locator('[data-memory]').count(),4);
    assert.deepEqual(writes,[]);
    await layout();
    if (process.env.LIBRARY_SHOTS) await page.screenshot({path:path.join(process.env.LIBRARY_SHOTS,mobile?'memory-phone.png':'memory.png')});
    await scope.selectOption('');
    assert.equal(await panel.locator('[data-memory]').count(),1);
    await scope.selectOption('demo');
    assert.equal(await panel.locator('[data-memory]').count(),2);
    await search.fill('Preview');
    await panel.evaluate(el=>el.reloadMemories());
    assert.equal(await panel.locator('[data-memory]').count(),1);
    assert.equal(await scope.inputValue(),'demo');
    await search.fill('');
    await page.evaluate(()=>setProject('demo'));
    await row('m1').waitFor();
    assert.equal(await row('m4').count(),0);
    assert.equal(await scope.locator('[value=other]').count(),0);
    await click(row('m3'),'Edit');
    assert.equal(await grant.count(),0);
    await dialogType.selectOption('constraint');
    await dialog.locator('textarea').fill('Preview on phones.');
    await click(dialog,'Save');
    await row('m3').getByText('Preview on phones.').waitFor();
    await click(row('m3'),'Approve');
    await panel.locator('[data-status=active] [data-memory=m3]').waitFor();
    assert.deepEqual(writes[1],['PATCH','m3',{status:'active'}]);
    await kind.selectOption('constraint');
    assert.equal(await panel.locator('[data-memory]').count(),1);
    await kind.selectOption('*');
    await click(panel,'Add memory');
    assert.equal(await project.inputValue(),'demo');
    assert.equal(await grant.isChecked(),false);
    assert.equal(await dialogType.inputValue(),'preference');
    await dialog.locator('textarea').fill('duplicate');
    await click(dialog,'Save');
    await dialog.getByText('Memory already exists.').waitFor();
    assert.equal(await dialog.locator('textarea').inputValue(),'duplicate');
    await dialog.locator('textarea').fill('界面用中文。');
    await grant.check();
    await project.selectOption('');
    assert.equal(await grant.isChecked(),false);
    await click(dialog,'Save');
    await row('new').getByText('界面用中文。').waitFor();
    assert.deepEqual(writes.at(-1),['POST',undefined,{text:'界面用中文。',project:'',kind:'preference',isolated:false}]);
    await click(row('new'),'Forget');
    await click(dialog,'Cancel');
    assert.equal(writes.length,4);
    await click(row('new'),'Forget');
    await click(dialog,'Forget');
    await row('new').waitFor({state:'detached'});
    assert.equal(writes.at(-1)[0],'DELETE');
    memories.push(item('m5','Consider this.','agent','','pending'));
    await panel.evaluate(el=>el.reloadMemories());
    await click(row('m5'),'Dismiss');
    await click(dialog,'Dismiss');
    await row('m5').waitFor({state:'detached'});
    assert.equal(memories.length,4);
    await click(row('m2'),'Edit');
    await dialogType.selectOption('decision');
    await grant.check();
    await click(dialog,'Save');
    await row('m2').getByText('Isolated access').waitFor();
    await click(row('m2'),'Edit');
    assert(await grant.isChecked());
    await dialog.locator('textarea').fill('New wording');
    assert.equal(await grant.isChecked(),false);
    await click(dialog,'Cancel');
    const replacement={...item('m6','Use short titles.','agent','demo','pending'),kind:'constraint',replaces:'m2',retire:false};
    memories.push(replacement);
    await panel.evaluate(el=>el.reloadMemories());
    await click(row('m6'),'Edit');
    assert(await project.isDisabled());
    await click(dialog,'Cancel');
    await click(row('m6'),'Review update');
    await dialog.getByText('Use bilingual titles.').waitFor();
    await dialog.getByText('Use short titles.').waitFor();
    await dialog.getByText(/removes isolated access/).waitFor();
    await click(dialog,'Approve update');
    await row('m2').getByText('Use short titles.').waitFor();
    assert.deepEqual(writes.at(-1),['PATCH','m6',{status:'active'}]);
    assert.equal(await row('m2').getByText('Isolated access').count(),0);
    memories.push({...replacement,id:'m7',retire:true,stale:true});
    await panel.evaluate(el=>el.reloadMemories());
    await row('m7').getByText(/outdated/).waitFor();
    assert.equal(await row('m7').getByRole('button').count(),1);
    await click(row('m7'),'Dismiss');
    await click(dialog,'Dismiss');
    await row('m7').waitFor({state:'detached'});
    memories.push({...replacement,id:'m8',retire:true});
    await panel.evaluate(el=>el.reloadMemories());
    await click(row('m8'),'Review retirement');
    await dialog.getByText('Use short titles.').waitFor();
    await click(dialog,'Retire');
    await row('m2').waitFor({state:'detached'});
    assert.equal(await row('m8').count(),0);
    assert.deepEqual(writes.at(-1),['PATCH','m8',{status:'active'}]);
    await layout();
    assert.deepEqual(errors,[]);
    console.log(mobile?'Mobile':'Desktop','OK: scope, type, isolated approval, stale proposals, updates, retirement and forgetting');
  } finally { await context.close(); }
}
(async()=>{
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH||undefined, chromiumSandbox:true,
    headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run','--disable-default-apps']});
  try { await run(browser,false); await run(browser,true); } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
