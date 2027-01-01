'use strict';
// Chromium only sees synthetic sessions and the checked-out static files.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname,'../aihub/web');
const origin = 'http://discuss-files.invalid';

async function run(browser, phone, table) {
  const context = await browser.newContext({serviceWorkers:'block', colorScheme:phone?'dark':'light',
    viewport:phone ? {width:390,height:844} : {width:1440,height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(6500);
  const tasks = ['Design review','Other task'].map((title,i) => ({id:'T-000'+(i+1),title,
    project:'demo',status:'in_progress',priority:'medium',tags:[],activity:[],checklist:[],acceptance:[],
    description:'Review a preview',updated:'2026-12-17 14:42'}));
  const sessions = ['agy','claude','claude'].map((agent,i) => ({id:'tmux:%'+(i+1),agent,node:'mac',
    is_agent:true,kind:'tmux',name:'terminal-'+i,state:'idle',cwd:'/test/projects/demo',task_ids:[tasks[0].id]}));
  const members = sessions.map((s,i) => ({...s,id:'member-'+i,session:s.id,readable:true,preset:s.agent,
    label:['Gemini','Claude','Private'][i],handle:['@gemini','@claude','@private'][i],
    lead:i===0,can_lead:i!==2,...(i===2?{isolation_id:'a'.repeat(32)}:{})}));
  const [gemini] = members;
  const discussion = {enabled:true,current:null};
  const api = {
    '/api/hub':{network:false,desktop_apps:false}, '/api/nodes':[{name:'mac',hostname:'test',
      workspace:'/test',tmux:true,gui:[],presets:['agy','claude','codex']}],
    '/api/tasks':tasks,'/api/sessions':sessions,'/api/projects':[{slug:'demo',title:'Demo',tasks:2,open:2,
      by_status:{in_progress:2}}],'/api/calls':{active:[],recent:[]},'/api/fs':{items:[]},
    '/api/settings/translation':{enabled:false},'/api/handoffs':[], '/api/stats':[], '/api/history':[],
    '/api/shares':{spaces:[],nodes:[]},'/api/tasks/T-0001/chats':{participants:members,linked_chats:[],discussion},
    '/api/tasks/T-0002/chats':{participants:[],linked_chats:[]}
  };
  for (const session of sessions) {
    api['/api/nodes/mac/sessions/'+session.id] = {session,state:'idle',messages:[],first:0,total:0};
  }
  const actions = [], errors = [], uploads = new Map();
  const discussionPath = '/api/tasks/T-0001/discussion';
  api['/api/discussions'] = {items:[]};
  api[discussionPath] = discussion;
  api['/api/tasks/T-0001/launch-prompts'] = {launch_prompts:[]};
  let rejected = false, interrupted = false;
  page.on('pageerror',e => errors.push(e.message));
  await context.route('**/*',async route => {
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    const json = body => route.fulfill({json:body});
    if (url.origin !== origin) { errors.push(url.origin); return route.abort(); }
    if (key==='/api/chat-uploads') {
      const {id,name,size} = req.postDataJSON();
      uploads.set(id,{name,size,rel:'inbox/'+id+'/'+name});
      return json({offset:0,complete:false});
    }
    if (key.startsWith('/api/chat-uploads/')) {
      if (req.method()==='GET') return json({offset:0,complete:false});
      if (!interrupted) {
        interrupted = true;
        return route.fulfill({status:409,json:{error:'Temporary interruption'}});
      }
      return json({offset:req.postDataBuffer().length,complete:true});
    }
    if (req.method()==='GET') {
      if (key.startsWith('/fs/inbox/')) return route.fulfill({contentType:'text/plain',body:'File contents'});
      if (key==='/api/changes') return url.searchParams.get('since')==='1' ? undefined : json({rev:1});
      if (Object.hasOwn(api,key)) return json(api[key]);
      if (!key.startsWith('/api/')) {
        const file = path.join(root,key==='/'?'index.html':key);
        if (file.startsWith(root+path.sep) && fs.existsSync(file)) return route.fulfill({path:file});
      }
    }
    if (req.method()==='POST' && key===discussionPath) {
      const b = req.postDataJSON(), room = discussion.current;
      actions.push(b);
      const attachments = (b.upload_ids || []).map(id => uploads.get(id));
      if (b.action==='start') discussion.current = {id:'d000000000001',topic:b.topic,host:b.host,members:[gemini],
        rounds:0,round:1,state:'active',phase:'waiting',messages:[],attachments};
      else if (b.action==='message') {
        if (!rejected) {
          rejected = true;
          return route.fulfill({status:409,json:{error:'Retry this message'}});
        }
        room.messages.push({author:'user',text:b.text||'Please review.',attachments,ts:1,round:1});
        Object.assign(room,{state:'blocked',phase:'ended',can_resume:true,resume_context:gemini.handle});
      } else if (b.action==='resume') {
        room.messages.push({author:gemini.id,text:'Next steps',context:true,ts:2,round:1});
        Object.assign(room,{state:'active',phase:'waiting',can_resume:false,resume_context:''});
      } else errors.push('Unexpected action '+b.action);
      return json(discussion);
    }
    errors.push(req.method()+' '+key);
    return route.fulfill({status:404});
  });
  try {
    await page.goto(origin+(table?'/#discuss/':'/#t/')+tasks[0].id,{waitUntil:'domcontentloaded'});
    if (!table) await page.locator('#tp-discuss').click();
    const setup = page.locator(table?'#rt-setup':'#tp-discuss-setup');
    const live = page.locator(table?'#rt-live':'#tp-discuss-panel');
    const start = setup.locator('button[type=submit]');
    const topic = 'Discuss the draft（file:///example/team/sketch.png）\nMore details';
    await setup.locator('[name=topic]').fill(topic);
    const doc = {name:'Notes & specifications.txt',mimeType:'text/plain',buffer:Buffer.from('sample')};
    await setup.locator('.td-picker').setInputFiles(doc);
    await setup.locator('[data-td-retry]').waitFor();
    assert(await start.isDisabled());
    await setup.locator('[data-td-retry]').click();
    await start.click();
    if (!table) await page.locator('#tp-discuss-open').click();
    if (!table) assert.equal(await page.locator('#tp-discuss-open').getAttribute('title'), 'Discuss the draft');
    assert.equal(await live.locator('.rt-topic-title').textContent(), 'Discuss the draft');
    assert(await live.locator('#rt-topic-full').isHidden());
    await live.locator('.rt-topic-toggle').click();
    assert.equal(await live.locator('#rt-topic-full').innerText(),topic);
    await live.locator('.rt-topic-toggle').click();
    await live.locator('header .td-files button').click();
    await page.locator('.file-preview').getByText('File contents').waitFor();
    await page.locator('.file-preview [data-close]').click();
    assert.equal(actions[0].upload_ids.length,1);
    const input = live.locator('#tp-discuss-input'), send = live.locator('#tp-discuss-send');
    await input.evaluate(el=>{
      const dt = new DataTransfer(), canvas = document.createElement('canvas');
      const data = Uint8Array.from(atob(canvas.toDataURL().split(',')[1]),c=>c.charCodeAt(0));
      dt.items.add(new File([data],'screen.png',{type:'image/png'}));
      el.dispatchEvent(new ClipboardEvent('paste',{clipboardData:dt,bubbles:true,cancelable:true}));
    });
    await live.locator('.td-uploads img').waitFor();
    await live.locator('.td-picker').setInputFiles(doc);
    await live.getByRole('button',{name:'Remove '+doc.name}).click();
    assert(await live.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    await send.click();
    await live.getByText('Retry this message').waitFor();
    assert.equal(await live.locator('.td-uploads img').count(),1);
    await send.click();
    await live.locator('#tp-discuss-log .td-files img').waitFor();
    const resume = live.locator('[data-discuss=resume]');
    await resume.waitFor();
    assert.match(await live.locator('.td-resume-note').textContent(),/@gemini/);
    if (!table) {
      await live.getByRole('button',{name:'Close discussion'}).click();
      await page.locator('#tp-discussion [data-discuss=resume]').click();
      await live.locator('.td-resume-note').waitFor();
    }
    assert.equal(actions.length,3);
    assert.deepEqual(actions[1],actions[2]);
    assert.equal(actions[2].text,'');
    assert.equal(actions[2].upload_ids.length,1);
    assert.equal(uploads.get(actions[2].upload_ids[0]).name,'screen.png');
    await resume.click();
    await input.waitFor();
    await live.getByText('Shared from chat').waitFor();
    assert.deepEqual(await live.locator('#tp-discuss-log [title="Discussion message number"]').allTextContents(),
      ['#1 · Round 1', '#2 · Round 1']);
    assert.deepEqual(actions[3],{action:'resume',id:discussion.current.id});
    assert.equal(await live.locator('.td-uploads .chip').count(),0);
    assert.equal(await live.locator('.td-files button').count(),2);
    assert.deepEqual(errors,[]);
    console.log(phone?'Mobile':'Desktop',table?'roundtable':'task dialog','OK: upload, retry, preview, image paste, resume');
  } catch (error) {
    console.error({phone,table,errors,actions});
    throw error;
  } finally {
    await context.close();
  }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined,chromiumSandbox:true,
    headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { for (const phone of [false,true]) for (const table of [false,true]) await run(browser,phone,table); }
  finally { await browser.close(); }
})().catch(e=>{console.error(e); process.exitCode=1;});
