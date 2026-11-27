import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { resolveColorSwatch, buildLiveLogistics } from '../src/utils/storeLogistics.js';
import { storeConfig } from '../src/data/store-config.js';

describe('PDP Logistics & Swatch Helpers', () => {
  it('resolves muted luxury swatch hex colors safely and returns null for unknown names', () => {
    assert.equal(resolveColorSwatch('green'), '#2E5E44');
    assert.equal(resolveColorSwatch('Forest Green'), '#1E4635');
    assert.equal(resolveColorSwatch('Yellow'), '#D9B243');
    assert.equal(resolveColorSwatch('charcoal'), '#3B3E3B');
    assert.equal(resolveColorSwatch('Custom Mystery Shade'), null);
    assert.equal(resolveColorSwatch(''), null);
  });

  it('keeps pre-launch fallback copy when checkout is disabled', () => {
    const logistics = buildLiveLogistics(
      { shipping_coverage_area: 'All Pakistan', standard_shipping_fee_minor: 20000 },
      { checkoutEnabled: false, paymentMethods: [] }
    );
    assert.equal(logistics.checkoutOpen, false);
    assert.equal(logistics.shippingHeadline, storeConfig.shippingInfo.standardRate);
    assert.equal(logistics.dispatchDetail, storeConfig.shippingInfo.dispatchTime);
  });

  it('derives accurate shipping rate and active payment methods when checkout is enabled', () => {
    const logistics = buildLiveLogistics(
      {
        shipping_coverage_area: 'All Pakistan',
        standard_shipping_fee_minor: 20000,
        free_shipping_threshold_minor: null,
        faq_items: [
          { id: 'faq_del_1', category: 'Delivery', is_enabled: true, answer: '2 to 4 working days nationwide.' },
          { id: 'faq_ret_3', category: 'Returns', is_enabled: true, answer: '7-day return & exchange window.' }
        ]
      },
      { checkoutEnabled: true, paymentMethods: ['cod', 'bank_transfer'] }
    );
    assert.equal(logistics.checkoutOpen, true);
    assert.match(logistics.shippingHeadline, /All Pakistan Delivery/);
    assert.match(logistics.shippingHeadline, /PKR 200 flat shipping/);
    assert.match(logistics.paymentHeadline, /Cash on Delivery \(COD\) & Bank Transfer available/);
    assert.equal(logistics.deliveryDetail, '2 to 4 working days nationwide.');
    assert.equal(logistics.returnDetail, '7-day return & exchange window.');
  });
});

