import { escapeHtml as esc, sanitizeMediaUrl } from '../../utils/dom.js';

const DEFAULT_LIMIT = 20;
const DEBOUNCE_MS = 280;

export function normalizeSearchQuery(raw) {
  return String(raw || '').trim().replace(/\s+/g, ' ');
}

function renderMediaThumb(asset) {
  const thumbUrl = asset.kind === 'video'
    ? sanitizeMediaUrl(asset.poster_url || '', '')
    : sanitizeMediaUrl(asset.url || '', '');
  if (thumbUrl) {
    return `<img src="${esc(thumbUrl)}" alt="" class="picker-item-thumb" loading="lazy" decoding="async">`;
  }
  if (asset.kind === 'video') {
    return `<span class="picker-item-thumb picker-item-thumb-icon" aria-hidden="true">
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="5 3 19 12 5 21 5 3"/></svg>
    </span>`;
  }
  return `<span class="picker-item-thumb picker-item-thumb-icon" aria-hidden="true">
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/></svg>
  </span>`;
}

function createModalShell({ title, subtitle, searchPlaceholder, footerHtml = '' }) {
  const overlay = document.createElement('div');
  overlay.className = 'admin-modal-overlay picker-modal-overlay';
  overlay.setAttribute('role', 'dialog');
  overlay.setAttribute('aria-modal', 'true');
  overlay.innerHTML = `
    <div class="admin-modal-card picker-modal-card">
      <div class="picker-modal-header">
        <div>
          <h3 class="picker-modal-title">${esc(title)}</h3>
          ${subtitle ? `<p class="picker-modal-subtitle">${esc(subtitle)}</p>` : ''}
        </div>
        <button type="button" class="btn btn-secondary btn-icon-only picker-modal-close" aria-label="Close" title="Close">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
        </button>
      </div>
      <div class="picker-search-bar">
        <svg class="picker-search-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>
        <input type="search" class="picker-search-input" placeholder="${esc(searchPlaceholder)}" autocomplete="off" spellcheck="false" maxlength="120">
        <button type="button" class="picker-search-clear" hidden aria-label="Clear search" title="Clear search">✕</button>
      </div>
      <div class="picker-meta-row" role="status" aria-live="polite"></div>
      <div class="picker-results-list"></div>
      ${footerHtml ? `<div class="picker-modal-footer">${footerHtml}</div>` : ''}
    </div>
  `;
  return overlay;
}

