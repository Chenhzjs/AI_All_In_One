'use strict';
// Chromium only sees synthetic sessions and the checked-out static files.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname,'../aihub/web');
const origin = 'http://discussion.invalid';

async function run(browser, phone) {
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
  const [gemini,claude,privateMember] = members;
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
  const sends = [], actions = [], errors = [], now = Math.floor(Date.now()/1000);
  const discussionPath = '/api/tasks/T-0001/discussion';
  const invited = {id:'member-3',handle:'@codex'};
  const turn = (author,text,round=1) => ({author,text,round,ts:now});
  let rejectMessage = false, rejectToggle = false;
  page.on('pageerror',e => errors.push(e.message));
  await context.route('**/*',async route => {
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    const json = body => route.fulfill({json:body});
    if (url.origin !== origin) { errors.push(url.origin); return route.abort(); }
    if (req.method()==='GET') {
      if (key==='/api/changes') return url.searchParams.get('since')==='1' ? undefined : json({rev:1});
      if (Object.hasOwn(api,key)) return json(api[key]);
      if (!key.startsWith('/api/')) {
        const file = path.join(root,key==='/'?'index.html':key);
        if (file.startsWith(root+path.sep) && fs.existsSync(file)) return route.fulfill({path:file});
      }
    }
    if (req.method()==='POST' && key===discussionPath) {
      const b = req.postDataJSON();
      actions.push(b);
      const room = discussion.current;
      if (b.action==='start') {
        if (room && !['stopped','finished'].includes(room.state)) errors.push('Duplicate start');
        const selected = members.filter(m => b.members.includes(m.id)).map(({id,handle})=>({id,handle}));
        if (b.invite) selected.push(invited);
        discussion.current = {id:'d'+String(actions.length).padStart(12,'0'),topic:b.topic,host:b.host,members:selected,
          rounds:b.rounds,auto_end:b.auto_end,round:1,state:'active',speaker:claude.id,detail:'',messages:[],finishing:false};
      } else if (!room || b.id!==room.id) {
        errors.push('Stale or missing discussion ID');
        return route.fulfill({status:409,json:{error:'Discussion changed.'}});
      } else if (b.action==='auto_end') {
        if (rejectToggle) return route.fulfill({status:409,json:{error:'Host setting changed.'}});
        room.auto_end = b.enabled;
      } else if (b.action==='message') {
        if (rejectMessage) return route.fulfill({status:409,json:{error:'Please retry.'}});
        room.messages.push(turn('user',b.text,room.round));
      } else if (b.action==='pause') room.state = 'paused';
      else if (b.action==='resume') room.state = 'active';
      else if (b.action==='summarize') Object.assign(room,{finishing:true,speaker:room.host,phase:'summary'});
      else if (b.action==='stop') Object.assign(room,{state:'stopped',finishing:false,speaker:'',phase:'ended'});
      else errors.push('Unexpected action '+b.action);
      return json(discussion);
    }
    if (req.method()==='POST' && key.endsWith('/send')) {
      const id = url.searchParams.get('participant');
      if (url.searchParams.get('task_id')!=='T-0001' || key!=='/api/nodes/mac/sessions/'+members.find(m=>m.id===id)?.session+'/send')
        errors.push('Incorrect route '+key);
      sends.push({id,...req.postDataJSON()});
      return json({ok:true});
    }
    errors.push(req.method()+' '+key);
    return route.fulfill({status:404});
  });
  const poll = () => page.evaluate(() => pollTaskPage());
  const discuss = page.locator('#tp-discuss'), setup = page.locator('#tp-discuss-setup');
  const strip = page.locator('#tp-discussion'), panel = page.locator('#tp-discuss-panel');
  const input = page.locator('#tp-input'), log = panel.locator('#tp-discuss-log');
  const interject = panel.locator('#tp-discuss-input'), submit = panel.locator('#tp-discuss-send');
  const member = m => setup.locator('input[name=member][value="'+m.id+'"]');
  const topic = setup.locator('textarea[name=topic]'), invite = setup.locator('select[name=invite]');
  const host = setup.locator('select[name=host]');
  const autoEnd = panel.getByRole('switch',{name:'Let host wrap up'});
  const start = setup.locator('button[type=submit]');
  const fits = async selector => {
    assert(await page.locator(selector).evaluate(el => el.scrollWidth<=el.clientWidth+1 &&
      el.getBoundingClientRect().right<=innerWidth+1 && el.getBoundingClientRect().left>=-1),
    selector+' overflows '+(phone?'phone':'desktop'));
  };
  const act = async (button, action, repeat=false) => {
    const before = actions.length;
    const response = page.waitForResponse(r=>new URL(r.url()).pathname===discussionPath &&
      r.request().method()==='POST' && r.request().postDataJSON().action===action);
    if (repeat) await button.evaluate(b=>{ b.click(); b.click(); });
    else await button.click();
    await response;
    assert.equal(actions.length,before+1);
    return actions.at(-1);
  };
  const open = async () => {
    if (!await panel.isVisible()) await page.locator('#tp-discuss-open').click();
    await panel.waitFor();
  };
  const close = async dialog => {
    await page.keyboard.press('Escape');
    await dialog.waitFor({state:'hidden'});
  };
  const switchTask = async task => {
    await page.evaluate(id=>{ location.hash='t/'+id; },task.id);
    await page.locator('#tp-name').getByText(task.title,{exact:true}).waitFor();
    await poll();
  };
  const shot = async name => {
    if (process.env.DISCUSSION_SHOTS) await page.screenshot({path:path.join(process.env.DISCUSSION_SHOTS,
      'discussion-'+name+(phone?'-phone':'-desktop')+'.png')});
  };

  try {
    await page.goto(origin+'/#t/T-0001',{waitUntil:'domcontentloaded'});
    await page.getByRole('button',{name:'Discuss',exact:true}).waitFor();
    await fits('#tp'); await fits('.tp-head');
    const draft = 'One-to-one draft';
    await input.fill(draft);
    await discuss.click();
    await setup.waitFor();
    assert.equal(await topic.inputValue(),'');
    assert.equal(await host.inputValue(),gemini.id);
    assert(await member(gemini).isChecked());
    assert(await member(gemini).isDisabled());
    assert(!await member(claude).isChecked());
    assert.equal(await member(privateMember).count(),0);
    assert.equal(await host.locator('option[value="'+privateMember.id+'"]').count(),0);
    assert.equal(await setup.locator('[name=rounds]').count(),0);
    assert(await setup.getByRole('switch',{name:'Let host wrap up'}).isChecked());
    assert.match(await setup.locator('#td-mode').textContent(),/summarize and end/);
    assert.deepEqual(await invite.locator('option').evaluateAll(opts=>opts.map(o=>o.value)),['','codex']);
    await host.selectOption(claude.id);
    assert(await member(claude).isChecked());
    assert(await member(claude).isDisabled());
    await host.selectOption(gemini.id);
    await member(claude).check();
    await invite.selectOption('codex');
    const question = 'Compare <img src=x> layouts · 方案 A 或 B？';
    await topic.fill(question);
    await poll();
    assert.equal(await topic.inputValue(),question);
    await fits('#tp-discuss-setup');
    await shot('setup');
    const body = await act(start,'start',true);
    assert.equal(body.topic,question);
    assert.equal(body.host,gemini.id);
    assert.equal(body.rounds,0);
    assert.equal(body.auto_end,true);
    assert.equal(body.invite,'codex');
    assert.deepEqual([...body.members].sort(),[gemini.id,claude.id]);
    await setup.waitFor({state:'hidden'});
    await strip.waitFor();
    assert.match(await strip.locator('.td-label').textContent(),/Round 1(?! of 0)/);
    assert.equal(await input.inputValue(),draft);
    assert.equal(await strip.locator('img[src=x]').count(),0);
    await fits('.tp-head'); await fits('#tp-discussion'); await fits('#tp-form');
    await shot('active');

    const room = discussion.current;
    room.messages.push(turn(claude.id,'Consider <img src=x> layout A.'));
    const native = api['/api/nodes/mac/sessions/'+claude.session];
    const envelope = '[AIHub discussion '+room.id+'-1 · T-0001 · @claude]\n'+question+'\n\nRouting context';
    const marker = '[AIHub discussion end '+room.id+'-1]';
    native.messages = [{role:'user',text:envelope,ts:now},{role:'assistant',text:'Consider layout A.\n\n'+marker,ts:now+1}];
    native.total = native.messages.length;
    await poll();
    const labeled = page.locator('#tp-chat .tp-exchange');
    await labeled.getByText(/Discussion · Turn 1 · @claude/).waitFor();
    assert(!/AIHub discussion|Routing context/.test(await labeled.textContent()));
    const timeline = await page.locator('#tp-chat').textContent();
    assert(timeline.includes('Consider layout A.') && !timeline.includes(marker));
    const raw = ['Note\n'+marker, marker, '   \n'+marker, 'Note '+marker, 'Note\n'+marker+'\nQuote', 'Note\r\n'+marker+'\r\n'];
    assert.deepEqual(await page.evaluate(lines=>lines.map((text,i)=>tpMessageBody({role:i?'assistant':'user',text})),raw),
      [...raw.slice(0,-1),'Note']);
    await open();
    await log.getByText(/Consider/).waitFor();
    assert.equal(await panel.locator('img[src=x]').count(),0);
    const comment = '优先移动端 <sample> 版本';
    await interject.fill(comment);
    assert(await autoEnd.isChecked());
    rejectToggle = true;
    await act(autoEnd,'auto_end');
    await panel.getByRole('alert').filter({hasText:'Host setting changed'}).waitFor();
    assert(await autoEnd.isChecked());
    rejectToggle = false;
    assert.deepEqual(await act(autoEnd,'auto_end'),{action:'auto_end',id:room.id,enabled:false});
    await panel.locator('[name=auto_end]:enabled:not(:checked)').waitFor();
    assert.equal(await interject.inputValue(),comment);
    await interject.focus();
    room.messages.push(turn(invited.id,'Second opinion: '+ 'long'.repeat(48)));
    room.speaker = gemini.id;
    await poll();
    await log.getByText(/Second opinion/).waitFor();
    assert.equal(await interject.inputValue(),comment);
    assert(await interject.evaluate(el=>document.activeElement===el));
    await fits('#tp-discuss-panel'); await fits('#tp-discuss-log');
    if (phone) {
      const previous = page.viewportSize();
      await page.setViewportSize({width:320,height:640});
      await fits('#tp-discuss-panel');
      await fits('#tp-discuss-panel .td-auto-end');
      for (const name of ['stop','summarize']) {
        assert(await panel.locator('[data-discuss='+name+']').isVisible());
        await fits('#tp-discuss-panel [data-discuss='+name+']');
      }
      await page.setViewportSize(previous);
    }
    await shot('panel');
    rejectMessage = true;
    await act(submit,'message');
    await panel.getByRole('alert').filter({hasText:'Please retry'}).waitFor();
    assert.equal(await interject.inputValue(),comment);
    rejectMessage = false;
    const message = await act(submit,'message',true);
    assert.equal(message.text,comment);
    await log.getByText(comment,{exact:false}).waitFor();
    assert.equal(await interject.inputValue(),'');
    assert.equal(await log.locator('sample').count(),0);
    assert.equal(room.messages.filter(m=>m.author==='user').length,1);
    assert.equal(sends.length,0);
    // New turns must not force a reader away from earlier discussion messages.
    room.messages.push(turn(gemini.id,'Review the margins before choosing a layout. '.repeat(70)));
    await poll();
    assert(await log.evaluate(el=>el.scrollHeight>el.clientHeight+40));
    await log.evaluate(el=>{ el.scrollTop=0; });
    room.round = 2;
    room.messages.push(turn(claude.id,'Narrow layout',2));
    await poll();
    room.messages.push(turn(invited.id,'Wide layout',2));
    await poll();
    assert.equal(await log.evaluate(el=>el.scrollTop),0);
    const unread = panel.getByRole('button',{name:/2 new messages/});
    await unread.click();
    assert(await log.evaluate(el=>el.scrollHeight-el.clientHeight-el.scrollTop<2));
    assert(!await unread.isVisible());
    await act(panel.locator('[data-discuss=pause]'),'pause');
    await panel.locator('[data-discuss=resume]').waitFor();
    await close(panel);
    await act(strip.locator('[data-discuss=resume]'),'resume');
    await strip.locator('[data-discuss=pause]').waitFor();
    if (phone) {
      const previous = page.viewportSize();
      await page.setViewportSize({width:320,height:640});
      await fits('#tp-discussion');
      await fits('#tp-discussion [data-discuss=stop]');
      await page.setViewportSize(previous);
    }
    assert.equal(await input.inputValue(),draft);

    // The ordinary composer still sends a private message to the current target.
    const direct = page.waitForResponse(r=>r.url().includes('/send?'));
    await page.locator('#tp-send').click();
    await direct;
    await page.waitForFunction(()=>!TP.sending);
    assert.equal(sends.length,1);
    assert.equal(sends[0].text,draft);
    assert.equal(sends[0].id,gemini.id);
    await switchTask(tasks[1]);
    assert(!await discuss.isVisible());
    assert(!await strip.isVisible());
    assert(!await panel.isVisible());
    await switchTask(tasks[0]);
    await strip.waitFor();
    await open();
    await log.getByText(comment,{exact:false}).waitFor();
    assert(!await autoEnd.isChecked());
    delete room.auto_end;
    await poll();
    assert(!await autoEnd.isChecked());
    room.rounds = 5;
    await poll();
    assert(!await autoEnd.isVisible());
    room.rounds = 0;
    await poll();
    assert.deepEqual(await act(autoEnd,'auto_end'),{action:'auto_end',id:room.id,enabled:true});
    await act(panel.locator('[data-discuss=summarize]'),'summarize',true);
    await panel.locator('[data-discuss=summarize]').waitFor({state:'hidden'});
    assert(!await autoEnd.isVisible());
    assert(!await submit.isVisible() || await submit.isDisabled());
    assert(await panel.locator('[data-discuss=stop]').isEnabled());
    await close(panel);
    await act(strip.locator('[data-discuss=stop]'),'stop');
    await strip.locator('[data-discuss=stop]').waitFor({state:'hidden'});
    await strip.waitFor({state:'hidden'});
    await page.locator('#tp-activity').click();
    await open();
    await log.getByText(comment,{exact:false}).waitFor();
    assert(!await submit.isVisible() || await submit.isDisabled());
    await close(panel);
    await discuss.click();
    await setup.waitFor();
    await topic.fill('Another topic');
    await member(claude).check();
    claude.state = 'offline';
    await poll();
    await start.click();
    await setup.getByRole('alert').filter({hasText:/chat changed/i}).waitFor();
    await close(setup);
    assert.equal(actions.filter(a=>a.action==='start').length,1);
    assert.deepEqual(actions.map(a=>a.action),['start','auto_end','auto_end','message','message','pause','resume','auto_end','summarize','stop']);
    assert.deepEqual(errors,[]);
    console.log(phone?'Mobile':'Desktop','OK: participant scope, invitation, rounds, live discussion, retries, pause, routing, stop and history');
  } catch (e) {
    console.error({phone,errors,actions,sends});
    throw e;
  } finally {
    await context.close();
  }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined,chromiumSandbox:true,
    headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { for (const phone of [false,true]) await run(browser,phone); }
  finally { await browser.close(); }
})().catch(e=>{ console.error(e); process.exitCode=1; });
