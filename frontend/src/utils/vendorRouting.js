function currentHostname(hostname) {
  if (typeof hostname === 'string') return hostname.trim().toLowerCase();
  if (typeof window !== 'undefined' && window.location?.hostname) {
    return window.location.hostname.trim().toLowerCase();
  }
  return '';
}

export function isVendorSubdomain(hostname) {
  const host = currentHostname(hostname);
  return host.startsWith('vendor.') && host.length > 'vendor.'.length;
}

export function normalizeVendorSubdomainPath(pathname, search = '', hostname) {
  if (!isVendorSubdomain(hostname)) return null;
  const raw = String(pathname || '');
  if (raw === '/vendor' || raw === '/vendor/') return `/${search || ''}`;
  if (raw.startsWith('/vendor/')) return `${raw.slice('/vendor'.length)}${search || ''}`;
  return null;
}

export function vendorStorefrontUrl(locationObj) {
  const loc = locationObj || (typeof window !== 'undefined' ? window.location : null);
  const host = currentHostname(loc?.hostname);
  if (!isVendorSubdomain(host)) return '/';
  const protocol = loc?.protocol || 'https:';
  const rootHost = host.slice('vendor.'.length);
  const port = loc?.port ? `:${loc.port}` : '';
  return `${protocol}//${rootHost}${port}/`;
}
