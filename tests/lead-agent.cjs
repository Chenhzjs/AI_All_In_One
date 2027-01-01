'use strict';
// Intercept all requests. Never attach to a real agent or send a prompt to a live hub.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname,'../aihub/web');
const origin = 'http://aihub-lead.invalid';

async function checkHeader(page, phone) {
  await page.evaluate(() => {
    clearTimeout(TP.timer);
    const original = TP.members;
    TP.members = Array.from({length:6}, (_,i) => ({
      ...original[i%original.length], id:'agent-'+i, handle:'@agent-'+i, lead:i===0
    }));
    tpTask().title = 'Review design and implementation '.repeat(4);
    tpTask().project = 'long-project-name-'.repeat(5);
    renderTaskHeader();
    for (const id of ['tp-links','tp-discuss','tp-btw-toggle']) document.getElementById(id).classList.remove('hidden');
  });
  for (const width of phone ? [320,390,700] : [900,901,1101,1366,1440,1181]) {
    await page.setViewportSize({width,height:844});
    if (width===1181) await page.evaluate(() => {
      const original = TP.members;
      TP.members = Array.from({length:20}, (_,i) => ({...original[i%6],id:'agent-'+i,lead:i===0}));
      renderMembers();
    });
    const check = () => page.evaluate(() => {
      const header = document.querySelector('.tp-head'), bounds = header.getBoundingClientRect();
      const controls = [...header.querySelectorAll(
        '#tp-back,#tp-name,.tp-sub > *, .tp-member > summary,#tp-add,.tp-actions > button,#tp-more summary'
      )].filter(el => el.offsetWidth);
      const errors = [];
      for (const [i,el] of controls.entries()) {
        const a = el.getBoundingClientRect(), name = el.id || el.className;
        if (a.left < bounds.left || a.right > bounds.right) errors.push(name+' outside header');
        for (const other of controls.slice(i+1)) {
          const b = other.getBoundingClientRect();
          if (a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom)
            errors.push(name+' overlaps '+(other.id || other.className));
        }
      }
      if (header.querySelector('.idchip').offsetHeight > header.querySelector('#tp-status').offsetHeight)
        errors.push('Task number wrapped');
      return errors;
    });
    assert.deepEqual(await check(),[], 'Header at '+width);
    await page.locator('.tp-member > summary').first().click();
    const card = page.locator('.tp-member[open] .tp-member-card');
    await card.locator('#tpm-role').waitFor();
    const menuFits = el => {
      const bounds = document.querySelector('#tp').getBoundingClientRect(), rect = el.getBoundingClientRect();
      return rect.left >= bounds.left && rect.right <= bounds.right && rect.bottom <= bounds.bottom
        && el.scrollWidth <= el.clientWidth+1 && rect.height>0;
    };
    assert(await card.evaluate(menuFits), 'Member menu clipped at '+width);
    if (width===1366 || width===1181) {
      await page.locator('#panel').evaluate((el,expand) => {
        el.style.transition='none';
        el.classList.remove('hidden');
        el.classList.toggle('task-expanded',expand);
      },width===1181);
      assert.deepEqual(await check(),[], 'Header with details');
      await page.waitForFunction(menuFits,await card.elementHandle());
    }
    await page.locator('#tp-name').click();
    await page.locator('#tp-more summary').click();
    const more = page.locator('#tp-more .more-items');
    await more.waitFor();
    assert(await more.evaluate(menuFits),'More menu clipped at '+width);
    await page.locator('#tp-name').click();
    await page.locator('#panel').evaluate(el => el.classList.add('hidden'));
  }
}

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block',colorScheme:phone?'dark':'light',
    viewport:phone ? {width:390,height:844} : {width:1440,height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(6500);
  const tasks = ['DemoApp','Other task'].map((title,i) => ({id:'T-000'+(i+2),title,
    project:'demo',status:'in_progress',priority:'medium',tags:[],activity:[],checklist:[],acceptance:[],
    description:'Review the demo page',updated:'2026-12-17 14:42'}));
  const sessions = ['claude','codex','agy'].map((agent,i) => ({id:'tmux:%'+(i+1),agent,node:'mac',is_agent:true,
    kind:'tmux',name:'terminal-'+i,state:'idle',cwd:'/test/projects/demo',task_ids:['T-0002']}));
  const members = sessions.map(s => ({...s,id:s.agent,session:s.id,readable:true,preset:s.agent,
    label:s.agent,handle:'@'+s.agent,lead:s.agent==='codex',can_lead:s.agent!=='agy'}));
  const [claude,codex] = members;
  const setLead = id => members.forEach(m => { m.lead = m.id===id; });
  const api = {
    '/api/hub':{network:false,desktop_apps:false}, '/api/tasks':tasks, '/api/sessions':sessions,
    '/api/nodes':[{name:'mac',hostname:'test',workspace:'/test',tmux:true,gui:[],presets:sessions.map(s=>s.agent)}],
    '/api/projects':[{slug:'demo',title:'Preview',tasks:2,open:2,by_status:{in_progress:2}}],
    '/api/calls':{active:[],recent:[]}, '/api/fs':{items:[]}, '/api/settings/translation':{enabled:false},
    '/api/handoffs':[], '/api/stats':[], '/api/history':[], '/api/shares':{spaces:[],nodes:[]},
    '/api/tasks/T-0002/chats':{participants:members,linked_chats:[]},
    '/api/tasks/T-0003/chats':{participants:[],linked_chats:[]}
  };
  for (const session of [...sessions, {...sessions[0],id:'other'}]) {
    api['/api/nodes/mac/sessions/'+session.id] = {session,state:'idle',messages:[],first:0,total:0};
  }
  const errors = [], sends = [], leads = [];
  const outcomes = new Map();
  let fail = false, pending, release;
  page.on('pageerror',e => errors.push(e.message));
  await context.route('**/*',async route => {
    const request = route.request(), url = new URL(request.url()), key = decodeURIComponent(url.pathname);
    const answer = json => route.fulfill({json});
    if (url.origin !== origin) { errors.push(url.origin); return route.abort(); }
    if (!key.startsWith('/api/')) {
      const file = path.join(root,key==='/'?'index.html':key);
      if (!file.startsWith(root+'/') || !fs.existsSync(file)) return route.fulfill({status:404});
      return route.fulfill({path:file});
    }
    if (request.method()==='GET') {
      if (key==='/api/changes') {
        if (Number(url.searchParams.get('since'))!==1) return answer({rev:1});
        return;
      }
      if (Object.hasOwn(api,key)) return answer(api[key]);
    }
    if (request.method()==='PATCH' && key==='/api/tasks/T-0002/chats/codex') {
      const body = request.postDataJSON();
      if (body.session !== codex.session || Object.keys(body).sort().join() !== 'role,session') errors.push('Unexpected role edit');
      codex.role = body.role;
      return answer({participants:members});
    }
    if (request.method()==='POST') {
      const body = request.postDataJSON();
      if (key==='/api/tasks/T-0002/lead') {
        leads.push(body);
        if (fail) return route.fulfill({status:409,json:{error:'Unavailable'}});
        setLead(body.participant);
        return answer({participants:members});
      }
      if (key==='/api/chat-uploads') return answer({offset:body.size,complete:true});
      if (key.endsWith('/send')) {
        const id = url.searchParams.get('participant');
        if (url.searchParams.get('task_id')!=='T-0002' || key!=='/api/nodes/mac/sessions/'+members.find(m=>m.id===id)?.session+'/send')
          errors.push('Incorrect route: '+key);
        sends.push({id,...body});
        if (pending) await pending;
        if (outcomes.has(id)) {
          const delivery = outcomes.get(id);
          if (delivery === 'disconnect') return route.abort();
          return route.fulfill({status:409,json:{error:'Check '+id,delivery}});
        }
        return answer({ok:!fail,followup:body.followup});
      }
    }
    errors.push(request.method()+' '+key);
    return route.fulfill({status:404});
  });
  const poll = () => page.evaluate(() => pollTaskPage());
  const input = page.locator('#tp-input'), send = page.locator('#tp-send');
  const target = async id => page.waitForFunction(x=>currentTarget()?.id===x || currentTarget()===x,id);
  const switchTask = async i => {
    await page.evaluate(id => { location.hash = 't/'+id; },tasks[i].id);
    await page.locator('#tp-name').getByText(tasks[i].title,{exact:true}).waitFor();
  };
  const member = id => page.locator('.tp-member[data-member="'+id+'"]');
  const menu = id => member(id).locator('summary');
  const action = id => member(id).locator('#tpm-lead');
  const submit = async (success=true) => {
    const sent = page.waitForRequest(r=>r.url().includes('/send?'));
    await send.click();
    await sent;
    await page.waitForFunction(()=>!TP.sending);
    if (success) assert.equal(await input.inputValue(),'');
  };
  const holdSend = async () => {
    pending = new Promise(resolve => { release = resolve; });
    const posted = page.waitForRequest(r=>r.url().includes('/send?'));
    await send.click();
    await posted;
  };
  try {
    await page.addInitScript(()=>localStorage.setItem('aihub.tp-target:T-0002','claude'));
    await page.goto(origin+'/#t/T-0002',{waitUntil:'domcontentloaded'});
    await target('codex');
    assert.match(await page.innerText('#tp-to'),/Lead/);
    await menu('codex').click();
    await action('codex').getByText('Remove lead',{exact:true}).waitFor();
    if (process.env.LEAD_SHOT) await page.screenshot({path:process.env.LEAD_SHOT+(phone?'-phone':'-desktop')+'.png'});
    assert(await page.evaluate(()=>['#tp','.tp-head','#tp-form','.tp-member[open] .tp-member-card'].every(s=>{
      const el = document.querySelector(s);
      return el.scrollWidth <= el.clientWidth+1;
    })));
    const role = member('codex').locator('#tpm-role');
    assert.equal(await role.getAttribute('list'), null);
    assert.equal(await role.inputValue(), '');
    await role.fill('coder-front');
    await member('codex').locator('#tpm-save').click();
    await page.locator('#tp-to').getByText('coder-front').waitFor();
    assert.equal(codex.lead, true);
    assert.equal(codex.handle, '@codex');
    await input.fill('@front');
    await page.locator('#tp-suggest [data-pick=codex]').waitFor();
    await input.fill('');
    await menu('codex').click();
    assert.equal(await role.inputValue(), 'coder-front');
    await role.fill('all');
    await member('codex').locator('#tpm-save').click();
    await page.locator('#tp-to .member-role').filter({hasText:/^all$/}).waitFor();
    await input.fill('@all');
    assert.equal(await page.locator('#tp-suggest .on').getAttribute('data-pick'), 'all');
    await input.fill('');
    await menu('codex').click();
    await role.fill('');
    await member('codex').locator('#tpm-save').click();
    await page.locator('#tp-to .member-role').waitFor({state:'detached'});
    await page.locator('#tp-add').click();
    assert.equal(await page.locator('#am-role').getAttribute('list'), null);
    assert.equal(await page.locator('#am-role').inputValue(), '');
    await page.locator('#am-role').fill('界面审核');
    await page.keyboard.press('Escape');
    assert.deepEqual(leads, []);
    assert.deepEqual(sends, []);
    await menu('agy').click();
    await member('agy').locator('#tpm-name').waitFor();
    assert(!await action('agy').isVisible());
    await menu('agy').click();
    // A temporarily offline lead stays selected. A pasted address still works.
    codex.state='offline'; codex.can_lead=false;
    await poll();
    await input.fill('Wait for Codex');
    assert(await send.isDisabled());
    await target('codex');
    await input.fill('@claude Review this');
    await target('claude');
    await submit();
    assert.deepEqual(sends.at(-1),{id:'claude',text:'Review this',upload_ids:[]});
    await target('codex');
    codex.state='idle'; codex.can_lead=true;
    await poll();
    for (const id of ['claude','all']) {
      await input.fill('@'+id+' Discard me');
      await target(id);
      await input.fill('');
      await target('codex');
      await input.fill('@');
      await page.click('[data-pick="'+id+'"]');
      await poll();
      await target(id);
      await input.press('Escape');
      await target('codex');
    }
    assert.equal(sends.length,1);
    await input.fill('@all Just one @cl');
    await page.click('[data-pick="claude"]');
    await target('claude');
    await submit();
    assert.equal(sends.length,2);
    assert.deepEqual(sends.at(-1),{id:'claude',text:'Just one',upload_ids:[]});
    await target('codex');
    await input.fill('@');
    await page.click('[data-pick="claude"]');
    await page.locator('#tp-file').setInputFiles({name:'cancel.txt',mimeType:'text/plain',buffer:Buffer.from('test')});
    await target('claude');
    await page.locator('[data-tp-remove]').click();
    await target('codex');
    claude.handle='@评审';
    await poll();
    await input.fill('@评审 检查测试');
    await target('claude');
    await submit();
    assert.deepEqual(sends.at(-1),{id:'claude',text:'检查测试',upload_ids:[]});
    claude.handle='@claude';
    await poll();
    await target('codex');
    // A picked name survives a poll and a failed delivery. A successful retry restores the lead.
    await input.fill('@');
    await page.click('[data-pick="agy"]');
    await poll();
    await target('agy');
    await input.fill('Check the layout');
    fail=true;
    await submit(false);
    assert.equal(await input.inputValue(),'Check the layout');
    await switchTask(1);
    await switchTask(0);
    await target('agy');
    fail=false;
    await submit();
    assert.equal(sends.at(-1).id,'agy');
    await target('codex');
    fail=true;
    await input.fill('@all Retry');
    await submit(false);
    await target('all');
    assert.equal(await input.inputValue(),'@all Retry');
    await input.fill('');
    fail=false;
    const report = page.locator('#tp-broadcast');
    const clear = report.locator('[data-dismiss]');
    assert.equal(await report.locator('[data-status=unknown]').count(),3);
    assert.equal(await report.locator('[data-retry]').count(),0);
    await clear.click();
    await target('codex');
    await input.fill('@all Status?');
    await submit();
    assert.deepEqual(sends.slice(-3).map(x=>x.id),['claude','codex','agy']);
    await target('codex');
    const beforeInvalid = sends.length;
    await input.fill('@cluade 评审');
    assert(await send.isDisabled());
    await input.press('Meta+Enter');
    const corrections = page.locator('#tp-candidates');
    await corrections.locator('[data-recipient="claude"]').click();
    await target('claude');
    assert.equal(await input.inputValue(),'评审');
    assert.equal(await corrections.locator('[data-recipient="all"]').count(),0);
    await input.fill('@cluade @all is a literal example');
    await corrections.locator('[data-recipient="claude"]').click();
    await target('claude');
    assert.equal(await input.inputValue(),'@claude @all is a literal example');
    await input.fill('@all Group');
    await input.evaluate(el=>{
      TP.members = TP.members.map(m=>m.id==='agy' ? {...m,handle:'@claude'} : m);
      el.value='@claude，给你';renderSuggestions();renderComposer();
    });
    assert(await send.isDisabled());
    await corrections.locator('[data-recipient="agy"]').click();
    await target('agy');
    assert.equal(await input.inputValue(),'给你');
    await poll();
    for (const invalid of ['@cluade 私信','＠cluade，私信','@missing, review','@cluade /btw now','@bad.name Hi','@unknown']) {
      await input.fill('@all Public');
      await input.fill(invalid);
      assert(await send.isDisabled());
      assert(await page.locator('#tp-hint').isVisible());
      assert(!await page.locator('#tp-broadcast-targets').isVisible());
      await input.press('Control+Enter');
    }
    assert.equal(sends.length,beforeInvalid);
    for (const separator of ['，','：',',',':','、','。',';','!','?',' ']) {
      await input.fill('@claude'+separator+'评审');
      await submit();
      assert.deepEqual(sends.at(-1),{id:'claude',text:'评审',upload_ids:[]});
    }
    await input.fill('＠claude：检查');
    await submit();
    assert.deepEqual(sends.at(-1),{id:'claude',text:'检查',upload_ids:[]});
    await input.fill('@all，Review');
    const recipients = page.locator('#tp-broadcast-targets');
    assert.match(await recipients.innerText(),/3 idle.*@claude.*@codex.*@agy/);
    assert.equal(await send.getAttribute('aria-label'),'Send to 3 idle agents');
    assert.equal(await send.getAttribute('data-count'),'3');
    await page.locator('#tp-file').setInputFiles({name:'sample.txt',mimeType:'text/plain',buffer:Buffer.from('test')});
    await page.locator('#tp-chips').getByText('Ready').waitFor();
    const beforeBatch = sends.length;
    outcomes.set('claude','not_attempted');
    outcomes.set('agy','unknown');
    await submit(false);
    assert.equal(sends.length,beforeBatch+3);
    assert.equal(await input.inputValue(),'@all，Review');
    assert.match(await page.locator('#tp-chips').innerText(),/sample\.txt/);
    assert.equal(await report.locator('[data-status=sent]').count(),1);
    assert.match(await report.locator('[data-status=unknown]').innerText(),/@agy.*Unconfirmed/s);
    assert.equal(await report.locator('[data-retry]').count(),1);
    assert(await send.isDisabled());
    await input.press('Meta+Enter');
    await switchTask(1);
    assert(!await report.isVisible());
    await switchTask(0);
    const retry = report.getByRole('button',{name:'Retry @claude'});
    await retry.waitFor();
    const session = claude.session;
    claude.session='other';
    await poll();
    assert(await retry.isDisabled());
    claude.session=session;
    await poll();
    assert(await retry.isEnabled());
    assert(await report.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    outcomes.clear();
    await retry.click();
    await page.waitForFunction(()=>!TP.sending);
    assert.equal(sends.length,beforeBatch+4);
    assert.deepEqual(sends.at(-1),sends[beforeBatch]);
    assert.equal(await report.locator('[data-retry]').count(),0);
    assert(await send.isDisabled());
    await clear.click();
    assert.equal(await input.inputValue(),'');
    await input.fill('@all status');
    outcomes.set('agy','not_attempted');
    await submit(false);
    outcomes.clear();
    await report.getByRole('button',{name:'Retry @agy'}).click();
    await report.waitFor({state:'hidden'});
    assert.equal(await input.inputValue(),'');
    assert.equal(sends.length,beforeBatch+8);
    assert.deepEqual(sends.at(-1),sends.at(-2));
    await input.fill('@all Check first');
    await page.evaluate(() => { TP.members[0].state='busy'; return sendFromComposer(); });
    assert.equal(sends.length,beforeBatch+8);
    await input.fill('');
    await poll();
    await input.fill('@all Review network failure');
    outcomes.set('agy','disconnect');
    await submit(false);
    outcomes.clear();
    assert.equal(await report.locator('[data-status=unknown]').count(),1);
    assert.equal(await report.locator('[data-retry]').count(),0);
    await clear.click();
    await target('codex');
    // The default changes even when the current draft is already attached to another chat.
    await input.fill('Review the tests');
    await menu('claude').click();
    await action('claude').getByText('Set as lead',{exact:true}).waitFor();
    fail=true;
    await action('claude').click();
    await page.waitForFunction(()=>!document.querySelector('.tp-member[open] #tpm-lead').disabled);
    assert.equal(leads.length,1);
    assert(await member('codex').evaluate(e=>e.classList.contains('lead')));
    fail=false;
    await action('claude').click();
    await page.waitForSelector('.tp-member.lead[data-member="claude"]');
    await target('codex');
    await submit();
    assert.equal(sends.at(-1).id,'codex');
    await target('claude');
    await page.locator('#tp-file').setInputFiles({name:'note.txt',mimeType:'text/plain',buffer:Buffer.from('draft')});
    await page.locator('#tp-chips .tp-file').getByText('Ready',{exact:true}).waitFor();
    setLead('codex');
    await poll();
    await target('claude');
    await submit();
    assert.equal(sends.at(-1).id,'claude');
    assert.equal(sends.at(-1).upload_ids.length,1);
    await target('codex');
    // A new draft typed while a send is pending stays bound to the visible recipient.
    await input.fill('@claude First');
    await holdSend();
    await input.fill('Second');
    release();
    await page.waitForFunction(()=>!TP.sending);
    await target('claude');
    assert.equal(await input.inputValue(),'Second');
    await submit();
    await target('codex');
    // Guidance sticks to a busy non-lead, even across a temporary send reservation.
    claude.state='busy'; claude.followups=['steer'];
    await poll();
    await input.fill('@claude Check the layout');
    await submit();
    await target('claude');
    claude.state='reserved'; claude.followups=[];
    await poll();
    await target('claude');
    claude.state='busy'; claude.followups=['steer'];
    await poll();
    await input.fill('Also check the colors');
    await submit();
    assert.deepEqual(sends.slice(-2), [
      {id:'claude',text:'Check the layout',followup:'steer'},
      {id:'claude',text:'Also check the colors',followup:'steer'}
    ]);
    await target('claude');
    await input.press('Escape');
    await target('codex');
    // A late confirmation must not clear an identical draft addressed to someone else.
    await input.fill('@');
    await page.click('[data-pick="claude"]');
    await input.fill('Review the sidebar');
    await holdSend();
    await input.fill('@');
    await page.click('[data-pick="agy"]');
    await input.fill('Review the sidebar');
    release();
    await page.waitForFunction(()=>!TP.sending);
    await target('agy');
    assert.equal(await input.inputValue(),'Review the sidebar');
    await submit();
    assert.deepEqual(sends.slice(-2).map(x=>x.id),['claude','agy']);
    await target('codex');
    await input.fill('@claude Finish the review');
    await submit();
    await target('claude');
    claude.state='idle'; claude.followups=[];
    await poll();
    await target('codex');
    // Reusing an old handle on an unverified session must never redirect this draft.
    await input.fill('@claude Keep safe');
    const previous = claude.session;
    claude.session = 'other';
    await poll();
    assert(await send.isDisabled());
    assert.match(await page.innerText('#tp-hint'),/Recipient changed/);
    claude.session = previous;
    await poll();
    await submit();
    await target('codex');
    // A disabled lead can still be removed. Without a lead, preserve the existing local preference.
    codex.can_lead=false;
    await poll();
    await menu('codex').click();
    await action('codex').click();
    await target('claude');
    assert.deepEqual(leads,[{participant:'claude'},{participant:'claude'},{participant:''}]);
    await input.fill('@agy Just you');
    await submit();
    await target('agy');
    assert.equal(await page.evaluate(()=>localStorage.getItem('aihub.tp-target:T-0002')),'agy');
    await checkHeader(page, phone);
    assert.deepEqual(errors,[]);
    console.log(phone?'390px dark':'1440px light','OK: lead selection, direct mentions, broadcasts, draft binding, retries, uploads, offline and stale sessions');
  } catch (e) {
    console.error({phone,errors,sends,leads});
    throw e;
  } finally {
    release?.();
    await context.close();
  }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH||undefined,
    chromiumSandbox:true,headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { for (const phone of [false,true]) await run(browser,phone); }
  finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode=1; });
