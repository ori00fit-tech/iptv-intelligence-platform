// Drives the Channels tab: intelligence stats, the table, an availability test,
// and a playlist comparison. Reports counts, statuses, overflow and page errors.
const {chromium, devices} = require('playwright');
(async () => {
  const [base, pin, shots] = process.argv.slice(2);
  const b = await chromium.launch();
  try {
    const p = await (await b.newContext({...devices['Pixel 7']})).newPage();
    const errors = [], out = {};
    p.on('pageerror', e => errors.push(e.message));
    const cut = () => p.evaluate(() => [...document.querySelectorAll('main *')]
      .filter(e => e.offsetParent && e.getBoundingClientRect().right > innerWidth + 1)
      .map(e => e.outerHTML.slice(0, 80)));
    const shot = async n => { if (shots) await p.screenshot({path: `${shots}/${n}.png`, fullPage: true}); };
    await p.goto(base + '/');
    await p.fill('[name=pin]', pin);
    await p.click('button[type=submit]');

    await p.click('[data-tab=channels]');
    await p.waitForSelector('#ciStats .card');
    out.cards = await p.locator('#ciStats .card').count();
    await p.waitForSelector('#ciTable tbody tr');
    out.rows = await p.locator('#ciTable tbody tr').count();
    await shot('channels');

    // Controlled availability test; wait until it finishes (cancel hides again).
    await p.click('#ciRun');
    await p.waitForSelector('#ciTable .hbadge', {timeout: 60000});
    await p.waitForFunction(
      () => document.querySelector('#ciCancel').classList.contains('hidden'),
      {timeout: 60000});
    out.statuses = await p.locator('#ciTable').innerText();
    out.cut = await cut();
    await shot('channels-tested');

    // Export downloads channel metadata + availability (never the stream URL).
    const [dl] = await Promise.all([p.waitForEvent('download'), p.click('#ciCsv')]);
    out.download = dl.suggestedFilename();

    // Compare two imported playlists (metadata, offline).
    await p.click('[data-tab=compare]');
    await p.waitForSelector('#cmpPlayBtn');
    await p.click('#cmpPlayBtn');
    await p.waitForSelector('#cmpPlayOut:not(.hidden)');
    out.compare = await p.locator('#cmpPlayOut').innerText();
    out.cutCompare = await cut();
    await shot('compare-playlists');

    console.log(JSON.stringify({...out, errors}));
  } finally { await b.close(); }
})().catch(e => { console.error(e); process.exit(1); });
