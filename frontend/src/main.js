import './styles/main.css';
import { initApp as initStorefrontApp } from './app.js';
import { startStorefront } from './utils/startup.js';
import { initStorefrontTheme } from './utils/theme.js';
import { isAdminSubdomain } from './utils/adminRouting.js';
import { isVendorSubdomain } from './utils/vendorRouting.js';

initStorefrontTheme();

if (import.meta.env.VITE_CHECKOUT_LAB === 'true') {
  const notice = document.createElement('div');
  notice.setAttribute('role', 'status');
  notice.className = 'checkout-lab-notice';
  notice.textContent = 'SAMPLE CHECKOUT LAB — simulated orders and payment verification only. Do not transfer real money.';
  document.body.prepend(notice);

  const updateNoticeHeight = () => {
    const h = notice.offsetHeight || 0;
    document.documentElement.style.setProperty('--lab-notice-height', `${h}px`);
  };
  updateNoticeHeight();
  window.addEventListener('resize', updateNoticeHeight);
  if (typeof ResizeObserver !== 'undefined') {
    new ResizeObserver(updateNoticeHeight).observe(notice);
  }
}

// Remote typography must not hold up a usable local store/dashboard.
const fonts = document.getElementById('brand-fonts');
if (fonts?.sheet) fonts.media = 'all';
else fonts?.addEventListener('load', () => { fonts.media = 'all'; }, { once: true });

startStorefront(() => {
  const path = window.location.pathname;
  if (isAdminSubdomain() || path === '/admin' || path.startsWith('/admin/')) {
    return import('./components/AdminDashboard.js').then(module => ({ initApp: module.initAdminDashboard }));
  }
  if (isVendorSubdomain() || path === '/vendor' || path.startsWith('/vendor/')) {
    return import('./components/VendorPortal.js').then(module => ({ initApp: module.initVendorPortal }));
  }
  return Promise.resolve({ initApp: initStorefrontApp });
});
