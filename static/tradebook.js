/* =============================================================================
   tradebook.js — Integrated Performance & Ledger (TWR / XIRR / FIFO) Module
   Mounts safely onto the FT Edition "view-tradebook" tab using textContent DOM APIs.
   ============================================================================= */

(function () {
  const tbState = {
    initialized: false,
    configured: false,
    holdings: [],
    closed: [],
    symbols: [],
    history: [],
    chartMode: 'twr',
    activeSubTab: 'holdings',
    sort: { col: 'Unrealized P&L', asc: false },
    chart: null,
  };

  const makeEl = (tag, cls = '', text = '') => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  };

  const fmtINR = (val) => {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return '—';
    const num = Number(val);
    const abs = Math.abs(num);
    const sign = num < 0 ? '-' : '';
    if (abs >= 1e7) return `${sign}₹${(abs / 1e7).toFixed(2)} Cr`;
    if (abs >= 1e5) return `${sign}₹${(abs / 1e5).toFixed(2)} L`;
    return `${sign}₹${abs.toLocaleString('en-IN', { maximumFractionDigits: 0 })}`;
  };

  const fmtPct = (val) => {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return '—';
    const n = Number(val);
    return `${n >= 0 ? '+' : ''}${n.toFixed(2)}%`;
  };

  async function api(url, opts) {
    const res = await fetch(url, opts);
    const data = await res.json();
    if (!res.ok || !data.success) {
      const err = new Error(data.error || `HTTP ${res.status}`);
      err.status = res.status;
      err.payload = data;
      throw err;
    }
    return data;
  }

  function notify(msg, type = 'info') {
    if (typeof window.showToast === 'function') window.showToast(msg, type);
  }

  function setActiveBtn(ids, activeId) {
    ids.forEach(id => {
      const b = document.getElementById(id);
      if (b) b.classList.toggle('active', id === activeId);
    });
  }

  function bindOnce() {
    if (tbState.initialized) return;
    tbState.initialized = true;

    const bookInput = document.getElementById('tb-upload-book');
    if (bookInput) bookInput.addEventListener('change', () => uploadFile(bookInput, 'tradebook'));

    const pnlInput = document.getElementById('tb-upload-pnl');
    if (pnlInput) pnlInput.addEventListener('change', () => uploadFile(pnlInput, 'pnl_master'));

    const refreshBtn = document.getElementById('tb-btn-refresh');
    if (refreshBtn) refreshBtn.addEventListener('click', refreshLedger);

    const modeTwr = document.getElementById('tb-mode-twr');
    const modeVal = document.getElementById('tb-mode-val');
    if (modeTwr) modeTwr.addEventListener('click', () => {
      tbState.chartMode = 'twr';
      setActiveBtn(['tb-mode-twr', 'tb-mode-val'], 'tb-mode-twr');
      const sub = document.getElementById('tb-chart-sub');
      if (sub) sub.textContent = 'Unitized Time-Weighted Return (TWR %) vs Nifty 50 — immune to deposits/withdrawals.';
      renderChart();
    });
    if (modeVal) modeVal.addEventListener('click', () => {
      tbState.chartMode = 'value';
      setActiveBtn(['tb-mode-twr', 'tb-mode-val'], 'tb-mode-val');
      const sub = document.getElementById('tb-chart-sub');
      if (sub) sub.textContent = 'Market Value vs Invested Cost (₹).';
      renderChart();
    });

    const cagrGo = document.getElementById('tb-cagr-go');
    if (cagrGo) cagrGo.addEventListener('click', computePeriodCagr);

    const overrideSave = document.getElementById('tb-override-save');
    if (overrideSave) overrideSave.addEventListener('click', saveOverride);

    ['holdings', 'closed', 'symbols'].forEach(tab => {
      const btn = document.getElementById(`tb-tab-${tab}`);
      if (btn) btn.addEventListener('click', () => switchSubTab(tab));
    });

    const filterInput = document.getElementById('tb-filter');
    if (filterInput) filterInput.addEventListener('input', renderActiveSubTab);

    document.querySelectorAll('[data-tb-sort]').forEach(th => {
      th.addEventListener('click', () => {
        const col = th.getAttribute('data-tb-sort');
        if (tbState.sort.col === col) tbState.sort.asc = !tbState.sort.asc;
        else { tbState.sort.col = col; tbState.sort.asc = col === 'Symbol'; }
        renderHoldings();
      });
    });

    const today = new Date();
    const sEl = document.getElementById('tb-cagr-start');
    const eEl = document.getElementById('tb-cagr-end');
    if (eEl && !eEl.value) eEl.valueAsDate = today;
    if (sEl && !sEl.value) sEl.valueAsDate = new Date(today.getFullYear(), 0, 1);

    const mainTabBtn = document.getElementById('tab-btn-tradebook');
    if (mainTabBtn) {
      mainTabBtn.addEventListener('click', () => loadTradebook());
    }
  }

  async function uploadFile(input, kind) {
    const file = input.files && input.files[0];
    if (!file) return;
    const form = new FormData();
    form.append('file', file);
    form.append('kind', kind);
    try {
      const res = await api('/api/tradebook/upload', { method: 'POST', body: form });
      notify(res.message || 'Uploaded successfully.', 'success');
      await loadTradebook();
    } catch (err) {
      notify(err.message || 'Upload failed.', 'error');
    } finally {
      input.value = '';
    }
  }

  async function refreshLedger() {
    try {
      await api('/api/tradebook/refresh', { method: 'POST' });
      notify('Tradebook quotes refreshed.', 'success');
      await loadTradebook();
    } catch (err) {
      notify(err.message || 'Refresh failed.', 'error');
    }
  }

  async function loadTradebook() {
    bindOnce();
    const emptyEl = document.getElementById('tb-empty-state');
    const contentEl = document.getElementById('tb-content');
    const badge = document.getElementById('badge-tradebook-status');

    try {
      const st = await api('/api/tradebook/status');
      tbState.configured = Boolean(st.configured);
      if (!st.configured) {
        if (emptyEl) emptyEl.style.display = 'block';
        if (contentEl) contentEl.style.display = 'none';
        if (badge) badge.textContent = 'Upload';
        return;
      }
      if (emptyEl) emptyEl.style.display = 'none';
      if (contentEl) contentEl.style.display = 'block';

      const [mRes, hRes, cRes, sRes, rRes, pRes, gRes, fRes] = await Promise.all([
        api('/api/tradebook/metrics'),
        api('/api/tradebook/holdings'),
        api('/api/tradebook/closed-trades?limit=300'),
        api('/api/tradebook/trades-by-symbol'),
        api('/api/tradebook/rolling-returns'),
        api('/api/tradebook/portfolio-value'),
        api('/api/tradebook/data-gaps'),
        api('/api/tradebook/failed-symbols'),
      ]);

      renderMetrics(mRes.data);
      tbState.holdings = hRes.data || [];
      tbState.closed = cRes.data || [];
      tbState.symbols = sRes.data || [];
      tbState.history = pRes.data || [];
      renderRolling(rRes.data || {}, mRes.data);
      renderGaps(gRes.data || {});
      renderFailedSymbols(fRes.data || []);
      renderChart();
      renderActiveSubTab();
      if (badge) badge.textContent = mRes.data.xirr !== null ? `XIRR ${fmtPct(mRes.data.xirr)}` : 'FIFO';
    } catch (err) {
      notify(err.message || 'Could not load tradebook ledger.', 'error');
    }
  }

  function renderMetrics(m) {
    const set = (id, text, cls) => {
      const node = document.getElementById(id);
      if (!node) return;
      node.textContent = text;
      if (cls) node.className = cls;
    };
    set('tb-total-pnl', fmtINR(m.total_pnl), `stat-value font-serif ${m.total_pnl >= 0 ? 'text-success' : 'text-danger'}`);
    set('tb-total-ret', `${fmtPct(m.total_return_pct)} • Realized ${fmtINR(m.realized_pnl)}`);
    set('tb-xirr', m.xirr !== null ? fmtPct(m.xirr) : 'N/A', `stat-value font-serif ${(m.xirr || 0) >= 0 ? 'text-success' : 'text-danger'}`);
    set('tb-cagr', `TWR CAGR: ${fmtPct(m.cagr)}`);
    set('tb-sharpe', Number(m.sharpe_ratio).toFixed(2));
    set('tb-sortino', `Sortino: ${Number(m.sortino_ratio).toFixed(2)} • Vol ${Number(m.volatility).toFixed(1)}%`);
    set('tb-max-dd', fmtPct(-Math.abs(m.max_drawdown)));
    set('tb-dd-dur', `${m.max_drawdown_duration_days} days max underwater`);
    set('tb-winrate', `${Number(m.win_rate).toFixed(1)}%`);
    set('tb-pf', `PF: ${Number(m.profit_factor).toFixed(2)} • ${m.closed_trades_count} lots`);

    if (m.validation_status === 'VALIDATED') {
      set('tb-val-status', 'Validated', 'stat-value font-serif text-success');
      set('tb-val-sub', '0 mismatches vs active CSV');
    } else if (m.validation_status === 'MISMATCH') {
      set('tb-val-status', `${Number(m.data_error_pct).toFixed(1)}% Err`, 'stat-value font-serif text-danger');
      set('tb-val-sub', `${m.quantity_mismatches} qty mismatch(es)`);
    } else {
      set('tb-val-status', 'N/A', 'stat-value font-serif');
      set('tb-val-sub', 'No holdings CSV linked');
    }
  }

  function renderGaps(g) {
    const banner = document.getElementById('tb-gaps-banner');
    const list = document.getElementById('tb-gaps-list');
    if (!banner || !list) return;
    list.replaceChildren();
    const notes = [];
    if (g.duplicate_master_rows_removed > 0) {
      notes.push(`Removed ${g.duplicate_master_rows_removed} exact duplicate row(s) from PNL_Master.xlsx (using latest snapshot per symbol across overlapping FYs).`);
    }
    if (g.unmatched_sells && g.unmatched_sells.length > 0) {
      const syms = [...new Set(g.unmatched_sells.map(u => u.symbol))].join(', ');
      notes.push(`${g.unmatched_sells.length} sell lot(s) lack matching buy lots in the tradebook (${syms}) — typical for IPO allotments, splits, bonuses, or demergers.`);
    }
    if (!g.using_historical_prices) {
      notes.push('Historical daily close quotes were unavailable; daily curve used last trade price fallback.');
    }
    if (g.last_trade_fallback_symbols && g.last_trade_fallback_symbols.length > 0) {
      notes.push(`Last-trade fallback price used for: ${g.last_trade_fallback_symbols.join(', ')}.`);
    }
    if (!notes.length) { banner.style.display = 'none'; return; }
    notes.forEach(t => list.appendChild(makeEl('li', '', `• ${t}`)));
    banner.style.display = 'block';
  }

  function renderFailedSymbols(syms) {
    const panel = document.getElementById('tb-fallback-panel');
    const container = document.getElementById('tb-failed-pills');
    if (!panel || !container) return;
    if (!syms.length) { panel.style.display = 'none'; return; }
    container.replaceChildren();
    syms.forEach(sym => {
      const pill = makeEl('button', 'btn btn-secondary btn-xs', sym);
      pill.type = 'button';
      pill.addEventListener('click', () => {
        const inp = document.getElementById('tb-override-sym');
        if (inp) inp.value = sym;
      });
      container.appendChild(pill);
    });
    panel.style.display = 'block';
  }

  async function saveOverride() {
    const sym = (document.getElementById('tb-override-sym')?.value || '').trim().toUpperCase();
    const price = parseFloat(document.getElementById('tb-override-price')?.value || '0');
    const msgEl = document.getElementById('tb-override-msg');
    if (!sym || !(price > 0)) {
      if (msgEl) msgEl.textContent = 'Enter symbol & positive price.';
      return;
    }
    try {
      const res = await api('/api/tradebook/manual-prices', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbol: sym, price }),
      });
      if (msgEl) msgEl.textContent = res.message;
      await loadTradebook();
    } catch (err) {
      if (msgEl) msgEl.textContent = err.message;
    }
  }

  function renderRolling(rolling, metrics) {
    const grid = document.getElementById('tb-rolling-grid');
    if (!grid) return;
    grid.replaceChildren();
    Object.entries(rolling).forEach(([k, v]) => {
      const card = makeEl('div', 'tb-roll-card');
      card.appendChild(makeEl('div', 'stat-meta', k));
      const valCls = v === null ? 'tb-roll-val' : `tb-roll-val ${v >= 0 ? 'text-success' : 'text-danger'}`;
      card.appendChild(makeEl('div', valCls, v !== null ? fmtPct(v) : 'N/A'));
      grid.appendChild(card);
    });
    const extra = [
      ['Best Trade', fmtINR(metrics.best_trade), 'text-success'],
      ['Worst Trade', fmtINR(metrics.worst_trade), 'text-danger'],
      ['Avg Win', fmtINR(metrics.avg_win), 'text-success'],
      ['Avg Loss', fmtINR(metrics.avg_loss), 'text-danger'],
    ];
    extra.forEach(([label, val, cls]) => {
      const card = makeEl('div', 'tb-roll-card');
      card.appendChild(makeEl('div', 'stat-meta', label));
      card.appendChild(makeEl('div', `tb-roll-val ${cls}`, val));
      grid.appendChild(card);
    });
  }

  function renderChart() {
    const canvas = document.getElementById('tb-perf-chart');
    if (!canvas || !tbState.history.length || typeof Chart === 'undefined') return;
    const isDark = document.body.classList.contains('ft-dark-theme');
    const tickColor = isDark ? '#b5a89d' : '#66605c';
    const gridColor = isDark ? 'rgba(255,255,255,0.08)' : 'rgba(0,0,0,0.06)';

    const labels = tbState.history.map(r => r.Date);
    const datasets = tbState.chartMode === 'twr'
      ? [
          {
            label: 'Portfolio TWR %',
            data: tbState.history.map(r => r['TWR Return %']),
            borderColor: '#0d7680',
            backgroundColor: 'rgba(13, 118, 128, 0.12)',
            borderWidth: 2,
            fill: true,
            pointRadius: 0,
            tension: 0.25,
          },
          {
            label: 'Nifty 50 %',
            data: tbState.history.map(r => r['Benchmark Return %']),
            borderColor: '#990f3d',
            borderWidth: 2,
            borderDash: [5, 5],
            fill: false,
            pointRadius: 0,
            tension: 0.25,
          },
        ]
      : [
          {
            label: 'Market Value (₹)',
            data: tbState.history.map(r => r['Portfolio Value']),
            borderColor: '#0d7680',
            backgroundColor: 'rgba(13, 118, 128, 0.12)',
            borderWidth: 2,
            fill: true,
            pointRadius: 0,
            tension: 0.2,
          },
          {
            label: 'Invested Cost (₹)',
            data: tbState.history.map(r => r['Invested']),
            borderColor: '#a85d00',
            borderWidth: 2,
            borderDash: [4, 4],
            fill: false,
            pointRadius: 0,
            tension: 0.2,
          },
        ];

    if (tbState.chart) tbState.chart.destroy();
    tbState.chart = new Chart(canvas.getContext('2d'), {
      type: 'line',
      data: { labels, datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { intersect: false, mode: 'index' },
        plugins: {
          legend: { labels: { color: tickColor } },
          tooltip: {
            callbacks: {
              label: ctx => tbState.chartMode === 'twr'
                ? `${ctx.dataset.label}: ${ctx.parsed.y !== null ? fmtPct(ctx.parsed.y) : 'N/A'}`
                : `${ctx.dataset.label}: ${fmtINR(ctx.parsed.y)}`,
            },
          },
        },
        scales: {
          x: { ticks: { color: tickColor, maxTicksLimit: 12 }, grid: { color: gridColor } },
          y: {
            ticks: {
              color: tickColor,
              callback: v => tbState.chartMode === 'twr' ? `${v}%` : fmtINR(v),
            },
            grid: { color: gridColor },
          },
        },
      },
    });
  }

  async function computePeriodCagr() {
    const s = document.getElementById('tb-cagr-start')?.value;
    const e = document.getElementById('tb-cagr-end')?.value;
    const out = document.getElementById('tb-cagr-result');
    if (!s || !e || !out) return;
    try {
      const res = await api(`/api/tradebook/cagr?start=${encodeURIComponent(s)}&end=${encodeURIComponent(e)}`);
      out.textContent = fmtPct(res.data.cagr);
      out.className = `font-mono ${res.data.cagr >= 0 ? 'text-success' : 'text-danger'}`;
    } catch {
      out.textContent = 'Err';
    }
  }

  function switchSubTab(tab) {
    tbState.activeSubTab = tab;
    setActiveBtn(['tb-tab-holdings', 'tb-tab-closed', 'tb-tab-symbols'], `tb-tab-${tab}`);
    ['holdings', 'closed', 'symbols'].forEach(t => {
      const panel = document.getElementById(`tb-panel-${t}`);
      if (panel) panel.style.display = t === tab ? 'block' : 'none';
    });
    renderActiveSubTab();
  }

  function renderActiveSubTab() {
    if (tbState.activeSubTab === 'holdings') renderHoldings();
    else if (tbState.activeSubTab === 'closed') renderClosed();
    else renderSymbols();
  }

  function filterText() {
    return (document.getElementById('tb-filter')?.value || '').trim().toUpperCase();
  }

  function renderHoldings() {
    const tbody = document.getElementById('tb-holdings-tbody');
    if (!tbody) return;
    tbody.replaceChildren();
    const q = filterText();
    const rows = tbState.holdings
      .filter(h => !q || String(h.Symbol).toUpperCase().includes(q))
      .slice()
      .sort((a, b) => {
        const av = a[tbState.sort.col];
        const bv = b[tbState.sort.col];
        const c = typeof av === 'string' ? av.localeCompare(bv) : (Number(av) - Number(bv));
        return tbState.sort.asc ? c : -c;
      });
    rows.forEach(h => {
      const tr = makeEl('tr');
      tr.appendChild(makeEl('td', 'font-mono', h.Symbol));
      tr.appendChild(makeEl('td', 'text-right font-mono', h.Quantity));
      tr.appendChild(makeEl('td', 'text-right font-mono', fmtINR(h['Avg Price'])));
      tr.appendChild(makeEl('td', 'text-right font-mono', fmtINR(h.CMP)));
      tr.appendChild(makeEl('td', 'text-right font-mono', fmtINR(h.Invested)));
      tr.appendChild(makeEl('td', 'text-right font-mono', fmtINR(h['Current Value'])));
      tr.appendChild(makeEl('td', 'text-right font-mono', `${Number(h['Weight %'] || 0).toFixed(1)}%`));
      tr.appendChild(makeEl('td', `text-right font-mono ${h['Unrealized P&L'] >= 0 ? 'text-success' : 'text-danger'}`, fmtINR(h['Unrealized P&L'])));
      tr.appendChild(makeEl('td', `text-right font-mono ${h['Unrealized %'] >= 0 ? 'text-success' : 'text-danger'}`, fmtPct(h['Unrealized %'])));
      tbody.appendChild(tr);
    });
  }

  function renderClosed() {
    const tbody = document.getElementById('tb-closed-tbody');
    if (!tbody) return;
    tbody.replaceChildren();
    const q = filterText();
    tbState.closed
      .filter(t => !q || String(t.symbol).toUpperCase().includes(q))
      .forEach(t => {
        const tr = makeEl('tr');
        tr.appendChild(makeEl('td', 'font-mono', t.symbol));
        tr.appendChild(makeEl('td', 'font-mono', t.buy_date));
        tr.appendChild(makeEl('td', 'font-mono', t.sell_date));
        tr.appendChild(makeEl('td', 'text-right font-mono', t.holding_days));
        tr.appendChild(makeEl('td', 'text-right font-mono', t.qty));
        tr.appendChild(makeEl('td', 'text-right font-mono', `₹${Number(t.buy_price).toFixed(2)}`));
        tr.appendChild(makeEl('td', 'text-right font-mono', `₹${Number(t.sell_price).toFixed(2)}`));
        tr.appendChild(makeEl('td', `text-right font-mono ${t.pnl >= 0 ? 'text-success' : 'text-danger'}`, fmtINR(t.pnl)));
        tr.appendChild(makeEl('td', `text-right font-mono ${t.pnl_pct >= 0 ? 'text-success' : 'text-danger'}`, fmtPct(t.pnl_pct)));
        tbody.appendChild(tr);
      });
  }

  function renderSymbols() {
    const tbody = document.getElementById('tb-symbols-tbody');
    if (!tbody) return;
    tbody.replaceChildren();
    const q = filterText();
    tbState.symbols
      .filter(s => !q || String(s.Symbol).toUpperCase().includes(q))
      .forEach(s => {
        const tr = makeEl('tr');
        tr.appendChild(makeEl('td', 'font-mono', s.Symbol));
        tr.appendChild(makeEl('td', 'text-right font-mono', s['Trade Count']));
        tr.appendChild(makeEl('td', 'text-right font-mono', s['Buy Qty']));
        tr.appendChild(makeEl('td', 'text-right font-mono', s['Sell Qty']));
        tr.appendChild(makeEl('td', 'text-right font-mono', s['Open Qty']));
        tr.appendChild(makeEl('td', 'text-right font-mono', fmtINR(s['Current Value'])));
        tr.appendChild(makeEl('td', 'text-right font-mono', `${Number(s['Weight %'] || 0).toFixed(1)}%`));
        tr.appendChild(makeEl('td', `text-right font-mono ${s['Realized P&L'] >= 0 ? 'text-success' : 'text-danger'}`, fmtINR(s['Realized P&L'])));
        tr.appendChild(makeEl('td', `text-right font-mono ${s['Unrealized P&L'] >= 0 ? 'text-success' : 'text-danger'}`, fmtINR(s['Unrealized P&L'])));
        tr.appendChild(makeEl('td', `text-right font-mono ${s['Total P&L'] >= 0 ? 'text-success' : 'text-danger'}`, fmtINR(s['Total P&L'])));
        tbody.appendChild(tr);
      });
  }

  window.loadTradebook = loadTradebook;
  document.addEventListener('DOMContentLoaded', bindOnce);
})();
