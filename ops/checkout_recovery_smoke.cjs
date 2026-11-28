const assert = require('node:assert/strict');
const { chromium } = require('playwright');

const origin = 'http://127.0.0.1:13001';

async function openCheckout(page) {
  const cart = page.locator('#cart-drawer');
  if (!(await cart.evaluate(element => element.classList.contains('is-open')))) {
    await page.locator('#btn-cart').click();
  }
  await page.locator('#btn-checkout').click();
  await page.locator('#checkout-modal').waitFor({ state: 'visible' });
}

async function main() {
  const capabilities = await fetch(`${origin}/api/v1/storefront/capabilities`).then(response => response.json());
  assert.equal(capabilities.test_mode, true, 'The independent checkout lab is required');
  assert.equal(capabilities.checkout_enabled, true);

  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH });
  try {
    const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
    const first = await context.newPage();
    await first.goto(`${origin}/products/sample-hardening-tee`);
    await first.locator('#btn-add-to-cart').click();
    await openCheckout(first);
    for (const [field, value] of Object.entries({
      'customer-name': 'SAMPLE Hardening Browser',
      'customer-phone': '03001234567',
      'shipping-address-1': 'SAMPLE Street',
      'shipping-city': 'Lahore',
      'shipping-province': 'Punjab',
    })) {
      await first.locator(`#input-${field}`).fill(value);
    }
    await first.locator('[name="payment_method"][value="cod"]').check();

    let committed;
    let submissions = 0;
    await context.route(`${origin}/api/v1/orders`, async route => {
      if (route.request().method() !== 'POST') return route.continue();
      submissions += 1;
      const response = await route.fetch();
      if (response.ok()) committed = await response.json();
      await route.abort('failed');
    });
    await first.locator('#btn-place-order').click();
    await first.getByRole('button', { name: /Confirm order/ }).click();
    await first.locator('#checkout-error-banner').waitFor({ state: 'visible' });
    assert(committed?.id, 'The API must commit before the browser loses the response');
    await first.close();

    const fresh = await context.newPage();
    await fresh.goto(`${origin}/products/sample-hardening-tee`);
    assert.equal(await fresh.evaluate(() => sessionStorage.getItem('alphazee_pending_checkout')), null);
    const [recovered] = await Promise.all([
      fresh.waitForResponse(response => response.url() === `${origin}/api/v1/orders/recover`),
      openCheckout(fresh),
    ]);
    assert.equal(recovered.status(), 200);
    const restored = await recovered.json();
    assert.equal(restored.id, committed.id);
    assert.equal(restored.access_code === committed.access_code, true, 'Checkout must reuse the original credential');
    await fresh.locator('#checkout-access-code').waitFor({ state: 'visible' });
    assert.equal(submissions, 1);
    const tracking = await context.request.get(`${origin}/api/v1/orders/${restored.order_number}`);
    assert.equal(tracking.status(), 200, 'Recovered browser session must allow order tracking');
    process.stdout.write('PASS: lost committed response recovered in a fresh Chromium tab with one order submission\n');
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  process.stderr.write(`${error.message}\n`);
  process.exitCode = 1;
});
