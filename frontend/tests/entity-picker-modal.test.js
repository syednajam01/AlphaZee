import test from 'node:test';
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
import {
  normalizeSearchQuery,
  openMediaPickerModal,
  openCollectionPickerModal,
} from '../src/components/admin/EntityPickerModal.js';

function setupDom() {
  const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'https://admin.alphazee.tech/' });
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  return dom;
}

const wait = ms => new Promise(resolve => setTimeout(resolve, ms));

test('normalizeSearchQuery trims and collapses repeated whitespace', () => {
  assert.equal(normalizeSearchQuery('   '), '');
  assert.equal(normalizeSearchQuery('  hoodie   black  '), 'hoodie black');
  assert.equal(normalizeSearchQuery(null), '');
});

test('openMediaPickerModal loads recent 20, debounces rapid typing, ignores stale responses, and selects with thumbnail', async () => {
  setupDom();
  const calls = [];
  let resolveSlow;
  const recentAssets = Array.from({ length: 20 }, (_, i) => ({
    id: `asset-${i + 1}`,
    original_name: `photo-${i + 1}.jpg`,
    kind: 'image',
    byte_size: 1024 * 200,
    url: `/api/v1/media/asset-${i + 1}/content`,
  }));

  const fetchMedia = params => {
    calls.push(params);
    if (params.q === 'ho') {
      return new Promise(resolve => { resolveSlow = resolve; });
    }
    if (params.q === 'hoodie') {
      return Promise.resolve({
        assets: [{
          id: 'asset-hoodie',
          original_name: 'heavy-hoodie.jpg',
          kind: 'image',
          byte_size: 1024 * 500,
          url: '/api/v1/media/asset-hoodie/content',
        }],
        total: 1,
      });
    }
    return Promise.resolve({ assets: recentAssets, total: 245 });
  };

  let picked = null;
  const knownAssets = new Map();
  openMediaPickerModal({
    title: 'Select Card Front Image',
    kind: 'image',
    fetchMedia,
    knownAssets,
    onSelect: asset => { picked = asset; },
  });

  await wait(20);
  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0], { page: 1, page_size: 20, kind: 'image' });
  assert.equal(document.querySelectorAll('.picker-item-row').length, 20);
  assert.ok(document.querySelector('.picker-item-thumb[loading="lazy"]'));

  const input = document.querySelector('.picker-search-input');
  // Rapidly type 'h' then 'ho' within debounce window: should only fire once for 'ho'
  for (const val of ['h', 'ho']) {
    input.value = val;
    input.dispatchEvent(new window.Event('input'));
  }
  assert.equal(calls.length, 1);
  await wait(320);
  assert.equal(calls.length, 2);
  assert.equal(calls[1].q, 'ho');

  // Now type 'hoodie' and press Enter before 'ho' resolves
  input.value = 'hoodie';
  input.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
  await wait(20);
  assert.equal(calls.length, 3);
  assert.equal(calls[2].q, 'hoodie');

  // Stale 'ho' resolves late -> must NOT overwrite 'hoodie' results
  resolveSlow({
    assets: [{ id: 'stale', original_name: 'stale-result.jpg', kind: 'image', url: '/stale.jpg' }],
    total: 1,
  });
  await wait(20);
  const rows = [...document.querySelectorAll('.picker-item-name')].map(n => n.textContent);
  assert.deepEqual(rows, ['heavy-hoodie.jpg']);

  // Clearing search restores cached top 20 without an extra network call
  document.querySelector('.picker-search-clear').click();
  await wait(20);
  assert.equal(calls.length, 3);
  assert.equal(document.querySelectorAll('.picker-item-row').length, 20);

  // Clicking an item selects it and closes modal
  document.querySelector('[data-asset-id="asset-1"]').click();
  assert.equal(picked?.id, 'asset-1');
  assert.equal(knownAssets.has('asset-1'), true);
  assert.equal(document.querySelector('.picker-modal-overlay'), null);
});

test('openCollectionPickerModal caps visible list at 20, searches, and preserves selections across searches', async () => {
  setupDom();
  const collections = Array.from({ length: 45 }, (_, i) => ({
    id: `col-${i + 1}`,
    name: i === 38 ? 'Winter Drops' : `Collection ${i + 1}`,
    slug: i === 38 ? 'winter-drops' : `collection-${i + 1}`,
    is_active: true,
    image_url: '',
  }));

  let applied = null;
  openCollectionPickerModal({
    collections,
    selectedIds: ['col-2'],
    onConfirm: ids => { applied = ids; },
  });

  assert.equal(document.querySelectorAll('.picker-item-row').length, 20);
  const input = document.querySelector('.picker-search-input');
  input.value = 'winter';
  input.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));

  const names = [...document.querySelectorAll('.picker-item-name')].map(n => n.textContent.trim());
  assert.deepEqual(names, ['Winter Drops']);

  const cb = document.querySelector('.picker-checkbox');
  cb.checked = true;
  cb.dispatchEvent(new window.Event('change', { bubbles: true }));

  document.querySelector('[data-picker-apply]').click();
  assert.deepEqual(applied, ['col-2', 'col-39']);
  assert.equal(document.querySelector('.picker-modal-overlay'), null);
});
