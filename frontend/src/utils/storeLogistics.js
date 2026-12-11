import { storeConfig } from '../data/store-config.js';
import { formatPkr } from './money.js';
import { fetchPublicStoreSettings } from './api.js';

let cachedSettings = null;
let pendingSettings = null;

function isValidStoreSettings(s) {
  return Boolean(
    s && typeof s === 'object'
    && ('brand_name' in s || 'shipping_rules_configured' in s || 'standard_shipping_fee_minor' in s)
  );
}

/**
 * Return the most recently fetched valid public store settings synchronously, if available.
 */
export function getCachedStoreSettings() {
  return cachedSettings;
}

/**
 * Coalesce public store-settings fetches across components without re-requesting on every drawer/modal open.
 */
export function loadPublicStoreSettings() {
  if (cachedSettings) return Promise.resolve(cachedSettings);
  if (!pendingSettings) {
    pendingSettings = Promise.resolve()
      .then(() => fetchPublicStoreSettings())
      .then(s => {
        if (isValidStoreSettings(s)) cachedSettings = s;
        return cachedSettings;
      })
      .catch(() => cachedSettings)
      .finally(() => { pendingSettings = null; });
  }
  return pendingSettings;
}

const APPAREL_SWATCHES = [
  ['black', '#1A1C19'],
  ['onyx', '#181A18'],
  ['charcoal', '#3B3E3B'],
  ['graphite', '#4B4E4B'],
  ['slate', '#5B6470'],
  ['grey', '#8C8F8B'],
  ['gray', '#8C8F8B'],
  ['silver', '#C4C7C2'],
  ['white', '#FAF9F5'],
  ['ivory', '#F6F4EA'],
  ['cream', '#F2EDE0'],
  ['ecru', '#EAE4D3'],
  ['oatmeal', '#DFD8C8'],
  ['beige', '#D8CEBA'],
  ['sand', '#CFC2A9'],
  ['khaki', '#B5A888'],
  ['camel', '#B8926A'],
  ['tan', '#B38B67'],
  ['taupe', '#8F8174'],
  ['brown', '#614836'],
  ['chocolate', '#473224'],
  ['espresso', '#36251C'],
  ['olive', '#556041'],
  ['moss', '#4B5B40'],
  ['sage', '#7F8F77'],
  ['forest', '#1E4635'],
  ['emerald', '#145C44'],
  ['green', '#2E5E44'],
  ['teal', '#1F5A5B'],
  ['navy', '#1D2D44'],
  ['midnight', '#192236'],
  ['indigo', '#2E3B5B'],
  ['cobalt', '#264985'],
  ['blue', '#3D618C'],
  ['sky', '#7CA0BE'],
  ['denim', '#476382'],
  ['burgundy', '#66232E'],
  ['maroon', '#6A2229'],
  ['wine', '#5D1F2A'],
  ['oxblood', '#521A22'],
  ['rust', '#9A432A'],
  ['terracotta', '#AD553A'],
  ['red', '#9E2A2B'],
  ['mustard', '#C9962B'],
  ['yellow', '#D9B243'],
  ['gold', '#C59B38'],
  ['orange', '#C86D36'],
  ['peach', '#DF9D83'],
  ['rose', '#B9787B'],
  ['pink', '#CFA0A4'],
  ['plum', '#5B344D'],
  ['purple', '#63446E'],
  ['lavender', '#9E8FB2'],
];

/**
 * Resolve a natural muted swatch color for a garment shade label, or null if unmatched.
 * @param {string} label
 * @returns {string|null}
 */
export function resolveColorSwatch(label) {
  if (!label || typeof label !== 'string') return null;
  const normalized = label.trim().toLowerCase();
  if (!normalized) return null;
  for (const [token, hex] of APPAREL_SWATCHES) {
    if (normalized === token) return hex;
  }
  for (const [token, hex] of APPAREL_SWATCHES) {
    if (normalized.includes(token)) return hex;
  }
  return null;
}