export function openMediaPickerModal({
  title = 'Select Media',
  kind = null,
  selectedId = '',
  allowClear = true,
  limit = DEFAULT_LIMIT,
  fetchMedia,
  knownAssets,
  onSelect,
}) {
  const overlay = createModalShell({
    title,
    subtitle: `Showing up to ${limit} most recently added ${kind ? `${kind} ` : ''}files. Search by filename for more.`,
    searchPlaceholder: `Search ${kind ? `${kind} ` : ''}filename…`,
    footerHtml: allowClear
      ? `<button type="button" class="btn btn-secondary btn-sm" data-picker-clear>Clear selection</button>
         <button type="button" class="btn btn-secondary btn-sm" data-picker-cancel>Cancel</button>`
      : `<button type="button" class="btn btn-secondary btn-sm" data-picker-cancel>Cancel</button>`,
  });
  document.body.appendChild(overlay);

  const input = overlay.querySelector('.picker-search-input');
  const clearSearchBtn = overlay.querySelector('.picker-search-clear');
  const metaEl = overlay.querySelector('.picker-meta-row');
  const listEl = overlay.querySelector('.picker-results-list');

  let closed = false;
  let debounceTimer = null;
  let requestSeq = 0;
  let lastSubmittedQuery = null;
  let cachedDefault = null;

  const cleanup = () => {
    if (closed) return;
    closed = true;
    if (debounceTimer) clearTimeout(debounceTimer);
    document.removeEventListener('keydown', onKeyDown);
    overlay.remove();
  };

  const onKeyDown = (event) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      cleanup();
    }
  };
  document.addEventListener('keydown', onKeyDown);

  overlay.addEventListener('click', (event) => {
    if (event.target === overlay) cleanup();
  });
  overlay.querySelector('.picker-modal-close')?.addEventListener('click', cleanup);
  overlay.querySelector('[data-picker-cancel]')?.addEventListener('click', cleanup);
  overlay.querySelector('[data-picker-clear]')?.addEventListener('click', () => {
    cleanup();
    onSelect?.(null);
  });

  function renderAssets(items, total, query) {
    if (closed) return;
    if (query) {
      metaEl.textContent = `${total} match${total === 1 ? '' : 'es'} for "${query}"${items.length < total ? ` (showing top ${items.length})` : ''}`;
    } else {
      metaEl.textContent = `Recent ${items.length} of ${total} ${kind ? `${kind} ` : ''}file${total === 1 ? '' : 's'}`;
    }
    if (!items.length) {
      listEl.innerHTML = `<div class="picker-empty-state">${query ? `No media matching "${esc(query)}".` : 'No media files found.'}</div>`;
      return;
    }
    listEl.innerHTML = items.map(asset => {
      const isSelected = String(asset.id) === String(selectedId || '');
      const sizeText = asset.byte_size ? `${(asset.byte_size / 1024 / 1024).toFixed(2)} MiB` : '';
      return `
        <button type="button" class="picker-item-row ${isSelected ? 'is-selected' : ''}" data-asset-id="${esc(asset.id)}">
          ${renderMediaThumb(asset)}
          <span class="picker-item-info">
            <span class="picker-item-name">${esc(asset.original_name || asset.id)}</span>
            <span class="picker-item-sub">${esc(asset.kind || 'file')}${sizeText ? ` · ${esc(sizeText)}` : ''}</span>
          </span>
          ${isSelected ? '<span class="picker-item-badge">Selected</span>' : ''}
        </button>
      `;
    }).join('');
    listEl.querySelectorAll('[data-asset-id]').forEach(btn => {
      btn.addEventListener('click', () => {
        const asset = items.find(a => String(a.id) === String(btn.dataset.assetId));
        if (asset && knownAssets) knownAssets.set(asset.id, asset);
        cleanup();
        if (asset) onSelect?.(asset);
      });
    });
  }

  async function runSearch(rawQuery, { force = false } = {}) {
    if (closed) return;
    const q = normalizeSearchQuery(rawQuery);
    if (!force && q === lastSubmittedQuery) return;
    lastSubmittedQuery = q;

    if (!q && cachedDefault) {
      renderAssets(cachedDefault.assets, cachedDefault.total, '');
      return;
    }

    const seq = ++requestSeq;
    metaEl.textContent = q ? `Searching "${q}"…` : 'Loading recent media…';
    if (!listEl.children.length) {
      listEl.innerHTML = '<div class="picker-empty-state">Loading…</div>';
    }
    try {
      const params = { page: 1, page_size: limit };
      if (kind) params.kind = kind;
      if (q) params.q = q;
      const data = await fetchMedia(params);
      if (closed || seq !== requestSeq) return;
      const items = data?.assets || [];
      const total = data?.total ?? items.length;
      if (knownAssets) items.forEach(a => knownAssets.set(a.id, a));
      if (!q) cachedDefault = { assets: items, total };
      renderAssets(items, total, q);
    } catch (err) {
      if (closed || seq !== requestSeq) return;
      metaEl.textContent = err?.message || 'Failed to load media.';
      listEl.innerHTML = '<div class="picker-empty-state picker-error">Could not load media. Try again.</div>';
    }
  }

  input.addEventListener('input', () => {
    const hasVal = input.value.length > 0;
    clearSearchBtn.hidden = !hasVal;
    if (debounceTimer) clearTimeout(debounceTimer);
    const q = normalizeSearchQuery(input.value);
    if (!q && cachedDefault) {
      lastSubmittedQuery = '';
      renderAssets(cachedDefault.assets, cachedDefault.total, '');
      return;
    }
    if (q === lastSubmittedQuery) return;
    debounceTimer = setTimeout(() => runSearch(input.value), DEBOUNCE_MS);
  });

  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      if (debounceTimer) clearTimeout(debounceTimer);
      runSearch(input.value, { force: true });
    }
  });

  clearSearchBtn.addEventListener('click', () => {
    input.value = '';
    clearSearchBtn.hidden = true;
    if (debounceTimer) clearTimeout(debounceTimer);
    runSearch('');
    input.focus();
  });

  runSearch('', { force: true });
  setTimeout(() => { if (!closed) input.focus(); }, 0);
  return { close: cleanup };
}

