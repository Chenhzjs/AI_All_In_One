'use strict';
// Fixture-only. Every browser request is intercepted before it reaches the network.
const {chromium} = require('playwright');
const path = require('node:path');
const fs = require('node:fs');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://aihub-steer-test.invalid';
const image = {name:'example.png',mimeType:'image/png',buffer:Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=','base64')};
const report = {name:'每日 报告.pdf',mimeType:'application/pdf',buffer:Buffer.from('%PDF-1.4\n%%EOF')};
const archive = {name:'source.zip',mimeType:'application/zip',buffer:Buffer.from([80,75,5,6,...Array(18).fill(0)])};
const source = {name:'input.py',mimeType:'text/x-python',buffer:Buffer.from('print(42)')};
const note = {name:'notes.md',mimeType:'text/markdown',buffer:Buffer.from('# sample')};
const bytesFor = name => [report,archive,source,note].find(file => file.name === name)?.buffer || image.buffer;
// The browser only sees synthetic picker responses. Never invoke the host file chooser.
const originals = [report,image].map((file,i) => ({
  id:'local-' + String(i+1).repeat(32), name:file.name, size:file.buffer.length,
  path:'/Users/fixture/资料 & "预览"/' + file.name
}));
const modified = 1712345678000;
const responsesFor = (agent) => {
  const models = {codex: 'gpt-0.1-example', agy: 'gemini-0-sample-high', claude: 'sonnet'};
  const options = Object.fromEntries(Object.entries(models).map(([key, model]) =>
    [key, {agent:key, models:[model], efforts:key === 'codex' ? ['medium', 'high'] : []}]));
  const node = {name:'mac', hostname:'fixture', os:'macos', workspace:'/test', tmux:true, gui:[],
    presets:Object.keys(options), agent_options:options};
  const task = {id:'T-0001', project:'sample', title:'Simulated follow-up', status:'in_progress', phase:'',
    tags:[], activity:[], checklist:[], acceptance:[]};
  const session = {id:'tmux:%1', node:'mac', agent, kind:'tmux', is_agent:true, name:'test', cwd:'/test/projects/sample',
    model:models[agent], state:'busy'};
  const label = {codex:'GPT', agy:'Gemini', claude:'Claude'}[agent];
  const member = {...session, id:'a', session:session.id, handle:label, label, preset:agent, readable:true,
    followups:agent === 'claude' ? ['steer'] : ['steer','queue']};
  const api = {
    '/api/nodes':[node], '/api/sessions':[session], '/api/tasks':[task],
    '/api/hub':{network:false,desktop_apps:false}, '/api/tasks/T-0001/chats':{participants:[member],linked_chats:[]},
    '/api/projects':[{title:'Sample', slug:'sample', rel:'projects/sample', tasks:1,open:1,by_status:{}}],
    '/api/calls':{active:[],recent:[]}, '/api/fs':{items:[]}, '/api/settings/translation':{enabled:false},
    '/api/handoffs':[], '/api/stats':[], '/api/history':[], '/api/shares':{spaces:[],nodes:[]},
    '/api/setup':{machines:[],nodes:[],spaces:[],connections:[]}
  };
  return {task, session, member, api};
};

async function run(browser, agent, phone, isolated = false) {
  const label = (isolated ? 'isolated ' : '') + agent + ' ' + (phone ? '390px dark' : '1440px light');
  const context = await browser.newContext({
    viewport:phone ? {width:390,height:844} : {width:1440,height:900},
    serviceWorkers:'block', colorScheme:phone ? 'dark' : 'light'
  });
  const {task, session, member, api} = responsesFor(agent);
  if (isolated) session.isolation_id = member.isolation_id = 'a'.repeat(32);
  const node = api['/api/nodes'][0], uploads = new Map();
  const modes = member.followups;
  const picks = [], matches = [];
  let pickMode = 'ok', browserChoosers = 0;
  const binding = agent + ':11111111-2222-4333-8444-555555555555';
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  const unexpected = [], errors = [], sent = [];
  const sessionPath = '/api/nodes/mac/sessions/' + session.id;
  let reply = 'ok', release;
  page.on('pageerror', error => errors.push(error.message));
  page.on('filechooser', () => browserChoosers++);
  await context.route('**/*', async route => {
    const request = route.request(), url = new URL(request.url());
    const key = decodeURIComponent(url.pathname);
    const answer = json => route.fulfill({json});
    if (url.origin !== origin) {
      unexpected.push(url.origin);
      return route.abort();
    }
    if (!key.startsWith('/api/')) {
      const file = path.join(root, key === '/' ? 'index.html' : key);
      if (!file.startsWith(root + '/') || !fs.existsSync(file)) return route.fulfill({status:404});
      return route.fulfill({path:file});
    }
    if (request.method() === 'GET') {
      if (key === '/api/changes') {
        if (Number(url.searchParams.get('since')) !== 1) return answer({rev:1});
        return; // Hold the long poll until context teardown.
      }
      if (key === sessionPath) return answer({session, state:session.state, messages:[], total:0, first:0,
        followups:member.followups, followup_chat:member.followups.length ? binding : '',
        has_more:false, screen:session.state === 'attention' ? 'Press enter to confirm' : ''});
      if (Object.hasOwn(api, key)) return answer(api[key]);
    }
    if (request.method() === 'POST' && key === '/api/local-files/pick') {
      picks.push(request.postDataJSON());
      const mode = pickMode;
      pickMode = 'ok';
      if (mode === 'fail') return route.fulfill({status:409, json:{error:'Picker unavailable.'}});
      // A pending picker must never attach to the recipient chosen after opening it.
      if (mode === 'switch') await page.evaluate(() => setTarget('all'));
      return answer({files:mode === 'cancel' ? [] : originals});
    }
    if (request.method() === 'POST' && key === '/api/local-files/match') {
      const data = request.postDataJSON();
      matches.push(data);
      const files = data.files.map(f => originals.find(o => o.path === f.path && o.name === f.name
        && o.size === f.size && f.lastModified === modified) || null);
      return answer({files});
    }
    if (request.method() === 'POST' && key === '/api/chat-uploads') {
      const row = {...request.postDataJSON(),offset:0,complete:false};
      uploads.set(row.id,row);
      return answer(row);
    }
    if (request.method() === 'PATCH' && key.startsWith('/api/chat-uploads/')) {
      const row = uploads.get(key.split('/').pop());
      assert.equal(Number(url.searchParams.get('offset')), row.offset);
      assert.deepEqual(request.postDataBuffer(), bytesFor(row.name));
      row.offset = row.size;
      row.complete = true;
      return answer(row);
    }
    if (request.method() === 'POST' && key === sessionPath + '/send') {
      const body = request.postDataJSON();
      sent.push({task:url.searchParams.get('task_id'), member:url.searchParams.get('participant'), body});
      const mode = reply;
      reply = 'ok';
      if (mode === 'fail') return route.fulfill({status:409, json:{error:'Please check the terminal first.'}});
      if (mode === 'hold') await new Promise(resolve => { release = resolve; });
      return answer({ok:true, followup:body.followup, delivery:mode});
    }
    unexpected.push(request.method() + ' ' + key);
    return route.fulfill({status:404, json:{error:'Unexpected fixture endpoint'}});
  });
  const picker = page.locator('#tp-followup'), input = page.locator('#tp-input'), button = page.locator('#tp-send');
  const checkClaude = async select => {
    assert.equal(await select.inputValue(), 'steer');
    assert(await select.isDisabled(), 'the only available mode must not be switchable');
    const choices = await select.locator('option').evaluateAll(opts => opts.filter(o => !o.hidden).map(o => o.text));
    assert.deepEqual(choices, ['Queue guidance']);
    assert(await select.locator('option[value="queue"]').evaluateAll(opts => opts.every(o => o.hidden && o.disabled)));
  };
  const sync = async (state, followups, phase = '') => {
    member.state = session.state = state;
    member.followups = followups;
    task.phase = phase;
    await page.evaluate(async () => { await refresh(); await pollTaskPage(); });
  };
  const checkWidth = async () => {
    const overflow = await page.evaluate(() => {
      const widths = [document.documentElement.scrollWidth - innerWidth];
      for (const el of document.querySelectorAll('#tp-form,#tp-form .c-row,#tp-send,#tp-followup,#s-followup,#send')) {
        if (!el.getClientRects().length) continue;
        const rect = el.getBoundingClientRect();
        widths.push(-rect.left, rect.right - innerWidth);
        if (el.matches('#tp-form,.c-row')) widths.push(el.scrollWidth - el.clientWidth);
      }
      return Math.max(...widths);
    });
    assert(overflow <= 1, 'composer overflow ' + overflow + 'px');
  };
  const checkPost = (index, text, followup) => {
    assert.equal(sent.length, index + 1, 'one send request');
    const row = sent[index];
    assert.equal(row.task, task.id);
    assert.equal(row.member, member.id);
    assert.equal(row.body.text, text);
    if (followup) assert.equal(row.body.followup, followup);
    else assert(!Object.hasOwn(row.body, 'followup'), 'idle send must omit followup');
  };
  const settle = async () => page.waitForFunction(() => !TP.sending);
  const insert = (selector, event, name = 'sample.png', type = image.mimeType, size = 0, hint = {}) =>
    page.locator(selector).evaluate((el, {event,name,type,bytes,size,hint,modified}) => {
      const data = new DataTransfer();
      const file = new File([new Uint8Array(size || bytes)], name, {type,lastModified:modified});
      if (hint.path) Object.defineProperty(file, 'path', {value:hint.path});
      if (hint.uri) data.setData('text/uri-list', hint.uri);
      data.items.add(file);
      el.dispatchEvent(event === 'paste' ? new ClipboardEvent(event, {clipboardData:data,bubbles:true,cancelable:true})
        : new DragEvent(event, {dataTransfer:data,bubbles:true,cancelable:true}));
    }, {event,name,type,bytes:[...bytesFor(name)],size,hint,modified});
  const choose = async (selector, files = [image], modifiers = []) => {
    const [chooser] = await Promise.all([page.waitForEvent('filechooser'),page.click(selector,{modifiers})]);
    const accept = await chooser.element().getAttribute('accept');
    if (isolated || !node.file_followups) assert.match(accept, /image\/png,image\/jpeg,image\/webp,image\/gif/);
    else assert.equal(accept, '', 'ordinary file guidance must not filter the native picker');
    await chooser.setFiles(files);
  };
  const pick = async (selector, mode='ok') => {
    const before = browserChoosers;
    pickMode = mode;
    const [response] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname === '/api/local-files/pick'), page.click(selector)
    ]);
    await response.finished();
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.deepEqual(picks.at(-1), {session:session.id});
    assert.equal(browserChoosers,before,'a native picker never triggers a second device chooser');
  };
  const checkOriginals = async selector => {
    const chips = page.locator(selector + ' .chip.local-original');
    await chips.nth(1).waitFor();
    assert.deepEqual(await chips.evaluateAll(rows => rows.map(row => row.title)),originals.map(o => o.path));
    for (const text of await chips.allTextContents()) assert.match(text,/Original/);
    await checkWidth();
  };
  const send = async (text, followup, mode='ok') => {
    const count = sent.length;
    await input.fill(text);
    assert(await button.isEnabled(), 'send should be enabled');
    reply = mode;
    const pending = page.waitForResponse(resp => decodeURIComponent(new URL(resp.url()).pathname) === sessionPath + '/send');
    const [response] = await Promise.all([pending, button.click()]);
    assert.equal(response.status(), mode === 'fail' ? 409 : 200);
    await settle();
    checkPost(count, text, followup);
    assert.equal(await input.inputValue(), mode === 'fail' ? text : '');
  };
  try {
    await page.goto(origin + '/#t/T-0001', {waitUntil:'domcontentloaded'});
    await page.waitForSelector('.tp-member summary');
    assert.equal(await page.locator('.toast.bad').count(), 0, 'no fixture or app errors at startup');
    await picker.waitFor({state:'visible'});
    assert.equal(await picker.inputValue(), 'steer');
    if (agent === 'claude') await checkClaude(picker);
    else assert.deepEqual(await picker.locator('option').evaluateAll(opts => opts.map(o => o.value)), modes);
    await checkWidth();
    await send('先看现有实现，再继续', 'steer');
    if (agent === 'agy') {
      for (const [delivery, feedback] of [['recorded',/Recorded in Gemini.*after this step/],
             ['accepted',/Gemini cleared the input/], ['queued',/Gemini queued this message for the next turn/]]) {
        await send('补充一条要求', 'steer', delivery);
        assert.match(await page.locator('.toast').last().textContent(), feedback);
      }
      await picker.selectOption('queue');
      await input.fill('保留我的队列选择');
      const count = sent.length, notice = page.locator('#tp-followup-note');
      await sync('busy', []);
      assert(await button.isDisabled());
      assert.match(await notice.innerText(), /temporarily unavailable/);
      await sync('busy', ['steer']);
      assert(await button.isDisabled());
      assert.match(await notice.innerText(), /Queue unavailable/);
      await sync('busy', modes);
      assert.equal(await picker.inputValue(),'queue');
      assert(await notice.isHidden());
      await sync('idle', []);
      assert(await button.isDisabled());
      assert.match(await notice.innerText(), /now idle/);
      await input.press('Control+Enter');
      assert.equal(sent.length, count);
      await checkWidth();
      await notice.getByRole('button').click();
      assert(await notice.isHidden());
      assert(await button.isEnabled());
      await button.click();
      await settle();
      checkPost(count, '保留我的队列选择');
      await sync('busy', modes);
    }
    if (modes.includes('queue')) {
      await picker.selectOption('queue');
      await page.evaluate(() => pollTaskPage());
      assert.equal(await picker.inputValue(), 'queue', 'polling should preserve the selected mode');
      await send('当前任务结束后再总结', 'queue');
    } else {
      await input.fill('/clear');
      assert(await button.isDisabled(), 'Claude guidance must reject commands');
      await page.evaluate(() => pollTaskPage());
      await checkClaude(picker);
      assert.match(await button.getAttribute('aria-label'), /Queue guidance/);
    }
    await input.fill('');
    assert(await page.isHidden('#tp-attach'), 'no images without capability');
    await insert('#tp-input','paste');
    assert.equal(await page.locator('#tp-chips .chip').count(),0);
    node.image_followups = true;
    await sync('busy', modes);
    assert(await page.isVisible('#tp-attach'));
    assert.equal(await page.isVisible('#tp-image-note'), isolated);
    if (isolated) {
      assert.match(await page.textContent('#tp-image-note'), /original image.*private read_file.*filename.*shared inbox/i);
      await insert('#tp', 'drop', 'large.png','image/png',4*1024*1024+1);
    }
    await insert('#tp', 'drop', 'report.txt','text/plain');
    assert.equal(await page.locator('#tp-chips .chip').count(),0);
    await insert('#tp-input','paste','image.png');
    await page.waitForFunction(() => TP.files.length === 1 && TP.files[0].complete);
    assert(await button.isEnabled(), 'images alone are valid guidance');
    await checkWidth();
    const selected = await picker.inputValue();
    await send('', selected, 'fail');
    const pasted = [...uploads.keys()];
    assert.equal(pasted.length,1);
    assert.deepEqual(sent.at(-1).body,{text:'',followup:selected,upload_ids:pasted});
    assert.equal(await page.locator('#tp-chips .chip').count(),1,'keep the image on rejection');
    await send('', selected);
    assert.deepEqual(sent.at(-1).body.upload_ids,pasted,'reuse the completed upload');
    assert.equal(await page.locator('#tp-chips .chip').count(),0);
    await picker.evaluate(el => { el.value = 'steer'; el.dispatchEvent(new Event('change')); });
    await choose('#tp-attach');
    await insert('#tp','drop');
    await page.waitForFunction(() => TP.files.length === 2 && TP.files.every(f => f.complete));
    await input.fill('/clear');
    assert(await button.isDisabled());
    const ids = await page.evaluate(() => TP.files.map(f => f.id));
    await send('按截图调整', 'steer');
    assert.deepEqual(sent.at(-1).body,{text:'按截图调整',followup:'steer',upload_ids:ids});
    node.file_followups = true;
    await sync('busy', modes);
    const uploadCount = uploads.size;
    await insert('#tp','drop',source.name,source.mimeType);
    if (isolated) {
      assert.equal(uploads.size,uploadCount);
      assert.equal(await page.locator('#tp-chips .chip').count(),0);
      assert.match(await page.locator('.toast.bad').last().textContent(), /Review files/);
      assert.match(await page.getAttribute('#tp-file','accept'), /image\/png/);
    } else {
      await page.waitForFunction(() => TP.files.length === 1 && TP.files[0].complete);
      const sourceId = [...uploads.keys()].at(-1);
      if (modes.includes('queue')) await picker.selectOption('queue');
      const mode = await picker.inputValue();
      await send('',mode,'fail');
      assert.equal(await page.locator('#tp-chips .chip').count(),1);
      // A capability change must not downgrade a document to an image or erase the draft.
      node.file_followups = false;
      await sync('busy', modes);
      assert(await button.isDisabled());
      node.file_followups = true;
      await sync('busy', modes);
      await send('',mode);
      assert.deepEqual(sent.at(-1).body,{text:'',followup:mode,upload_ids:[sourceId]});
      await choose('#tp-attach',[report,archive,image]);
      await page.waitForFunction(() => TP.files.length === 3 && TP.files.every(f => f.complete));
      const mixed = await page.evaluate(() => TP.files.map(f => f.id));
      assert.deepEqual(mixed.map(id => uploads.get(id).name),[report.name,archive.name,image.name]);
      await checkWidth();
      await send('对照这个压缩包和报告',mode);
      assert.deepEqual(sent.at(-1).body,{text:'对照这个压缩包和报告',followup:mode,upload_ids:mixed});
    }
    node.original_files = true;
    await sync('busy', modes);
    if (isolated) {
      await choose('#tp-attach');
      await insert('#tp-input','paste',image.name,image.mimeType,0,{path:originals[1].path});
      await page.waitForFunction(() => TP.files.length === 2 && TP.files.every(f => f.complete));
      await send('仅图片副本','steer');
      assert.deepEqual(sent.at(-1).body.upload_ids,[...uploads.keys()].slice(-2));
    } else {
      const mode = await picker.inputValue();
      const count = uploads.size;
      await pick('#tp-attach','cancel');
      assert.equal(await page.locator('#tp-chips .chip').count(),0);
      await pick('#tp-attach');
      await checkOriginals('#tp-chips');
      assert.equal(uploads.size,count,'references must skip chat uploads');
      await send('',mode,'fail');
      await checkOriginals('#tp-chips');
      await send('',mode);
      assert.deepEqual(sent.at(-1).body,{text:'',followup:mode,upload_ids:originals.map(o => o.id)});
      await choose('#tp-attach',[note],['Alt']);
      await page.waitForFunction(() => TP.files.length === 1 && TP.files[0].complete);
      const copyId = [...uploads.keys()].at(-1);
      await insert('#tp','drop',report.name,report.mimeType,0,{uri:new URL('file://' + originals[0].path).href});
      await page.locator('#tp-chips .local-original').waitFor();
      assert.deepEqual(matches.at(-1), {session:session.id, files:[{name:report.name,size:report.buffer.length,
        lastModified:modified,path:originals[0].path}]});
      assert.equal(uploads.size,count+1);
      await send('副本和原件',mode);
      assert.deepEqual(sent.at(-1).body.upload_ids,[copyId,originals[0].id]);
    }
    await sync('idle', []);
    assert(!await picker.isVisible(), 'idle hides the picker');
    assert.equal(await page.isHidden('#tp-attach'), isolated);
    assert(await page.isHidden('#tp-image-note'));
    if (!isolated) {
      await pick('#tp-attach','switch');
      assert.equal(await page.locator('#tp-chips .chip').count(),0,'discard stale picker results');
      await page.evaluate(() => setTarget('a'));
      await pick('#tp-attach','fail');
      await choose('#attach-copy',[archive]);
      await page.waitForFunction(() => TP.files.length === 1 && TP.files[0].complete);
      await send('副本');
      assert.deepEqual(sent.at(-1).body.upload_ids,[...uploads.keys()].slice(-1));
      await pick('#tp-attach');
      await checkOriginals('#tp-chips');
      await page.evaluate(() => setTarget('all'));
      assert(await button.isDisabled(),'original references must not enter a broadcast');
      await page.evaluate(() => setTarget('a'));
    }
    await send('普通消息');
    if (!isolated) assert.deepEqual(sent.at(-1).body.upload_ids,originals.map(o => o.id));
    await sync('busy', ['steer'], 'running');
    assert.equal(await picker.inputValue(), 'steer');
    assert.equal(await picker.locator('option[value="queue"]:enabled').count(), 0);
    await checkWidth();
    await send('保持当前验收条件', 'steer');
    await input.fill('审批期间保留这条草稿');
    for (const state of ['attention','busy']) {
      await sync(state, []);
      const count = sent.length;
      assert(await button.isDisabled(), state + ' without followups must block sending');
      await input.press('Control+Enter');
      await page.waitForTimeout(90);
      assert.equal(sent.length, count, 'keyboard shortcut must respect disabled state');
      assert.equal(await input.inputValue(), '审批期间保留这条草稿');
    }
    await sync('busy', modes);
    if (agent === 'claude') await checkClaude(picker);
    else await picker.selectOption('steer');
    await send('失败时不要清掉这条消息', 'steer', 'fail');

    const count = sent.length;
    await input.fill('第一条引导');
    reply = 'hold';
    const posted = page.waitForRequest(req => decodeURIComponent(new URL(req.url()).pathname) === sessionPath + '/send');
    await button.click();
    await posted;
    await page.waitForFunction(() => TP.sending);
    assert(await button.isDisabled(), 'send should be locked in flight');
    assert(await input.isEditable(), 'composer should remain editable');
    await input.fill('第二条尚未发送的草稿');
    assert.equal(typeof release, 'function');
    release();
    release = undefined;
    await settle();
    checkPost(count, '第一条引导', 'steer');
    assert.equal(await input.inputValue(), '第二条尚未发送的草稿');
    await sync('idle', []);
    assert.equal(await input.inputValue(), '第二条尚未发送的草稿');
    // A task-scoped session pins task + participant for images and documents.
    await sync('busy', modes);
    await page.goto(origin + '/#s/mac/' + encodeURIComponent(session.id) + '?task=' + task.id + '&participant=' + member.id);
    await page.waitForFunction(() => state.taskChatReady && !!sessionTaskDraft());
    await page.locator('#s-followup').waitFor();
    if (isolated) await insert('#input','paste','image.png');
    else await insert('#input','paste',note.name,note.mimeType);
    await page.waitForFunction(() => state.files.length === 1 && state.files.every(attachmentReady));
    assert(await page.isEnabled('#send'));
    if (!isolated) {
      // A reply already selected in an idle draft must be removed before steering.
      await page.evaluate(() => {
        sessionTaskDraft().draft.refs.push({label:'Another agent',excerpt:'Earlier reply',ref:{participant:'b',index:0,digest:'abc'}});
        renderDesktopComposer();
      });
      assert(await page.isDisabled('#send'));
      await page.click('#s-task-ref-chips [data-tq-remove]');
      assert(await page.isEnabled('#send'));
    }
    const beforeScoped = sent.length;
    await page.click('#send');
    await page.waitForFunction(() => !composerSending && !state.files.length);
    checkPost(beforeScoped, '', 'steer');
    assert.deepEqual(sent.at(-1).body.upload_ids,[...uploads.keys()].slice(-1));
    assert(!Object.hasOwn(sent.at(-1).body,'references'));
    assert(!Object.hasOwn(sent.at(-1).body,'expected_chat'));
    if (!isolated) {
      const count = uploads.size;
      await pick('#composer-attach');
      await checkOriginals('#chips');
      await page.click('#send');
      await page.waitForFunction(() => !composerSending && !state.files.length);
      assert.deepEqual(sent.at(-1).body.upload_ids,originals.map(o => o.id));
      assert.equal(sent.at(-1).member,member.id);
      assert.equal(sent.at(-1).task,task.id);
      assert.equal(uploads.size,count);
    }
    // The standalone composer must pin the exact conversation when no task scopes the request.
    {
      await page.goto(origin + '/#s/mac/' + encodeURIComponent(session.id) + '?tab=chat');
      const select = page.locator('#s-followup');
      await select.waitFor();
      if (agent === 'claude') {
        await checkClaude(select);
        assert.match(await select.evaluate(el => el.nextElementSibling.textContent), /after the current step/i);
      }
      assert.equal(await page.locator('#composer').getByText(/original image.*private read_file.*shared inbox/i).isVisible(), isolated);
      await checkWidth();
      const next = sent.length;
      await page.fill('#input', 'Keep the original behavior');
      if (agent === 'agy') {
        const note = page.locator('#s-followup-note');
        await select.selectOption('queue');
        member.followups = [];
        await page.evaluate(() => poll());
        await note.waitFor();
        assert(await page.isDisabled('#send'));
        member.followups = modes;
        await page.evaluate(() => poll());
        await select.waitFor();
        assert.equal(await select.inputValue(), 'queue');
        await select.selectOption('steer');
      }
      await page.click('#send');
      await page.waitForFunction(() => !composerSending && !document.querySelector('#input').value);
      assert.deepEqual(sent.slice(next), [{task:null,member:null,
        body:{text:'Keep the original behavior',followup:'steer',expected_chat:binding}}]);
      await page.evaluate(() => addFiles([{name:'notes.md',workspacePath:'projects/sample/notes.md'}]));
      assert.equal(await page.locator('#chips .chip').count(),0);
      if (modes.includes('queue')) await select.selectOption('queue');
      const mode = await select.inputValue();
      await insert('#session','drop',note.name,note.mimeType);
      if (isolated) {
        assert.equal(await page.locator('#chips .chip').count(),0);
        assert.match(await page.locator('.toast.bad').last().textContent(), /Review files/);
        await choose('#composer-attach');
      }
      await page.waitForFunction(() => state.files.length === 1 && state.files.every(attachmentReady));
      await checkWidth();
      const pinned = {text:'',followup:mode,expected_chat:binding,upload_ids:[...uploads.keys()].slice(-1)};
      reply = 'fail';
      await page.click('#send');
      await page.waitForFunction(() => !composerSending);
      assert.deepEqual(sent.at(-1).body,pinned);
      assert.equal(await page.locator('#chips .chip').count(),1);
      await page.click('#send');
      await page.waitForFunction(() => !composerSending && !state.files.length);
      assert.deepEqual(sent.at(-1).body,pinned);
      await insert('#input','paste','image.png');
      if (isolated) await insert('#session','drop');
      else await choose('#composer-attach',[archive],['Alt']);
      await page.waitForFunction(() => state.files.length === 2 && state.files.every(attachmentReady));
      await page.fill('#input','Use these attachments');
      const fileIds = await page.evaluate(() => state.files.map(f => composerUploads.get(f).id));
      await page.click('#send');
      await page.waitForFunction(() => !composerSending && !state.files.length);
      assert.deepEqual(sent.at(-1).body,{...pinned,text:'Use these attachments',upload_ids:fileIds});
      if (!isolated) {
        const count = uploads.size;
        await insert('#input','paste',image.name,image.mimeType,0,{path:originals[1].path});
        const chip = page.locator('#chips .local-original');
        await chip.waitFor();
        assert.equal(await chip.getAttribute('title'),originals[1].path);
        assert.equal(uploads.size,count);
        await insert('#session','drop',report.name,report.mimeType,0,{path:'/Users/missing/' + report.name});
        await page.waitForFunction(() => state.files.length === 2 && state.files.every(attachmentReady));
        assert.equal(uploads.size,count+1,'missing original falls back to upload');
        assert.equal(matches.at(-1).files[0].path,'/Users/missing/' + report.name);
        const before = matches.length;
        await insert('#session','drop',image.name,image.mimeType,0,{uri:'https://example.invalid/example.png'});
        await page.waitForFunction(() => state.files.length === 3 && state.files.every(attachmentReady));
        assert.equal(matches.length,before,'non-file URLs are not local paths');
        await page.click('#send');
        await page.waitForFunction(() => !composerSending && !state.files.length);
        assert.deepEqual(sent.at(-1).body,{...pinned,upload_ids:[originals[1].id,...[...uploads.keys()].slice(-2)]});
        member.state = session.state = 'idle';
        member.followups = [];
        await page.evaluate(() => poll());
        await select.waitFor({state:'hidden'});
        if (agent === 'agy') {
          member.state = session.state = 'busy';
          member.followups = modes;
          await page.evaluate(() => poll());
          await select.waitFor();
          await page.fill('#input', '下一轮讨论');
          member.state = session.state = 'idle';
          member.followups = [];
          await page.evaluate(() => poll());
          const notice = page.locator('#s-followup-note');
          await notice.waitFor();
          assert(await page.isDisabled('#send'));
          await notice.getByRole('button').click();
          assert(await page.isEnabled('#send'));
          await page.fill('#input', '');
        }
        await page.click('#composer-attach');
        assert(await page.isVisible('#attach-copy'));
        assert(await page.isVisible('#attach-workspace'));
        await pick('#attach-local');
        await checkOriginals('#chips');
        await page.click('#send');
        await page.waitForFunction(() => !composerSending && !state.files.length);
        assert.deepEqual(sent.at(-1).body,{text:'',upload_ids:originals.map(o => o.id)});
      }
      await page.fill('#input', 'Do not submit during approval');
      member.state = session.state = 'attention';
      member.followups = [];
      await page.evaluate(() => poll());
      await select.waitFor({state:'hidden'});
      assert(await page.isDisabled('#send'));
      assert.equal(await page.inputValue('#input'), 'Do not submit during approval');
    }
    if (isolated) {
      assert.deepEqual(picks, [], 'isolated agents never open an original file picker');
      assert.deepEqual(matches, [], 'isolated agents never match path hints');
    }
    assert.deepEqual(unexpected, []);
    assert.deepEqual(errors, []);
    console.log(label, 'OK:', agent === 'claude' ? 'Queue guidance and pinned session,' : 'steer and queue,',
      'idle, steer-only run, blocked approval, rejected follow-up, in-flight draft, files, original paths and images, layout');
  } catch (error) {
    console.error(label, {unexpected, errors, sent, state:member.state, followups:member.followups});
    throw error;
  } finally {
    release?.();
    await context.close();
  }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined,
    chromiumSandbox:true, headless:true, args:['--disable-background-networking','--disable-sync','--no-first-run','--disable-default-apps']});
  try {
    for (const agent of ['codex','agy','claude']) for (const phone of [false,true]) await run(browser, agent, phone);
    for (const phone of [false,true]) await run(browser, 'claude', phone, true);
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode=1; });
