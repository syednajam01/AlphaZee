import { test } from 'node:test';
import assert from 'node:assert/strict';
import { act } from 'react';
import { installDom } from '../react-tests/dom.js';
import { createHeader } from '../src/components/Header.js';
import { createProductPage } from '../src/components/ProductPage.js';
import { FLY_LAND_EVENT, FLY_START_EVENT } from '../src/utils/flyToCart.js';
import { cart } from '../src/utils/cart.js';

test('closed compact navbar wakes on fly-start, catches on fly-land, and re-collapses after dwell', async () => {
  installDom();
  globalThis.fetch = async () => ({ ok: true, json: async () => ({}) });

  let header;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  await act(async () => {
    header = createHeader({ onCart: () => {}, onMenu: () => {}, onCatalog: () => {}, onTrack: () => {} });
    document.body.appendChild(header);
  });
  globalThis.IS_REACT_ACT_ENVIRONMENT = false;

  // Wait past IDLE_TIMEOUT_MS (2000ms) so navbar enters compact closed state
  await new Promise(resolve => setTimeout(resolve, 2150));
  assert.equal(header.dataset.navState, 'compact', 'navbar should collapse to compact after 2s idle');

  await act(async () => {
    window.dispatchEvent(new CustomEvent(FLY_START_EVENT, { detail: { durationMs: 650 } }));
  });
  assert.notEqual(header.dataset.navState, 'compact', 'closed navbar must open to accept flying item');

  await act(async () => {
    window.dispatchEvent(new CustomEvent(FLY_LAND_EVENT));
  });
  await new Promise(resolve => setTimeout(resolve, 40));
  const cartBtn = document.getElementById('btn-cart');
  const badge = document.getElementById('header-cart-count');
  assert.ok(cartBtn.classList.contains('is-catching'), 'cart button should show catch bounce');
  assert.ok(badge.classList.contains('is-popping'), 'cart badge should pop on catch');

  // After ~850ms catch dwell, navbar woken from compact should collapse back to compact
  await new Promise(resolve => setTimeout(resolve, 950));
  assert.equal(header.dataset.navState, 'compact', 'navbar should re-collapse back to compact after catch');

  header.destroy();
});

test('ProductPage validates size before flying and never locks page scrolling on add', async () => {
  installDom();
  cart.clear();
  const sampleProduct = {
    id: 'tee-1',
    slug: 'tee-1',
    title: 'Editorial Tee',
    image_url: '/api/v1/media/abc/content',
    variants: [
      { id: 101, sku: 'T1-S', size: 'S', color: 'Black', availability: 'available', price_minor: 250000 },
      { id: 102, sku: 'T1-M', size: 'M', color: 'Black', availability: 'available', price_minor: 250000 },
    ],
  };
  globalThis.fetch = async url => ({
    ok: String(url).includes('/products/tee-1'),
    json: async () => sampleProduct,
  });

  let flyStarts = 0;
  let flyLands = 0;
  const onStart = () => { flyStarts += 1; };
  const onLand = () => { flyLands += 1; };
  window.addEventListener(FLY_START_EVENT, onStart);
  window.addEventListener(FLY_LAND_EVENT, onLand);

  const page = createProductPage({ onAddedToCart: () => {}, onNavigate: () => {} });
  document.body.appendChild(page.element);
  await page.load('tee-1');

  // Missing size -> must not animate
  page.element.querySelector('#btn-add-to-cart').click();
  assert.equal(flyStarts, 0, 'must not trigger fly animation without size selection');

  // Select size M and click Add to Shopping Bag
  page.element.querySelector('[data-option-size="M"]').click();
  page.element.querySelector('#btn-add-to-cart').click();
  assert.equal(flyStarts, 1, 'valid add must dispatch fly-to-cart start');
  assert.equal(document.body.style.overflow, '', 'page scrolling must remain unlocked');
  assert.equal(cart.getState().count, 1);

  await new Promise(resolve => setTimeout(resolve, 120));
  assert.equal(flyLands, 1, 'fly-to-cart must emit landing event');

  window.removeEventListener(FLY_START_EVENT, onStart);
  window.removeEventListener(FLY_LAND_EVENT, onLand);
  page.destroy();
});

