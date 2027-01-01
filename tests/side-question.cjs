'use strict';
// All side cards, terminal responses and conversations are synthetic.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://side-question.invalid';

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block', colorScheme:phone ? 'dark' : 'light',
    viewport:phone ? {width:390, height:844} : {width:1440, height:900}});
  const page = await context.newPage(), errors = [], posts = [];
  page.setDefaultTimeout(7200);
  page.on('pageerror', err => errors.push(err.message));
  const tasks = ['校对移动端布局', '核对导航文案'].map((title, i) => ({
    id:'T-000'+(i+3), title, project:'demo', status:'in_progress', context_sharing:'on',
    tags:[], activity:[], checklist:[], acceptance:[]
  }));
  const sessions = ['agy', 'codex', 'claude'].map((agent, i) => ({
    id:'tmux:%'+(i+1), node:'mac', kind:'tmux', name:agent==='agy' ? 'gemini' : agent,
    agent, is_agent:true, state:i ? 'idle' : 'busy', cwd:'/workspace/projects/demo',
    task_ids:[tasks[i===2 ? 1 : 0].id], conversation:agent+':demo-'+i
  }));
  const members = sessions.map((s, i) => ({...s, id:String(i+1).repeat(32), session:s.id,
    handle:'@'+s.name, label:s.name, readable:true, lead:i===0, followups:i ? [] : ['steer','queue']}));
  members[0].role = 'lead';
  Object.assign(members[2],{handle:'@editor-mac', role:'reviewer'});
  const main = ['检查侧栏布局', '检查标题间距', '核对菜单用语'];
  const now = Date.now()-90000;
  const histories = main.map((text, i) => [
    {role:'user', text, ts:new Date(now+1000*i).toISOString()},
    {role:'assistant', text:i===0 ? '正在核对窄屏下的间距。' : '已检查。', ts:new Date(now+1000*i+500).toISOString()}
  ]);
  const api = {
    '/api/hub':{network:false, desktop_apps:false, side_questions:true},
    '/api/tasks':tasks, '/api/sessions':sessions,
    '/api/nodes':[{name:'mac', hostname:'example', workspace:'/workspace', tmux:true, gui:[],
      presets:sessions.map(s=>s.agent), side_questions:true}],
    '/api/projects':[{slug:'demo', title:'Demo', tasks:2, open:2, by_status:{in_progress:2}}],
    '/api/handoffs':[], '/api/history':[], '/api/stats':[], '/api/shares':{spaces:[],nodes:[]},
    '/api/calls':{active:[], recent:[]}, '/api/settings/translation':{enabled:false}, '/api/fs':{items:[]}
  };
  for (const t of tasks) api['/api/tasks/'+t.id+'/chats'] = {
    participants:members.filter(m=>m.task_ids.includes(t.id)), linked_chats:[],
    collaboration:{exchanges:[], claims:[], conflicts:[]}
  };
  const cards = sessions.map(s=>({agent:s.agent, binding:s.conversation, screen:'Main screen',
    active:false, ready:true, reason:'', answer:'', controls:[], tab_action:''}));
  const question = '手机上还应该验证什么？', answer = '建议检查小屏下的换行、横向滚动和键盘弹出后的输入框位置。';
  const folded = {tab_action:'expand', screen:'Brief answer · Tab to expand', answer:'简短回答'};
  const expanded = {tab_action:'collapse', screen:'Full answer · Tab to collapse', answer:'完整回答，含展开后的新内容。'};
  const raw = 'Side chat <img src=x onerror="window.hacked=1"> — native output';
  const stale = 'Delayed answer from another task';
  const rejected = 'The side answer changed before forwarding.';
  let delivery = 'queued';
  const receiptId = 'a'.repeat(32);
  let receiptReads=0, releaseReceipt;
  const recorded = new Promise(resolve=>{releaseReceipt=resolve;});
  let delayed, unblock;
  const received = new Promise(resolve=>{delayed=resolve;});
  const gate = new Promise(resolve=>{unblock=resolve;});
  const endpoint = i => '/api/nodes/mac/sessions/'+sessions[i].id;
  await context.route('**/*', async route => {
    const req=route.request(), u=new URL(req.url()), key=decodeURIComponent(u.pathname), method=req.method();
    if (u.origin===origin) {
      const i=sessions.findIndex((_,j)=>key===endpoint(j)+'/side-question');
      if (i!==-1) {
        if (u.searchParams.get('task_id')!==sessions[i].task_ids[0] || u.searchParams.get('participant')!==members[i].id)
          errors.push('Missing or stale side question scope '+u.search);
        const card=cards[i];
        if (method==='GET') {
          if (u.searchParams.has('receipt')) {
            if (i===0 && delivery==='queued' && u.searchParams.get('receipt')==='b'.repeat(32))
              return route.fulfill({json:{delivery:'recorded'}});
            if (i!==0 || delivery!=='unknown' || u.searchParams.get('receipt')!==receiptId)
              errors.push('Unexpected delivery receipt lookup');
            if (++receiptReads===1) return route.fulfill({json:{delivery:'pending'}});
            await recorded;
            return route.fulfill({json:{delivery:'recorded'}});
          }
          if (card.answer===stale) {
            delayed();
            await gate;
          }
          return route.fulfill({json:card});
        }
        if (method==='POST') {
          const body=req.postDataJSON();
          posts.push({i,...body});
          if (body.binding!==card.binding) errors.push('Wrong conversation binding');
          if ('transfer' in body) {
            if (!card.transfer || body.transfer!==card.transfer) errors.push('Wrong transfer preview');
            if (i===1) return route.fulfill({json:{ok:false,error:rejected}});
            members[i].state=sessions[i].state;
            Object.assign(card,{active:false,ready:true,answer:'',controls:[],screen:'Main screen',transfer:''});
            if (delivery==='unknown')
              return route.fulfill({json:{ok:false,delivery,receipt:receiptId,error:'Delivery unconfirmed'}});
            if (delivery==='queued')
              return route.fulfill({json:{ok:true,main:true,delivery,followup:'steer',receipt:'b'.repeat(32)}});
            return route.fulfill({json:{ok:true,main:true,followup:delivery==='delivered' ? '' : 'steer',delivery}});
          }
          if ('key' in body) {
            if (i===0 && body.key==='Tab' && card.tab_action) {
              if (body.screen!==card.screen) errors.push('Tab does not match the visible Gemini card');
              Object.assign(card,card.tab_action==='expand' ? expanded : folded);
              return route.fulfill({json:{ok:true,submitted:true}});
            }
            if (body.key!=='Escape' || body.screen!==card.screen) errors.push('Unexpected terminal key');
            members[i].state=sessions[i].state;
            Object.assign(card,{active:false, ready:true, answer:'', controls:[], screen:'Main screen',transfer:''});
          } else {
            const result = i===0 ? answer : i===1 ? stale : '';
            if (!i) members[i].state = 'starting'; // transient redraw must not unmount the side question
            Object.assign(card,{active:true, ready:false, question:body.question, answer:result, screen:result||raw,
              controls:i===1 ? ['C-c'] : ['Tab','Escape'], transfer:result ? 'preview-'+i+'-'+posts.length : ''});
          }
          return route.fulfill({json:{ok:true, submitted:true}});
        }
      }
      if (method==='GET') {
        if (key==='/api/changes') {
          if (u.searchParams.get('since')==='1') return;
          return route.fulfill({json:{rev:1}});
        }
        if (Object.hasOwn(api,key)) return route.fulfill({json:api[key]});
        const j=sessions.findIndex((_,index)=>key===endpoint(index));
        if (j!==-1) {
          const first=Number(u.searchParams.get('since')||0), session=sessions[j];
          return route.fulfill({json:{session, state:session.state, messages:histories[j].slice(first),
            first, total:histories[j].length, has_more:false, screen:'Main screen', screen_hash:'fixture'}});
        }
        const file=path.join(root,key==='/' ? 'index.html' : key);
        if (file.startsWith(root+path.sep) && fs.existsSync(file) && fs.statSync(file).isFile())
          return route.fulfill({path:file});
      }
    }
    // In particular, no ordinary /send, /keys, or agent-dispatch endpoint.
    errors.push(method+' '+key);
    return route.abort();
  });

  const taskPanel=page.locator('#tp-btw'), sessionPanel=page.locator('#s-btw');
  const chat=page.locator('#tp-chat'), draft=page.locator('#tp-input');
  const forward=taskPanel.locator('[data-btw-forward]'), review=taskPanel.locator('textarea[data-btw-review]');
  const confirm=taskPanel.locator('[data-btw-confirm]');
  const open = async prefix => {
    const panel=page.locator('#'+prefix+'-btw');
    if (!await panel.isVisible()) await page.locator('#'+prefix+'-btw-toggle').click();
    await panel.waitFor();
    assert(await panel.evaluate(el=>el.getBoundingClientRect().right<=innerWidth+1
      && el.getBoundingClientRect().left>=-1 && document.documentElement.scrollWidth<=innerWidth+1));
    return panel;
  };
  const close = async panel => {
    await panel.locator('[data-btw-close]').click();
    await panel.waitFor({state:'hidden'});
  };
  const ask = async (panel, text) => {
    await panel.locator('[data-btw-input]').fill(text);
    await panel.locator('[data-btw-send]').click();
  };
  const shortcut = phone ? 'Control+Enter' : 'Meta+Enter';
  const multiline = async (input, button, first, second) => {
    const before=posts.length;
    await input.fill(first);
    await taskPanel.locator(button+':enabled').waitFor();
    await input.press('End');
    // Selecting a candidate (including WebKit's 229) and key auto-repeat must never submit.
    for (const extra of [{isComposing:true},{keyCode:229},{repeat:true}])
      await input.dispatchEvent('keydown',{key:'Enter',metaKey:!phone,ctrlKey:phone,...extra});
    await input.press('Enter');
    await page.keyboard.insertText(second);
    assert.equal(await input.inputValue(),first+'\n'+second);
    assert.equal(posts.length,before);
    await input.press(shortcut);
  };
  try {
    await page.goto(origin+'/#t/'+tasks[0].id,{waitUntil:'domcontentloaded'});
    await chat.getByText(main[0],{exact:true}).first().waitFor();
    const original='下一个修改先检查布局。';
    await draft.fill(original);
    await open('tp');
    assert.equal(await taskPanel.locator('.btw-head .muted').textContent(),'@gemini · lead');
    assert.match(await taskPanel.locator('.btw-intro').textContent(),/@gemini · lead/);
    if (!phone) {
      const left=await chat.boundingBox(), right=await taskPanel.boundingBox();
      assert(left.x+left.width<=right.x+1,'Chat should remain next to the side question');
    }
    const field=taskPanel.locator('[data-btw-input]');
    await multiline(field,'[data-btw-send]','手机上','还应该验证什么？');
    const singleLine='手机上 还应该验证什么？';
    await taskPanel.locator('[data-btw-answer]').filter({hasText:answer}).waitFor();
    await taskPanel.locator('[data-btw-question]').filter({hasText:singleLine}).waitFor();
    assert.deepEqual(posts,[{i:0, binding:cards[0].binding, question:singleLine}]);
    assert.equal(await draft.inputValue(),original);
    assert(!(await chat.innerText()).includes(singleLine));
    assert(!(await chat.innerText()).includes(answer));
    if (process.env.FLOW_SHOTS)
      await page.screenshot({path:path.join(process.env.FLOW_SHOTS,phone ? 'side-question-mobile.png' : 'side-question.png')});
    // Opening or cancelling a preview must leave both the card and the main draft intact.
    await forward.click();
    assert.match(await taskPanel.locator('.btw-transfer strong').textContent(),/@gemini · lead/);
    const preview=await review.inputValue();
    assert(preview.includes(singleLine) && preview.includes(answer) && !preview.includes(original));
    assert(await confirm.evaluate(el=>el.getBoundingClientRect().right<=innerWidth+1 &&
      el.getBoundingClientRect().bottom<=innerHeight+1 && document.documentElement.scrollWidth<=innerWidth+1));
    if (process.env.FLOW_SHOTS)
      await page.screenshot({path:path.join(process.env.FLOW_SHOTS,phone ? 'side-forward-mobile.png' : 'side-forward.png')});
    await review.fill('只是一份预览');
    cards[0].transfer='updated-preview'; // a poll sees a different CLI card
    await taskPanel.locator('[data-btw-review-status]').filter({hasText:'The side answer changed'}).waitFor();
    assert(await confirm.isDisabled());
    await review.press(shortcut);
    assert.equal(await review.inputValue(),'只是一份预览');
    await taskPanel.locator('[data-btw-cancel]').click();
    await review.waitFor({state:'hidden'});
    assert.equal(posts.length,1);
    assert.equal(await draft.inputValue(),original);
    await taskPanel.locator('[data-btw-key="Escape"]').click();
    if (await taskPanel.isVisible()) await close(taskPanel);
    assert.deepEqual(posts.slice(1),[{i:0,binding:cards[0].binding,screen:answer,key:'Escape'}]);
    assert.equal(await draft.inputValue(),original);

    // A slash command targets only the named member, even with another member designated as lead.
    await draft.fill('@codex，/side 这处间距是多少？');
    await page.locator('#tp-send').click();
    await taskPanel.waitFor();
    await Promise.race([received,page.waitForTimeout(6000).then(()=>{throw Error('No follow-up read for Codex');})]);
    assert.equal(await taskPanel.locator('.btw-head .muted').textContent(),'@codex');
    assert.deepEqual(posts[2],{i:1,binding:cards[1].binding,question:'这处间距是多少？'});
    await page.goto(origin+'/#s/mac/'+encodeURIComponent(sessions[2].id)+'?task='+tasks[1].id+'&participant='+members[2].id,
      {waitUntil:'domcontentloaded'});
    await page.locator('#chat').getByText(main[2],{exact:true}).first().waitFor();
    await open('s');
    assert.equal(await sessionPanel.locator('.btw-head .muted').textContent(),'@editor-mac · reviewer');
    unblock();
    await ask(sessionPanel,'检查了哪些菜单？');
    await sessionPanel.locator('[data-btw-key="Escape"]').waitFor();
    assert.equal(await sessionPanel.locator('[data-btw-native],img').count(),0);
    assert(!(await sessionPanel.textContent()).includes('native output'));
    assert(!(await sessionPanel.innerHTML()).includes('window.hacked'));
    assert(!await sessionPanel.locator('[data-btw-forward]:enabled').isVisible(),
      'An unparsed terminal screen cannot be forwarded as an answer');
    assert(!(await sessionPanel.textContent()).includes(stale));
    assert(!(await sessionPanel.textContent()).includes(answer));
    await close(sessionPanel);
    assert.deepEqual(posts.slice(3),[{i:2,binding:cards[2].binding,question:'检查了哪些菜单？'}]);
    await page.goto(origin+'/#t/'+tasks[0].id,{waitUntil:'domcontentloaded'});
    await chat.getByText(main[0],{exact:true}).first().waitFor();
    await draft.fill('@all /btw 这条旁问不能广播');
    await draft.press('Control+Enter');
    await page.locator('#tp-to').filter({hasText:'@all'}).waitFor();
    assert.equal(posts.length,4);
    await draft.fill('@codex /btw 可以追问吗？');
    const branch='Side 1/1 from main';
    Object.assign(cards[1],{active:true, branch, ready:true, question:'Earlier',answer:'Yes',controls:['C-c']});
    await page.locator('#tp-send').click();
    await taskPanel.locator('[data-btw-answer]').filter({hasText:stale}).waitFor();
    assert.deepEqual(posts[4],{i:1,binding:cards[1].binding,question:'可以追问吗？',branch});
    // The server rejected this exact card. Keep the edited text for recovery
    // and never route a failed forward through the ordinary chat composer.
    await forward.click();
    const edit='只发给当前 Codex 的修改。';
    await review.fill(edit);
    await confirm.click();
    await taskPanel.locator('[data-btw-review-status]').filter({hasText:rejected}).waitFor();
    assert.equal(await review.inputValue(),edit);
    assert(await confirm.isDisabled());
    assert.deepEqual(posts[5],{i:1,binding:cards[1].binding,transfer:cards[1].transfer,text:edit});
    await taskPanel.locator('[data-btw-cancel]').click();
    await close(taskPanel);
    await draft.fill('@gemini /btw 第二次旁问');
    await page.locator('#tp-send').click();
    await taskPanel.locator('[data-btw-answer]').filter({hasText:answer}).waitFor();
    assert.deepEqual(posts[6],{i:0,binding:cards[0].binding,question:'第二次旁问'});
    await close(taskPanel);
    await draft.fill('@gemini '+original);
    await open('tp');
    await forward.click();
    assert((await review.inputValue()).includes('第二次旁问'));
    assert(!(await review.inputValue()).includes(edit));
    await review.fill('  ');
    assert(await confirm.isDisabled());
    await review.fill('字'.repeat(4001));
    assert(await confirm.isDisabled());
    const text='请参考旁问建议。\n仅检查移动端换行。', transfer=cards[0].transfer;
    await multiline(review,'[data-btw-confirm]',...text.split('\n'));
    await taskPanel.waitFor({state:'hidden'});
    assert.deepEqual(posts.slice(7),[{i:0,binding:cards[0].binding,transfer,text}]);
    assert.equal(await draft.inputValue(),'@gemini '+original);
    const receipt = (message, icon) => page.locator('#toasts .toast').filter({hasText:message})
      .locator(`i[data-i="${icon}"]`).waitFor();
    await receipt('Gemini queued this message for the next turn.', 'clock');
    await receipt('Recorded in Gemini’s main chat.', 'check');
    assert.equal(await page.locator('#toasts .toast').filter({hasText:'Gemini queued'}).count(),0);
    assert.equal(posts.length,8);

    // Only a matching native chat entry deserves a check mark. A response
    // without a receipt must leave the reviewed text available for recovery.
    for (const [next, message, icon] of [
      ['accepted', 'Gemini cleared the input. Chat entry not yet confirmed.', 'clock'],
      ['recorded', 'Recorded in Gemini. Guidance may take effect after this step.', 'check'],
      ['delivered', 'Recorded in Gemini’s main chat.', 'check'],
      ['unknown', 'Recorded in Gemini', 'check'],
      [undefined, 'Delivery unconfirmed']
    ]) {
      delivery = next;
      members[0].state = sessions[0].state = next==='delivered' ? 'idle' : 'busy';
      await open('tp');
      await ask(taskPanel,question);
      await forward.click();
      const current=cards[0].transfer, before=posts.length;
      await review.fill(text);
      // A previous transfer may still have an identical confirmation on screen.
      if (next==='unknown' || next==='delivered')
        await page.locator('#toasts .toast').filter({hasText:message}).first().waitFor({state:'hidden'});
      const pending=next==='unknown' && page.waitForResponse(r=>r.request().method()==='GET'
        && new URL(r.url()).searchParams.get('receipt')===receiptId);
      await confirm.evaluate(button=>{button.click(); button.click();});
      if (pending) {
        assert.deepEqual(await (await pending).json(),{delivery:'pending'});
        assert(await review.isVisible());
        assert.equal(await review.inputValue(),text);
        assert(await confirm.isDisabled());
        await confirm.evaluate(button=>button.click());
        releaseReceipt();
      }
      if (icon) {
        await taskPanel.waitFor({state:'hidden'});
        await receipt(message,icon);
      } else {
        await taskPanel.locator('[data-btw-review-status]').filter({hasText:message}).waitFor();
        assert.equal(await review.inputValue(),text);
        assert(await confirm.isDisabled());
        await confirm.evaluate(button=>button.click());
      }
      assert.deepEqual(posts.slice(before),[{i:0,binding:cards[0].binding,transfer:current,text}]);
      assert.equal(await draft.inputValue(),'@gemini '+original);
    }
    assert.equal(receiptReads,2);

    // Reopen an existing Gemini question. Auto-expand once, respect a manual
    // collapse across polling and allow the user to expand again explicitly.
    await taskPanel.locator('[data-btw-cancel]').click();
    await close(taskPanel);
    const beforeTabs=posts.length;
    Object.assign(cards[0],folded,{active:true,ready:false,question:'展开这条已有的旁问？',
      transfer:'existing-preview',controls:['Tab','Escape']});
    await open('tp');
    const tab=taskPanel.locator('[data-btw-key="Tab"]');
    const sideAnswer=taskPanel.locator('[data-btw-answer]');
    const tabPost=screen=>({i:0,binding:cards[0].binding,key:'Tab',screen});
    await sideAnswer.filter({hasText:expanded.answer}).waitFor();
    await tab.filter({hasText:/^Collapse$/}).waitFor();
    assert.deepEqual(posts.slice(beforeTabs),[tabPost(folded.screen)]);
    await tab.click();
    await tab.filter({hasText:/^Expand$/}).waitFor();
    await page.waitForResponse(r=>r.request().method()==='GET'
      && decodeURIComponent(new URL(r.url()).pathname)===endpoint(0)+'/side-question');
    assert.equal(await tab.innerText(),'Expand');
    assert.deepEqual(posts.slice(beforeTabs),[tabPost(folded.screen),tabPost(expanded.screen)]);
    await tab.click();
    await sideAnswer.filter({hasText:expanded.answer}).waitFor();
    assert.deepEqual(posts.slice(beforeTabs),[tabPost(folded.screen),tabPost(expanded.screen),tabPost(folded.screen)]);
    assert.equal(await draft.inputValue(),'@gemini '+original);
    assert.deepEqual(errors,[]);
    console.log((phone ? 'mobile' : 'desktop')+' OK: native side questions, draft, scope, controls, delayed reads and forwarding');
  } finally {
    releaseReceipt();
    unblock();
    if (errors.length) console.error(errors);
    await context.close();
  }
}

(async()=>{
  const browser=await chromium.launch({executablePath:process.env.CHROME_PATH||undefined,
    chromiumSandbox:true, headless:true, args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { await run(browser,false); await run(browser,true); }
  finally { await browser.close(); }
})().catch(err=>{console.error(err); process.exitCode=1;});
