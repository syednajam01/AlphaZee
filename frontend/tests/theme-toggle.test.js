import { test } from 'node:test';
import assert from 'node:assert/strict';
import { installDom } from '../react-tests/dom.js';
import { applyStorefrontTheme, getStorefrontTheme, initStorefrontTheme, toggleStorefrontTheme } from '../src/utils/theme.js';

test('storefront theme defaults to dark, toggles cleanly, and syncs theme-color meta', () => {
  installDom();
  const meta = document.createElement('meta');
  meta.name = 'theme-color';
  meta.content = '#10100E';
  document.head.appendChild(meta);

  assert.equal(initStorefrontTheme(), 'dark');
  assert.equal(document.documentElement.dataset.storefrontTheme, 'dark');
  assert.equal(meta.getAttribute('content'), '#10100E');

  assert.equal(toggleStorefrontTheme(), 'light');
  assert.equal(getStorefrontTheme(), 'light');
  assert.equal(document.documentElement.dataset.storefrontTheme, 'light');
  assert.equal(meta.getAttribute('content'), '#FAF9F5');

  assert.equal(applyStorefrontTheme('invalid'), 'dark');
  assert.equal(document.documentElement.dataset.storefrontTheme, 'dark');
});

