'use strict';
// Local static assets and synthetic responses only. No real tasks, uploads or CLI sessions.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://aihub-task-switch.invalid';

async function run(browser, phone) {
  const context = await browser.newContext({serviceWorkers:'block', colorScheme:phone ? 'dark' : 'light',
    viewport:phone ? {width:390,height:844} : {width:1440,height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(6000);
  const tasks = ['样例页面 <本地>', 'Second draft', 'Unrelated task'].map((title,i) => ({
    id:'T-000'+(i+1), title, project:'demo-'+i, status:'todo', priority:'medium',
    tags:[], activity:[], checklist:[], acceptance:[], description:'', updated:'2026-01-01 12:00'
  }));
  const sessions = tasks.map((t,i) => ({id:'tmux:%'+(i+1), node:'mac', agent:'codex', is_agent:true,
    kind:'tmux', name:'terminal-'+i, state:'idle', cwd:'/test/projects/'+t.project, task_ids:[t.id]}));
  const members = sessions.map((s,i) => ({...s, id:'agent-'+i, session:s.id, readable:true, preset:s.agent,
    label:'Codex', handle:'@worker'+i}));
  const sessionPath = i => '/api/nodes/mac/sessions/'+sessions[i].id;
  const api = {
    '/api/nodes':[{name:'mac', hostname:'test', workspace:'/test', tmux:true, gui:[], presets:['codex']}],
    '/api/hub':{network:false,desktop_apps:false}, '/api/tasks':[...tasks].reverse(), '/api/sessions':sessions,
    '/api/projects':tasks.map((t,i) => ({slug:t.project,title:['演示项目','Sample Project','Other'][i],
      rel:'projects/'+t.project,tasks:1,open:1,by_status:{todo:1}})),
    '/api/calls':{active:[],recent:[]}, '/api/fs':{items:[]}, '/api/settings/translation':{enabled:false},
    '/api/handoffs':[], '/api/stats':[], '/api/history':[], '/api/shares':{spaces:[],nodes:[]}
  };
  tasks.forEach((task,i) => {
    api['/api/tasks/'+task.id+'/chats'] = {participants:[members[i]],linked_chats:[]};
    api[sessionPath(i)] = {session:sessions[i],state:'idle',messages:[],first:0,total:0,has_more:false};
  });
  const errors = [], sends = [];
  let upload, finishUpload, finishSend;
  const uploading = new Promise(resolve => { finishUpload = resolve; });
  const sending = new Promise(resolve => { finishSend = resolve; });
  page.on('pageerror', e => errors.push(e.message));
  await context.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    const answer = json => route.fulfill({json});
    if (url.origin !== origin) { errors.push(url.origin); return route.abort(); }
    if (!key.startsWith('/api/')) {
      const file = path.join(root, key === '/' ? 'index.html' : key);
      if (!file.startsWith(root+'/') || !fs.existsSync(file)) return route.fulfill({status:404});
      return route.fulfill({path:file});
    }
    if (req.method() === 'GET') {
      if (key === '/api/changes') {
        if (Number(url.searchParams.get('since')) !== 1) return answer({rev:1});
        return;
      }
      if (Object.hasOwn(api,key)) return answer(api[key]);
    }
    if (req.method() === 'POST' && key === '/api/chat-uploads') {
      upload = req.postDataJSON();
      return answer({...upload,offset:0,complete:false});
    }
    if (req.method() === 'PATCH' && upload && key === '/api/chat-uploads/'+upload.id) {
      await uploading;
      return answer({...upload,offset:upload.size,complete:true});
    }
    if (req.method() === 'POST' && key.endsWith('/send')) {
      sends.push({path:key,task:url.searchParams.get('task_id'),member:url.searchParams.get('participant'),
        body:req.postDataJSON()});
      await sending;
      return answer({ok:true});
    }
    errors.push(req.method()+' '+key);
    return route.fulfill({status:404,json:{error:'Unexpected request'}});
  });
  const input = page.locator('#tp-input'), submit = page.locator('#tp-send');
  const shortcut = i => page.locator((phone ? '#tp-switch' : '#nav-tasks')+' a[href="#t/'+tasks[i].id+'"]');
  const checkTask = async i => {
    await page.locator('#tp-members [data-member="'+members[i].id+'"]').waitFor();
    assert.equal(new URL(page.url()).hash,'#t/'+tasks[i].id);
    assert.equal(await page.textContent('#tp-name'),tasks[i].title);
    assert(await page.isHidden('#panel'));
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth+1));
  };
  const switchTo = async i => {
    await shortcut(i).click();
    await checkTask(i);
  };
  const search = async (query,i) => {
    await page.keyboard.press(phone ? 'Control+k' : 'Meta+k');
    assert(await page.evaluate(() => document.activeElement.id === 'q'));
    if (query) await page.fill('#q',query);
    assert.equal(await page.inputValue('#q'),query);
    await page.locator('#q-res').waitFor();
    await page.keyboard.press('Enter');
    await checkTask(i);
  };
  try {
    await page.goto(origin+'/#tasks',{waitUntil:'domcontentloaded'});
    await page.locator(phone ? '.compact-tasks' : '.board').first().waitFor();
    const snapshot = async name => {
      if (process.env.LIBRARY_SHOTS) await page.screenshot({path:path.join(process.env.LIBRARY_SHOTS,
        name+(phone?'-phone':'-desktop')+'.png'),animations:'disabled'});
    };
    await snapshot('task-list');
    if (phone) {
      await page.locator('[data-m="board"]').click();
      await page.locator('.board').first().waitFor();
      await page.locator('[data-m="list"]').click();
      await page.locator('.compact-tasks').waitFor();
    }
    // Picking a project on #tasks must repaint even though the hash stays the same.
    for (const i of [0,1]) {
      if (phone) await page.click('#menu');
      await page.click('#nav-projects [data-setproj="demo-'+i+'"]');
      assert.equal(await page.textContent('#proj-name'),api['/api/projects'][i].title);
      assert(await page.evaluate(()=>document.querySelector('#view').scrollWidth <= document.querySelector('#view').clientWidth + 1));
      assert.deepEqual(await page.locator('#view [data-task]').evaluateAll(items=>items.map(x=>x.dataset.task)),[tasks[i].id]);
      await page.click('.page-tasks [data-act=newtask]');
      assert.equal(await page.inputValue('#nt-project'),tasks[i].project);
      await page.click('#dlg-task button[value=cancel]');
    }
    tasks[1].phase='waiting_user';
    await page.goto(origin+'/?dashboard',{waitUntil:'domcontentloaded'});
    await page.locator('.dashboard-focus').waitFor();
    await snapshot('dashboard-focus');
    assert.equal(await page.locator('.dashboard-focus .wi').getAttribute('href'),'#t/'+tasks[1].id);
    assert.equal(await page.locator('.dash-lists a.wi').count(),1);
    assert.equal(decodeURIComponent(await page.locator('.dash-lists a.wi').getAttribute('href')),'#s/mac/'+sessions[1].id);
    assert(await page.evaluate(()=>document.querySelector('#view').scrollWidth <= document.querySelector('#view').clientWidth + 1));
    delete tasks[1].phase;
    await page.goto(origin+'/#tasks',{waitUntil:'domcontentloaded'});
    await page.locator('.page-tasks [data-setp=""]').click();
    const card = page.locator('.tcard[data-task="T-0001"]');
    await card.getByText(tasks[0].title,{exact:true}).click();
    await page.locator('#panel .ov-title').waitFor();
    assert.equal(new URL(page.url()).hash,'#tasks');
    await page.click('#pn-x');
    await card.locator('.task-open-chat').click();
    await checkTask(0);

    // Leave the first task during an upload. The second composer must stay independent.
    const message = '未发送的配置草稿';
    await input.fill(message);
    const patching = page.waitForRequest(r => r.method() === 'PATCH');
    await page.setInputFiles('#tp-file',{name:'first.txt',mimeType:'text/plain',buffer:Buffer.from('fixture')});
    await patching;
    assert(await submit.isDisabled());
    await switchTo(1);
    assert.equal(await input.inputValue(),'');
    assert.equal(await page.locator('#tp-chips .tp-file').count(),0);
    const uploaded = page.waitForResponse(r => r.request().method() === 'PATCH');
    finishUpload();
    await uploaded;
    await input.fill('Only for the second task');
    await page.goBack();
    await checkTask(0);
    assert.equal(await input.inputValue(),message);
    await page.locator('#tp-chips .tp-file').getByText('Ready',{exact:true}).waitFor();
    assert((await page.innerText('#tp-chips')).includes('first.txt'));

    await search('',1);
    assert.equal(await input.inputValue(),'Only for the second task');
    assert.equal(await page.locator('#tp-chips .tp-file').count(),0);
    await search('演示项目',0);
    await search('T-0002',1);
    await switchTo(0);
    assert.deepEqual(sends,[]);
    assert.equal(await input.inputValue(),message);

    // A slow acknowledgement belongs to the sending task, even after multiple route changes.
    const posted = page.waitForRequest(r => r.url().includes('/send?'));
    await submit.click();
    await posted;
    await switchTo(1);
    await input.fill('New text in the second task');
    assert(await submit.isEnabled());
    await switchTo(0);
    assert(await submit.isDisabled());
    await switchTo(1);
    const received = page.waitForResponse(r => r.url().includes('/send?'));
    finishSend();
    await received;
    await switchTo(0);
    await page.waitForFunction(() => !document.querySelector('#tp-input').value);
    assert.equal(await page.locator('#tp-chips .tp-file').count(),0);
    await switchTo(1);
    assert.equal(await input.inputValue(),'New text in the second task');
    assert.deepEqual(sends,[{path:sessionPath(0)+'/send',task:tasks[0].id,member:members[0].id,
      body:{text:message,upload_ids:[upload.id]}}]);

    await page.click('#tp-back');
    await card.getByText(tasks[0].title,{exact:true}).click();
    await page.click('#panel .ov-actions a');
    await checkTask(0);
    await page.click('#tp-back');
    await page.locator('.page-tasks [data-m="list"]').first().click();
    await page.click((phone ? '.compact-tasks' : '.tlist')+' [data-task="T-0002"] .task-open-chat');
    await checkTask(1);
    assert.equal(await input.inputValue(),'New text in the second task');

    // A restored draft keeps the chosen delivery mode and cannot follow a new recipient.
    Object.assign(members[1], {state:'busy',followups:['steer','queue']});
    await page.evaluate(()=>pollTaskPage());
    await page.selectOption('#tp-followup','queue');
    await switchTo(0);
    await switchTo(1);
    await page.waitForFunction(()=>document.querySelector('#tp-followup')?.value==='queue');
    await switchTo(0);
    api['/api/tasks/'+tasks[1].id+'/chats'].participants = [members[2]];
    await shortcut(1).click();
    await page.locator('#tp-hint').getByText('Recipient changed.',{exact:false}).waitFor();
    assert.equal(await input.inputValue(),'New text in the second task');
    assert(await submit.isDisabled());
    await input.press('Control+Enter');
    assert.equal(sends.length,1);
    await page.reload({waitUntil:'domcontentloaded'});
    await page.locator('#tp-input').waitFor();
    assert.equal(await input.inputValue(),'');
    await search('',0);
    assert.deepEqual(errors,[]);
    console.log(phone ? '390px dark' : '1440px light','OK: task shortcuts, search, back, drafts, uploads and delayed sends');
  } catch (e) {
    console.error({phone, errors, sends});
    throw e;
  } finally {
    finishUpload(); finishSend();
    await context.close();
  }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined,
    chromiumSandbox:true, headless:true, args:['--disable-background-networking','--disable-sync','--no-first-run']});
  try { for (const phone of [false,true]) await run(browser,phone); }
  finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode=1; });
