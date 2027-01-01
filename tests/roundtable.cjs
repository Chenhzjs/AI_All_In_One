'use strict';
// Stub all network traffic, including messages and task updates. Only static assets come from disk.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://roundtable.invalid';

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block', colorScheme:phone?'dark':'light',
    viewport:phone ? {width:390,height:844} : {width:1440,height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(10000);
  const tasks = ['阅读体验优化','新版本发布计划'].map((title,i) => ({id:'T-000'+(i+1),title,
    project:'reader',status:'in_progress',priority:'medium',tags:[],activity:[],checklist:[],acceptance:[],
    description:'Review release options',updated:'2026-12-17 14:42'}));
  const [first, second] = tasks.map(t => t.id);
  const roster = {}, sessions = [];
  for (const task of tasks) {
    roster[task.id] = [];
    for (const [i, agent] of ['agy','claude','codex','agy','claude','codex'].entries()) {
      if (task.id === first && i > 3) break;
      const s = {id:'tmux:%'+(sessions.length+1),agent,node:'mac',is_agent:true,kind:'tmux',
        name:'terminal-'+i,state:'idle',cwd:'/test/projects/reader',task_ids:[task.id]};
      const label = ['Gemini','Claude','Codex','Research','Design','QA'][i];
      const role = ['lead','reviewer','coder','research','designer','tester'][i];
      roster[task.id].push({...s,id:'member-'+sessions.length,session:s.id,readable:true,preset:agent,
        label,role,handle:'@'+label.toLowerCase(),lead:i===2,can_lead:true,
        ...(task.id===first && i===3 ? {isolation_id:'a'.repeat(32)} : {})});
      sessions.push(s);
    }
  }
  const [gemini,claude,codex,isolated] = roster[first];
  codex.handle = '@writer-mac';
  const topic = '如何让用户在三分钟内读完今天的重点？';
  const subject = '评估新版阅读体验';
  const longTopic = subject+'（图：/test/inbox/'+'x'.repeat(120)+'-screenshot.png）。\n'+
    '优先考虑手机阅读、信息层级和后续的验证安排。'.repeat(20)+'保留 <b>原文</b>。';
  const now = Math.floor(Date.now()/1000);
  const msg = (author,text,round=1) => ({author,text,round,ts:now});
  const participant = ({id,handle,agent,role}) => ({id,handle,agent,role});
  const other = roster[second];
  const rooms = {
    [first]:{enabled:true,current:null},
    [second]:{enabled:true,history:[{discussion:'d000000000003',topic:'Earlier topic',total:1}],
      current:{id:'d000000000002',topic:longTopic,state:'finished',can_resume:true,
      members:other.map(participant),host:other[0].id,round:2,rounds:2,speaker:'',next_speaker:'',
      phase:'ended',submitted:false,detail:'',messages:[msg(other[0].id,'我们决定先发布阅读模式。',2)]}}
  };
  const startup = {launch_prompts:[],trusted_folder:''};
  const api = {
    '/api/hub':{network:false,desktop_apps:false}, '/api/nodes':[{name:'mac',hostname:'test',
      workspace:'/test',tmux:true,gui:[],presets:['agy','claude','codex'],launch_prompts:true}],
    '/api/tasks':tasks,'/api/sessions':sessions,'/api/projects':[{slug:'reader',title:'Reader',tasks:2,open:2,
      by_status:{in_progress:2}}],'/api/calls':{active:[],recent:[]},'/api/fs':{items:[]},
    '/api/settings/translation':{enabled:false},'/api/handoffs':[], '/api/stats':[], '/api/history':[],
    '/api/shares':{spaces:[],nodes:[]}
  };
  for (const task of tasks) {
    const base = '/api/tasks/'+task.id;
    api[base+'/chats'] = {participants:roster[task.id],linked_chats:[],discussion:rooms[task.id],...startup};
    api[base+'/launch-prompts'] = startup;
    api[base+'/discussion'] = rooms[task.id];
  }
  const actions = [], errors = [];
  const discussionPath = '/api/tasks/'+first+'/discussion';
  page.on('pageerror',e => errors.push(e.message));
  await context.route('**/*',async route => {
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    const json = body => route.fulfill({json:body});
    if (url.origin !== origin) { errors.push(url.origin); return route.abort(); }
    if (req.method()==='GET') {
      if (key==='/api/tasks/'+second+'/discussion' && url.searchParams.has('archive'))
        return json({archived:{id:'d000000000003',topic:'Earlier topic',state:'archived',
          members:other.map(({id,agent})=>({id,agent,handle:'@original-'+id})),messages:[msg(other[1].id,'Archived evidence')]}});
      if (key==='/api/changes') return url.searchParams.get('since')==='1' ? undefined : json({rev:1});
      if (key==='/api/discussions') {
        return json({items:tasks.filter(t=>rooms[t.id].current).map(t=>{
          const {id,topic,state,round,rounds} = rooms[t.id].current;
          return {task:t.id,id,topic,state,round,rounds,updated:t.id===first ? now : now-1200};
        })});
      }
      if (Object.hasOwn(api,key)) return json(api[key]);
      if (!key.startsWith('/api/')) {
        const file = path.join(root,key==='/'?'index.html':key);
        if (file.startsWith(root+path.sep) && fs.existsSync(file)) return route.fulfill({path:file});
      }
    }
    if (req.method()==='POST' && key===discussionPath) {
      const b = req.postDataJSON(), room = rooms[first].current;
      actions.push(b);
      if (b.action==='start' && !room) {
        rooms[first].current = {id:'d000000000001',topic:b.topic,host:b.host,rounds:b.rounds,auto_end:b.auto_end,round:1,
          members:roster[first].filter(m=>b.members.includes(m.id)).map(participant),
          state:'active',speaker:codex.id,next_speaker:gemini.id,phase:'turn',submitted:true,finishing:false,detail:'',
          messages:[msg(claude.id,'建议先展示三条核心结论。每条用一句话概括，点开后再看完整背景和来源。')]};
      } else if (!room || b.id!==room.id) {
        errors.push('Stale or missing discussion ID');
        return route.fulfill({status:409,json:{error:'Discussion changed.'}});
      } else if (b.action==='message') room.messages.push(msg('user',b.text,room.round));
      else if (b.action==='auto_end') room.auto_end=b.enabled;
      else if (b.action==='pause') room.state='paused';
      else if (b.action==='resume') room.state='active';
      else if (b.action==='summarize') Object.assign(room,{finishing:true,phase:'summary',
        speaker:room.host,next_speaker:'',submitted:true});
      else if (b.action==='stop') Object.assign(room,{state:'stopped',speaker:'',phase:'ended',submitted:false});
      else errors.push('Unexpected action '+b.action);
      return json(rooms[first]);
    }
    errors.push(req.method()+' '+key);
    return route.fulfill({status:404});
  });

  const rt = page.locator('#roundtable'), select = rt.locator('#rt-task');
  const table = rt.locator('#rt-seating'), seats = table.locator('.rt-seat');
  const seat = id => table.locator('.rt-seat[data-member="'+id+'"]');
  const setup = rt.locator('#rt-setup'), live = rt.locator('#rt-live');
  const log = live.locator('#tp-discuss-log'), input = live.locator('#tp-discuss-input');
  const control = action => live.locator('[data-discuss="'+action+'"]');
  const autoEnd = live.getByRole('switch',{name:'Let host wrap up'});
  const shot = async name => {
    if (!process.env.ROUNDTABLE_SHOTS) return;
    await page.evaluate(()=>document.fonts.ready);
    await page.screenshot({path:path.join(process.env.ROUNDTABLE_SHOTS,
      name+(phone?'-phone':'-desktop')+'.png'),animations:'disabled'});
  };
  const checkSeats = async n => {
    await seat('user').waitFor();
    assert.equal(await seats.count(),n);
    assert.equal(await rt.locator('.rt-surface, .rt-core, .rt-wave').count(),0);
    const boxes = await seats.evaluateAll(els =>
      els.map(e=>({...e.getBoundingClientRect().toJSON(),label:e.textContent.trim()})));
    const stage = await rt.locator('.rt-stage').boundingBox();
    assert(stage.height < 110, 'Participant bar should leave room for discussion');
    assert(await table.evaluate(el=>el.scrollHeight<=el.clientHeight+1),'Unexpected extra row');
    assert(await table.evaluate(el=>getComputedStyle(el).overflowX==='auto' || el.scrollWidth<=el.clientWidth+1),
      'Participants must be reachable on narrow screens');
    for (const [i,a] of boxes.entries()) {
      if (!a.width && !a.height) continue;
      assert(a.width && a.height && Math.abs(a.top-boxes[0].top)<1 &&
        a.top>=stage.y-1 && a.bottom<=stage.y+stage.height+1,'Seat clipped: '+a.label);
      for (const b of boxes.slice(i+1)) {
        const overlap = Math.min(a.right,b.right)-Math.max(a.left,b.left);
        assert(overlap<=1 || Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)<=1,
          'Seats overlap: '+a.label+' / '+b.label);
      }
    }
    assert(await rt.evaluate(el=>el.scrollWidth<=el.clientWidth+1),'Discussion overflows viewport');
  };
  const checkTopic = async () => {
    const title = live.locator('.rt-topic-title'), toggle = live.locator('button.rt-topic-toggle');
    const full = live.locator('#rt-topic-full'), header = live.locator('header').first();
    const fits = el => el.scrollWidth<=el.clientWidth+1;
    assert((await title.textContent()).startsWith(subject));
    assert.doesNotMatch(await title.textContent(),/inbox|screenshot/);
    assert(await title.evaluate(el=>{
      const style = getComputedStyle(el);
      return parseFloat(style.fontSize)<=15 && Number(style.fontWeight)<=600 && el.offsetHeight<=26;
    }), 'The topic should fit on one compact line');
    const bar = await header.boundingBox();
    assert(bar.height<=112, 'Collapsed topic should leave room for messages');
    const buttons = live.locator('.rt-actions');
    const resume = await buttons.locator('[data-discuss="resume"]').boundingBox();
    const start = await buttons.locator('#rt-new').boundingBox();
    assert(resume && start && Math.abs(resume.y-start.y)<8 && start.x-resume.x-resume.width<32 &&
      start.x+start.width>=bar.x+bar.width-40, 'Resume and New discussion should be grouped at the right');
    assert.equal(await toggle.getAttribute('aria-expanded'),'false');
    assert(!await full.isVisible());
    assert(await header.evaluate(fits));
    await shot('long-topic-'+page.viewportSize().width);
    await toggle.click();
    await full.waitFor();
    assert.equal(await toggle.getAttribute('aria-expanded'),'true');
    assert.equal(await full.textContent(),longTopic);
    assert(await full.evaluate(fits) && await header.evaluate(fits) && await rt.evaluate(fits),
      'Long topic paths should wrap without widening the discussion');
    await shot('full-topic-'+page.viewportSize().width);
    await toggle.click();
    await full.waitFor({state:'hidden'});
    assert.equal(await toggle.getAttribute('aria-expanded'),'false');
    assert(await log.isVisible());
  };
  const act = async (button, action) => {
    const count = actions.length;
    const response = page.waitForResponse(r=>new URL(r.url()).pathname===discussionPath &&
      r.request().method()==='POST' && r.request().postDataJSON().action===action);
    await button.click();
    await response;
    assert.equal(actions.length,count+1);
    return actions.at(-1);
  };

  try {
    await page.goto(origin+'/#discuss/'+first,{waitUntil:'domcontentloaded'});
    await setup.waitFor();
    assert.equal(await select.inputValue(),first);
    await setup.locator('[name=host]').selectOption(gemini.id);
    assert.equal(await seat('user').locator('.rt-person').textContent(),'You');
    assert.equal(await seat(gemini.id).locator('.rt-person').textContent(),'@gemini · lead');
    assert.match(await seat(gemini.id).getAttribute('aria-label'),/^@gemini · lead · Host/);
    const member = m => setup.locator('input[name=member][value="'+m.id+'"]');
    assert.equal(await member(isolated).count(),0);
    assert(await member(gemini).isChecked() && await member(gemini).isDisabled());
    await seat(claude.id).click();
    assert(await member(claude).isChecked());
    await seat(claude.id).click();
    assert(!await member(claude).isChecked());
    await member(claude).check();
    await member(codex).check();
    assert.equal(await setup.locator('[name=rounds]').count(),0);
    const defaultEnd = setup.getByRole('switch',{name:'Let host wrap up'});
    assert(await defaultEnd.isChecked());
    await defaultEnd.uncheck();
    assert.match(await setup.locator('#td-mode').textContent(),/Only you can end/);
    await setup.locator('[name=topic]').fill(topic);
    await checkSeats(4);
    await shot('setup');
    const face = await setup.locator('.td-roster .rt-face').first().boundingBox();
    assert(face && face.width<=40 && Math.abs(face.width-face.height)<1, 'Roster avatar is stretched');
    const start = await act(setup.locator('button[type=submit]'),'start');
    assert.equal(start.topic,topic);
    assert.equal(start.host,gemini.id);
    assert.equal(start.rounds,0);
    assert.equal(start.auto_end,false);
    assert.deepEqual([...start.members].sort(),[gemini.id,claude.id,codex.id].sort());
    const room = rooms[first].current;
    await log.getByText(/三条核心结论/).waitFor();
    await seat(codex.id).and(table.locator('.is-current')).waitFor();
    assert.equal(await seat(codex.id).locator('.rt-person').textContent(),'@writer-mac · coder');
    assert.match(await log.textContent(),/@claude · reviewer/);
    assert(!await autoEnd.isChecked());
    room.members.find(m=>m.id===claude.id).role = 'editor';
    assert.deepEqual(await act(autoEnd,'auto_end'),{action:'auto_end',id:room.id,enabled:true});
    await live.locator('[name=auto_end]:enabled:checked').waitFor();
    assert.equal(await seat(claude.id).locator('.rt-person').textContent(),'@claude · editor');
    assert.match(await log.textContent(),/@claude · editor/);
    await checkSeats(4);
    await seat('user').click();
    assert(await input.evaluate(el=>el === document.activeElement));
    const comment = '优先考虑手机阅读，保留查看原文的入口。';
    await input.fill(comment);
    const posted = await act(live.locator('#tp-discuss-send'),'message');
    assert.equal(posted.text,comment);
    await log.getByText(comment).waitFor();
    assert.equal(await input.inputValue(),'');
    room.messages.push(msg(codex.id,'可以让卡片默认只显示标题和摘要，右下角放「查看原文」。首屏只加载三条，其余按需展开。'));
    Object.assign(room,{speaker:gemini.id,next_speaker:claude.id});
    await seat(gemini.id).and(table.locator('.is-current')).waitFor();
    await log.getByText(/按需展开/).waitFor();
    await shot('active');
    if (!phone) assert(await live.locator('.rt-topic-toggle').isDisabled(), 'No disclosure for a title that already fits');
    assert.match(await rt.locator('.rt-progress').textContent(),/Speaking @gemini.*Next @claude/);
    if (phone) {
      const previous = page.viewportSize();
      await input.blur();
      await page.setViewportSize({width:320,height:640});
      await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
      await shot('narrow');
      await checkSeats(4);
      const toggleTopic = live.locator('.rt-topic-toggle');
      await toggleTopic.press('Enter');
      await live.locator('#rt-topic-full').waitFor();
      assert.equal(await live.locator('#rt-topic-full').textContent(), topic);
      await toggleTopic.press('Enter');
      await live.locator('#rt-topic-full').waitFor({state:'hidden'});
      assert(await autoEnd.evaluate(e=>{
        const rect = e.closest('label').getBoundingClientRect();
        return rect.left>=0 && rect.right<=innerWidth+1 && rect.height>0;
      }), 'Host switch overflows narrow screen');
      assert(await input.evaluate(e=>{
        const rect = e.getBoundingClientRect();
        return rect.height>0 && rect.bottom<=innerHeight+1 &&
          document.elementFromPoint(rect.left+4,rect.top+4)===e;
      }), 'Narrow screen composer is obscured');
      for (const name of ['pause','summarize','stop']) {
        const button = control(name);
        assert(await button.isVisible());
        assert(await button.evaluate(e=>e.getBoundingClientRect().right<=innerWidth+1 &&
          e.getBoundingClientRect().left>=-1 && e.scrollWidth<=e.clientWidth+1), name+' overflows narrow screen');
      }
      await page.setViewportSize(previous);
      const toggle = rt.locator('#rt-collapse');
      await toggle.click();
      await table.waitFor({state:'hidden'});
      assert(await input.isVisible());
      await toggle.click();
      await table.waitFor();
    }
    await act(control('pause'),'pause');
    await control('resume').waitFor();
    assert.deepEqual(await act(autoEnd,'auto_end'),{action:'auto_end',id:room.id,enabled:false});
    assert.match(await select.locator('option:checked').textContent(),/Paused/);
    await act(control('resume'),'resume');
    await control('pause').waitFor();
    assert.match(await select.locator('option:checked').textContent(),/Live/);
    await input.fill('仅在当前讨论保留的草稿');
    await select.selectOption(second);
    await log.getByText(/先发布阅读模式/).waitFor();
    assert.match(await rt.locator(".rt-round").textContent(),/Round 2/);
    assert(!await input.isVisible() || await input.isDisabled());
    await checkSeats(7);
    await checkTopic();
    await shot('six-agents');
    const topics = rt.locator('#rt-topics');
    await topics.selectOption('d000000000003');
    await log.getByText('Archived evidence').waitFor();
    assert.equal(await seat(other[1].id).locator('.rt-person').textContent(),'@original-'+other[1].id);
    assert(!(await log.textContent()).includes('reviewer'));
    assert.equal(await live.locator('form:visible, #rt-new:visible, [data-discuss]:visible').count(),0);
    await topics.selectOption('');
    await log.getByText(/先发布阅读模式/).waitFor();
    assert(await control('resume').isVisible());
    const size = page.viewportSize();
    await page.setViewportSize(phone ? {width:320,height:640} : {width:1120,height:720});
    await checkSeats(7);
    await checkTopic();
    await page.setViewportSize(size);
    await select.selectOption(first);
    await log.getByText(comment).waitFor();
    assert.equal(await input.inputValue(),'仅在当前讨论保留的草稿');
    assert(!await autoEnd.isChecked());
    await input.fill('');
    if (!phone) room.messages.push(msg(claude.id,'Long introduction. '.repeat(100)));
    room.messages.push(msg(gemini.id,[
      '先验证可读性和操作成本。首屏要说明发生了什么、为什么重要，以及接下来值得关注什么。',
      '**手机端优先**',
      '摘要尽量控制在两行，标题允许换行。把来源和发布时间放在一起，保证放大字体后也能打开原文。长图放在展开区域，避免抢占第一屏。',
      '**验证方式**',
      '给两组用户看相同的三条内容。一组先看摘要，另一组直接看完整报道。记录三分钟内读完的人数，再请他们复述最重要的变化。',
      '点击次数和停留时长只作辅助。读者可能因为标题含糊而频繁展开，也可能已经从摘要获得答案。',
      '**边界情况**',
      '只有一条重要更新时直接展示这一条。来源失效时仍可阅读本地摘要，并标注最近一次成功获取内容的时间。',
      '还有一个取舍需要确认。来源入口应该一直显示，还是放到展开后的正文中？'
    ].join('\n\n')));
    if (!phone) room.messages.push(msg(claude.id,'Follow-up material. '.repeat(100)));
    Object.assign(room,{round:2,speaker:claude.id,next_speaker:codex.id});
    await log.getByText(/验证可读性/).waitFor();
    assert(await log.evaluate(el=>el.scrollHeight>el.clientHeight+80));
    const resize = async size => {
      await page.setViewportSize(size);
      await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
    };
    const widths = [{width:390,height:844},size];
    if (!phone) for (const box of widths) {
      await resize(box);
      assert(await log.evaluate(el=>el.scrollHeight-el.clientHeight-el.scrollTop<=2),
        'Discuss should keep following the last message');
    }
    await log.evaluate(el=>{el.scrollTop=0;});
    room.messages.push(msg(claude.id,'第二轮建议保留来源入口，和发布时间放在同一行。读者可以跳过展开这一步。',2));
    Object.assign(room,{speaker:codex.id,next_speaker:gemini.id});
    await log.getByText(/第二轮建议/).waitFor();
    assert.equal(await log.evaluate(el=>el.scrollTop),0);
    if (!phone) {
      const article = log.locator('article').filter({hasText:'验证可读性'});
      await article.evaluate(el => {
        const parent = el.parentElement;
        parent.scrollTop += el.getBoundingClientRect().top - parent.getBoundingClientRect().top + 11;
      });
      const offset = () => article.evaluate(el=>el.getBoundingClientRect().top-el.parentElement.getBoundingClientRect().top);
      await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
      const prior = await offset();
      assert(Math.abs(prior+11)<1);
      for (const box of widths) {
        await resize(box);
        assert(Math.abs((await offset())-prior)<=1,'Discuss should retain the current reading position');
        assert(await live.locator('#td-new').isVisible());
      }
    }
    await live.locator('#td-new').click();
    assert(await log.evaluate(el=>el.scrollHeight-el.clientHeight-el.scrollTop<2));
    // A continuous discussion must remain open beyond the old three-round limit.
    room.messages.push(msg(codex.id,'链接复用现有组件即可，保留返回时的阅读位置。',2));
    Object.assign(room,{round:4,speaker:gemini.id,next_speaker:claude.id});
    await log.getByText(/链接复用/).waitFor();
    assert.match(await rt.locator(".rt-round").textContent(),/Round 4(?!\s*(\/|of)\s*0)/);
    assert(await input.isEnabled());
    await act(control('summarize'),'summarize');
    await control('summarize').waitFor({state:'hidden'});
    assert(!await autoEnd.isVisible());
    assert.match(await select.locator('option:checked').textContent(),/Wrapping up/);
    assert(await control('stop').isEnabled());
    assert(!await input.isVisible() || await input.isDisabled());
    await shot('summary');
    room.messages.push(msg(gemini.id,'**达成共识**\n\n首屏最多显示三条摘要，每条保留来源，完整内容按需展开。下一步在手机上验证三分钟内的阅读完成率。',4));
    Object.assign(room,{state:'finished',speaker:'',next_speaker:'',phase:'ended',submitted:false,finishing:false});
    await log.getByText(/达成共识/).waitFor();
    await rt.locator('#rt-new').waitFor();
    assert.equal(await table.locator('.is-current').count(),0);
    assert.doesNotMatch(await select.locator('option:checked').textContent(),/Live|Paused/);
    await shot('finished');
    // Enter from the main navigation after leaving the task, then review its last discussion.
    await page.goto(origin+'/#tasks');
    if (phone) await page.locator('#menu').click();
    await page.locator('#nav a[href="#discuss"]').click();
    await select.waitFor();
    if (await select.inputValue() !== first) await select.selectOption(first);
    await log.getByText(/达成共识/).waitFor();
    await rt.locator('#rt-new').click();
    await setup.waitFor();
    assert.equal(await setup.locator('[name=topic]').inputValue(),'');
    assert(await defaultEnd.isChecked());
    assert.deepEqual(actions.map(a=>a.action),['start','auto_end','message','pause','auto_end','resume','summarize']);
    assert.deepEqual(errors,[]);
    console.log(phone?'Mobile':'Desktop','OK: setup, speaking order, pause, interjection, unread, tasks and recap');
  } catch (error) {
    console.error({phone,errors,actions});
    await shot('failed');
    throw error;
  } finally {
    await context.close();
  }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined,chromiumSandbox:true,
    headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { for (const phone of [false,true]) await run(browser,phone); }
  finally { await browser.close(); }
})().catch(e=>{console.error(e); process.exitCode=1;});