/**
 * Derive honest customer-facing delivery and payment copy from live store settings and capabilities.
 * Falls back cleanly to pre-launch storeConfig defaults when checkout is disabled.
 * @param {Object|null} settings
 * @param {Object|null} caps
 */
export function buildLiveLogistics(settings, caps) {
  const checkoutOpen = Boolean(caps?.checkoutEnabled || caps?.checkout_enabled);
  const methods = Array.isArray(caps?.paymentMethods)
    ? caps.paymentMethods
    : (Array.isArray(caps?.payment_methods) ? caps.payment_methods : []);

  const hasSettings = Boolean(settings && typeof settings === 'object');
  const coverage = settings?.shipping_coverage_area || null;
  const karachiFeeMinor = settings?.karachi_shipping_fee_minor;
  const feeMinor = settings?.standard_shipping_fee_minor;
  const thresholdMinor = settings?.free_shipping_threshold_minor;

  let shippingHeadline = storeConfig.shippingInfo.standardRate;
  let deliveryDetail = storeConfig.shippingInfo.standardTime;
  let dispatchDetail = storeConfig.shippingInfo.dispatchTime;
  let returnDetail = storeConfig.shippingInfo.returnPolicy;

  if (checkoutOpen) {
    const areaText = coverage || 'Nationwide';
    const hasZoneSplit = typeof karachiFeeMinor === 'number' && typeof feeMinor === 'number' && karachiFeeMinor !== feeMinor;
    const feeText = hasZoneSplit
      ? `Karachi ${formatPkr(karachiFeeMinor)} · Other cities ${formatPkr(feeMinor)}`
      : (feeMinor === 0
        ? 'Complimentary shipping'
        : (typeof feeMinor === 'number' && feeMinor > 0 ? `${formatPkr(feeMinor)} flat shipping` : 'Standard courier rate applies at checkout'));

    shippingHeadline = coverage ? `${areaText} Delivery · ${feeText}` : feeText;
    if (typeof thresholdMinor === 'number' && thresholdMinor > 0) {
      shippingHeadline += ` (Complimentary over ${formatPkr(thresholdMinor)})`;
    }

    const deliveryFaq = Array.isArray(settings?.faq_items)
      ? settings.faq_items.find(f => f.is_enabled !== false && (f.category === 'Delivery' || f.id === 'faq_del_1'))
      : null;

    if (settings?.delivery_policy) {
      deliveryDetail = settings.delivery_policy;
    } else if (deliveryFaq?.answer) {
      deliveryDetail = deliveryFaq.answer;
    } else {
      deliveryDetail = `${areaText} courier delivery (${feeText})`;
    }

    dispatchDetail = 'Orders are verified and handed to courier once confirmed.';
  } else if (hasSettings && settings?.delivery_policy) {
    deliveryDetail = settings.delivery_policy;
  }

  const returnFaq = Array.isArray(settings?.faq_items)
    ? settings.faq_items.find(f => f.is_enabled !== false && (f.category === 'Returns' || f.id === 'faq_ret_3'))
    : null;
  if (hasSettings && settings?.return_policy) {
    returnDetail = settings.return_policy;
  } else if (checkoutOpen && returnFaq?.answer) {
    returnDetail = returnFaq.answer;
  }

  let paymentHeadline = 'Payment options appear at checkout';
  if (checkoutOpen && methods.length > 0) {
    const labels = [];
    if (methods.includes('cod')) labels.push('Cash on Delivery (COD)');
    if (methods.includes('bank_transfer')) labels.push('Bank Transfer');
    if (labels.length > 0) {
      paymentHeadline = `${labels.join(' & ')} available`;
    }
  }

  return {
    checkoutOpen,
    shippingHeadline,
    paymentHeadline,
    deliveryDetail,
    dispatchDetail,
    returnDetail,
  };
}

