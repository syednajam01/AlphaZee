import {
  fetchAdminCustomers,
  fetchAdminCustomerDetail,
  updateAdminCustomer,
} from '../../utils/api.js';
import { formatPkr } from '../../utils/money.js';
import { escapeHtml } from '../../utils/dom.js';

function formatDateTime(iso) {
  if (!iso) return '—';
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '—';
    return d.toLocaleDateString('en-PK', {
      day: '2-digit',
      month: 'short',
      year: 'numeric',
    });
  } catch {
    return '—';
  }
}

function formatWhatsAppUrl(phone) {
  const digits = String(phone || '').replace(/\D+/g, '');
  if (!digits) return '#';
  const intl = digits.startsWith('0') ? `92${digits.slice(1)}` : digits;
  return `https://wa.me/${intl}`;
}

function riskBadgeHtml(flag) {
  if (flag === 'vip') {
    return '<span class="cust-badge is-vip">VIP</span>';
  }
  if (flag === 'watchlist') {
    return '<span class="cust-badge is-watchlist">Watchlist</span>';
  }
  return '<span class="cust-badge is-normal">Normal</span>';
}

function zoneBadgeHtml(zone) {
  return zone === 'karachi'
    ? '<span class="cust-zone-pill is-khi">Karachi</span>'
    : '<span class="cust-zone-pill is-other">Other City</span>';
}

