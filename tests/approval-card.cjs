'use strict';
// Offline fixtures only. Every request, including API calls, is intercepted.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../aihub/web');
const origin = 'http://aihub-approval-test.invalid';
const codex = [
  'Would you like to run the following command?', '',
  '  Reason: Run the browser checks for the new dashboard?', '',
  '  $ npm run test:ui -- --project chromium --grep "Sample <item> & analytics"', '',
  '› 1. Yes, proceed (y)', "  2. Yes, and don't ask again for commands that start with npm run test:ui (p)",
  '  3. No, and tell Codex what to do differently (esc)', '', 'Press enter to confirm or esc to cancel'
].join('\n');
const claude = [
  'Earlier output', '───────────', 'Bash command', '', '  python3 -m unittest discover -s tests',
  '  Verify the latest report changes', '', 'Do you want to proceed?', '  1. Yes',
  '  2. Yes, and don’t ask again for python3 commands in', '     /tmp/demo', '❯ 3. No',
  'Esc to cancel · Tab to amend'
].join('\n');
// Codex can leave only the bottom of a tool permission dialog in a short terminal.
const toolMenu = [
  '› 1. Allow                   Run the tool and continue',
  '  2. Allow for this session  Run the tool and remember this choice for this session',
  '  3. Always allow            Run the tool and remember this choice for future tool calls',
  '  4. Cancel                  Cancel this tool call',
  'enter to submit | esc to cancel'
].join('\n');
const toolPrompt = [
  '• Calling probe.check_doc({"message":"inspect <item> & results"})', '',
  'Field 1/1', 'Allow the probe MCP server to run tool "check_doc"?', '',
  '  message: inspect <item> & results', '', toolMenu
].join('\n');
// Both long descriptions wrap at word boundaries in an 80-column terminal.
const wrappedTool = toolPrompt.replace('› 1.', '  1.').replace('  3. Always', '› 3. Always')
  .replace('choice for this session', 'choice for this\n                             session')
  .replace('future tool calls', 'future\n                             tool calls');
const shortTool = toolPrompt.replace(toolMenu, [
  '  1. Allow   Run the tool and continue',
  '› 2. Cancel  Cancel this tool call',
  'enter to submit | esc to cancel'
].join('\n'));

