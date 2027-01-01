'use strict';
// All network requests are intercepted. No real project, files, prompts, CLI or MCP server.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://aihub-isolation.invalid';

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block', colorScheme:phone?'dark':'light',
    viewport:phone?{width:390,height:844}:{width:1440,height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(6000);
  const errors = [], writes = [];
  page.on('pageerror',e=>errors.push(e.message));
  const tasks = ['App','General'].map((title,i)=>({id:'T-000'+(i+1),title,project:i?'':'demo',
    status:'in_progress',priority:'medium',tags:[],activity:[],checklist:[],acceptance:[],description:'Fixture'}));
  const node = {name:'mac',os:'macos',hostname:'fixture',workspace:'/test',tmux:true,gui:[],
    start_permissions:{claude:{default:'full',modes:[{id:'',label:'CLI default'},
      {id:'full',label:'Bypass permissions',hint:'Automatic approvals',warn:true}]}},
    presets:['claude','codex'],claude_isolation:true,agent_options:{claude:{agent:'claude',models:['opus'],efforts:['high']}}};
  const id = 'a'.repeat(32), base = '/api/isolation/'+id;
  const session = {id:'tmux:%6',agent:'claude',is_agent:true,kind:'tmux',node:'mac',state:'idle',
    name:'Claude',cwd:'/test/isolated',isolation_id:id,isolation_pending:5};
  const member = {...session,id:'m-1',session:session.id,readable:true,preset:'claude',label:'Claude',handle:'@claude'};
  const paths = ['a.py','b.js','c.txt','src/'+'filename'.repeat(13)+'<img src=x>.js','missing.py'];
  const reviews = paths.map((path,i)=>({id:String(i+1).repeat(32),kind:i===1||i===3?'submit':'request',path,status:'pending'}));
  const reviewPath = i=>base+'/reviews/'+reviews[i].id;
  const original = 'private\r\nfunction test() {}\r\n</textarea><img src=x>\r\n';
  const preview = (i,overrides={})=>({...reviews[i],original,content:original,working:'new',baseline:'old',
    revision:'revision'+i,diff:'',manual_merge:false,...overrides});
  const sessions = [], participants = [];
  const api = {
    '/api/hub':{network:false,desktop_apps:false},'/api/tasks':tasks,'/api/sessions':sessions,'/api/nodes':[node],
    '/api/projects':[{slug:'demo',rel:'projects/demo',title:'Demo',tasks:1,open:1,by_status:{in_progress:1}}],
    '/api/task-exchanges':{items:[],total:0},
    '/api/calls':{active:[],recent:[]},'/api/fs':{items:[]},'/api/settings/translation':{enabled:false},
    '/api/handoffs':[],'/api/stats':[],'/api/shares':{spaces:[],nodes:[]},'/api/history':[],
    '/api/tasks/T-0001/chats':{participants,linked_chats:[]},'/api/tasks/T-0002/chats':{participants:[],linked_chats:[]},
    ['/api/nodes/mac/sessions/'+session.id]:{session,state:'idle',messages:[],first:0,total:0},
    [base]:{project:'demo',files:['src/<img src=x>.js'],reviews},[reviewPath(0)]:preview(0),
    [reviewPath(1)]:preview(1,{manual_merge:true,diff:'-old\n+new'}),
    [reviewPath(2)]:preview(2,{has_copy:true}),
    [reviewPath(3)]:preview(3,{content:'proposed',diff:'-old\n+<img src=x>',excerpt:true})
  };
  const aliases = {active:true, revision:'map1',count:2,entries:[
    {kind:'project',original:'demo',alias:'AihX0000000000000001Z'},
    {kind:'identifier',original:'ExampleClient',alias:'AihX0000000000000abcZ'}
  ],introduced:[{name:'AihX0000000000000abcZBuilder',restored:'ExampleClientBuilder'},{name:'plainName',restored:'plainName'}]};
  const mapped = {mapping:true,mapped_path:'src/AihX0000000000000abcZ.py',mapped_content:'class AihX0000000000000abcZ:\n    pass\n'};
  let conflict = true, releasePreview;
  await context.route('**/*',async route=>{
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    const answer = json=>route.fulfill({json});
    if (url.origin!==origin) { errors.push(url.origin); return route.abort(); }
    if (!key.startsWith('/api/')) {
      const file = path.join(root,key==='/'?'index.html':key);
      if (!file.startsWith(root+'/') || !fs.existsSync(file)) return route.fulfill({status:404});
      return route.fulfill({path:file});
    }
    if (req.method()==='GET') {
      if (key==='/api/changes') {
        if (url.searchParams.get('since')!=='1') return answer({rev:1});
        return;
      }
      if (key===reviewPath(4)) return route.fulfill({status:400,json:{error:'Name conflicts with an existing identifier.'}});
      if (key===base+'/mapping') return answer(aliases);
      if (Object.hasOwn(api,key)) return answer(api[key]);
    }
    if (req.method()==='POST') {
      const body = req.postDataJSON();
      writes.push({key,body});
      if (key==='/api/tasks/T-0001/members') {
        sessions.push(session);
        participants.push(member);
        return answer({participant:member,participants});
      }
      if (key==='/api/launch') return answer(session);
      if (key===reviewPath(0)+'/prepare') return answer({revision:'revision0',content:'function test() {}\n',note:'Draft <img src=x>'});
      if (key===base+'/mapping') {
        if (aliases.revision==='map1') {
          aliases.revision='map2';
          return route.fulfill({status:409,json:{error:'Refresh project names.'}});
        }
        aliases.entries.push({kind:'identifier',original:body.names[0],alias:'AihX0000000000000003Z'});
        aliases.revision='map3';
        api[base].mapping.count=++aliases.count;
        return answer(aliases);
      }
      if (key===reviewPath(2)+'/mapped') {
        if (body.content==='stale') await new Promise(resolve=>{releasePreview=resolve;});
        if (body.content==='conflict') return route.fulfill({status:400,json:{error:'Cannot map this identifier.'}});
        return answer({...mapped,revision:'revision2',mapped_content:body.content.replaceAll('ExampleClient','AihX0000000000000abcZ')});
      }
      const i = reviews.findIndex((_,i)=>key===reviewPath(i));
      if (i!==-1) {
        if (i===1 && conflict) { conflict=false; return route.fulfill({status:409,json:{error:'File changed'}}); }
        if (i===1) {
          // Start with legacy review responses, then exercise automatic mapping.
          api[base].mapping={active:true,count:aliases.count,introduced:aliases.introduced.length,revision:aliases.revision};
          Object.assign(api[reviewPath(2)],mapped,{content:'class ExampleClient:\r\n    pass\r\n'});
          Object.assign(api[reviewPath(3)],mapped,{introduced:aliases.introduced,mapped_content:'class AihX0000000000000abcZBuilder {}'});
        }
        reviews[i].status = body.action==='deny'?'denied':'approved';
        api[base].notification = i===4?'expired':'waiting';
        session.isolation_pending = --member.isolation_pending;
        return answer({ok:true});
      }
    }
    errors.push(req.method()+' '+key);
    return route.fulfill({status:404});
  });
  const widths = () => page.evaluate(()=>[...document.querySelectorAll('dialog[open],.iso-actions,.iso-row,.iso-preview,.iso-bar')].every(el=>
    el.scrollWidth<=el.clientWidth+1 && el.getBoundingClientRect().right<=innerWidth+1));
  const shot = name=>process.env.ISOLATION_SHOT ? page.screenshot({animations:'disabled',path:process.env.ISOLATION_SHOT+'-'+name+(phone?'-phone':'-desktop')+'.png'}) : null;
  const dialog = page.locator('.iso-dialog'), editor = dialog.locator('textarea'), approve = dialog.locator('[data-approve]');
  const open = async i=>{
    await dialog.locator('button.iso-row').filter({hasText:paths[i]}).click();
    if (i!==4) await editor.waitFor();
  };
  const done = async (i,body)=>{
    await dialog.getByText(/Awaiting review/).waitFor();
    assert.deepEqual(writes.at(-1),{key:reviewPath(i),body});
  };
  try {
    await page.goto(origin+'/#t/T-0001',{waitUntil:'domcontentloaded'});
    await page.click('#tp-add');
    const add = page.locator('#am-isolation input');
    assert(!await add.isChecked());
    await page.selectOption('#am-preset','codex');
    assert(await add.isHidden());
    await page.selectOption('#am-preset','claude');
    await page.selectOption('#am-permissions','full');
    await add.check();
    assert(await page.isHidden('#am-permissions') && await page.isDisabled('#am-permissions'));
    assert(await page.isHidden('#am-brief'));
    await shot('add');
    assert(await widths());
    await page.click('#am-go');
    await page.locator('#tp-isolation button').getByText('5 pending').waitFor();
    assert.equal(writes[0].body.isolated,true);
    assert(!Object.hasOwn(writes[0].body,'permissions'));
    assert(await page.isHidden('#tp-attach'));
    await page.click('.tp-member summary');
    await page.waitForSelector('#tpm-name');
    assert(await page.isHidden('#tpm-opts') && await page.isHidden('#tpm-resume') && await page.isHidden('#tpm-new'));
    await page.click('.tp-member summary');
    await page.click('#tp-isolation button');
    await dialog.getByText('Awaiting review · 5').waitFor();
    assert(await widths());
    await shot('list');
    await open(0);
    assert.equal(await editor.inputValue(),original.replaceAll('\r\n','\n'));
    await editor.evaluate(el=>el.setSelectionRange(0,7));
    await dialog.getByRole('button',{name:'Keep selection'}).click();
    assert.equal(await editor.inputValue(),'private');
    await dialog.getByRole('button',{name:'Reset draft'}).click();
    await dialog.getByText('Optional instructions for Codex').click();
    await dialog.getByLabel('Instructions for Codex').fill('Share only the function');
    await dialog.getByRole('button',{name:'Prepare with Codex'}).click();
    await dialog.getByText('Draft <img src=x>').waitFor();
    assert.equal(await dialog.locator('img').count(),0);
    assert.deepEqual(writes.slice(1),[{key:reviewPath(0)+'/prepare',body:{revision:'revision0',instruction:'Share only the function'}}]);
    assert.equal(await editor.inputValue(),'function test() {}\n');
    await approve.click();
    await done(0,{action:'approve',revision:'revision0',content:'function test() {}\r\n'});
    await dialog.getByText('Finish all reviews to notify Claude.').waitFor();
    await open(1);
    assert(await approve.isDisabled());
    await editor.fill('new');
    assert(await approve.isDisabled());
    await editor.fill('private\nnew');
    await approve.click();
    await dialog.getByText('File changed',{exact:true}).waitFor();
    assert.equal(await editor.inputValue(),'private\nnew');
    await approve.click();
    await done(1,{action:'approve',revision:'revision1',content:'private\r\nnew'});
    await dialog.getByText('2 aliases · 2 names from Claude').waitFor();
    await dialog.locator('[data-mapping]').click();
    await dialog.getByText('ExampleClientBuilder',{exact:true}).waitFor();
    const search = dialog.getByLabel('Search project names');
    await search.fill('ABC');
    assert.equal(await dialog.locator('.iso-pairs bdi').count(),4);
    await search.fill('unknown');
    assert(await dialog.getByText('No matching names.').isVisible());
    await search.fill('');
    const addName = dialog.getByRole('button',{name:'Add name'});
    await dialog.getByLabel('Private identifier').fill('NewClient');
    await addName.click();
    await dialog.getByText('Refresh project names.').waitFor();
    assert.deepEqual(writes.at(-1),{key:base+'/mapping',body:{names:['NewClient'],revision:'map1'}});
    await dialog.getByRole('button',{name:'Refresh'}).click();
    await dialog.getByText('ExampleClientBuilder',{exact:true}).waitFor();
    assert.equal(await dialog.getByLabel('Private identifier').inputValue(),'NewClient');
    await addName.click();
    await dialog.getByText('AihX0000000000000003Z').waitFor();
    assert.deepEqual(writes.at(-1),{key:base+'/mapping',body:{names:['NewClient'],revision:'map2'}});
    await search.fill('');
    await shot('names');
    assert(await widths());
    await dialog.getByRole('button',{name:'Files',exact:true}).click();
    await dialog.getByText('3 aliases · 2 names from Claude').waitFor();
    await open(2);
    await dialog.getByText('Current private copy').waitFor();
    const actualCopy = dialog.locator('[data-mapped] pre');
    assert.equal(await actualCopy.textContent(),mapped.mapped_content);
    await editor.fill('conflict');
    assert(await approve.isDisabled());
    await dialog.getByText('Cannot map this identifier.').waitFor();
    assert(await approve.isDisabled());
    await editor.fill('stale');
    await page.waitForRequest(r=>r.url().endsWith('/mapped'));
    await editor.fill('class ExampleClient:\n    label = "<img src=x>"\n');
    await dialog.locator('[data-mapped] pre').filter({hasText:'AihX0000000000000abcZ'}).waitFor();
    assert.deepEqual(writes.at(-1),{key:reviewPath(2)+'/mapped',body:{revision:'revision2',content:'class ExampleClient:\r\n    label = "<img src=x>"\r\n'}});
    releasePreview();
    await page.waitForTimeout(100);
    assert((await actualCopy.textContent()).includes('AihX0000000000000abcZ'));
    assert.equal(await dialog.locator('img').count(),0);
    assert(await widths());
    await shot('mapped');
    await approve.click();
    await done(2,{action:'approve',revision:'revision2',content:'class ExampleClient:\r\n    label = "<img src=x>"\r\n'});
    await open(3);
    await dialog.getByText('ExampleClientBuilder',{exact:true}).waitFor();
    assert.equal(await dialog.locator('.iso-pairs bdi').count(),4);
    assert.equal(await editor.inputValue(),'proposed');
    assert(await widths());
    await shot('submit');
    assert.equal(await dialog.locator('img').count(),0);
    await approve.click();
    await done(3,{action:'approve',revision:'revision3'});
    await open(4);
    await dialog.getByText('Name conflicts with an existing identifier.').waitFor();
    await page.evaluate(()=>{location.hash='t/T-0002';});
    await dialog.waitFor({state:'hidden'});
    await page.locator('#tp-name').getByText('General',{exact:true}).waitFor();
    await page.click('#tp-add');
    assert(await add.isDisabled());
    await page.keyboard.press('Escape');
    await page.evaluate(()=>{location.hash='agents';});
    await page.click('[data-start="mac|claude"]');
    const isolated = page.locator('#new-isolation input'), start = page.locator('#dlg-new button[value=ok]');
    assert(!await isolated.isChecked());
    assert.match(await page.textContent('#new-permissions-hint'),/Automatic approvals/);
    await isolated.check();
    assert(await page.isHidden('#new-permissions'));
    assert(await page.isHidden('#new-cwd'));
    await page.click('#new-mode [data-mode=resume]');
    assert(await isolated.isHidden());
    await page.click('#new-mode [data-mode=new]');
    assert(!await isolated.isChecked());
    await page.selectOption('#new-permissions','full');
    await isolated.check();
    await page.selectOption('#new-isolation select','demo');
    await start.click();
    await page.locator('#s-isolation button').getByText('1 pending').waitFor();
    assert.equal(writes.at(-1).body.project,'demo');
    assert.equal(writes.at(-1).body.isolated,true);
    assert(!Object.hasOwn(writes.at(-1).body,'permissions'));
    assert(!Object.hasOwn(writes.at(-1).body,'cwd'));
    assert(await page.isHidden('#composer-attach') && await page.isHidden('#btn-handoff'));
    await page.click('#s-isolation button');
    await open(4);
    await dialog.locator('[data-deny]').click();
    await done(4,{action:'deny'});
    await dialog.getByText(/Notification timed out/).waitFor();
    await page.keyboard.press('Escape');
    await page.evaluate(()=>{location.hash='projects';});
    await page.locator('[data-act=projectsession][data-project=demo]').first().click();
    await isolated.check();
    assert(await page.isHidden('#new-cwd') && await page.isHidden('#new-isolation select'));
    await start.click();
    await page.locator('#s-isolation button').waitFor();
    assert.equal(writes.at(-1).body.project,'demo');
    assert.equal(writes.at(-1).body.isolated,true);
    node.claude_isolation = false;
    await page.goto(origin+'/?unsupported#agents',{waitUntil:'domcontentloaded'});
    await page.click('[data-start="mac|claude"]');
    assert(await isolated.isHidden());
    assert.deepEqual(errors,[]);
    console.log(phone?'390px dark':'1440px light','OK: start, scope, restricted controls, approvals, Codex drafts, project aliases, new names, stale previews and conflicts');
  } catch (e) { console.error(errors); throw e; }
  finally { await context.close(); }
}

(async()=>{
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined,chromiumSandbox:true,
    headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run','--no-default-browser-check']});
  try { for (const phone of [false,true]) await run(browser,phone); }
  finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
