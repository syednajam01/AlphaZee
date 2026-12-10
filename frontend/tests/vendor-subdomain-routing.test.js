import test from 'node:test';
import assert from 'node:assert/strict';
import {
  isVendorSubdomain,
  normalizeVendorSubdomainPath,
  vendorStorefrontUrl,
} from '../src/utils/vendorRouting.js';

test('isVendorSubdomain detects vendor.* hosts only', () => {
  assert.equal(isVendorSubdomain('vendor.alphazee.tech'), true);
  assert.equal(isVendorSubdomain('VENDOR.AlphaZee.tech'), true);
  assert.equal(isVendorSubdomain('vendor.localhost'), true);
  assert.equal(isVendorSubdomain('alphazee.tech'), false);
  assert.equal(isVendorSubdomain('admin.alphazee.tech'), false);
  assert.equal(isVendorSubdomain('vendor'), false);
  assert.equal(isVendorSubdomain('vendor.'), false);
});

test('normalizeVendorSubdomainPath strips /vendor prefix on vendor subdomain', () => {
  assert.equal(normalizeVendorSubdomainPath('/vendor', '', 'vendor.alphazee.tech'), '/');
  assert.equal(normalizeVendorSubdomainPath('/vendor/', '?q=hoodie', 'vendor.alphazee.tech'), '/?q=hoodie');
  assert.equal(normalizeVendorSubdomainPath('/vendor/stock', '', 'vendor.alphazee.tech'), '/stock');
  assert.equal(normalizeVendorSubdomainPath('/', '', 'vendor.alphazee.tech'), null);
  assert.equal(normalizeVendorSubdomainPath('/vendor', '', 'alphazee.tech'), null);
});

test('vendorStorefrontUrl links back to root storefront from vendor subdomain', () => {
  assert.equal(vendorStorefrontUrl({ protocol: 'https:', hostname: 'vendor.alphazee.tech', port: '' }), 'https://alphazee.tech/');
  assert.equal(vendorStorefrontUrl({ protocol: 'http:', hostname: 'vendor.localhost', port: '13000' }), 'http://localhost:13000/');
  assert.equal(vendorStorefrontUrl({ protocol: 'https:', hostname: 'alphazee.tech', port: '' }), '/');
});