async function run(browser, phone, agent) {
  const context = await browser.newContext({serviceWorkers:'block', colorScheme:phone ? 'dark' : 'light',
    viewport:phone ? {width:390,height:844} : {width:1280,height:840}});
  const page = await context.newPage();
  page.setDefaultTimeout(4500);
  const task = {id:'T-0001', title:'Sample dashboard', status:'in_progress', project:'sample', phase:'',
    tags:[], activity:[], checklist:[], acceptance:[]};
  const node = {name:'mac', hostname:'test', os:'macos', workspace:'/test', tmux:true, gui:[], presets:['claude','codex']};
  const isClaude = agent === 'claude';
  const session = {id:'tmux:%4', node:node.name, agent, state:'attention', kind:'tmux', is_agent:true, name:'fixture'};
  const member = {...session, id:'a', handle:'@'+agent, label:agent, session:session.id, readable:true, followups:[]};
  const endpoint = '/api/nodes/mac/sessions/' + session.id;
  const snapshot = {session, state:session.state, messages:[], total:0, first:0, has_more:false,
    screen:isClaude ? claude : codex, screen_hash:'a0b1c2d3e4f5'};
  const data = {
    '/api/nodes':[node], '/api/sessions':[session], '/api/tasks':[task], [endpoint]:snapshot,
    '/api/hub':{network:false,desktop_apps:false}, '/api/tasks/T-0001/chats':{participants:[member],linked_chats:[]},
    '/api/projects':[{title:'Sample', slug:'sample', rel:'projects/sample', tasks:1,open:1,by_status:{}}],
    '/api/calls':{active:[],recent:[]}, '/api/fs':{items:[]}, '/api/settings/translation':{enabled:false},
    '/api/handoffs':[], '/api/stats':[], '/api/history':[], '/api/shares':{spaces:[],nodes:[]},
    '/api/setup':{machines:[],nodes:[],spaces:[],connections:[]}
  };
  const sent = [], errors = [];
  let confirmed = true;
  page.on('pageerror', e => errors.push(e.message));
  await context.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url()), key = decodeURIComponent(url.pathname);
    if (url.origin !== origin) { errors.push(url.origin); return route.abort(); }
    if (!key.startsWith('/api/')) {
      const file = path.join(root, key === '/' ? 'index.html' : key);
      if (!file.startsWith(root + '/') || !fs.existsSync(file)) return route.fulfill({status:404});
      return route.fulfill({path:file});
    }
    if (req.method() === 'GET') {
      if (key === '/api/changes') {
        if (Number(url.searchParams.get('since')) !== 1) return route.fulfill({json:{rev:1}});
        return;
      }
      if (Object.hasOwn(data, key)) return route.fulfill({json:data[key]});
    }
    if (req.method() === 'POST' && key === endpoint+'/keys') {
      sent.push({task:url.searchParams.get('task_id'), member:url.searchParams.get('participant'), body:req.postDataJSON()});
      return route.fulfill({json:{ok:confirmed}});
    }
    errors.push(req.method()+' '+key);
    return route.fulfill({status:404, json:{error:'Unexpected fixture endpoint'}});
  });
  const card = page.locator('.tp-approval');
  const keys = card.locator('button[data-tp-key]');
  const change = async (screen, hash='012345abcdef') => {
    snapshot.screen = screen;
    snapshot.screen_hash = hash;
    await page.evaluate(() => pollTaskPage());
    await page.waitForFunction(([s,h]) => TP.pages.get('a')?.screen === s && TP.pages.get('a').screen_hash === h,
      [screen, hash]);
  };
  const checkLayout = async () => {
    const widths = await card.evaluate(el => [el.scrollWidth - el.clientWidth, el.getBoundingClientRect().right-innerWidth,
      document.documentElement.scrollWidth - innerWidth]);
    assert(Math.max(...widths) <= 1, 'card overflow '+widths);
  };
  const checkSent = (i, key) => assert.deepEqual(sent[i], {task:task.id, member:member.id,
    body:{keys:[key], screen_hash:snapshot.screen_hash}});
  try {
    await page.goto(origin+'/#t/T-0001', {waitUntil:'domcontentloaded'});
    await card.waitFor();
    assert.equal(await keys.count(), 3);
    assert(!await card.locator('.tp-choice-remember').isVisible());
    assert.match(await card.locator('.tp-ask-preview').textContent(), isClaude ? /python3 -m unittest/ : /Sample <item> & analytics/);
    assert.equal(await card.locator('item').count(), 0);
    assert.equal(await card.locator('a').getAttribute('href'), '#s/mac/tmux%3A%254?task=T-0001&participant=a&tab=screen');
    await checkLayout();
    if (process.env.APPROVAL_SHOTS && (!phone || isClaude)) {
      await page.evaluate(() => document.fonts.ready);
      await page.screenshot({path:path.join(process.env.APPROVAL_SHOTS,'approval-'+agent+'.png')});
    }
    await card.locator('.tp-ask-raw summary').click();
    assert.equal(await card.locator('pre.tp-screen').textContent(), snapshot.screen);
    await card.locator('.tp-ask-raw summary').click();
    await card.locator('.tp-ask-rule summary').click();
    assert.match(await card.locator('.tp-ask-rule p').textContent(), isClaude ? /\/tmp\/demo/ : /npm run test:ui/);
    assert.equal(sent.length, 0);
    await checkLayout();
    await page.evaluate(() => {
      const b = document.querySelector('.tp-choice-once'), page = TP.pages.get('a');
      const old = state.route, hash = page.screen_hash;
      state.route = 't/T-0002'; b.click(); state.route = old;
      page.screen_hash = 'deadbeef1234'; b.click(); page.screen_hash = hash;
      TP.readErrors.add('a'); b.click(); TP.readErrors.delete('a');
      tpKey('a', 'Enter', b);
    });
    assert.equal(sent.length, 0);
    const key = isClaude ? '2' : '1';
    await card.locator('[data-tp-key="'+key+'"]').evaluate(b => { b.click(); b.click(); });
    await page.waitForFunction(() => document.querySelector('.tp-ask-decide').textContent.includes('Response sent'));
    checkSent(0, key);
    await page.evaluate(() => { TP.sig = ''; renderTimeline(); });
    assert.equal(await keys.count(), 0);
    for (const screen of ['1. Yes\n2. No', 'Do you want to proceed?\n1. Yes\n2. No', 'Allow all future requests? (y/n)',
      'Choose a file\n❯ 1. Yes\n  2. No', codex+'\nOther output', codex.replace('1. Yes','3. Yes'),
      codex.replace('1. Yes, proceed (y)', '1. Yes, always grant everything'), 'Enter to select']) {
      await change(screen);
      assert.equal(await keys.count(), 0, screen);
    }
    await change('Allow command? (y/n)', '');
    assert.equal(await keys.count(), 0);
    await change('Allow command? [y/N]', '0123456789ab');
    await card.locator('.tp-choice-deny').click();
    await page.waitForFunction(() => document.querySelector('.tp-ask-decide').textContent.includes('Response sent'));
    checkSent(1, 'n');
    const long = codex.replace('npm run', 'long'.repeat(300)).replace('3. No','4. No');
    await change(long);
    await checkLayout();
    await card.locator('.tp-choice-deny').click();
    await page.waitForFunction(() => document.querySelector('.tp-ask-decide').textContent.includes('Response sent'));
    checkSent(2, '4');
    assert.equal(sent.length, 3);
    if (isClaude) {
      await change(toolPrompt);
      assert.equal(await keys.count(), 0, 'Codex tool choices must not appear on a Claude terminal');
      assert.match(await page.textContent('#tp-hint'), /Terminal/);
    } else {
      const choice = key => card.locator('[data-tp-key="'+key+'"]');
      for (const [index, screen] of [toolMenu, toolPrompt, wrappedTool,
        toolMenu.replace('› 1.', '  1.').replace('  4. Cancel', '› 4. Cancel')].entries()) {
        const key = String(index + 1);
        await change(screen, 'b0000000000'+key);
        assert.equal(await keys.count(), 4, screen);
        assert.match(await page.textContent('#tp-hint'), /Respond above/);
        assert(await choice('1').isVisible());
        assert(await choice('4').isVisible());
        assert.match(await choice('1').textContent(), /allow/i);
        assert.match(await choice('4').textContent(), /cancel|deny/i);
        assert(!await choice('2').isVisible());
        assert(!await choice('3').isVisible());
        await checkLayout();
        if (screen.includes('<item>')) {
          assert.match(await card.locator('.tp-ask-prompt').textContent(), /check_doc/);
          assert.match(await card.locator('.tp-ask-preview').textContent(), /<item> & results/);
          assert.equal(await card.locator('item').count(), 0);
        }
        await page.evaluate(() => {
          const b = document.querySelector('[data-tp-key="1"]'), p = TP.pages.get('a');
          const hash = p.screen_hash;
          p.screen_hash = '111111111111'; b.click(); p.screen_hash = hash;
          p.saved = true; b.click(); p.saved = false;
          tpKey('a', '4', b);
          // Broader grants require the user to open their details.
          document.querySelector('[data-tp-key="2"]').click();
          document.querySelector('[data-tp-key="3"]').click();
        });
        await card.locator('.tp-ask-rule summary').click();
        assert(await choice('2').isVisible());
        assert(await choice('3').isVisible());
        assert.match(await choice('2').textContent(), /session/i);
        assert.match(await choice('3').textContent(), /always/i);
        assert.equal(sent.length, 3 + index);
        await checkLayout();
        if (process.env.APPROVAL_SHOTS && index === 1) {
          await page.screenshot({path:path.join(process.env.APPROVAL_SHOTS,
            phone ? 'approval-tool-phone.png' : 'approval-tool-desktop.png')});
        }
        await choice(key).evaluate(b => { b.click(); b.click(); });
        await page.waitForFunction(() => document.querySelector('.tp-ask-decide').textContent.includes('Response sent'));
        checkSent(3 + index, key);
        await page.evaluate(() => { TP.sig = ''; renderTimeline(); });
        assert.equal(await keys.count(), 0);
        assert.equal(sent.length, 4 + index);
      }
      for (const screen of [toolMenu.replace('›', ' '), toolMenu.replace('  2.', '› 2.'),
        toolPrompt.replace('Field 1/1', 'Field 1/2'), shortTool.replace('Field 1/1', 'Field 2/2'),
        toolMenu.replace('3. Always', '2. Always'), toolMenu.replace('4. Cancel','4. Trust this project'),
        toolMenu.replace('1. Allow ', '1. Always allow '), toolMenu.replace('for this session  ', 'forever  '),
        toolMenu.replace('enter to submit | esc to cancel', ''), toolMenu + '\n› Ask Codex to do anything',
        toolMenu.replace('enter to submit', '  5. Something else\nenter to submit')]) {
        await change(screen, 'c00000000001');
        assert.equal(await keys.count(), 0, screen);
        assert.match(await page.textContent('#tp-hint'), /Terminal/);
      }
      assert.equal(sent.length, 7);
      await change(shortTool, 'd00000000001');
      assert.equal(await keys.count(), 2);
      assert.equal(await card.locator('.tp-ask-rule').count(), 0);
      assert.match(await choice('1').textContent(), /allow/i);
      assert.match(await choice('2').textContent(), /cancel|deny/i);
      await checkLayout();
      await choice('2').click();
      await page.waitForFunction(() => document.querySelector('.tp-ask-decide').textContent.includes('Response sent'));
      checkSent(7, '2');
      assert.equal(sent.length, 8);
    }
    confirmed = false;
    const last = sent.length;
    await change('Allow this change? [y/N]', '9876543210ab');
    await card.locator('.tp-choice-once').click();
    await page.waitForFunction(() => document.querySelector('.tp-ask-decide').textContent.includes('unconfirmed'));
    checkSent(last, 'y');
    await page.evaluate(() => { TP.sig = ''; renderTimeline(); });
    assert.equal(await keys.count(), 0);
    assert.match(await card.textContent(), /unconfirmed/);
    assert.equal(sent.length, last + 1);
    assert.deepEqual(errors, []);
    console.log(agent, phone ? 'mobile' : 'desktop', 'OK: approval cards, single-key responses, stale and duplicate guard, fallback, responsive layout');
  } finally {
    if (errors.length) console.error(errors);
    await context.close();
  }
}
(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined,
    chromiumSandbox:true, headless:true, args:['--disable-background-networking','--disable-sync','--no-first-run','--disable-default-apps']});
  try {
    await run(browser, false, 'codex');
    await run(browser, true, 'codex');
    await run(browser, true, 'claude');
  }
  finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode=1; });
