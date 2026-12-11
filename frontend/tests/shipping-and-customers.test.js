import test from 'node:test';
import assert from 'node:assert/strict';

import { buildLiveLogistics } from '../src/utils/storeLogistics.js';
import { adminSection } from '../src/utils/adminRouting.js';

test('buildLiveLogistics shows Karachi and Other Cities rates when configured', () => {
  const res = buildLiveLogistics(
    {
      shipping_coverage_area: 'All Pakistan',
      karachi_shipping_fee_minor: 20000,
      standard_shipping_fee_minor: 30000,
      free_shipping_threshold_minor: null,
    },
    { checkoutEnabled: true, paymentMethods: ['cod'] }
  );
  assert.match(res.shippingHeadline, /Karachi PKR 200/);
  assert.match(res.shippingHeadline, /Other cities PKR 300/);
});

test('adminRouting resolves customers section on path and admin subdomain', () => {
  assert.equal(adminSection('/admin/customers', 'alphazee.tech'), 'customers');
  assert.equal(adminSection('/customers', 'admin.alphazee.tech'), 'customers');
});
