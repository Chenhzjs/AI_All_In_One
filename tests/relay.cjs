'use strict';
// Local HTML and intercepted fixture responses only. No live CLI, node or user session.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname,'../aihub/web');
const origin = 'http://aihub-relay.invalid';

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block',colorScheme:phone?'dark':'light',
    viewport:phone ? {width:390,height:844} : {width:1440,height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(6500);
  const tasks = ['DemoApp','Separate task'].map((title,i) => ({id:'T-000'+(i+2),title,
    project:'demo',status:'in_progress',priority:'medium',tags:[],activity:[],checklist:[],acceptance:[],
    description:'Test the shared preview',summary:'Saved progress <img src=x>',summary_at:'2026-12-17 14:54',updated:'2026-12-17 14:42'}));
  const sessions = ['claude','codex'].map((agent,i) => ({id:'tmux:%'+(i+1),agent,node:'mac',is_agent:true,
    kind:'tmux',name:'terminal-'+i,state:'idle',cwd:'/test/projects/demo',task_ids:['T-0002']}));
  const members = sessions.map(s => ({...s,id:s.agent+'-member',session:s.id,readable:true,preset:s.agent,
    label:s.agent,handle:'@'+s.agent}));
  const now = Date.now()/1000;
  const id = 'q000000000001';
  const paths = ['src/app/<img src=x>.js','src/ui/'+'verylong'.repeat(16)+'.css'];
  const x = {id,from:'@claude',to:'@codex',created:now-30,updated:now,status:'waiting'};
  const collab = {exchanges:[x],claims:[{owner:'@codex',paths,expires:now+600}],
    conflicts:[{owner:'@codex',requester:'T-0003',paths:[paths[0]],created:now}]};
  const notes = '\n\n[AIHub relay] Internal delivery instructions\nPrivate suffix';
  const question = '[AIHub question '+id+' · T-0002 · @claude → @codex]\nDoes v2 accept **metrics**?'+notes;
  const reply = '[AIHub reply '+id+' · T-0002 · @codex → @claude]\nYes, **metrics** are optional.'+notes;
  const row = (text,ts,role='user') => ({role,text,ts:now+ts});
  const messages = [[row('Please check the card format.',0),row(reply,3)],
    [row(question,1),row('Yes, metrics are optional.',2,'assistant')]];
  const api = {
    '/api/hub':{network:false,desktop_apps:false}, '/api/tasks':tasks, '/api/sessions':sessions,
    '/api/nodes':[{name:'mac',hostname:'test',workspace:'/test',tmux:true,gui:[],presets:['claude','codex']}],
    '/api/projects':[{slug:'demo',title:'Preview',tasks:2,open:2,by_status:{in_progress:2}}],
    '/api/calls':{active:[],recent:[]}, '/api/fs':{items:[]}, '/api/settings/translation':{enabled:false},
    '/api/handoffs':[], '/api/stats':[], '/api/history':[], '/api/shares':{spaces:[],nodes:[]},
    '/api/tasks/T-0002/chats':{participants:members,linked_chats:[],collaboration:collab},
    '/api/tasks/T-0003/chats':{participants:[],linked_chats:[]}
  };
  sessions.forEach((session,i) => {
    api['/api/nodes/mac/sessions/'+session.id] = {session,state:'idle',messages:messages[i],first:0,total:2};
  });
  const errors = [], cancellations = [];
  page.on('pageerror',e => errors.push(e.message));
  const cancelPath = '/api/tasks/T-0002/exchanges/'+id+'/cancel';
  const relayBase = '/api/tasks/T-0002/exchanges/';
  const attempts = [], previews = [], dismissals = [];
  const retryable = {...x,id:'q000000000002',from:'@codex',to:'@claude',status:'blocked',direction:'reply',
    detail:'The task changed before the reply could be sent.'};
  const uncertain = {...retryable,id:'q000000000003',status:'uncertain',direction:'question',updated:now-300,
    detail:'Check both terminals before continuing.'};
  const gemini = {...uncertain,id:'q000000000004',to:'@gemini'};
  const expired = {...retryable,id:'q000000000005',status:'expired',updated:now-800,detail:'No confirmed delivery within 30 minutes.'};
  const preview = {question:'How should DemoApp handle missing metrics?',
    reply:'Show the story without a score. Keep the source and publication date visible.\n\nThe verification tests already cover this case.',
    can_retry:true,token:'reviewed-once'};
  const recovery = {...preview,return_only:true,token:'return-answer-only'};
  let releaseRetry, releasePreview, rejectReview = false;
  const retryGate = new Promise(resolve => { releaseRetry = resolve; });
  const previewGate = new Promise(resolve => { releasePreview = resolve; });
  let finish;
  const releasing = new Promise(resolve => { finish = resolve; });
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
    if (request.method()==='POST' && key===cancelPath) {
      cancellations.push(request.postDataJSON());
      await releasing;
      x.status = 'cancelled';
      return answer({ok:true});
    }
    if (key.startsWith(relayBase)) {
      const [ident, action] = key.slice(relayBase.length).split('/');
      if (request.method()==='GET') {
        previews.push(ident);
        if (rejectReview) return route.fulfill({status:409,json:{error:'This reply is no longer available.'}});
        if (ident===uncertain.id) return answer({...preview,reason:'Unconfirmed <img src=x>',reply:'<img src=x>'+'x'.repeat(140)});
        if (ident===gemini.id) return answer(recovery);
        if (ident===expired.id) await previewGate;
        return answer(preview);
      }
      if (request.method()==='POST' && ident===retryable.id && action==='retry') {
        attempts.push(request.postDataJSON());
        await retryGate;
        retryable.status = 'queued';
        retryable.detail = 'Waiting for the previous reply to be confirmed.';
        return answer({ok:true,status:'queued'});
      }
      if (request.method()==='POST' && ident===gemini.id && action==='retry') {
        attempts.push(request.postDataJSON());
        gemini.status = 'queued';
        gemini.direction = 'reply';
        gemini.detail = 'Waiting for the previous reply to be confirmed.';
        return answer({ok:true,status:'queued'});
      }
      if (request.method()==='POST' && ident==='dismiss') {
        const {ids} = request.postDataJSON();
        dismissals.push(ids);
        for (const item of collab.exchanges) if (ids.includes(item.id)) item.dismissed = true;
        return answer({ok:true});
      }
    }
    errors.push(request.method()+' '+key);
    return route.fulfill({status:404});
  });
  const poll = () => page.evaluate(() => pollTaskPage());
  const panel = page.locator('#tp-relay'), summary = panel.locator(':scope > summary');
  const pending = panel.getByRole('button',{name:'Cancel relay'});
  const questionRow = page.locator('.tp-exchange').first();
  const switchTo = async i => {
    await page.evaluate(id => { location.hash = 't/'+id; },tasks[i].id);
    await page.locator('#tp-name').getByText(tasks[i].title,{exact:true}).waitFor();
  };
  try {
    await page.goto(origin+'/#t/T-0002',{waitUntil:'domcontentloaded'});
    await questionRow.waitFor();
    assert(await panel.isVisible(), 'show delivery and reservation issues outside collapsed activity');
    assert(await page.locator('#tp-brief').isHidden());
    await page.locator('#tp-activity').click();
    assert.match(await page.locator('#tp-brief').innerText(),/Status saved .*14:54/);
    await page.locator('#tp-brief-toggle').click();
    assert.equal(await page.locator('.tp-summary p').textContent(), 'Saved progress <img src=x>');
    assert.equal(await page.locator('.tp-summary img').count(),0);
    await page.locator('#tp-brief-toggle').click();
    assert.equal(await page.locator('#tp-chat .turn.user').count(),1);
    assert.equal(await page.locator('.tp-exchange').count(),2);
    assert.match(await questionRow.innerText(),/Question · @claude → @codex/);
    assert.match(await page.locator('.tp-exchange').last().innerText(),/Reply · @codex → @claude/);
    assert.doesNotMatch(await page.textContent('#tp-chat'),/AIHub relay|Private suffix|Internal delivery|q000000000001/);
    await questionRow.locator('summary').click();
    assert.equal(await questionRow.locator('strong').textContent(),'metrics');
    assert.match(await summary.innerText(),/1 file conflict · Waiting for reply · 2 files reserved/);
    await summary.click();
    await pending.waitFor();
    assert.equal(await panel.locator('img').count(),0);
    assert.match(await panel.innerText(),/T-0003 requested files reserved by @codex/);
    if (process.env.RELAY_SHOT) await page.screenshot({path:process.env.RELAY_SHOT+(phone?'-phone':'-desktop')+'.png'});
    assert(await page.evaluate(()=>['#tp','#tp-chat','#tp-relay','.tp-relay-list'].every(s=>{
      const el = document.querySelector(s);
      return el.scrollWidth <= el.clientWidth+1;
    })));
    for (const [status,title] of [['sending','Sending question'],['waiting','Waiting for reply'],['delivering','Sending reply'],
      ['confirming','Checking receipt'],['delivered','Reply delivered'],['uncertain','Delivery unconfirmed'],['queued','Reply queued']]) {
      x.status = status;
      x.detail = '<img src=x>';
      collab.conflicts = [];
      collab.claims = [];
      await poll();
      await panel.getByText(title,{exact:false}).last().waitFor();
      assert.equal(await panel.locator('img').count(),0);
      assert.equal(await pending.count(),['waiting','queued'].includes(status)?1:0);
      if (status==='waiting') assert.match(await summary.innerText(),/@claude → @codex · Waiting for reply/);
      if (status==='confirming') assert.match(await summary.innerText(),/@codex → @claude · Checking receipt/);
      if (status==='queued') assert.match(await summary.innerText(),/@codex → @claude · Reply queued/);
      assert(await questionRow.evaluate(el=>el.open));
    }
    // Multiple replies can target one working member. Only a reply still held by
    // the hub can be cancelled. No warning, retry or second submission while checking.
    x.detail = 'Waiting for the previous reply to be confirmed.';
    const submitted = {...x,id:'q000000000006',to:'@gemini',status:'confirming',direction:'reply',
      detail:'Submitted to the CLI. Checking the chat for confirmation.'};
    const second = {...x,id:'q000000000007',to:'@codex-2',direction:'reply'};
    collab.exchanges = [submitted,x,second];
    await poll();
    assert.equal(await summary.innerText(),'Checking 1 receipt · 2 replies queued');
    assert(await panel.evaluate(el=>el.classList.contains('active') && !el.classList.contains('warning')));
    assert.equal(await panel.locator('[data-view], [data-dismiss], [data-dismiss-all]').count(),0);
    const checking = panel.locator('.tp-relay-row').filter({hasText:'Checking receipt'});
    assert.match(await checking.innerText(),/@gemini → @claude/);
    assert.equal(await checking.locator('button').count(),0);
    assert.equal(await panel.getByText(x.detail,{exact:true}).count(),2);
    assert.equal(await pending.count(),2);
    assert.equal(await panel.getByRole('button',{name:'Cancel relay from @codex-2 to @claude'}).getAttribute('data-cancel'),second.id);
    assert(await panel.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    if (process.env.RELAY_SHOT) await page.screenshot({path:process.env.RELAY_SHOT+'-parallel'+(phone?'-phone':'-desktop')+'.png'});
    submitted.status = 'delivered';
    submitted.detail = '';
    second.status = 'delivering';
    second.detail = '';
    await poll();
    assert.equal(await summary.innerText(),'Sending 1 reply · 1 reply queued');
    assert.equal(await pending.count(),1);
    assert.equal(await pending.getAttribute('data-cancel'),x.id);
    assert.deepEqual(cancellations,[]);
    collab.exchanges = [x];
    await poll();
    const post = page.waitForRequest(r=>r.url()===origin+cancelPath);
    await pending.click();
    await post;
    assert(await pending.isDisabled());
    await switchTo(1);
    await page.locator('.chat-empty').waitFor();
    const received = page.waitForResponse(r=>r.url()===origin+cancelPath);
    finish();
    await received;
    assert(await panel.isHidden());
    assert.equal(await page.locator('.tp-exchange').count(),0);
    await switchTo(0);
    assert(await panel.isHidden(), 'closed history stays collapsed when reopening the task');
    await page.locator('#tp-activity').click();
    await panel.waitFor();
    assert.equal(await panel.evaluate(el=>el.open),false);
    await summary.click();
    await panel.getByText('Cancelled',{exact:false}).waitFor();
    assert.equal(await pending.count(),0);
    assert.deepEqual(cancellations,[{}]);
    x.detail = '';
    collab.exchanges = [retryable, uncertain, expired, x];
    const panelRows = panel.locator('.tp-relay-row');
    const rendered = value => panel.getByText(value,{exact:true});
    const dialog = page.getByRole('dialog',{name:'Delivery details'});
    const retry = dialog.getByRole('button',{name:'Retry reply'});
    const takeReply = dialog.getByRole('button',{name:'Return reply'});
    const show = record => panel.locator(`[data-view="${record.id}"]`);
    const dismiss = record => panel.locator(`[data-dismiss="${record.id}"]`);
    const dismissAll = panel.getByRole('button',{name:'Dismiss all'});
    const screenshot = name => {
      if (process.env.RELAY_SHOT) return page.screenshot({path:process.env.RELAY_SHOT+'-'+name+(phone?'-phone':'-desktop')+'.png'});
    };
    await poll();
    await dismissAll.waitFor();
    assert.equal(await summary.innerText(),'3 delivery issues');
    assert.match(await panelRows.filter({hasText:'Reply blocked'}).innerText(),/@claude → @codex/);
    assert.match(await panelRows.filter({hasText:'Delivery unconfirmed'}).innerText(),/@codex → @claude/);
    assert.deepEqual(previews,[]);
    assert.deepEqual(attempts,[]);
    await screenshot('issues');
    await show(uncertain).click();
    await dialog.getByText('Unconfirmed <img src=x>').waitFor();
    assert.equal(await retry.count(),0);
    assert.equal(await takeReply.count(),0);
    assert.equal(await dialog.locator('img').count(),0);
    assert(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    await page.keyboard.press('Escape');
    await show(retryable).click();
    await retry.waitFor();
    assert.match(await dialog.innerText(),/Question from @codex[\s\S]*Reply from @claude/);
    assert.match(await dialog.innerText(),/missing metrics/);
    assert.match(await dialog.innerText(),/verification tests/);
    assert(!(await dialog.innerHTML()).includes(preview.token));
    collab.claims = [{owner:'@codex',paths:['README.md'],expires:now+300}];
    await poll();
    assert(await retry.isVisible());
    assert.deepEqual(previews,[uncertain.id,retryable.id]);
    await screenshot('review');
    const startingRetry = page.waitForRequest(r=>r.url()===origin+relayBase+retryable.id+'/retry');
    await retry.click();
    await startingRetry;
    await dialog.waitFor({state:'hidden'});
    collab.claims = [];
    await poll();
    assert(await show(retryable).isDisabled());
    assert(await dismiss(retryable).isDisabled());
    assert(await dismissAll.isDisabled());
    releaseRetry();
    await panel.getByText('Reply queued',{exact:false}).last().waitFor();
    assert.deepEqual(attempts,[{token:preview.token}]);
    assert.match(await summary.innerText(),/2 delivery issues/);
    retryable.status = 'delivered';
    retryable.detail = '';
    await poll();

    // Explicit server confirmation covers the question only. Never retry an uncertain reply.
    gemini.direction = 'reply';
    collab.exchanges.unshift(gemini);
    await poll();
    await show(gemini).click();
    await dialog.getByText(gemini.detail).waitFor();
    assert.equal(await dialog.locator('footer button').count(),0);
    await page.keyboard.press('Escape');
    gemini.direction = 'question';
    await poll();
    for (const [key, invalid] of [['can_retry',false], ['return_only','true'], ['reply',''], ['token','']]) {
      const previous = recovery[key];
      recovery[key] = invalid;
      await show(gemini).click();
      await dialog.getByText(gemini.detail).waitFor();
      assert.equal(await dialog.locator('footer button').count(),0);
      await page.keyboard.press('Escape');
      recovery[key] = previous;
    }
    await show(gemini).click();
    await takeReply.waitFor();
    assert.equal(await retry.count(),0);
    assert.match(await dialog.innerText(),/@gemini received the question\. Only the reply will go to @codex\. The question won't be sent again\./);
    assert(!(await dialog.innerHTML()).includes(recovery.token));
    assert(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    assert.equal(attempts.length,1);
    await screenshot('gemini-return');
    await takeReply.click();
    await dialog.waitFor({state:'hidden'});
    await panelRows.filter({hasText:'@gemini → @codex'}).getByText('Reply queued',{exact:false}).waitFor();
    assert.deepEqual(attempts,[{token:preview.token},{token:recovery.token}]);
    gemini.status = 'delivered';
    gemini.detail = '';
    await poll();

    // Dismissing changes the warning count, while the review remains available.
    await dismiss(uncertain).click();
    const archive = panel.locator('details');
    await rendered('Dismissed issues (1)').waitFor();
    assert.equal(await summary.innerText(),'1 delivery issue');
    await archive.locator('summary').click();
    await show(uncertain).click();
    await dialog.getByText('Unconfirmed <img src=x>').waitFor();
    await dialog.getByRole('button',{name:'Close'}).click();
    rejectReview = true;
    await show(expired).click();
    await dialog.getByText('This reply is no longer available.').waitFor();
    assert.equal(await retry.count(),0);
    await page.keyboard.press('Escape');
    rejectReview = false;
    const another = {...expired,id:'q000000000008'};
    collab.exchanges.unshift(another);
    await poll();
    assert(await archive.evaluate(el=>el.open));
    await dismissAll.click();
    await rendered('Dismissed issues (3)').waitFor();
    assert.deepEqual(dismissals,[[uncertain.id],[another.id,expired.id]]);
    assert.doesNotMatch(await summary.innerText(),/delivery issue/);
    assert(!(await panel.evaluate(el => el.classList.contains('warning'))));
    assert.equal(await archive.locator('[data-view]').count(),3);
    assert.equal(await archive.locator('[data-dismiss]').count(),0);

    // A changed exchange or task must invalidate an open review, including a delayed response.
    await show(another).click();
    await retry.waitFor();
    another.status = 'delivered';
    await poll();
    await dialog.waitFor({state:'hidden'});
    const opening = page.waitForRequest(r=>r.url()===origin+relayBase+expired.id);
    await show(expired).click();
    await opening;
    await switchTo(1);
    await dialog.waitFor({state:'hidden'});
    const late = page.waitForResponse(r=>r.url()===origin+relayBase+expired.id);
    releasePreview();
    await late;
    assert(await panel.isHidden());
    assert(!((await page.locator('body').innerText()).includes(preview.question)));
    assert.equal(attempts.length,2);
    assert.deepEqual(errors,[]);
    console.log(phone?'390px dark':'1440px light','OK: parallel replies, confirmations, relay history, conflict warnings, cancellation, preview, retry, Gemini answer recovery, dismissal and task isolation');
  } catch (e) {
    console.error({phone,errors,cancellations});
    throw e;
  } finally {
    finish();
    releaseRetry(); releasePreview();
    await context.close();
  }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH||undefined,
    chromiumSandbox:true,headless:true,args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { for (const phone of [false,true]) await run(browser,phone); }
  finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode=1; });
