// Uses the app on a phone: failures, reopening during a benchmark, lost server.
const {chromium, devices} = require('playwright');
(async () => {
  const [base, pin, playlist, appPid, shots, portalUrl] = process.argv.slice(2);
  const b = await chromium.launch();
  try {
    const p = await (await b.newContext({...devices['Pixel 7']})).newPage();
    const errors = [], out = {};
    p.on('pageerror', e => errors.push(e.message));
    const cut = () => p.evaluate(() => [...document.querySelectorAll('main *, .live *')]
      .filter(e => e.offsetParent && e.getBoundingClientRect().right > innerWidth + 1)
      .map(e => e.outerHTML.slice(0, 80)));
    const shot = async n => { if (shots) await p.screenshot({path: `${shots}/${n}.png`, fullPage: true}); };
    await p.goto(base + '/');
    await p.fill('[name=pin]', pin);
    await p.click('button[type=submit]');
    await p.click('[data-tab=import]');
    // Portal health check (read-only online diagnostic) against an authorized URL.
    await p.fill('#healthForm [name=urls]', portalUrl);
    await p.click('#healthForm button');
    await p.waitForSelector('#healthOut .hbadge');
    out.health = await p.locator('#healthOut').innerText();
    out.cutImport = await cut();
    await shot('health');
    await p.fill('#importForm [name=label]', 'My source');
    await p.fill('#importForm [name=playlist_text]', playlist);
    await p.click('#importForm button');
    await p.click('#ranking [data-run]');
    await p.waitForSelector('#liveLog .reason');
    await p.reload();
    await p.waitForSelector('#livePanel:not(.hidden) #liveLog .reason');
    out.resumed = await p.locator('#liveLog > div').count();
    out.cutLive = await cut();
    await shot('live');
    await p.waitForSelector('#liveStatus.completed', {timeout: 40000});
    out.replayed = await p.locator('#liveLog > div').count();
    await p.waitForSelector('#livePanel', {state: 'hidden'});
    await p.waitForFunction(() => document.querySelector('#monitorStatus').innerText.includes('Monitoring'));
    out.monitor = await p.locator('#monitorStatus').innerText();
    out.cutDash = await cut();
    await p.click('[data-tab=compare]');
    await p.waitForSelector('#bestTable');
    out.best = await p.locator('#bestPanel').innerText();
    out.cutCompare = await cut();
    await p.click('[data-tab=dashboard]');
    // Accessibility: tab roles, arrow-key navigation, and a visible focus ring.
    await p.focus('#tab-dashboard');
    await p.keyboard.press('ArrowRight');
    out.a11y = await p.evaluate(() => {
      const active = document.activeElement;
      const ring = active && getComputedStyle(active).outlineStyle;
      return {focused: active && active.id, selected: active && active.getAttribute('aria-selected'),
              shown: !document.querySelector('#view-import').classList.contains('hidden'),
              ring};
    });
    await p.click('[data-tab=dashboard]');
    await p.click('#ranking [data-hist]');
    await p.waitForSelector('#srcSummary .summarybox');
    out.summary = await p.locator('#srcSummary').innerText();
    out.cutHist = await cut();
    await p.click('#histTable [data-rid]');
    await p.waitForSelector('#runDetail .chan');
    out.details = await p.locator('#runDetail').innerText();
    out.version = await p.locator('#version').textContent();
    out.cutDetails = await cut();
    await shot('details');
    process.kill(Number(appPid));
    await p.waitForTimeout(1500);
    await p.click('#refreshBtn');
    await p.waitForSelector('.toast.show');
    out.offline = await p.locator('#toast').innerText();
    console.log(JSON.stringify({...out, errors}));
  } finally { await b.close(); }
})().catch(e => { console.error(e); process.exit(1); });
