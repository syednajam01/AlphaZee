const assert = require('node:assert/strict');
const { chromium } = require('playwright');

const origin = 'http://127.0.0.1:13001';
const exportsPath = '/api/v1/admin/reports/orders/exports';

async function main() {
  const capabilities = await fetch(`${origin}/api/v1/storefront/capabilities`).then(response => response.json());
  assert.equal(capabilities.test_mode, true, 'Use the isolated checkout lab');
  const username = process.env.SAMPLE_REPORT_USER;
  const password = process.env.SAMPLE_REPORT_PASSWORD;
  assert(username?.startsWith('sample_report_') && password, 'Use a disposable SAMPLE owner');
  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH });
  try {
    const context = await browser.newContext({ acceptDownloads: true });
    const page = await context.newPage();
    await page.goto(`${origin}/admin/reports`);
    await page.locator('#admin-username').fill(username);
    await page.locator('#admin-password').fill(password);
    await page.locator('#admin-login-submit').click();

    const [submitted] = await Promise.all([
      page.waitForResponse(response => response.url() === origin + exportsPath && response.request().method() === 'POST'),
      page.getByRole('button', { name: 'Prepare orders CSV' }).click(),
    ]);
    assert.equal(submitted.status(), 202);
    const job = await submitted.json();
    assert.equal(job.state, 'queued');

    // Drop the first status request in a second tab. Its next poll must recover.
    const recovered = await context.newPage();
    let statusLost = false;
    await recovered.route(origin + exportsPath, route => {
      if (route.request().method() === 'GET' && !statusLost) {
        statusLost = true;
        return route.abort('failed');
      }
      return route.continue();
    });
    await recovered.goto(`${origin}/admin/reports`);
    const [download] = await Promise.all([
      recovered.waitForEvent('download'),
      recovered.locator(`a[href$="/${job.id}/download"]`).click(),
    ]);
    assert(statusLost);
    assert.equal(await download.failure(), null);
    const chunks = [];
    for await (const part of await download.createReadStream()) chunks.push(part);
    const rows = Buffer.concat(chunks).toString('utf8').trimEnd().split('\r\n');
    assert.equal(rows.length, 3);
    assert(rows[0].startsWith('Order Number,'));
    assert(rows.slice(1).every(row => row.startsWith('SAMPLE-REPORT-')));
    process.stdout.write('PASS: order CSV queued, recovered after status request loss in a fresh tab, and downloaded through the owner portal\n');
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  process.stderr.write(`${error.message}\n`);
  process.exitCode = 1;
});
