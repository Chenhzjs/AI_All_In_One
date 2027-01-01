'use strict';
// Every request uses synthetic fixtures. No CLI, local history, network or real messages.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://aihub-agent-resume.invalid';
const resumePath = '/api/nodes/mac/resume';

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block',colorScheme:phone?'dark':'light',
    viewport:phone?{width:390,height:844}:{width:1440,height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(5500);
  const agents = ['codex','agy','claude'];
  const node = {name:'mac',os:'macos',hostname:'fixture',workspace:'/test',tmux:true,gui:[],presets:agents,resume_all_folders:true,
    codex_start_permissions:true, codex_default_permissions:'full',
    agent_options:Object.fromEntries(agents.map(agent=>[agent,{agent,models:[agent+'-model'],efforts:agent==='agy'?[]:['high']}]))};
  const record = (agent, id, title, running=null) => ({
    node:'mac',agent,path:'/test/history/'+agent+' '+id+'.jsonl',conversation:agent+':00000000-0000-4000-8000-'+String(id).padStart(12,'0'),
    title,mtime:1700000000+id,project:'demo',task:'',resumable:true,running
  });
  const saved = record('codex',1,'Saved Codex chat');
  const running = record('codex',2,'Running Codex chat','tmux:%4');
  const gemini = {...record('agy',3,'Gemini conversation'),external:true,project:'',cwd:'/outside/研究 <demo>'};
  const claude = {...record('claude',4,'Claude conversation'),external:true,project:'',cwd:'/other/code'};
  const session = (item,id) => ({node:'mac',id,agent:item.agent,kind:'tmux',is_agent:true,name:item.title,
    state:'idle',cwd:'/test/projects/demo',conversation:item.conversation,transcript:item.path});
  const sessions = [session(running,running.running)];
  const responses = {
    '/api/nodes':[node],'/api/sessions':sessions,'/api/hub':{network:false,desktop_apps:false},'/api/tasks':[],
    '/api/projects':[{title:'Demo',slug:'demo',rel:'projects/demo',tasks:0,open:0}],
    '/api/task-exchanges':{items:[],total:0},
    '/api/calls':{active:[],recent:[]},'/api/fs':{items:[]},'/api/settings/translation':{enabled:false},
    '/api/handoffs':[], '/api/stats':[], '/api/shares':{spaces:[],nodes:[]}
  };
  const errors = [], writes = [], queries = [];
  let release, delivered, failResume = true;
  const pause = new Promise(resolve=>{release=resolve;});
  const settled = new Promise(resolve=>{delivered=resolve;});
  page.on('pageerror',e=>errors.push(e.message));
  await context.route('**/*',async route=>{
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    if (url.origin !== origin) { errors.push(url.origin); return route.abort(); }
    if (!key.startsWith('/api/')) {
      const file = path.join(root,key==='/'?'index.html':key);
      if (!file.startsWith(root+'/') || !fs.existsSync(file)) return route.fulfill({status:404});
      return route.fulfill({path:file});
    }
    const answer = json=>route.fulfill({json}), params = url.searchParams;
    if (req.method()==='GET') {
      if (key==='/api/changes') {
        if (params.get('since')!=='1') return answer({rev:1});
        return;
      }
      if (Object.hasOwn(responses,key)) return answer(responses[key]);
      if (key==='/api/history') {
        const agent = params.get('agent'), q = params.get('q') || '';
        queries.push({agent,q});
        if (params.get('scope')!=='all' || params.has('project')) errors.push('Incorrect resume scope');
        if (params.get('node')!=='mac' || !agents.includes(agent) || params.get('resumable')!=='1'
            || !(Number(params.get('limit'))>0) || params.get('offset')!=='0') errors.push(url.search);
        if (agent==='codex' && q==='delayed') {
          await pause;
          try { return await answer([record('codex',5,'Delayed old result')]); }
          finally { delivered(); }
        }
        if (agent==='codex' && q==='failure') return route.fulfill({status:503,json:{error:'Fixture history unavailable'}});
        if (agent==='codex' && q==='saved') return answer([saved]);
        if (agent==='codex' && q==='running') return answer([running]);
        return answer(agent==='codex'?[saved,running]:agent==='agy'?[gemini]:[claude]);
      }
      const s = sessions.find(s=>key==='/api/nodes/mac/sessions/'+s.id);
      if (s) return answer({session:s,state:'idle',messages:[],total:0,first:0,has_more:false});
    } else {
      writes.push({method:req.method(),key,body:req.postDataJSON()});
      if (key===resumePath && req.method()==='POST') {
        if (failResume) return route.fulfill({status:409,json:{error:'Fixture conversation changed'}});
        const item = req.postDataJSON().path===running.path ? running : saved;
        // A running conversation can move to a different pane after the search.
        const s = session(item,item===running?'tmux:%9':'tmux:%8');
        sessions.push(s);
        return answer(s);
      }
      if (key==='/api/launch' && req.method()==='POST') {
        const s = session(record('codex',6,'New chat'),'tmux:%10');
        sessions.push(s);
        return answer(s);
      }
    }
    errors.push(req.method()+' '+url.pathname+url.search);
    return route.fulfill({status:404});
  });

  const dialog = page.locator('#dlg-new'), history = dialog.locator('#new-history');
  const radio = history.locator('input[type=radio]'), search = history.locator('input[type=search]');
  const submit = dialog.locator('button[value=ok]');
  const open = async name=>{
    await page.goto(origin+'/?'+name+'#agents',{waitUntil:'domcontentloaded'});
    await page.click('[data-start="mac|codex"]');
    await dialog.waitFor();
  };
  const resume = async ()=>{
    await page.click('#new-mode [data-mode=resume]');
    await history.getByText(saved.title).waitFor();
    assert(await history.getByText('All folders').isVisible());
    assert(await submit.isDisabled());
    for (const id of ['#new-prompt','#new-cwd','#new-opts']) assert(await page.isHidden(id));
  };
  const expectChat = async id=>{
    await page.waitForFunction(hash=>location.hash===hash,'#s/mac/'+encodeURIComponent(id));
    await page.waitForSelector('#s-state.idle');
  };
  const expected = ({path,conversation})=>({method:'POST',key:resumePath,body:{path,conversation}});
  try {
    await open('search');
    assert.equal(queries.length,0);
    await page.fill('#new-prompt','Do not send this draft');
    await resume();
    await radio.first().check();
    assert(await submit.isEnabled());
    const pending = page.waitForRequest(r=>new URL(r.url()).searchParams.get('q')==='delayed');
    await search.fill('delayed');
    await pending;
    assert(await submit.isDisabled());
    await page.click('#new-preset [data-v=agy]');
    await history.getByText(gemini.title).waitFor();
    release(); await settled;
    await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
    assert((await history.textContent()).includes(gemini.title));
    assert((await history.innerText()).includes(gemini.cwd));
    assert(!(await history.innerText()).includes('General'));
    assert(!(await history.textContent()).includes('Delayed old result'));
    assert(await submit.isDisabled());
    await page.click('#new-preset [data-v=claude]');
    await history.getByText(claude.title).waitFor();
    assert((await history.innerText()).includes(claude.cwd));
    await radio.check();
    assert((await history.innerText()).includes('original folder'));
    assert(!(await history.textContent()).includes(gemini.title));
    await page.click('#new-preset [data-v=codex]');
    await search.fill('failure');
    await history.getByText('Fixture history unavailable').waitFor();
    assert(await submit.isDisabled());
    assert.deepEqual(writes,[]);
    await search.fill('saved');
    await history.getByText(saved.title).waitFor();
    await radio.check();
    await submit.click();
    await history.getByText('Fixture conversation changed').waitFor();
    assert.equal(new URL(page.url()).hash,'#agents');
    assert.deepEqual(writes,[expected(saved)]);

    failResume = false;
    for (const [item,id,q] of [[saved,'tmux:%8','saved'],[running,'tmux:%9','running']]) {
      await open(q);
      await page.fill('#new-cwd','/test/ignored');
      await page.fill('#new-prompt','Never forward this');
      await resume();
      await search.fill(q);
      await page.waitForFunction(()=>document.querySelectorAll('#new-history input[type=radio]').length===1);
      await history.getByText(item.title).waitFor();
      await radio.check();
      assert.equal((await history.locator('.resume-hint').textContent()).includes('Full Access'), !item.running);
      assert(await dialog.evaluate(d=>d.scrollWidth<=d.clientWidth+1));
      await submit.click();
      await expectChat(id);
      assert.deepEqual(writes.at(-1),expected(item));
    }
    assert.deepEqual(writes,[expected(saved),expected(saved),expected(running)]);

    // A project launch must still offer previous work started outside its folder.
    await page.evaluate(()=>openProjectSession('demo'));
    await resume();
    await page.click('#new-preset [data-v=agy]');
    await history.getByText(gemini.cwd).waitFor();
    await dialog.locator('button[value=cancel]').click();
    assert.deepEqual(writes,[expected(saved),expected(saved),expected(running)]);

    // Switching back to Start new must launch only the user's new request.
    await open('new');
    await page.fill('#new-cwd','/test/projects/demo');
    await page.fill('#new-prompt','Create a report');
    await page.selectOption('#new-model','codex-model');
    await page.selectOption('#new-effort','high');
    await resume();
    await radio.first().check();
    await page.click('#new-mode [data-mode=new]');
    assert(await history.isHidden());
    assert(await submit.isEnabled());
    await submit.click();
    await expectChat('tmux:%10');
    assert.deepEqual(writes.slice(3),[{method:'POST',key:'/api/launch',body:{
      node:'mac',preset:'codex',cwd:'/test/projects/demo',prompt:'Create a report',model:'codex-model',effort:'high'}}]);
    assert.deepEqual(errors,[]);
    console.log(phone?'390px dark':'1440px light','OK: provider isolation, stale history, errors, saved/running resume, Start new');
  } finally { release(); await context.close(); }
}

(async()=>{
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined,
    chromiumSandbox:true,headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { for (const phone of [false,true]) await run(browser,phone); }
  finally { await browser.close(); }
})().catch(e=>{ console.error(e); process.exitCode=1; });