export function openCollectionPickerModal({
  title = 'Select Collections',
  collections = [],
  selectedIds = [],
  limit = DEFAULT_LIMIT,
  onConfirm,
}) {
  const overlay = createModalShell({
    title,
    subtitle: `Showing up to ${limit} collections. Search by name or slug to find more.`,
    searchPlaceholder: 'Search collections…',
    footerHtml: `
      <button type="button" class="btn btn-secondary btn-sm" data-picker-clear>Clear all</button>
      <div style="display: flex; gap: 8px;">
        <button type="button" class="btn btn-secondary btn-sm" data-picker-cancel>Cancel</button>
        <button type="button" class="btn btn-primary btn-sm" data-picker-apply>Apply Selection</button>
      </div>
    `,
  });
  document.body.appendChild(overlay);

  const input = overlay.querySelector('.picker-search-input');
  const clearSearchBtn = overlay.querySelector('.picker-search-clear');
  const metaEl = overlay.querySelector('.picker-meta-row');
  const listEl = overlay.querySelector('.picker-results-list');

  const workingSet = new Set((selectedIds || []).map(String));
  let closed = false;
  let debounceTimer = null;

  const cleanup = () => {
    if (closed) return;
    closed = true;
    if (debounceTimer) clearTimeout(debounceTimer);
    document.removeEventListener('keydown', onKeyDown);
    overlay.remove();
  };

  const onKeyDown = (event) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      cleanup();
    }
  };
  document.addEventListener('keydown', onKeyDown);

  overlay.addEventListener('click', (event) => {
    if (event.target === overlay) cleanup();
  });
  overlay.querySelector('.picker-modal-close')?.addEventListener('click', cleanup);
  overlay.querySelector('[data-picker-cancel]')?.addEventListener('click', cleanup);
  overlay.querySelector('[data-picker-clear]')?.addEventListener('click', () => {
    workingSet.clear();
    renderList(input.value);
  });
  overlay.querySelector('[data-picker-apply]')?.addEventListener('click', () => {
    const orderedIds = collections.filter(c => workingSet.has(String(c.id))).map(c => c.id);
    cleanup();
    onConfirm?.(orderedIds);
  });

  function renderList(rawQuery) {
    if (closed) return;
    const q = normalizeSearchQuery(rawQuery).toLowerCase();
    const matched = q
      ? collections.filter(c =>
        String(c.name || '').toLowerCase().includes(q)
        || String(c.slug || '').toLowerCase().includes(q))
      : [...collections].sort((a, b) => Number(workingSet.has(String(b.id))) - Number(workingSet.has(String(a.id))));
    const visible = matched.slice(0, limit);
    const total = matched.length;
    const selectedCount = workingSet.size;
    metaEl.textContent = q
      ? `${selectedCount} selected · ${total} match${total === 1 ? '' : 'es'} for "${normalizeSearchQuery(rawQuery)}"${visible.length < total ? ` (top ${visible.length})` : ''}`
      : `${selectedCount} selected · showing ${visible.length} of ${collections.length} collection${collections.length === 1 ? '' : 's'}`;

    if (!visible.length) {
      listEl.innerHTML = `<div class="picker-empty-state">${q ? `No collections matching "${esc(normalizeSearchQuery(rawQuery))}".` : 'No collections created yet.'}</div>`;
      return;
    }

    listEl.innerHTML = visible.map(col => {
      const checked = workingSet.has(String(col.id));
      const thumbUrl = sanitizeMediaUrl(col.image_url || '', '');
      return `
        <label class="picker-item-row picker-item-check ${checked ? 'is-selected' : ''}">
          <input type="checkbox" class="picker-checkbox" value="${esc(col.id)}" ${checked ? 'checked' : ''}>
          ${thumbUrl
            ? `<img src="${esc(thumbUrl)}" alt="" class="picker-item-thumb" loading="lazy" decoding="async">`
            : `<span class="picker-item-thumb picker-item-thumb-icon" aria-hidden="true">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>
              </span>`}
          <span class="picker-item-info">
            <span class="picker-item-name">${esc(col.name)}${col.is_active ? '' : ' <em class="chip-inactive">(inactive)</em>'}</span>
            ${col.slug ? `<span class="picker-item-sub">/${esc(col.slug)}</span>` : ''}
          </span>
        </label>
      `;
    }).join('');

    listEl.querySelectorAll('.picker-checkbox').forEach(cb => {
      cb.addEventListener('change', () => {
        if (cb.checked) workingSet.add(String(cb.value));
        else workingSet.delete(String(cb.value));
        cb.closest('.picker-item-row')?.classList.toggle('is-selected', cb.checked);
        const count = workingSet.size;
        const nq = normalizeSearchQuery(input.value);
        metaEl.textContent = nq
          ? `${count} selected · ${total} match${total === 1 ? '' : 'es'} for "${nq}"${visible.length < total ? ` (top ${visible.length})` : ''}`
          : `${count} selected · showing ${visible.length} of ${collections.length} collection${collections.length === 1 ? '' : 's'}`;
      });
    });
  }

  input.addEventListener('input', () => {
    clearSearchBtn.hidden = input.value.length === 0;
    if (debounceTimer) clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => renderList(input.value), 140);
  });

  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      if (debounceTimer) clearTimeout(debounceTimer);
      renderList(input.value);
    }
  });

  clearSearchBtn.addEventListener('click', () => {
    input.value = '';
    clearSearchBtn.hidden = true;
    if (debounceTimer) clearTimeout(debounceTimer);
    renderList('');
    input.focus();
  });

  renderList('');
  setTimeout(() => { if (!closed) input.focus(); }, 0);
  return { close: cleanup };
}
