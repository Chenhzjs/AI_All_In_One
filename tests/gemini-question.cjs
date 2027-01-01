'use strict';
// Offline task page. The browser never talks to a live agent.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://question.invalid';

function question(prompt, hash) {
  const choices = ['(Recommended) 预览样式', '检查 <sample> & 配色', '保存草稿至 ' + 'example-'.repeat(10) + 'file']
    .map(text => ({text, checked:false}));
  const screen = ['? ' + prompt, 'Question', '─'.repeat(40), 'Question 1/1: ' + prompt, '',
    ...choices.map((c, i) => (i ? '  ' : '> ') + (i+1) + '. [ ] ' + c.text), '  4. Write-in...'].join('\n');
  return {screen, screen_hash:hash, question:{prompt, number:1, total:1, choices, write_in:true, cursor:1}};
}

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block', colorScheme:phone ? 'dark' : 'light',
    viewport:phone ? {width:390,height:844} : {width:1280,height:840}});
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  const task = {id:'T-0001', title:'Sample', status:'in_progress', project:'demo', phase:'',
    tags:[], activity:[], checklist:[], acceptance:[]};
  const node = {name:'mac', hostname:'test', os:'macos', workspace:'/test', tmux:true, gui:[], presets:['agy']};
  const session = {id:'tmux:%4', node:node.name, agent:'agy', state:'attention', kind:'tmux', is_agent:true,
    name:'fixture', conversation:'agy:11111111-1111-4111-8111-111111111111'};
  const member = {...session, id:'a'.repeat(32), handle:'@demo', label:'Gemini', session:session.id, readable:true, followups:[]};
  const endpoint = '/api/nodes/mac/sessions/' + session.id;
  const snapshot = {session, state:'attention', messages:[], total:0, first:0, has_more:false,
    ...question('要预览哪些内容？', '012345abcdef')};
  const data = {
    '/api/nodes':[node], '/api/sessions':[session], '/api/tasks':[task], [endpoint]:snapshot,
    '/api/hub':{network:false,desktop_apps:false}, '/api/tasks/T-0001/chats':{participants:[member],linked_chats:[]},
    '/api/projects':[{title:'Demo', slug:'demo', rel:'projects/demo', tasks:1,open:1,by_status:{}}],
    '/api/calls':{active:[],recent:[]}, '/api/fs':{items:[]}, '/api/settings/translation':{enabled:false},
    '/api/handoffs':[], '/api/stats':[], '/api/history':[], '/api/shares':{spaces:[],nodes:[]},
    '/api/setup':{machines:[],nodes:[],spaces:[],connections:[]}
  };
  const sent = [], errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await context.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    if (url.origin !== origin) { errors.push(url.origin); return route.abort(); }
    if (!key.startsWith('/api/')) {
      const file = path.join(root, key === '/' ? 'index.html' : key);
      return file.startsWith(root + path.sep) && fs.existsSync(file) ? route.fulfill({path:file}) : route.fulfill({status:404});
    }
    if (req.method() === 'GET') {
      if (key === '/api/changes') {
        if (url.searchParams.get('since') !== '1') return route.fulfill({json:{rev:1}});
        return;
      }
      if (Object.hasOwn(data, key)) return route.fulfill({json:data[key]});
    }
    if (req.method() === 'POST' && key === endpoint + '/keys') {
      sent.push({task:url.searchParams.get('task_id'), member:url.searchParams.get('participant'), body:req.postDataJSON()});
      return route.fulfill({json:{ok:true}});
    }
    errors.push(req.method() + ' ' + key);
    return route.fulfill({status:404, json:{error:'Unexpected endpoint'}});
  });
  const card = page.locator('#tp-chat .tp-question');
  const boxes = card.locator('input[type=checkbox]');
  const checked = () => boxes.evaluateAll(items => items.map(el => el.checked));
  const submit = card.locator('button[data-question-submit]');
  const redraw = () => page.evaluate(async () => { TP.sig = ''; await pollTaskPage(); });
  try {
    await page.goto(origin + '/#t/T-0001', {waitUntil:'domcontentloaded'});
    await card.waitFor();
    const initial = {...snapshot};
    delete snapshot.question;
    snapshot.file_picker = true;
    snapshot.screen_hash = 'cc1234abcdef';
    snapshot.screen = '[AIHub relay] Return address task:T-0001:demo:' + 'a'.repeat(28) + '.\n' +
      '─────\n> Type to search workspace files...  File    Keep typing to filter files or directories\n↑/↓ Navigate · enter Select';
    await redraw();
    const picker = page.locator('#tp-chat .tp-file-picker');
    await picker.waitFor();
    assert.match(await picker.innerText(), /File search is open/);
    assert.equal(await page.locator('#tp-chat .tp-approval, #tp-chat [data-tp-key]').count(), 0);
    assert(!(await page.locator('#tp-chat').innerText()).includes('Return address'));
    assert.equal(await picker.locator('a[href*="tab=screen"]').count(), 1);
    assert.equal(sent.length, 0);
    for (const prefix of ['', '@']) {
      const result = await page.evaluate(p => {
        const reply = `[AIHub reply q0123456789ab · T-0001 · ${p}review → ${p}demo]\nSee @example\n\n[AIHub relay] hidden`;
        const talk = `[AIHub discussion d0123456789ab-1 · T-0001 · ${p}demo]\nTopic\nMore context`;
        return [tpRelayLabel(reply), tpUserText(reply), tpRelayLabel(talk), tpUserText(talk)];
      }, prefix);
      assert.deepEqual(result, ['Reply · @review → @demo', 'See @example', 'Discussion · Turn 1 · @demo', 'Topic']);
    }
    const merged = await page.evaluate(member => {
      const guidance = '请继续核对第二项。';
      const text = '[AIHub reply q0123456789ab · T-0001 · review → demo]\n原始回复\n\n[AIHub relay] hidden\n' + guidance;
      const msg = {text, role:'user', relay_guidance:guidance};
      const area = document.createElement('div');
      area.innerHTML = renderMessages([{...msg, text:tpMessageBody(msg), taskParticipant:member,
        taskKey:member.id + ':0', taskIndex:0, relayLabel:tpRelayLabel(text)}], 'idle', member, false, null, 0, false);
      const {rows} = conversationFlow({id:'T-0001'}, [member], new Map([[member.id,{messages:[msg]}]]), [], null, []);
      return [area.querySelector('.tp-exchange .md').textContent.trim(), area.querySelector('.turn.user .md').textContent.trim(),
        area.querySelectorAll('[data-work-at]').length, rows.map(x => [x.kind,x.text])];
    }, member);
    assert.deepEqual(merged, ['原始回复', '请继续核对第二项。', 1, [['reply','原始回复'], ['direct','请继续核对第二项。']]]);
    delete snapshot.file_picker;
    Object.assign(snapshot, initial);
    await redraw();
    await card.waitFor();
    assert.equal(await picker.count(), 0);
    assert.deepEqual(await checked(), [false,false,false]);
    await boxes.nth(1).check();
    await redraw();
    assert.deepEqual(await checked(), [false,true,false]);
    Object.assign(snapshot, question('要执行哪些 <actions>？', 'a0b1c2d3e4f5'));
    await redraw();
    assert.deepEqual(await checked(), [false,false,false]);
    assert((await card.innerText()).includes(snapshot.question.prompt));
    assert((await card.innerText()).includes('检查 <sample> & 配色'));
    assert.equal(await card.locator('actions, sample').count(), 0);
    await boxes.nth(2).check();
    await boxes.nth(0).check();
    assert.equal(sent.length, 0);
    assert(await submit.isEnabled());
    assert(await card.evaluate(el => el.scrollWidth <= el.clientWidth + 1 &&
      el.getBoundingClientRect().right <= innerWidth + 1 && document.documentElement.scrollWidth <= innerWidth + 1));
    if (process.env.QUESTION_SHOTS) {
      await page.screenshot({path:path.join(process.env.QUESTION_SHOTS, phone ? 'question-phone.png' : 'question-desktop.png')});
    }
    const response = page.waitForResponse(r => r.url().includes('/keys?'));
    await submit.evaluate(b => { b.click(); b.click(); });
    await response;
    await redraw();
    assert.equal(await card.locator('button[data-question-submit]:enabled').count(), 0);
    assert.deepEqual(sent, [{task:task.id, member:member.id, body:{screen_hash:snapshot.screen_hash, selection:[1,3]}}]);
    Object.assign(snapshot, question('选择要预览的文档', 'a0b1c2d3e4f6'));
    const agentCard = page.locator('#chat .tp-question');
    await page.evaluate(id => { location.hash = sessHash('mac',id) + '?tab=chat'; },session.id);
    await agentCard.waitFor();
    assert((await agentCard.innerText()).includes(snapshot.question.prompt));
    if (!phone) {
      await page.evaluate(([id, member]) => { location.hash = sessHash('mac',id,'T-0001',member); }, [session.id, member.id]);
      await page.waitForFunction(() => !!activeTaskTimeline());
      await agentCard.waitFor();
      Object.assign(snapshot, question('选择要分享的示例', 'a0b1c2d3e4f7'));
      await page.evaluate(() => activeTaskTimeline().history.poll());
      await agentCard.getByText(snapshot.question.prompt).waitFor();
      delete snapshot.question;
      snapshot.file_picker = true;
      snapshot.screen_hash = 'ff1234abcdef';
      await page.evaluate(() => activeTaskTimeline().history.poll());
      await page.locator('#chat .tp-file-picker [data-review-terminal]').click();
      await page.waitForFunction(() => state.tab === 'screen');
    }
    assert.equal(sent.length, 1);
    assert.deepEqual(errors, []);
    console.log('Gemini', phone ? 'mobile' : 'desktop', 'OK: choices, redraw, changed prompt, single submission');
  } finally {
    await context.close();
  }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined, chromiumSandbox:true,
    headless:true, args:['--disable-background-networking','--disable-sync','--no-first-run','--disable-default-apps']});
  try { await run(browser, false); await run(browser, true); }
  finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode=1; });