export function mountCustomersDirectory(container, { isCurrent, onOpenOrder, showAlert }) {
  let state = {
    search: '',
    filter: 'all', // all | repeat | karachi | other_cities | vip | watchlist
    page: 1,
    pageSize: 25,
    items: [],
    total: 0,
    kpis: {
      total_customers: 0,
      repeat_customers: 0,
      karachi_customers: 0,
      other_city_customers: 0,
      vip_customers: 0,
      watchlist_customers: 0,
    },
    selectedId: null,
    selectedDetail: null,
    loadingList: true,
    loadingDetail: false,
    savingDetail: false,
    error: null,
  };

  let listReqSeq = 0;
  let detailReqSeq = 0;
  let searchTimer = null;

  function queryParamsFromFilter() {
    const params = {
      search: state.search,
      page: state.page,
      pageSize: state.pageSize,
    };
    if (state.filter === 'repeat') params.repeatOnly = true;
    if (state.filter === 'karachi') params.cityZone = 'karachi';
    if (state.filter === 'other_cities') params.cityZone = 'other_cities';
    if (state.filter === 'vip') params.riskFlag = 'vip';
    if (state.filter === 'watchlist') params.riskFlag = 'watchlist';
    return params;
  }

  async function loadCustomers() {
    const seq = ++listReqSeq;
    state.loadingList = true;
    state.error = null;
    render();
    try {
      const res = await fetchAdminCustomers(queryParamsFromFilter());
      if (!isCurrent() || seq !== listReqSeq) return;
      state.items = Array.isArray(res?.items) ? res.items : [];
      state.total = Number(res?.total || 0);
      if (res?.kpis) state.kpis = res.kpis;
      state.loadingList = false;
      render();
    } catch (err) {
      if (!isCurrent() || seq !== listReqSeq) return;
      state.loadingList = false;
      state.error = err?.message || 'Failed to load customers.';
      render();
    }
  }

  async function loadCustomerDetail(customerId) {
    const seq = ++detailReqSeq;
    state.selectedId = customerId;
    state.loadingDetail = true;
    state.selectedDetail = null;
    render();
    try {
      const detail = await fetchAdminCustomerDetail(customerId);
      if (!isCurrent() || seq !== detailReqSeq) return;
      state.selectedDetail = detail;
      state.loadingDetail = false;
      render();
    } catch (err) {
      if (!isCurrent() || seq !== detailReqSeq) return;
      state.loadingDetail = false;
      showAlert?.(err?.message || 'Could not load customer details.', 'error');
      render();
    }
  }

  async function saveCustomerMeta(customerId, riskFlag, adminNotes) {
    if (state.savingDetail) return;
    state.savingDetail = true;
    render();
    try {
      const updated = await updateAdminCustomer(customerId, {
        risk_flag: riskFlag,
        admin_notes: adminNotes,
      });
      if (!isCurrent()) return;
      state.selectedDetail = updated;
      state.savingDetail = false;
      showAlert?.('Customer profile updated.');
      await loadCustomers();
    } catch (err) {
      if (!isCurrent()) return;
      state.savingDetail = false;
      showAlert?.(err?.message || 'Failed to save customer updates.', 'error');
      render();
    }
  }

  function renderDetailPanel() {
    if (!state.selectedId) return '';
    if (state.loadingDetail) {
      return `
        <aside class="cust-detail-panel" aria-label="Customer details">
          <div class="cust-detail-header">
            <h3>Loading profile…</h3>
            <button type="button" class="cust-icon-btn" id="cust-close-detail" data-tooltip="Close customer profile" title="Close" aria-label="Close">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
            </button>
          </div>
        </aside>
      `;
    }
    const d = state.selectedDetail;
    if (!d) return '';
    const fullAddress = [
      d.last_address_line1,
      d.last_address_line2,
      d.city,
      d.province,
      d.postal_code,
    ].filter(Boolean).map(escapeHtml).join(', ');

    const ordersHtml = Array.isArray(d.orders) && d.orders.length > 0
      ? d.orders.map(o => `
        <div class="cust-order-row">
          <div class="cust-order-main">
            <div class="cust-order-num">#${escapeHtml(o.order_number)}</div>
            <div class="cust-order-meta">
              ${formatDateTime(o.placed_at)} · ${escapeHtml(o.payment_method.toUpperCase())} (${escapeHtml(o.payment_status)}) · ${escapeHtml(o.order_status)}
            </div>
            <div class="cust-order-addr">${escapeHtml(o.shipping_address_line1)}, ${escapeHtml(o.shipping_city)}</div>
          </div>
          <div class="cust-order-right">
            <div class="cust-order-total">${formatPkr(o.total_minor)}</div>
            <button type="button" class="cust-view-order-btn" data-open-order="${escapeHtml(o.id)}" data-order-number="${escapeHtml(o.order_number)}" data-tooltip="Open order in Orders & Logistics" title="View Order" aria-label="View order ${escapeHtml(o.order_number)}">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>
            </button>
          </div>
        </div>
      `).join('')
      : '<p class="cust-muted">No orders recorded yet.</p>';

    return `
      <aside class="cust-detail-panel" aria-label="Customer details">
        <div class="cust-detail-header">
          <div>
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <h3 class="cust-detail-name">${escapeHtml(d.full_name)}</h3>
              ${riskBadgeHtml(d.risk_flag)}
              ${zoneBadgeHtml(d.city_zone)}
            </div>
            <div class="cust-detail-phone">${escapeHtml(d.phone)}${d.email ? ` · ${escapeHtml(d.email)}` : ''}</div>
          </div>
          <div style="display:flex;align-items:center;gap:6px;">
            <button type="button" class="cust-icon-btn" id="cust-copy-phone" data-phone="${escapeHtml(d.phone)}" data-tooltip="Copy mobile number" title="Copy phone" aria-label="Copy mobile number">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
            </button>
            <a class="cust-icon-btn" href="${escapeHtml(formatWhatsAppUrl(d.phone))}" target="_blank" rel="noopener noreferrer" data-tooltip="Message on WhatsApp" title="WhatsApp" aria-label="Message on WhatsApp">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"/></svg>
            </a>
            <button type="button" class="cust-icon-btn" id="cust-close-detail" data-tooltip="Close customer profile" title="Close" aria-label="Close">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
            </button>
          </div>
        </div>

        <div class="cust-detail-stats">
          <div class="cust-stat-box"><span>Orders</span><strong>${d.order_count}</strong></div>
          <div class="cust-stat-box"><span>Delivered</span><strong>${d.delivered_count}</strong></div>
          <div class="cust-stat-box"><span>RTO</span><strong>${d.rto_count}</strong></div>
          <div class="cust-stat-box"><span>Total Spent</span><strong>${formatPkr(d.total_spent_minor)}</strong></div>
        </div>

        <div class="cust-detail-section">
          <div class="cust-section-label">Latest Delivery Address</div>
          <div class="cust-address-text">${fullAddress || '—'}</div>
          <div class="cust-muted" style="margin-top:4px;">First order: ${formatDateTime(d.first_order_at)} · Last order: ${formatDateTime(d.last_order_at)}</div>
        </div>

        <form id="cust-meta-form" class="cust-detail-section">
          <div class="cust-section-label">Customer Tag & Private Owner Notes</div>
          <div style="display:flex;gap:8px;margin-bottom:8px;flex-wrap:wrap;">
            <select id="cust-risk-select" class="admin-input" style="min-width:150px;">
              <option value="normal" ${d.risk_flag === 'normal' ? 'selected' : ''}>Normal</option>
              <option value="vip" ${d.risk_flag === 'vip' ? 'selected' : ''}>VIP</option>
              <option value="watchlist" ${d.risk_flag === 'watchlist' ? 'selected' : ''}>Watchlist</option>
            </select>
            <button type="submit" class="cust-save-btn" ${state.savingDetail ? 'disabled' : ''} data-tooltip="Save tag and private notes" title="Save">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><polyline points="17 21 17 13 7 13 7 21"/><polyline points="7 3 7 8 15 8"/></svg>
              <span>${state.savingDetail ? 'Saving…' : 'Save'}</span>
            </button>
          </div>
          <textarea id="cust-notes-input" rows="3" class="admin-input" style="width:100%;resize:vertical;" placeholder="Private notes (delivery preferences, COD behavior, etc.)">${escapeHtml(d.admin_notes || '')}</textarea>
        </form>

        <div class="cust-detail-section">
          <div class="cust-section-label">Order & Payment History (${Array.isArray(d.orders) ? d.orders.length : 0})</div>
          <div class="cust-orders-list">${ordersHtml}</div>
        </div>
      </aside>
    `;
  }

  function render() {
    if (!isCurrent()) return;
    const totalPages = Math.max(1, Math.ceil(state.total / state.pageSize));
    const k = state.kpis;
    const activeSearch = container.querySelector('#cust-search-input');
    const searchHadFocus = activeSearch && document.activeElement === activeSearch;
    const selStart = activeSearch?.selectionStart ?? null;

    const filterPills = [
      { id: 'all', label: `All (${k.total_customers})` },
      { id: 'repeat', label: `Repeat (${k.repeat_customers})` },
      { id: 'karachi', label: `Karachi (${k.karachi_customers})` },
      { id: 'other_cities', label: `Other Cities (${k.other_city_customers})` },
      { id: 'vip', label: `VIP (${k.vip_customers})` },
      { id: 'watchlist', label: `Watchlist (${k.watchlist_customers})` },
    ];

    let listBody = '';
    if (state.loadingList && state.items.length === 0) {
      listBody = '<div class="cust-empty">Loading customers…</div>';
    } else if (state.error) {
      listBody = `<div class="cust-empty">${escapeHtml(state.error)}</div>`;
    } else if (state.items.length === 0) {
      listBody = '<div class="cust-empty">No customers match this search or filter.</div>';
    } else {
      listBody = `
        <div class="cust-table-wrap">
          <table class="cust-table">
            <thead>
              <tr>
                <th>Customer</th>
                <th>Phone & City</th>
                <th>Orders</th>
                <th>Spent</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              ${state.items.map(c => `
                <tr class="cust-row ${state.selectedId === c.id ? 'is-selected' : ''}" data-customer-id="${escapeHtml(c.id)}" tabindex="0">
                  <td>
                    <div class="cust-name">${escapeHtml(c.full_name)}</div>
                    <div class="cust-sub">${c.email ? escapeHtml(c.email) : `Last: ${formatDateTime(c.last_order_at)}`}</div>
                  </td>
                  <td>
                    <div class="cust-phone">${escapeHtml(c.phone)}</div>
                    <div class="cust-sub">${escapeHtml(c.city || '—')} ${zoneBadgeHtml(c.city_zone)}</div>
                  </td>
                  <td class="cust-num">
                    <strong>${c.order_count}</strong>
                    ${c.rto_count > 0 ? `<span class="cust-rto-tag">${c.rto_count} RTO</span>` : ''}
                  </td>
                  <td class="cust-num">${formatPkr(c.total_spent_minor)}</td>
                  <td>${riskBadgeHtml(c.risk_flag)}</td>
                </tr>
              `).join('')}
            </tbody>
          </table>
        </div>
      `;
    }

    container.innerHTML = `
      <div class="cust-workspace">
        <div class="cust-kpi-strip">
          <div class="cust-kpi-card"><span>Total Customers</span><strong>${k.total_customers}</strong></div>
          <div class="cust-kpi-card"><span>Repeat Buyers</span><strong>${k.repeat_customers}</strong></div>
          <div class="cust-kpi-card"><span>Karachi</span><strong>${k.karachi_customers}</strong></div>
          <div class="cust-kpi-card"><span>Other Cities</span><strong>${k.other_city_customers}</strong></div>
        </div>

        <div class="cust-toolbar">
          <div class="cust-filter-pills" role="tablist" aria-label="Customer filters">
            ${filterPills.map(p => `
              <button type="button" class="cust-pill ${state.filter === p.id ? 'is-active' : ''}" data-filter="${p.id}">${escapeHtml(p.label)}</button>
            `).join('')}
          </div>
          <div class="cust-search-wrap">
            <input type="search" id="cust-search-input" class="admin-input" placeholder="Search name, 03..., city, email" value="${escapeHtml(state.search)}" aria-label="Search customers">
          </div>
        </div>

        <div class="cust-split ${state.selectedId ? 'has-detail' : ''}">
          <div class="cust-list-pane">
            ${listBody}
            <div class="cust-pagination">
              <span>Showing ${state.items.length} of ${state.total}</span>
              <div style="display:flex;gap:6px;">
                <button type="button" class="cust-icon-btn" id="cust-prev-page" ${state.page <= 1 ? 'disabled' : ''} data-tooltip="Previous page" title="Previous page" aria-label="Previous page">
                  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="15 18 9 12 15 6"/></svg>
                </button>
                <span style="font-size:0.75rem;align-self:center;">${state.page} / ${totalPages}</span>
                <button type="button" class="cust-icon-btn" id="cust-next-page" ${state.page >= totalPages ? 'disabled' : ''} data-tooltip="Next page" title="Next page" aria-label="Next page">
                  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="9 18 15 12 9 6"/></svg>
                </button>
              </div>
            </div>
          </div>
          ${renderDetailPanel()}
        </div>
      </div>
    `;

    const newSearch = container.querySelector('#cust-search-input');
    if (searchHadFocus && newSearch) {
      newSearch.focus();
      if (selStart !== null) newSearch.setSelectionRange(selStart, selStart);
    }

    newSearch?.addEventListener('input', () => {
      state.search = newSearch.value;
      state.page = 1;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        loadCustomers();
      }, 280);
    });

    container.querySelectorAll('.cust-pill').forEach(btn => {
      btn.addEventListener('click', () => {
        state.filter = btn.dataset.filter || 'all';
        state.page = 1;
        loadCustomers();
      });
    });

    container.querySelectorAll('.cust-row').forEach(row => {
      const open = () => {
        const id = row.dataset.customerId;
        if (id) loadCustomerDetail(id);
      };
      row.addEventListener('click', open);
      row.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          open();
        }
      });
    });

    container.querySelector('#cust-prev-page')?.addEventListener('click', () => {
      if (state.page > 1) {
        state.page -= 1;
        loadCustomers();
      }
    });
    container.querySelector('#cust-next-page')?.addEventListener('click', () => {
      if (state.page < totalPages) {
        state.page += 1;
        loadCustomers();
      }
    });

    container.querySelector('#cust-close-detail')?.addEventListener('click', () => {
      state.selectedId = null;
      state.selectedDetail = null;
      render();
    });

    container.querySelector('#cust-copy-phone')?.addEventListener('click', async (e) => {
      const phone = e.currentTarget.dataset.phone;
      if (!phone) return;
      try {
        await navigator.clipboard.writeText(phone);
        showAlert?.(`Copied ${phone}`);
      } catch {
        showAlert?.(phone);
      }
    });

    container.querySelector('#cust-meta-form')?.addEventListener('submit', (e) => {
      e.preventDefault();
      if (!state.selectedId) return;
      const riskFlag = container.querySelector('#cust-risk-select')?.value || 'normal';
      const notes = container.querySelector('#cust-notes-input')?.value || '';
      saveCustomerMeta(state.selectedId, riskFlag, notes);
    });

    container.querySelectorAll('[data-open-order]').forEach(btn => {
      btn.addEventListener('click', () => {
        const orderId = btn.dataset.openOrder;
        const orderNumber = btn.dataset.orderNumber || '';
        if (orderId) onOpenOrder?.(orderId, orderNumber);
      });
    });
  }

  loadCustomers();

  return {
    destroy() {
      clearTimeout(searchTimer);
    },
  };
}
