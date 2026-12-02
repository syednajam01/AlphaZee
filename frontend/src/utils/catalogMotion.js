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

