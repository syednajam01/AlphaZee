import { animate } from 'motion';

function prefersReducedMotion() {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return true;
  }
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/**
 * Bounded stagger entrance for catalog grid cards (collections & products).
 * Only animates cards at index >= startIndex so "Load More" never re-animates existing cards.
 * Safe in jsdom/unit tests and respects prefers-reduced-motion.
 */
export function animateCatalogCards(cards, { startIndex = 0 } = {}) {
  if (!cards || cards.length === 0) return;
  if (typeof window === 'undefined' || prefersReducedMotion()) return;

  const list = Array.from(cards);
  list.forEach((card, idx) => {
    if (idx < startIndex || !card) return;
    const relativeIdx = idx - startIndex;
    const delay = Math.min(relativeIdx, 7) * 0.035;
    try {
      animate(
        card,
        { opacity: [0, 1], transform: ['translateY(10px)', 'translateY(0px)'] },
        { duration: 0.28, delay, ease: [0.22, 1, 0.36, 1] }
      );
    } catch {
      // No-op in headless/non-WAAPI environments
    }
  });
}

/**
 * Scroll-triggered bounded stagger reveal for Home page sections.
 * Fires once when the section enters the viewport; falls back immediately when
 * IntersectionObserver is unavailable or reduced-motion is enabled.
 */
export function observeAndAnimateCards(sectionEl, selector, opts = {}) {
  if (!sectionEl) return;
  const run = () => {
    const cards = sectionEl.querySelectorAll(selector);
    animateCatalogCards(cards, opts);
  };

  if (typeof window === 'undefined' || prefersReducedMotion() || typeof IntersectionObserver === 'undefined') {
    run();
    return;
  }

  const rect = typeof sectionEl.getBoundingClientRect === 'function' ? sectionEl.getBoundingClientRect() : null;
  if (rect && rect.top < (window.innerHeight || 900) * 0.92) {
    run();
    return;
  }

  let triggered = false;
  const observer = new IntersectionObserver(
    (entries) => {
      if (triggered) return;
      for (const entry of entries) {
        if (entry.isIntersecting) {
          triggered = true;
          observer.disconnect();
          run();
          break;
        }
      }
    },
    { threshold: 0.1, rootMargin: '0px 0px -32px 0px' }
  );
  observer.observe(sectionEl);
}

