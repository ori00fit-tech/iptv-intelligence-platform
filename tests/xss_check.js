// Pairs a browser, visits every view that shows source labels, reports results.
const {chromium} = require('playwright');
(async () => {
  const [base, pin, bypass] = process.argv.slice(2);
  const b = await chromium.launch();
  try {
    const p = await (await b.newContext({bypassCSP: bypass === 'true'})).newPage();
    await p.goto(base + '/');
    await p.fill('[name=pin]', pin);
    await p.fill('[name=device_name]', '<img src=x onerror="window.PWNED=1">');
    await p.click('button[type=submit]');
    await p.waitForSelector('#ranking [data-run]');
    const labelsShown = await p.locator('#ranking tbody td:nth-child(2)', {hasText: 'PWNED'}).count();
    await p.locator('[data-hist]').first().click();
    await p.waitForSelector('#histTable tbody tr');
    await p.click('[data-tab=compare]');
    for (const cb of await p.locator('#cmpPick input').all()) await cb.check();
    const compared = await p.locator('#cmpTable th', {hasText: 'PWNED'}).count();
    await p.click('[data-tab=devices]');
    await p.waitForSelector('#deviceTable [data-revoke]');
    const devices = await p.locator('#deviceTable tbody tr').count();
    await p.waitForTimeout(300);
    const res = await p.evaluate(() => ({pwned: window.PWNED === 1,
      injected: document.querySelectorAll('main img, main svg').length}));
    console.log(JSON.stringify({...res, labelsShown, compared, devices}));
  } finally { await b.close(); }
})().catch(e => { console.error(e); process.exit(1); });
