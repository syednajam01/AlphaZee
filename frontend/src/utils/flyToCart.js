export const FLY_START_EVENT = 'alphazee:fly-to-cart-start';
export const FLY_LAND_EVENT = 'alphazee:fly-to-cart-land';
export const FLY_DURATION_MS = 650;
const MAX_ACTIVE_FLYERS = 5;

function isSafeImageUrl(url) {
  if (typeof url !== 'string') return false;
  const trimmed = url.trim();
  return trimmed.startsWith('/') || trimmed.startsWith('https://') || trimmed.startsWith('http://');
}

function getOrCreateLayer() {
  let layer = document.getElementById('fly-to-cart-layer');
  if (!layer) {
    layer = document.createElement('div');
    layer.id = 'fly-to-cart-layer';
    layer.className = 'fly-to-cart-layer';
    layer.setAttribute('aria-hidden', 'true');
    document.body.appendChild(layer);
  }
  return layer;
}

function createFlyToken(imageUrl) {
  const token = document.createElement('div');
  token.className = 'fly-to-cart-token';

  if (isSafeImageUrl(imageUrl)) {
    const img = document.createElement('img');
    img.className = 'fly-to-cart-thumb';
    img.src = imageUrl.trim();
    img.alt = '';
    img.decoding = 'async';
    token.appendChild(img);
  } else {
    const bag = document.createElement('span');
    bag.className = 'fly-to-cart-bag-fallback';
    bag.innerHTML =
      '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4Z"/><path d="M3 6h18M8 10a4 4 0 0 0 8 0"/></svg>';
    token.appendChild(bag);
  }

  const crest = document.createElement('span');
  crest.className = 'fly-to-cart-crest';
  crest.innerHTML =
    '<svg width="10" height="10" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 21.35l-1.45-1.32C5.4 15.36 2 12.28 2 8.5 2 5.42 4.42 3 7.5 3c1.74 0 3.41.81 4.5 2.09C13.09 3.81 14.76 3 16.5 3 19.58 3 22 5.42 22 8.5c0 3.78-3.4 6.86-8.55 11.54L12 21.35z"/></svg>';
  token.appendChild(crest);
  return token;
}

function readRect(el) {
  if (!el || typeof el.getBoundingClientRect !== 'function') return null;
  const r = el.getBoundingClientRect();
  if (!r || (r.width === 0 && r.height === 0)) return null;
  return r;
}

function easeInOutCubic(t) {
  return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
}

/**
 * Launch a non-blocking curved flight from a product CTA button to the navbar cart button.
 * Fires FLY_START_EVENT immediately so a collapsed navbar can open to accept the item,
 * and fires FLY_LAND_EVENT when the token reaches #btn-cart.
 */
export function flyToCart({ sourceEl, sourceRect, imageUrl } = {}) {
  if (typeof window === 'undefined' || typeof document === 'undefined') return;

  const reducedMotion =
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  window.dispatchEvent(
    new CustomEvent(FLY_START_EVENT, {
      detail: { reducedMotion, durationMs: reducedMotion ? 160 : FLY_DURATION_MS },
    })
  );

  const startRect = sourceRect && (sourceRect.width > 0 || sourceRect.height > 0)
    ? sourceRect
    : readRect(sourceEl);

  const emitLand = () => {
    window.dispatchEvent(new CustomEvent(FLY_LAND_EVENT));
  };

  if (reducedMotion || !startRect || typeof window.requestAnimationFrame !== 'function') {
    setTimeout(emitLand, reducedMotion ? 160 : 50);
    return;
  }

  const layer = getOrCreateLayer();
  while (layer.children.length >= MAX_ACTIVE_FLYERS) {
    layer.firstElementChild?.remove();
  }

  const token = createFlyToken(imageUrl);
  layer.appendChild(token);

  const sx = startRect.left + startRect.width / 2;
  const sy = startRect.top + startRect.height / 2;

  let lastTarget = readRect(document.getElementById('btn-cart'));
  const vw = window.innerWidth || 390;
  const fallbackTx = vw - 64;
  const fallbackTy = 36;

  let startTs = 0;
  const step = (now) => {
    if (!startTs) startTs = now;
    const elapsed = now - startTs;
    const raw = Math.min(1, elapsed / FLY_DURATION_MS);
    const u = easeInOutCubic(raw);

    const liveTarget = readRect(document.getElementById('btn-cart'));
    if (liveTarget) lastTarget = liveTarget;

    const tx = lastTarget ? lastTarget.left + lastTarget.width / 2 : fallbackTx;
    const ty = lastTarget ? lastTarget.top + lastTarget.height / 2 : fallbackTy;

    // Curve inward toward screen center so vertical mobile & angled desktop arcs both look natural
    const inwardShift = sx > tx ? -Math.min(72, vw * 0.16) : Math.min(72, vw * 0.16);
    const cx = Math.max(28, Math.min(vw - 28, (sx + tx) / 2 + inwardShift));
    const cy = Math.max(18, Math.min(sy, ty) - Math.max(56, Math.abs(sy - ty) * 0.22));

    const oneMinusU = 1 - u;
    const x = oneMinusU * oneMinusU * sx + 2 * oneMinusU * u * cx + u * u * tx;
    const y = oneMinusU * oneMinusU * sy + 2 * oneMinusU * u * cy + u * u * ty;

    const scale = raw < 0.25 ? 0.55 + (raw / 0.25) * 0.57 : 1.12 - ((raw - 0.25) / 0.75) * 0.72;
    const opacity = raw > 0.86 ? Math.max(0, 1 - (raw - 0.86) / 0.14) : 1;
    const rot = (raw - 0.5) * -14;

    token.style.transform = `translate3d(${x.toFixed(1)}px, ${y.toFixed(1)}px, 0) translate(-50%, -50%) scale(${scale.toFixed(3)}) rotate(${rot.toFixed(1)}deg)`;
    token.style.opacity = opacity.toFixed(3);

    if (raw < 1) {
      window.requestAnimationFrame(step);
    } else {
      token.remove();
      emitLand();
    }
  };

  window.requestAnimationFrame(step);
}

