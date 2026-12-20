/**
 * QuantRebalance | Financial Times Edition Engine & Dashboard Controller
 */

let state = {
  holdings: [],
  metrics: {},
  strategies: {},
  rebalancePlan: null,
  activeView: 'view-summary',     // default to Executive Summary Dashboard
  activeFile: 'sample_holdings.csv',
  availableFiles: [],
  activeCategory: 'all',          // asset class filter
  activeRecCategory: 'all',       // recommendation category isolation
  quickFilter: 'all',             // oversold, strong_buy, gainers, laggards
  searchQuery: '',
  sortColumn: 'val',
  sortDirection: 'desc',
  viewMode: 'flat',               // 'flat' or 'grouped'
  theme: 'ft-paper',              // 'ft-paper' or 'ft-dark'
  rebalanceParams: {
    strategy_key: 'core_satellite',
    rebalance_mode: 'smart_inflow',
    fresh_capital: 0,
    tolerance_band: 3.0
  },
  charts: {
    allocation: null,
    drift: null
  },
  strategyLab: {
    leaderboard: null,
    history: [],
    timeframe: 90,
    statusFilter: 'all',
    strategyFilter: 'all'
  }
};

// Currency & Percentage Formatting (Indian Numbering System)
function formatINR(val, decimals = 0) {
  if (val === null || val === undefined || isNaN(val)) return '₹0';
  const num = Number(val);
  const fixed = num.toLocaleString('en-IN', {
    maximumFractionDigits: decimals,
    minimumFractionDigits: decimals
  });
  return '₹' + fixed;
}

function formatPct(val, withPlus = false) {
  if (val === null || val === undefined || isNaN(val)) return '0.0%';
  const num = Number(val);
  const prefix = (withPlus && num > 0) ? '+' : '';
  return prefix + num.toFixed(2) + '%';
}

function showToast(message, type = 'info') {
  const container = document.getElementById('toast-container');
  if (!container) return;
  const toast = document.createElement('div');
  toast.className = `toast toast-${type}`;
  toast.innerHTML = `<span>${message}</span>`;
  container.appendChild(toast);
  setTimeout(() => {
    toast.style.opacity = '0';
    setTimeout(() => toast.remove(), 200);
  }, 3000);
}

// Initialization on DOM ready
document.addEventListener('DOMContentLoaded', () => {
  initTheme();
  setupEventListeners();
  fetchPortfolioData();
});

// Theme Management
function initTheme() {
  const saved = localStorage.getItem('quant_ft_theme') || 'ft-paper';
  setTheme(saved);
}

function setTheme(theme) {
  state.theme = theme;
  const body = document.body;
  const toggleIcon = document.getElementById('theme-toggle-icon');
  const toggleText = document.getElementById('theme-toggle-text');

  if (theme === 'ft-dark') {
    body.classList.remove('ft-paper-theme');
    body.classList.add('ft-dark-theme');
    if (toggleIcon) toggleIcon.textContent = '☀️';
    if (toggleText) toggleText.textContent = 'FT Paper Edition';
  } else {
    body.classList.remove('ft-dark-theme');
    body.classList.add('ft-paper-theme');
    if (toggleIcon) toggleIcon.textContent = '🌙';
    if (toggleText) toggleText.textContent = 'FT Dark Edition';
  }
  localStorage.setItem('quant_ft_theme', theme);
  
  // Re-render chart colors if active
  if (state.activeView === 'view-allocation') {
    renderAllocationCharts();
  }
}

// Setup Event Listeners
function setupEventListeners() {
  // Theme Toggle Button
  const btnTheme = document.getElementById('btn-theme-toggle');
  if (btnTheme) {
    btnTheme.addEventListener('click', () => {
      const nextTheme = state.theme === 'ft-paper' ? 'ft-dark' : 'ft-paper';
      setTheme(nextTheme);
      showToast(`Switched to ${nextTheme === 'ft-paper' ? 'Financial Times Paper (Salmon)' : 'FT Dark Edition'}`, 'info');
    });
  }

  // Statement File Switcher Dropdown Toggle
  const btnFileToggle = document.getElementById('btn-file-switcher-toggle');
  const fileDropdown = document.getElementById('file-switcher-dropdown');
  if (btnFileToggle && fileDropdown) {
    btnFileToggle.addEventListener('click', (e) => {
      e.stopPropagation();
      fileDropdown.classList.toggle('open');
    });
    document.addEventListener('click', (e) => {
      if (!fileDropdown.contains(e.target) && !btnFileToggle.contains(e.target)) {
        fileDropdown.classList.remove('open');
      }
    });
  }

  const btnDropdownUpload = document.getElementById('btn-dropdown-upload-trigger');
  if (btnDropdownUpload) {
    btnDropdownUpload.addEventListener('click', () => {
      if (fileDropdown) fileDropdown.classList.remove('open');
      const uploadModal = document.getElementById('upload-modal');
      if (uploadModal) uploadModal.classList.add('open');
    });
  }

  const btnGotoRebal = document.getElementById('btn-goto-rebalance');
  if (btnGotoRebal) {
    btnGotoRebal.addEventListener('click', () => switchView('view-rebalance'));
  }

  // Navigation View Tabs
  document.querySelectorAll('.tab-btn').forEach(btn => {
    btn.addEventListener('click', () => switchView(btn.dataset.view));
  });

  // Category Filter Buttons (Asset Class)
  document.querySelectorAll('#category-filter-buttons .category-chip').forEach(chip => {
    chip.addEventListener('click', () => {
      document.querySelectorAll('#category-filter-buttons .category-chip').forEach(c => c.classList.remove('active'));
      chip.classList.add('active');
      state.activeCategory = chip.dataset.category;
      state.activeRecCategory = 'all'; // reset rec category focus
      updateActiveFilterBanner();
      renderHoldingsTable();
    });
  });

  // Quick Isolation Chips
  const quickChips = [
    { id: 'chip-filter-oversold', filter: 'oversold' },
    { id: 'chip-filter-strong-buy', filter: 'strong_buy' },
    { id: 'chip-filter-gainers', filter: 'gainers' },
    { id: 'chip-filter-laggards', filter: 'laggards' }
  ];

  quickChips.forEach(({ id, filter }) => {
    const el = document.getElementById(id);
    if (el) {
      el.addEventListener('click', () => {
        if (state.quickFilter === filter) {
          state.quickFilter = 'all';
          el.classList.remove('active');
        } else {
          document.querySelectorAll('.isolation-chip').forEach(c => c.classList.remove('active'));
          el.classList.add('active');
          state.quickFilter = filter;
        }
        updateActiveFilterBanner();
        renderHoldingsTable();
      });
    }
  });

  // Table Column Header Clickable Sorting
  document.querySelectorAll('th.sortable-th').forEach(th => {
    th.addEventListener('click', () => {
      const col = th.dataset.sort;
      if (state.sortColumn === col) {
        state.sortDirection = state.sortDirection === 'desc' ? 'asc' : 'desc';
      } else {
        state.sortColumn = col;
        state.sortDirection = (col === 'instrument') ? 'asc' : 'desc';
      }
      updateSortHeaderIndicators();
      renderHoldingsTable();
    });
  });

  // View Mode Toggle (Grouped vs Flat)
  const btnGrouped = document.getElementById('btn-mode-grouped');
  const btnFlat = document.getElementById('btn-mode-flat');
  if (btnGrouped && btnFlat) {
    btnGrouped.addEventListener('click', () => {
      btnGrouped.classList.add('active');
      btnFlat.classList.remove('active');
      state.viewMode = 'grouped';
      renderHoldingsTable();
    });
    btnFlat.addEventListener('click', () => {
      btnFlat.classList.add('active');
      btnGrouped.classList.remove('active');
      state.viewMode = 'flat';
      renderHoldingsTable();
    });
  }

  // Live Search Input
  const searchInput = document.getElementById('holding-search-input');
  const btnClearSearch = document.getElementById('btn-clear-search');
  if (searchInput) {
    searchInput.addEventListener('input', (e) => {
      state.searchQuery = e.target.value.toLowerCase().trim();
      if (btnClearSearch) {
        btnClearSearch.style.display = state.searchQuery ? 'block' : 'none';
      }
      updateActiveFilterBanner();
      renderHoldingsTable();
    });
  }
  if (btnClearSearch) {
    btnClearSearch.addEventListener('click', () => {
      if (searchInput) searchInput.value = '';
      state.searchQuery = '';
      btnClearSearch.style.display = 'none';
      updateActiveFilterBanner();
      renderHoldingsTable();
    });
  }

  // Reset Filters Banner Button
  const btnReset = document.getElementById('btn-reset-filters');
  if (btnReset) {
    btnReset.addEventListener('click', resetAllFilters);
  }

  // Market Refresh
  const btnRefresh = document.getElementById('btn-refresh-data');
  if (btnRefresh) {
    btnRefresh.addEventListener('click', () => fetchPortfolioData(true));
  }

  // Rebalance Strategy Cards
  document.querySelectorAll('.strategy-card').forEach(card => {
    card.addEventListener('click', () => {
      document.querySelectorAll('.strategy-card').forEach(c => c.classList.remove('selected'));
      card.classList.add('selected');
      state.rebalanceParams.strategy_key = card.dataset.strategy;
      runRebalanceSimulation();
    });
  });

  // Mode Toggle
  const btnSmart = document.getElementById('btn-mode-smart');
  const btnFull = document.getElementById('btn-mode-full');
  if (btnSmart && btnFull) {
    btnSmart.addEventListener('click', () => {
      btnSmart.classList.add('active');
      btnFull.classList.remove('active');
      state.rebalanceParams.rebalance_mode = 'smart_inflow';
      runRebalanceSimulation();
    });
    btnFull.addEventListener('click', () => {
      btnFull.classList.add('active');
      btnSmart.classList.remove('active');
      state.rebalanceParams.rebalance_mode = 'full_rebalance';
      runRebalanceSimulation();
    });
  }

  // Sliders
  const sliderCapital = document.getElementById('slider-fresh-capital');
  const lblCapital = document.getElementById('lbl-fresh-capital');
  if (sliderCapital && lblCapital) {
    sliderCapital.addEventListener('input', (e) => {
      const val = Number(e.target.value);
      state.rebalanceParams.fresh_capital = val;
      lblCapital.textContent = formatINR(val);
    });
    sliderCapital.addEventListener('change', runRebalanceSimulation);
  }

  const sliderTol = document.getElementById('slider-tolerance');
  const lblTol = document.getElementById('lbl-tolerance');
  if (sliderTol && lblTol) {
    sliderTol.addEventListener('input', (e) => {
      const val = Number(e.target.value);
      state.rebalanceParams.tolerance_band = val;
      lblTol.textContent = `±${val.toFixed(1)}%`;
    });
    sliderTol.addEventListener('change', runRebalanceSimulation);
  }

  // Rebalance Trigger
  const btnRebal = document.getElementById('btn-calculate-rebalance');
  if (btnRebal) btnRebal.addEventListener('click', runRebalanceSimulation);

  // Copy & Export
  const btnCopy = document.getElementById('btn-copy-orders');
  if (btnCopy) btnCopy.addEventListener('click', copyOrdersToClipboard);

  const btnExport = document.getElementById('btn-export-orders-csv');
  if (btnExport) btnExport.addEventListener('click', exportOrdersToCSV);

  // Modal Closers
  const uploadModal = document.getElementById('upload-modal');
  const btnOpenUpload = document.getElementById('btn-open-upload-modal');
  const btnCloseUpload = document.getElementById('upload-modal-close-btn');
  if (btnOpenUpload && uploadModal) {
    btnOpenUpload.addEventListener('click', () => uploadModal.classList.add('open'));
  }
  if (btnCloseUpload && uploadModal) {
    btnCloseUpload.addEventListener('click', () => uploadModal.classList.remove('open'));
  }

  const deepModal = document.getElementById('deepdive-modal');
  const btnCloseDeep = document.getElementById('modal-close-btn');
  if (btnCloseDeep && deepModal) {
    btnCloseDeep.addEventListener('click', () => deepModal.classList.remove('open'));
  }

  // File Upload
  const dropzone = document.getElementById('csv-dropzone');
  const fileInput = document.getElementById('csv-file-input');
  if (dropzone && fileInput) {
    dropzone.addEventListener('click', () => fileInput.click());
    dropzone.addEventListener('dragover', (e) => { e.preventDefault(); dropzone.classList.add('dragover'); });
    dropzone.addEventListener('dragleave', () => dropzone.classList.remove('dragover'));
    dropzone.addEventListener('drop', (e) => {
      e.preventDefault();
      dropzone.classList.remove('dragover');
      if (e.dataTransfer.files.length > 0) uploadCSVFile(e.dataTransfer.files[0]);
    });
    fileInput.addEventListener('change', (e) => {
      if (e.target.files.length > 0) uploadCSVFile(e.target.files[0]);
    });
  }

  const btnLoadSample = document.getElementById('btn-load-sample');
  if (btnLoadSample) {
    btnLoadSample.addEventListener('click', () => {
      selectActiveFile('sample_holdings.csv');
      if (uploadModal) uploadModal.classList.remove('open');
    });
  }

  // Strategy Lab & Backtesting Listeners
  const btnEval = document.getElementById('btn-run-evaluation');
  if (btnEval) btnEval.addEventListener('click', runBacktestEvaluation);

  const btnSnap = document.getElementById('btn-take-snapshot');
  if (btnSnap) btnSnap.addEventListener('click', takeDailySnapshot);

  const btnSeed = document.getElementById('btn-seed-simulation');
  if (btnSeed) btnSeed.addEventListener('click', seedHistoricalSimulation);

  // Timeframe filter chips in Strategy Lab
  document.querySelectorAll('#lab-timeframe-filters .category-chip').forEach(chip => {
    chip.addEventListener('click', () => {
      document.querySelectorAll('#lab-timeframe-filters .category-chip').forEach(c => c.classList.remove('active'));
      chip.classList.add('active');
      state.strategyLab.timeframe = Number(chip.dataset.days) || 90;
      loadRecommendationsHistory();
    });
  });

  // Table filters in Strategy Lab
  const selStatus = document.getElementById('select-history-status');
  if (selStatus) {
    selStatus.addEventListener('change', (e) => {
      state.strategyLab.statusFilter = e.target.value;
      loadRecommendationsHistory();
    });
  }

  const selStrat = document.getElementById('select-history-strategy');
  if (selStrat) {
    selStrat.addEventListener('change', (e) => {
      state.strategyLab.strategyFilter = e.target.value;
      loadRecommendationsHistory();
    });
  }
}

// Reset All Filters
function resetAllFilters() {
  state.activeCategory = 'all';
  state.activeRecCategory = 'all';
  state.quickFilter = 'all';
  state.searchQuery = '';

  const searchInput = document.getElementById('holding-search-input');
  if (searchInput) searchInput.value = '';
  const btnClear = document.getElementById('btn-clear-search');
  if (btnClear) btnClear.style.display = 'none';

  document.querySelectorAll('#category-filter-buttons .category-chip').forEach(c => {
    c.classList.toggle('active', c.dataset.category === 'all');
  });
  document.querySelectorAll('.isolation-chip').forEach(c => c.classList.remove('active'));
  document.querySelectorAll('.cat-card').forEach(c => c.classList.remove('active'));

  updateActiveFilterBanner();
  renderHoldingsTable();
  showToast('All filters cleared', 'info');
}

// Update Sort Header Icons & Styling
function updateSortHeaderIndicators() {
  document.querySelectorAll('th.sortable-th').forEach(th => {
    const col = th.dataset.sort;
    const iconEl = th.querySelector('.sort-icon');
    if (col === state.sortColumn) {
      th.classList.add('sorted-active');
      if (iconEl) iconEl.textContent = state.sortDirection === 'desc' ? '▼' : '▲';
    } else {
      th.classList.remove('sorted-active');
      if (iconEl) iconEl.textContent = '↕';
    }
  });
}

// Switch View Tabs
function switchView(viewId) {
  state.activeView = viewId;
  document.querySelectorAll('.tab-btn').forEach(btn => {
    const isMatch = btn.dataset.view === viewId;
    btn.classList.toggle('active', isMatch);
    btn.setAttribute('aria-selected', isMatch ? 'true' : 'false');
  });

  document.querySelectorAll('.view-content').forEach(view => {
    view.classList.toggle('active', view.id === viewId);
  });

  if (viewId === 'view-summary') {
    renderSummaryDashboard();
  } else if (viewId === 'view-allocation') {
    renderAllocationCharts();
  } else if (viewId === 'view-backtest') {
    loadStrategyLab();
  }
}

// Fetch Full Portfolio Data
async function fetchPortfolioData(isRefresh = false) {
  try {
    const res = await fetch(isRefresh ? '/api/portfolio?refresh=true' : '/api/portfolio');
    const data = await res.json();
    if (data.success) {
      state.holdings = data.holdings || [];
      state.metrics = data.metrics || {};
      state.strategies = data.strategies || {};
      state.activeFile = data.active_file || state.activeFile;
      state.availableFiles = data.available_files || state.availableFiles;

      renderFileSwitcher();
      renderKPICards();
      renderSummaryDashboard();
      renderCategoryFocusCards();
      renderHoldingsTable();
      updateSortHeaderIndicators();
      runRebalanceSimulation();
      
      const now = new Date();
      const timeStr = now.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit' });
      const lastSync = document.getElementById('last-sync-time');
      if (lastSync) lastSync.textContent = `Synced: Today ${timeStr} IST`;

      if (isRefresh) {
        showToast('Real-time market quotes & consensus data updated!', 'success');
      }
    }
  } catch (err) {
    console.error('Failed to load portfolio:', err);
    showToast('Failed to load live portfolio data.', 'error');
  }
}

// Render Top KPI Section
function renderKPICards() {
  const m = state.metrics;
  if (!m.total_current_value) return;

  const totalValEl = document.getElementById('kpi-total-val');
  if (totalValEl) totalValEl.textContent = formatINR(m.total_current_value);

  const investedEl = document.getElementById('kpi-invested-val');
  if (investedEl) investedEl.textContent = formatINR(m.total_invested);

  const pnlValEl = document.getElementById('kpi-pnl-val');
  const pnlPctEl = document.getElementById('kpi-pnl-pct');
  if (pnlValEl && pnlPctEl) {
    pnlValEl.textContent = (m.total_pnl >= 0 ? '+' : '') + formatINR(m.total_pnl);
    pnlValEl.className = m.total_pnl >= 0 ? 'kpi-main-number font-serif text-success' : 'kpi-main-number font-serif text-danger';
    pnlPctEl.textContent = formatPct(m.total_pnl_pct, true) + ' Net';
    pnlPctEl.className = m.total_pnl >= 0 ? 'kpi-badge badge-success' : 'kpi-badge badge-danger';
  }

  const dayBadge = document.getElementById('kpi-day-badge');
  const dayPnl = document.getElementById('kpi-day-pnl');
  if (dayBadge && dayPnl) {
    const dVal = Number(m.day_pnl || 0);
    const dPct = Number(m.day_pnl_pct || 0);
    dayBadge.textContent = formatPct(dPct, true) + ' Today';
    dayBadge.className = dVal >= 0 ? 'kpi-badge badge-neutral' : 'kpi-badge badge-danger';
    dayPnl.textContent = (dVal >= 0 ? '+' : '') + formatINR(dVal) + ' today';
  }

  const arbData = m.class_breakdown ? m.class_breakdown['Arbitrage / Cash'] : null;
  if (arbData) {
    const cashValEl = document.getElementById('kpi-cash-val');
    const cashPctEl = document.getElementById('kpi-cash-pct');
    if (cashValEl) cashValEl.textContent = formatINR(arbData.value);
    if (cashPctEl) cashPctEl.textContent = `${arbData.weight_pct}% Reserve`;
  }

  const countBadge = document.getElementById('badge-total-holdings');
  if (countBadge) countBadge.textContent = state.holdings.length;
}

// Statement File Switcher Renderer & Selector
function renderFileSwitcher() {
  const activeLabel = document.getElementById('active-file-label');
  const fileCountBadge = document.getElementById('file-count-badge');
  const dropdownList = document.getElementById('file-dropdown-list');
  const modalFilesList = document.getElementById('modal-files-list');
  const summaryFileBadge = document.getElementById('summary-file-badge-text');

  if (activeLabel) {
    activeLabel.textContent = state.activeFile || 'Select File';
  }
  if (summaryFileBadge) {
    summaryFileBadge.textContent = `ACTIVE: ${state.activeFile}`;
  }
  if (fileCountBadge) {
    fileCountBadge.textContent = `${state.availableFiles.length} Statements`;
  }

  // Populate Dropdown in Masthead
  if (dropdownList) {
    if (state.availableFiles.length === 0) {
      dropdownList.innerHTML = `<div style="padding: 12px; font-size: 0.8rem; color: var(--ft-muted); text-align: center;">No statements found.</div>`;
    } else {
      dropdownList.innerHTML = state.availableFiles.map(f => {
        const isActive = f.filename === state.activeFile;
        const icon = f.is_sample ? '📋' : '📊';
        return `
          <div class="file-dropdown-item ${isActive ? 'active' : ''}" data-filename="${f.filename}">
            <div class="file-item-icon">${icon}</div>
            <div class="file-item-info">
              <div class="file-item-name font-serif">${f.filename}</div>
              <div class="file-item-meta">${f.is_sample ? 'Benchmark Fixture' : 'Statement Upload'} • ${f.last_modified || 'Recent'}</div>
            </div>
            ${isActive ? '<span class="file-active-check">✓</span>' : ''}
          </div>
        `;
      }).join('');

      dropdownList.querySelectorAll('.file-dropdown-item').forEach(item => {
        item.addEventListener('click', () => {
          const fname = item.dataset.filename;
          selectActiveFile(fname);
          const fileDropdown = document.getElementById('file-switcher-dropdown');
          if (fileDropdown) fileDropdown.classList.remove('open');
        });
      });
    }
  }

  // Populate Switcher in Upload Modal
  if (modalFilesList) {
    modalFilesList.innerHTML = state.availableFiles.map(f => {
      const isActive = f.filename === state.activeFile;
      return `
        <div class="modal-file-row ${isActive ? 'active' : ''}" data-filename="${f.filename}">
          <div class="modal-file-left">
            <span class="modal-file-badge ${f.is_sample ? 'badge-sample' : 'badge-user'}">${f.is_sample ? 'FIXTURE' : 'STATEMENT'}</span>
            <div>
              <div class="modal-file-title font-serif">${f.filename}</div>
              <div class="modal-file-sub">${f.display_name} • ${f.last_modified}</div>
            </div>
          </div>
          <div>
            ${isActive 
              ? '<span class="badge badge-success">Active Statement</span>' 
              : `<button class="btn btn-secondary btn-xs btn-switch-file" data-filename="${f.filename}">Switch</button>`
            }
          </div>
        </div>
      `;
    }).join('');

    modalFilesList.querySelectorAll('.btn-switch-file').forEach(btn => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const fname = btn.dataset.filename;
        selectActiveFile(fname);
        const uploadModal = document.getElementById('upload-modal');
        if (uploadModal) uploadModal.classList.remove('open');
      });
    });
  }
}

async function selectActiveFile(filename) {
  showToast(`Switching active portfolio to "${filename}"...`, 'info');
  try {
    const res = await fetch('/api/files/select', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ filename })
    });
    const data = await res.json();
    if (data.success) {
      state.activeFile = data.active_file || filename;
      state.holdings = data.holdings || [];
      state.metrics = data.metrics || {};
      state.availableFiles = data.files || state.availableFiles;

      renderFileSwitcher();
      renderKPICards();
      renderSummaryDashboard();
      renderCategoryFocusCards();
      renderHoldingsTable();
      runRebalanceSimulation();

      showToast(`Switched active portfolio to "${state.activeFile}" (${state.holdings.length} assets)`, 'success');
    } else {
      showToast(`Could not switch file: ${data.error}`, 'error');
    }
  } catch (err) {
    showToast(`Network error switching files: ${err.message}`, 'error');
  }
}

// Executive Summary & Condensed Dashboard Renderer
function renderSummaryDashboard() {
  const m = state.metrics || {};
  const holdings = state.holdings || [];
  if (!m.total_current_value && holdings.length === 0) return;

  // 1. Update Top Stat Cards
  const valEl = document.getElementById('sum-stat-val');
  const dayEl = document.getElementById('sum-stat-day');
  const invEl = document.getElementById('sum-stat-invested');
  const pnlEl = document.getElementById('sum-stat-pnl');
  const pnlPctEl = document.getElementById('sum-stat-pnl-pct');
  const cashEl = document.getElementById('sum-stat-cash');
  const cashPctEl = document.getElementById('sum-stat-cash-pct');
  const hCountEl = document.getElementById('sum-stat-holdings');
  const stratEl = document.getElementById('sum-stat-strat');
  const stratSubEl = document.getElementById('sum-stat-strat-sub');

  if (valEl) valEl.textContent = formatINR(m.total_current_value);
  if (dayEl) {
    const dVal = m.day_pnl || 0;
    const dPct = m.day_pnl_pct || 0;
    dayEl.textContent = `${dVal >= 0 ? '+' : ''}${formatINR(dVal)} (${formatPct(dPct, true)}) today`;
    dayEl.className = dVal >= 0 ? 'stat-sub text-success' : 'stat-sub text-danger';
  }
  if (invEl) invEl.textContent = formatINR(m.total_invested);
  if (pnlEl) {
    pnlEl.textContent = (m.total_pnl >= 0 ? '+' : '') + formatINR(m.total_pnl);
    pnlEl.className = m.total_pnl >= 0 ? 'stat-value font-serif text-success' : 'stat-value font-serif text-danger';
  }
  if (pnlPctEl) {
    pnlPctEl.textContent = `${formatPct(m.total_pnl_pct, true)} overall gain`;
    pnlPctEl.className = m.total_pnl >= 0 ? 'stat-sub text-success' : 'stat-sub text-danger';
  }

  const arbData = m.class_breakdown ? m.class_breakdown['Arbitrage / Cash'] : null;
  if (arbData && cashEl) {
    cashEl.textContent = formatINR(arbData.value);
    if (cashPctEl) cashPctEl.textContent = `${arbData.weight_pct}% in Arbitrage Cash Buffer`;
  }
  if (hCountEl) hCountEl.textContent = holdings.length;

  // Active top strategy badge
  const activeStratKey = state.rebalanceParams.strategy_key || 'core_satellite';
  const stratObj = state.strategies[activeStratKey] || { name: 'Strategic Core-Satellite' };
  const sumStratName = document.getElementById('sum-strategy-name');
  if (sumStratName) sumStratName.textContent = stratObj.name;
  if (stratEl) stratEl.textContent = stratObj.name.split(' ')[0] + ' ' + (stratObj.name.split(' ')[1] || '');

  // 2. Render Condensed Drift Progress Bars
  const driftContainer = document.getElementById('sum-drift-bars');
  if (driftContainer && state.rebalancePlan && state.rebalancePlan.class_drift) {
    const drifts = state.rebalancePlan.class_drift;
    driftContainer.innerHTML = Object.entries(drifts).map(([ac, d]) => {
      const tol = state.rebalanceParams.tolerance_band || 3.0;
      const isOver = d.drift_pct > tol;
      const isUnder = d.drift_pct < -tol;
      const statusClass = isOver ? 'badge-amber' : (isUnder ? 'badge-teal' : 'badge-success');
      const statusText = isOver ? `+${d.drift_pct}% Overweight` : (isUnder ? `${d.drift_pct}% Underweight` : 'Balanced');
      
      const maxVal = Math.max(d.current_weight_pct, d.target_weight_pct, 40);
      const currWidth = Math.min(100, Math.max(2, (d.current_weight_pct / maxVal) * 100));
      const targetPos = Math.min(100, Math.max(2, (d.target_weight_pct / maxVal) * 100));

      return `
        <div class="mini-drift-card">
          <div class="mini-drift-header">
            <span class="mini-drift-name font-serif">${ac}</span>
            <span class="badge ${statusClass} font-mono">${statusText}</span>
          </div>
          <div class="mini-drift-numbers">
            <span>Current: <strong>${d.current_weight_pct}%</strong> (${formatINR(d.current_value)})</span>
            <span>Target: <strong>${d.target_weight_pct}%</strong> (${formatINR(d.target_value)})</span>
          </div>
          <div class="mini-bar-track">
            <div class="mini-bar-current ${isOver ? 'bar-over' : (isUnder ? 'bar-under' : 'bar-ok')}" style="width: ${currWidth}%;"></div>
            <div class="mini-bar-target-marker" style="left: ${targetPos}%;" title="Target: ${d.target_weight_pct}%"></div>
          </div>
        </div>
      `;
    }).join('');
  }

  // 3. Render Condensed Actionable Orders
  const ordersTbody = document.getElementById('sum-orders-tbody');
  const ordersSummaryBar = document.getElementById('sum-orders-summary-bar');
  if (ordersTbody && state.rebalancePlan) {
    const orders = state.rebalancePlan.orders || [];
    const actionOrders = orders.filter(o => o.action !== 'HOLD' && o.action !== 'HOLD BUFFER');

    if (actionOrders.length === 0) {
      ordersTbody.innerHTML = `
        <tr>
          <td colspan="8" class="text-center text-muted" style="padding: 24px;">
            ✓ Portfolio is fully balanced within ±${state.rebalanceParams.tolerance_band || 3.0}% tolerance. No immediate orders required.
          </td>
        </tr>
      `;
    } else {
      ordersTbody.innerHTML = actionOrders.slice(0, 8).map(o => {
        const actionBadgeClass = o.action === 'BUY' ? 'badge-success' : (o.action === 'DEPLOY CASH' ? 'badge-claret' : 'badge-amber');
        const prioClass = o.priority === 'HIGH' ? 'text-danger font-bold' : (o.priority === 'MEDIUM' ? 'text-warning font-bold' : 'text-muted');
        return `
          <tr>
            <td><span class="badge ${actionBadgeClass}">${o.action}</span></td>
            <td>
              <strong class="font-serif">${o.instrument}</strong>
              <span style="font-size: 0.72rem; color: var(--ft-muted); display: block;">${o.asset_class}</span>
            </td>
            <td class="text-right font-mono font-bold">${o.order_quantity}</td>
            <td class="text-right font-mono">${formatINR(o.price, 1)}</td>
            <td class="text-right font-mono font-bold">${formatINR(o.order_amount)}</td>
            <td class="text-center font-mono text-teal">${o.target_1 ? formatINR(o.target_1, 1) : '-'}</td>
            <td class="text-center font-mono text-danger">${o.stop_loss ? formatINR(o.stop_loss, 1) : '-'}</td>
            <td class="text-center ${prioClass}">${o.priority}</td>
          </tr>
        `;
      }).join('');
    }

    if (ordersSummaryBar && state.rebalancePlan.summary) {
      const s = state.rebalancePlan.summary;
      ordersSummaryBar.innerHTML = `
        <div class="sum-footer-pill">Total Buy: <strong>${formatINR(s.total_buy_value)}</strong> (${s.num_buys} Orders)</div>
        <div class="sum-footer-pill text-claret">Cash From Arbitrage: <strong>${formatINR(s.deploy_cash_value)}</strong></div>
        <div class="sum-footer-pill text-success">Net Capital: <strong>${formatINR(s.net_capital_required)}</strong></div>
      `;
    }
  }

  // 4. Render Dalal Street Extremes (Conviction Buys, Gainers, Laggards)
  const oversoldContainer = document.getElementById('sum-pills-oversold');
  const gainersContainer = document.getElementById('sum-pills-gainers');
  const laggardsContainer = document.getElementById('sum-pills-laggards');

  // Conviction Buys / Oversold
  const oversoldList = holdings.filter(h => {
    const rsi = h.technical?.rsi14;
    const rec = h.analysis?.recommendation;
    return (rsi && rsi <= 35) || rec === 'STRONG BUY';
  }).sort((a, b) => (b.analysis?.composite_score || 0) - (a.analysis?.composite_score || 0));

  const escHtml = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  if (oversoldContainer) {
    const elCount = document.getElementById('sum-count-oversold');
    if (elCount) elCount.textContent = `${oversoldList.length} High Conviction`;
    if (oversoldList.length === 0) {
      oversoldContainer.innerHTML = `<span class="text-muted" style="font-size: 0.8rem; padding: 10px;">No severely oversold assets currently.</span>`;
    } else {
      oversoldContainer.innerHTML = oversoldList.slice(0, 4).map(h => `
        <div class="extreme-pill-card pill-oversold js-deepdive-pill" data-symbol="${escHtml(h.instrument)}">
          <div class="pill-title font-serif"><strong>${escHtml(h.instrument)}</strong> <span class="badge badge-danger">RSI ${escHtml(h.technical?.rsi14 ?? 'N/A')}</span></div>
          <div class="pill-meta">${formatINR(h.live_price || h.ltp, 1)} • Target 1: <strong class="text-teal">${formatINR(h.analysis?.target_1, 1)}</strong></div>
          <div class="pill-score">Score: ${escHtml(h.analysis?.composite_score ?? 60)}/100 • ${escHtml(h.analysis?.recommendation || 'ACCUMULATE')}</div>
        </div>
      `).join('');
      oversoldContainer.querySelectorAll('.js-deepdive-pill').forEach(el => el.addEventListener('click', () => openDeepDiveModal(el.dataset.symbol)));
    }
  }

  // Top Gainers
  const gainersList = [...holdings].sort((a, b) => (b.net_chg || 0) - (a.net_chg || 0));
  if (gainersContainer) {
    gainersContainer.innerHTML = gainersList.slice(0, 4).map(h => `
      <div class="extreme-pill-card pill-gainer js-deepdive-pill" data-symbol="${escHtml(h.instrument)}">
        <div class="pill-title font-serif"><strong>${escHtml(h.instrument)}</strong> <span class="badge badge-success">+${(h.net_chg || 0).toFixed(1)}%</span></div>
        <div class="pill-meta">P&L: <strong class="text-success">+${formatINR(h.pnl)}</strong></div>
        <div class="pill-score">Value: ${formatINR(h.current_value)}</div>
      </div>
    `).join('');
    gainersContainer.querySelectorAll('.js-deepdive-pill').forEach(el => el.addEventListener('click', () => openDeepDiveModal(el.dataset.symbol)));
  }

  // Top Laggards / Drawdowns
  const laggardsList = [...holdings].sort((a, b) => (a.net_chg || 0) - (b.net_chg || 0));
  if (laggardsContainer) {
    laggardsContainer.innerHTML = laggardsList.slice(0, 4).map(h => `
      <div class="extreme-pill-card pill-laggard js-deepdive-pill" data-symbol="${escHtml(h.instrument)}">
        <div class="pill-title font-serif"><strong>${escHtml(h.instrument)}</strong> <span class="badge badge-warning">${(h.net_chg || 0).toFixed(1)}%</span></div>
        <div class="pill-meta">P&L: <strong class="text-danger">${formatINR(h.pnl)}</strong></div>
        <div class="pill-score">Value: ${formatINR(h.current_value)}</div>
      </div>
    `).join('');
    laggardsContainer.querySelectorAll('.js-deepdive-pill').forEach(el => el.addEventListener('click', () => openDeepDiveModal(el.dataset.symbol)));
  }

  // 5. Render Asset Class Breakdown Table
  const breakdownTbody = document.getElementById('sum-breakdown-tbody');
  if (breakdownTbody && m.class_breakdown && state.rebalancePlan && state.rebalancePlan.class_drift) {
    const drifts = state.rebalancePlan.class_drift;
    breakdownTbody.innerHTML = Object.entries(m.class_breakdown).map(([ac, c]) => {
      const d = drifts[ac] || {};
      const tol = state.rebalanceParams.tolerance_band || 3.0;
      const isOver = d.drift_pct > tol;
      const isUnder = d.drift_pct < -tol;
      const postureBadge = isOver 
        ? `<span class="badge badge-amber">+${d.drift_pct}% Overweight</span>` 
        : (isUnder ? `<span class="badge badge-teal">${d.drift_pct}% Underweight</span>` : `<span class="badge badge-success">Balanced</span>`);

      const pnlClass = c.pnl >= 0 ? 'text-success' : 'text-danger';

      return `
        <tr>
          <td><strong class="font-serif">${ac}</strong></td>
          <td class="text-center font-mono">${c.holdings_count}</td>
          <td class="text-right font-mono">${formatINR(c.invested)}</td>
          <td class="text-right font-mono font-bold">${formatINR(c.value)}</td>
          <td class="text-right font-mono ${pnlClass}">
            ${c.pnl >= 0 ? '+' : ''}${formatINR(c.pnl)} (${formatPct(c.pnl_pct, true)})
          </td>
          <td class="text-right font-mono font-bold">${c.weight_pct}%</td>
          <td class="text-right font-mono text-muted">${d.target_weight_pct ? d.target_weight_pct + '%' : '-'}</td>
          <td class="text-center">${postureBadge}</td>
        </tr>
      `;
    }).join('');
  }
}

// Render Recommendation Category Isolation Cards
function renderCategoryFocusCards() {
  const container = document.getElementById('category-cards-grid');
  if (!container) return;

  // Group holdings by recommendation_category
  const groups = {};
  state.holdings.forEach(h => {
    const cat = h.analysis?.recommendation_category || 'Strategic Satellite';
    if (!groups[cat]) {
      groups[cat] = {
        name: cat,
        theme: h.analysis?.recommendation_theme || 'Diversified Asset',
        count: 0,
        totalVal: 0,
        totalPnl: 0
      };
    }
    groups[cat].count++;
    groups[cat].totalVal += (h.current_value || 0);
    groups[cat].totalPnl += (h.pnl || 0);
  });

  const categories = Object.values(groups);

  container.innerHTML = categories.map(cat => {
    const isActive = state.activeRecCategory === cat.name;
    const pnlColor = cat.totalPnl >= 0 ? 'text-success' : 'text-danger';
    return `
      <div class="cat-card ${isActive ? 'active' : ''}" data-reccat="${cat.name}">
        <div>
          <div class="cat-card-header">
            <span class="cat-card-name">${cat.name}</span>
            <span class="cat-card-count">${cat.count}</span>
          </div>
          <div class="cat-card-desc">${cat.theme}</div>
        </div>
        <div class="cat-card-footer">
          <span class="cat-card-val">${formatINR(cat.totalVal)}</span>
          <span class="${pnlColor}">${(cat.totalPnl >= 0 ? '+' : '')}${formatINR(cat.totalPnl)}</span>
        </div>
      </div>
    `;
  }).join('');

  // Attach card click handlers for instant isolation
  container.querySelectorAll('.cat-card').forEach(card => {
    card.addEventListener('click', () => {
      const recCat = card.dataset.reccat;
      if (state.activeRecCategory === recCat) {
        state.activeRecCategory = 'all';
        card.classList.remove('active');
      } else {
        container.querySelectorAll('.cat-card').forEach(c => c.classList.remove('active'));
        card.classList.add('active');
        state.activeRecCategory = recCat;
      }
      updateActiveFilterBanner();
      renderHoldingsTable();
    });
  });
}

// Filter and Sort Holdings Helper
function getFilteredAndSortedHoldings() {
  let filtered = [...state.holdings];

  // 1. Asset Class Filter
  if (state.activeCategory !== 'all') {
    filtered = filtered.filter(h => h.asset_class === state.activeCategory);
  }

  // 2. Recommendation Category Isolation
  if (state.activeRecCategory !== 'all') {
    filtered = filtered.filter(h => (h.analysis?.recommendation_category || '') === state.activeRecCategory);
  }

  // 3. Quick Isolation Chips
  if (state.quickFilter === 'oversold') {
    filtered = filtered.filter(h => (h.technical?.rsi14 || 50) <= 32);
  } else if (state.quickFilter === 'strong_buy') {
    filtered = filtered.filter(h => (h.analysis?.recommendation || '').includes('STRONG BUY'));
  } else if (state.quickFilter === 'gainers') {
    filtered = filtered.filter(h => (h.pnl || 0) > 0);
  } else if (state.quickFilter === 'laggards') {
    filtered = filtered.filter(h => (h.pnl || 0) < 0);
  }

  // 4. Search Filter
  if (state.searchQuery) {
    filtered = filtered.filter(h => {
      const sym = (h.instrument || '').toLowerCase();
      const sub = (h.sub_class || '').toLowerCase();
      const theme = (h.analysis?.recommendation_theme || '').toLowerCase();
      const cat = (h.analysis?.recommendation_category || '').toLowerCase();
      const rec = (h.analysis?.recommendation || '').toLowerCase();
      return sym.includes(state.searchQuery) || sub.includes(state.searchQuery) ||
             theme.includes(state.searchQuery) || cat.includes(state.searchQuery) || rec.includes(state.searchQuery);
    });
  }

  // 5. Interactive Column Sorting
  filtered.sort((a, b) => {
    let aVal, bVal;
    switch (state.sortColumn) {
      case 'instrument':
        aVal = (a.instrument || '').toLowerCase();
        bVal = (b.instrument || '').toLowerCase();
        return state.sortDirection === 'asc' ? aVal.localeCompare(bVal) : bVal.localeCompare(aVal);
      case 'qty':
        aVal = a.quantity || 0;
        bVal = b.quantity || 0;
        break;
      case 'ltp':
        aVal = a.live_price || a.ltp || 0;
        bVal = b.live_price || b.ltp || 0;
        break;
      case 'val':
        aVal = a.current_value || 0;
        bVal = b.current_value || 0;
        break;
      case 'pnl':
        aVal = a.pnl || 0;
        bVal = b.pnl || 0;
        break;
      case 'rsi':
        aVal = a.technical?.rsi14 !== undefined ? a.technical.rsi14 : 999;
        bVal = b.technical?.rsi14 !== undefined ? b.technical.rsi14 : 999;
        break;
      case 'upside':
        aVal = a.analysis?.upside_pct || -999;
        bVal = b.analysis?.upside_pct || -999;
        break;
      case 'score':
        aVal = a.analysis?.composite_score || 0;
        bVal = b.analysis?.composite_score || 0;
        break;
      default:
        aVal = a.current_value || 0;
        bVal = b.current_value || 0;
    }

    if (state.sortDirection === 'asc') {
      return aVal > bVal ? 1 : (aVal < bVal ? -1 : 0);
    } else {
      return aVal < bVal ? 1 : (aVal > bVal ? -1 : 0);
    }
  });

  return filtered;
}

// Update Active Filter Banner Text
function updateActiveFilterBanner() {
  const banner = document.getElementById('active-filter-banner');
  const bannerText = document.getElementById('active-filter-text');
  if (!banner || !bannerText) return;

  const filters = [];
  if (state.activeRecCategory !== 'all') {
    filters.push(`Category: "${state.activeRecCategory}"`);
  }
  if (state.activeCategory !== 'all') {
    filters.push(`Asset Class: "${state.activeCategory}"`);
  }
  if (state.quickFilter !== 'all') {
    const labels = { oversold: 'RSI ≤ 32 Dips', strong_buy: 'Strong Buys', gainers: 'Gainers', laggards: 'Drawdowns' };
    filters.push(labels[state.quickFilter] || state.quickFilter);
  }
  if (state.searchQuery) {
    filters.push(`Search: "${state.searchQuery}"`);
  }

  if (filters.length > 0) {
    const list = getFilteredAndSortedHoldings();
    const sumVal = list.reduce((acc, h) => acc + (h.current_value || 0), 0);
    bannerText.innerHTML = `Isolating: <strong>${filters.join(' &bull; ')}</strong> (${list.length} holdings &bull; ${formatINR(sumVal)})`;
    banner.style.display = 'flex';
  } else {
    banner.style.display = 'none';
  }
}

// Render Holdings Table (Flat or Grouped View)
function renderHoldingsTable() {
  const tbody = document.getElementById('holdings-tbody');
  if (!tbody) return;

  const filtered = getFilteredAndSortedHoldings();

  if (filtered.length === 0) {
    tbody.innerHTML = `
      <tr>
        <td colspan="10" class="text-center" style="padding: 48px; color: var(--ft-muted);">
          <div style="font-size: 1.1rem; font-family: var(--font-serif); margin-bottom: 6px; color: var(--ft-ink);">No holdings match your current filter</div>
          <p style="font-size: 0.8rem;">Try clearing search keywords or resetting category isolation.</p>
          <button class="btn btn-secondary btn-sm" onclick="resetAllFilters()" style="margin-top: 12px;">Reset All Filters</button>
        </td>
      </tr>
    `;
    return;
  }

  // GROUPED VIEW
  if (state.viewMode === 'grouped') {
    const groups = {};
    filtered.forEach(h => {
      const cat = h.analysis?.recommendation_category || 'Strategic Satellite';
      if (!groups[cat]) groups[cat] = [];
      groups[cat].push(h);
    });

    let html = '';
    for (const [groupName, items] of Object.entries(groups)) {
      const groupVal = items.reduce((acc, h) => acc + (h.current_value || 0), 0);
      const groupPnl = items.reduce((acc, h) => acc + (h.pnl || 0), 0);
      const pnlClass = groupPnl >= 0 ? 'text-success' : 'text-danger';

      html += `
        <tr class="group-header-row">
          <td colspan="10">
            <div class="group-header-content">
              <span>
                <strong class="group-title-badge font-serif">■ ${groupName}</strong>
                <span style="font-size: 0.75rem; color: var(--ft-muted); font-family: var(--font-sans);">(${items.length} ${items.length === 1 ? 'asset' : 'assets'})</span>
              </span>
              <span class="group-subtotal font-mono">
                Total Value: <strong style="color: var(--ft-ink);">${formatINR(groupVal)}</strong> &bull; P&L: <strong class="${pnlClass}">${(groupPnl >= 0 ? '+' : '')}${formatINR(groupPnl)}</strong>
              </span>
            </div>
          </td>
        </tr>
      `;

      html += items.map(h => renderHoldingRow(h)).join('');
    }
    tbody.innerHTML = html;
  } else {
    // FLAT VIEW
    tbody.innerHTML = filtered.map(h => renderHoldingRow(h)).join('');
  }

  // Attach Deep Dive click handlers to buttons and instrument columns
  document.querySelectorAll('.btn-deepdive, .col-instrument').forEach(el => {
    el.style.cursor = 'pointer';
    el.addEventListener('click', (e) => {
      e.stopPropagation();
      const sym = el.dataset.symbol || el.closest('tr')?.querySelector('.btn-deepdive')?.dataset.symbol;
      if (sym) openDeepDiveModal(sym);
    });
  });
}

// Render a single Holding Row HTML
function renderHoldingRow(h) {
  const tech = h.technical || {};
  const fund = h.fundamental || {};
  const analysis = h.analysis || {};
  const price = h.live_price || h.ltp;

  // RSI styling
  let rsiBadge = '<span class="pill-rsi rsi-neutral">N/A</span>';
  if (tech.rsi14 !== undefined && tech.rsi14 !== null) {
    if (tech.rsi14 <= 20) {
      rsiBadge = `<span class="pill-rsi rsi-deep-oversold" title="Deeply Oversold Bullish Value">RSI ${tech.rsi14} 🔥</span>`;
    } else if (tech.rsi14 <= 32) {
      rsiBadge = `<span class="pill-rsi rsi-oversold" title="Oversold Pullback">RSI ${tech.rsi14}</span>`;
    } else if (tech.rsi14 >= 70) {
      rsiBadge = `<span class="pill-rsi rsi-overbought" title="Overbought">RSI ${tech.rsi14}</span>`;
    } else {
      rsiBadge = `<span class="pill-rsi rsi-neutral">RSI ${tech.rsi14}</span>`;
    }
  }

  // Recommendation Badge
  const rec = analysis.recommendation || 'HOLD';
  let recBadgeClass = 'badge-hold';
  if (rec.includes('STRONG BUY')) recBadgeClass = 'badge-strong-buy';
  else if (rec.includes('ACCUMULATE')) recBadgeClass = 'badge-accumulate';
  else if (rec.includes('TRIM')) recBadgeClass = 'badge-trim';
  else if (rec.includes('BUFFER')) recBadgeClass = 'badge-deploy';

  // Upside text
  let upsideText = '<span class="text-muted">-</span>';
  if (analysis.upside_pct !== undefined && analysis.upside_pct !== null) {
    const clr = analysis.upside_pct > 0 ? 'text-success' : 'text-danger';
    upsideText = `<span class="${clr} font-mono font-bold">${analysis.upside_pct > 0 ? '+' : ''}${analysis.upside_pct}%</span>`;
  }

  const pnlColorClass = (h.pnl || 0) >= 0 ? 'text-success' : 'text-danger';
  const categoryName = analysis.recommendation_category || h.asset_class;

  return `
    <tr>
      <td>
        <div class="col-instrument">
          <span class="instrument-symbol font-serif">${h.instrument}</span>
          <span class="instrument-category-tag">${categoryName}</span>
          <span class="instrument-sub">${h.asset_class} &bull; ${h.sub_class}</span>
        </div>
      </td>
      <td class="text-right">
        <div class="price-cell font-mono">${h.quantity.toLocaleString('en-IN')}</div>
        <span class="price-change text-muted">Cost ${formatINR(h.avg_cost, 2)}</span>
      </td>
      <td class="text-right">
        <div class="price-cell font-mono font-bold">${formatINR(price, 2)}</div>
        <span class="price-change ${h.day_chg >= 0 ? 'text-success' : 'text-danger'} font-mono">${formatPct(h.day_chg, true)}</span>
      </td>
      <td class="text-right">
        <div class="price-cell font-mono font-bold">${formatINR(h.current_value)}</div>
        <span class="price-change text-muted font-mono">${formatINR(h.invested)} cost</span>
      </td>
      <td class="text-right">
        <div class="price-cell font-mono ${pnlColorClass} font-bold">${(h.pnl >= 0 ? '+' : '')}${formatINR(h.pnl)}</div>
        <span class="price-change ${pnlColorClass} font-mono">${formatPct(h.net_chg, true)}</span>
      </td>
      <td class="text-center">
        <div style="display: flex; flex-direction: column; align-items: center; gap: 3px;">
          ${rsiBadge}
          <span style="font-size: 0.68rem; color: var(--ft-muted);">${tech.trend || 'Balanced'}</span>
        </div>
      </td>
      <td class="text-center">
        <div style="font-size: 0.78rem;">
          ${fund.pe ? `<span class="font-mono text-muted">PE ${fund.pe}</span> &bull; ` : ''}
          ${upsideText}
        </div>
      </td>
      <td class="text-center">
        <div style="display: flex; flex-direction: column; align-items: center; gap: 3px;">
          <span class="badge-rec ${recBadgeClass}">${rec}</span>
          <span style="font-size: 0.68rem; font-family: var(--font-mono); color: var(--ft-muted);">Score ${analysis.composite_score || 50}/100</span>
        </div>
      </td>
      <td class="text-center">
        <div class="target-cluster font-mono">
          <div class="target-row"><span>T1 (Swing):</span> <strong class="text-teal">${formatINR(analysis.target_1, 1)}</strong></div>
          <div class="target-row"><span>T2 (Target):</span> <strong class="text-success">${formatINR(analysis.target_2, 1)}</strong></div>
          <div class="target-row"><span>Stop Loss:</span> <strong class="sl-text">${formatINR(analysis.stop_loss, 1)}</strong></div>
        </div>
      </td>
      <td class="text-center">
        <button class="btn btn-secondary btn-sm btn-deepdive" data-symbol="${h.instrument}">
          Inspect
        </button>
      </td>
    </tr>
  `;
}

// Run Rebalance Simulation
async function runRebalanceSimulation() {
  try {
    const res = await fetch('/api/rebalance', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(state.rebalanceParams)
    });
    const data = await res.json();
    if (data.success) {
      state.rebalancePlan = data.plan;
      renderRebalanceOrders();
      renderDriftTable();
      renderSummaryDashboard();
      if (state.activeView === 'view-allocation') {
        renderAllocationCharts();
      }
    }
  } catch (err) {
    console.error('Rebalance simulation error:', err);
  }
}

// Render Orders Sheet in View 2
function renderRebalanceOrders() {
  const plan = state.rebalancePlan;
  if (!plan) return;

  const summaryContainer = document.getElementById('orders-summary-container');
  const tbody = document.getElementById('orders-tbody');
  const badgeOrders = document.getElementById('badge-action-orders');

  if (summaryContainer) {
    const totalOrders = plan.summary?.total_buy_orders ?? plan.summary?.num_buys ?? 0;
    const totalBuy = plan.summary?.total_buy_amount ?? plan.summary?.total_buy_value ?? 0;
    const cashDeployed = plan.summary?.cash_deployed_from_arbitrage ?? plan.summary?.deploy_cash_value ?? 0;
    const netCash = plan.summary?.net_cash_required ?? plan.summary?.net_capital_required ?? 0;

    summaryContainer.innerHTML = `
      <div class="order-stat-card">
        <div class="order-stat-label">TOTAL BUY ORDERS</div>
        <div class="order-stat-number text-success font-serif">${totalOrders} Orders</div>
      </div>
      <div class="order-stat-card">
        <div class="order-stat-label">CAPITAL DEPLOYMENT</div>
        <div class="order-stat-number text-teal font-serif">${formatINR(totalBuy)}</div>
      </div>
      <div class="order-stat-card">
        <div class="order-stat-label">ARBITRAGE RESERVE DRAW</div>
        <div class="order-stat-number text-claret font-serif">${formatINR(cashDeployed)}</div>
      </div>
      <div class="order-stat-card">
        <div class="order-stat-label">NET FRESH CASH REQUIRED</div>
        <div class="order-stat-number font-serif">${formatINR(netCash)}</div>
      </div>
    `;
  }

  if (badgeOrders) {
    const totalOrders = plan.summary?.total_buy_orders ?? plan.summary?.num_buys ?? 0;
    badgeOrders.textContent = `${totalOrders} Orders`;
  }

  if (!tbody) return;

  tbody.innerHTML = plan.orders.map(o => {
    let actionBadge = 'badge-hold';
    if (o.action === 'BUY') actionBadge = 'badge-strong-buy';
    else if (o.action === 'SELL') actionBadge = 'badge-danger';
    else if (o.action === 'DEPLOY CASH') actionBadge = 'badge-deploy';
    else if (o.action === 'HOLD BUFFER') actionBadge = 'badge-hold';

    let priorityBadge = 'priority-med';
    if (o.priority === 'HIGH') priorityBadge = 'priority-high';
    else if (o.priority === 'LOW') priorityBadge = 'priority-low';

    return `
      <tr>
        <td><span class="badge-rec ${actionBadge}">${o.action}</span></td>
        <td>
          <div class="col-instrument">
            <span class="instrument-symbol font-serif">${o.instrument}</span>
            <span class="instrument-category-tag">${o.recommendation_category || o.recommendation}</span>
          </div>
        </td>
        <td><span class="instrument-sub">${o.asset_class}</span></td>
        <td class="text-right font-mono">${formatINR(o.current_value)}</td>
        <td class="text-right font-mono">${formatINR(o.target_value)}</td>
        <td class="text-right font-mono">${formatINR(o.price, 2)}</td>
        <td class="text-center font-mono font-bold ${o.order_quantity > 0 ? 'text-teal' : 'text-muted'}">
          ${o.order_quantity > 0 ? o.order_quantity.toLocaleString('en-IN') : '-'}
        </td>
        <td class="text-right font-mono font-bold ${o.order_amount > 0 ? 'text-success' : 'text-muted'}">
          ${o.order_amount > 0 ? formatINR(o.order_amount) : '-'}
        </td>
        <td class="text-center">
          <span class="priority-pill ${priorityBadge}">${o.priority}</span>
        </td>
        <td class="text-center font-mono text-muted" style="font-size: 0.72rem;">
          ${o.target_1 ? `T1: ${formatINR(o.target_1, 0)} &bull; T2: ${formatINR(o.target_2, 0)}` : '-'}
        </td>
      </tr>
    `;
  }).join('');
}

// Render Drift Table in View 3
function renderDriftTable() {
  const plan = state.rebalancePlan;
  if (!plan || !plan.class_drift) return;

  const tbody = document.getElementById('drift-tbody');
  if (!tbody) return;

  tbody.innerHTML = Object.entries(plan.class_drift).map(([ac, d]) => {
    const driftColor = d.drift_pct > 0 ? 'text-danger' : (d.drift_pct < 0 ? 'text-teal' : 'text-muted');
    return `
      <tr>
        <td class="font-bold font-serif">${ac}</td>
        <td class="text-right font-mono">${formatINR(d.current_value)}</td>
        <td class="text-right font-mono">${d.current_weight_pct}%</td>
        <td class="text-right font-mono text-teal font-bold">${d.target_weight_pct}%</td>
        <td class="text-right font-mono">${formatINR(d.target_value)}</td>
        <td class="text-right font-mono ${driftColor} font-bold">${d.drift_pct > 0 ? '+' : ''}${d.drift_pct}%</td>
        <td class="text-right font-mono ${driftColor}">${formatINR(d.drift_value)}</td>
        <td class="text-center">
          <span class="badge ${d.status === 'Within Tolerance' ? 'badge-neutral' : (d.status === 'Overweight' ? 'badge-amber' : 'badge-claret')}">
            ${d.status}
          </span>
        </td>
        <td class="text-center">
          <span class="badge-rec ${d.action.includes('BUY') ? 'badge-strong-buy' : (d.action.includes('TRIM') ? 'badge-trim' : 'badge-hold')}">
            ${d.action}
          </span>
        </td>
      </tr>
    `;
  }).join('');
}

// Render Allocation & Drift Charts using Chart.js with FT Styling
function renderAllocationCharts() {
  const m = state.metrics;
  const plan = state.rebalancePlan;
  if (!m.class_breakdown || !plan) return;

  const labels = Object.keys(m.class_breakdown);
  const currentValues = labels.map(l => m.class_breakdown[l].value);
  const currentWeights = labels.map(l => m.class_breakdown[l].weight_pct);
  const targetWeights = labels.map(l => plan.class_drift[l]?.target_weight_pct || 0);

  const isDark = state.theme === 'ft-dark';
  const textColor = isDark ? '#f7ede2' : '#262a33';
  const gridColor = isDark ? 'rgba(255, 255, 255, 0.08)' : 'rgba(0, 0, 0, 0.06)';

  const ftColors = [
    '#990f3d', // FT Claret
    '#0d7680', // FT Teal
    '#0f5499', // FT Blue
    '#a85d00', // FT Amber
    '#008040'  // FT Green
  ];

  // 1. Doughnut Allocation Chart
  const ctxAllocation = document.getElementById('chart-current-allocation');
  if (ctxAllocation) {
    if (state.charts.allocation) state.charts.allocation.destroy();
    state.charts.allocation = new Chart(ctxAllocation, {
      type: 'doughnut',
      data: {
        labels: labels,
        datasets: [{
          data: currentValues,
          backgroundColor: ftColors,
          borderColor: isDark ? '#1a1f2c' : '#ffffff',
          borderWidth: 2,
          hoverOffset: 6
        }]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: {
            position: 'right',
            labels: {
              color: textColor,
              font: { family: 'Inter', size: 12 },
              padding: 14
            }
          },
          tooltip: {
            callbacks: {
              label: function(ctx) {
                const val = ctx.raw;
                const total = ctx.dataset.data.reduce((a, b) => a + b, 0);
                const pct = ((val / total) * 100).toFixed(1);
                return ` ${ctx.label}: ${formatINR(val)} (${pct}%)`;
              }
            }
          }
        },
        cutout: '68%'
      }
    });
  }

  // 2. Drift Comparison Bar Chart
  const ctxDrift = document.getElementById('chart-drift-bars');
  if (ctxDrift) {
    if (state.charts.drift) state.charts.drift.destroy();
    state.charts.drift = new Chart(ctxDrift, {
      type: 'bar',
      data: {
        labels: labels,
        datasets: [
          {
            label: 'Current Allocation (%)',
            data: currentWeights,
            backgroundColor: isDark ? 'rgba(230, 57, 107, 0.75)' : '#990f3d',
            borderRadius: 3
          },
          {
            label: 'Target Bounds (%)',
            data: targetWeights,
            backgroundColor: isDark ? 'rgba(34, 184, 199, 0.75)' : '#0d7680',
            borderRadius: 3
          }
        ]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        scales: {
          x: {
            grid: { color: gridColor },
            ticks: { color: textColor, font: { family: 'Inter', size: 11 } }
          },
          y: {
            grid: { color: gridColor },
            ticks: {
              color: textColor,
              callback: v => v + '%'
            }
          }
        },
        plugins: {
          legend: {
            labels: { color: textColor, font: { family: 'Inter', size: 12 } }
          }
        }
      }
    });
  }
}

// Open Stock Deep Dive Modal
async function openDeepDiveModal(symbol) {
  const modal = document.getElementById('deepdive-modal');
  const body = document.getElementById('modal-content-area');
  const tickerEl = document.getElementById('modal-ticker');
  const nameEl = document.getElementById('modal-company-name');
  const badgeEl = document.getElementById('modal-badge-rec');

  if (!modal || !body) return;

  body.innerHTML = `<div class="text-center" style="padding: 40px; color: var(--ft-muted); font-family: var(--font-serif);">Retrieving comprehensive Dalal Street intelligence...</div>`;
  modal.classList.add('open');

  try {
    const res = await fetch(`/api/deepdive/${encodeURIComponent(symbol)}`);
    const data = await res.json();
    if (!data.success) {
      body.textContent = data.error || 'Could not load instrument details.';
      return;
    }
    if (data.success) {
      const h = data.holding;
      const tech = data.technical || {};
      const fund = data.fundamental || {};
      const analysis = data.analysis || {};

      tickerEl.textContent = h.instrument;
      nameEl.textContent = `${h.instrument} (${h.asset_class} • ${analysis.recommendation_category || ''})`;
      badgeEl.textContent = analysis.recommendation || 'HOLD';
      badgeEl.className = `badge ${analysis.action_badge === 'success' ? 'badge-success' : 'badge-claret'}`;

      const curPrice = h.live_price || h.ltp;
      const w52High = tech.w52_high || curPrice;
      const w52Low = tech.w52_low || curPrice;
      const rangeSpan = Math.max(1, w52High - w52Low);
      const curPosPct = Math.min(100, Math.max(0, ((curPrice - w52Low) / rangeSpan) * 100));

      body.innerHTML = `
        <!-- Price & 52-Week Range Bar -->
        <div class="target-slider-card">
          <div style="display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 8px;">
            <div>
              <span style="font-size: 2rem; font-weight: 800; font-family: var(--font-serif);">${formatINR(curPrice, 2)}</span>
              <span style="margin-left: 8px;" class="${h.day_chg >= 0 ? 'text-success' : 'text-danger'} font-mono font-bold">${formatPct(h.day_chg, true)}</span>
            </div>
            <div style="font-size: 0.82rem; color: var(--ft-muted);">
              Current Holding: <strong style="color: var(--ft-ink);">${h.quantity} units</strong> &bull; Total Value: <strong style="color: var(--ft-ink);">${formatINR(h.current_value)}</strong>
            </div>
          </div>

          <div style="margin-top: 14px;">
            <div style="display: flex; justify-content: space-between; font-size: 0.72rem; color: var(--ft-muted); font-family: var(--font-mono);">
              <span>52W Low: ${formatINR(w52Low, 1)}</span>
              <span>52-Week Price Position (${curPosPct.toFixed(0)}%)</span>
              <span>52W High: ${formatINR(w52High, 1)}</span>
            </div>
            <div class="analyst-bar">
              <div class="analyst-marker" style="left: ${curPosPct}%;"></div>
            </div>
          </div>
        </div>

        <!-- Metric Boxes Grid -->
        <div class="deepdive-grid">
          <!-- Technical Indicators -->
          <div class="metric-box">
            <div class="metric-box-title">
              <span>Technical Indicators</span>
            </div>
            <div class="metric-row">
              <span class="metric-lbl">RSI (14-period)</span>
              <span class="metric-val ${tech.rsi14 <= 32 ? 'text-danger' : ''}">${tech.rsi14 || 'N/A'}</span>
            </div>
            <div class="metric-row">
              <span class="metric-lbl">20 SMA (Short-term)</span>
              <span class="metric-val">${tech.sma20 ? formatINR(tech.sma20, 1) : 'N/A'}</span>
            </div>
            <div class="metric-row">
              <span class="metric-lbl">50 SMA (Medium-term)</span>
              <span class="metric-val">${tech.sma50 ? formatINR(tech.sma50, 1) : 'N/A'}</span>
            </div>
            <div class="metric-row">
              <span class="metric-lbl">200 SMA (Long-term)</span>
              <span class="metric-val">${tech.sma200 ? formatINR(tech.sma200, 1) : 'N/A'}</span>
            </div>
            <div class="metric-row">
              <span class="metric-lbl">20-Day Swing Support</span>
              <span class="metric-val text-success font-bold">${tech.support ? formatINR(tech.support, 1) : 'N/A'}</span>
            </div>
            <div class="metric-row">
              <span class="metric-lbl">20-Day Swing Resistance</span>
              <span class="metric-val text-teal font-bold">${tech.resistance ? formatINR(tech.resistance, 1) : 'N/A'}</span>
            </div>
          </div>

          <!-- Fundamentals & Consensus -->
          <div class="metric-box">
            <div class="metric-box-title">
              <span>Fundamentals & Institutional Consensus</span>
            </div>
            <div class="metric-row">
              <span class="metric-lbl">Trailing P/E Ratio</span>
              <span class="metric-val">${fund.pe || 'N/A'}</span>
            </div>
            <div class="metric-row">
              <span class="metric-lbl">Forward P/E Ratio</span>
              <span class="metric-val">${fund.forward_pe || 'N/A'}</span>
            </div>
            <div class="metric-row">
              <span class="metric-lbl">Net Profit Margin</span>
              <span class="metric-val">${fund.profit_margins_pct ? fund.profit_margins_pct + '%' : 'N/A'}</span>
            </div>
            <div class="metric-row">
              <span class="metric-lbl">Debt to Equity</span>
              <span class="metric-val">${fund.debt_to_equity ? fund.debt_to_equity + '%' : 'N/A'}</span>
            </div>
            <div class="metric-row">
              <span class="metric-lbl">Analyst Consensus</span>
              <span class="metric-val text-claret font-bold">${(fund.recommendation_key || 'HOLD').toUpperCase()} (${fund.num_analysts || 0} analysts)</span>
            </div>
            <div class="metric-row">
              <span class="metric-lbl">Analyst Target (Mean)</span>
              <span class="metric-val text-success font-bold">${fund.target_mean ? formatINR(fund.target_mean, 1) : 'N/A'}</span>
            </div>
          </div>
        </div>

        <!-- Actionable Quant Plan -->
        <div class="target-slider-card">
          <div class="metric-box-title">
            <span>Quant Trade Plan & Strategic Bounds</span>
          </div>
          <div style="display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-top: 10px;">
            <div class="order-stat-card">
              <div class="order-stat-label">SWING TARGET 1</div>
              <div class="order-stat-number text-teal font-serif">${formatINR(analysis.target_1, 1)}</div>
            </div>
            <div class="order-stat-card">
              <div class="order-stat-label">CONSENSUS TARGET 2</div>
              <div class="order-stat-number text-success font-serif">${formatINR(analysis.target_2, 1)}</div>
            </div>
            <div class="order-stat-card">
              <div class="order-stat-label">STOP LOSS</div>
              <div class="order-stat-number text-danger font-serif">${formatINR(analysis.stop_loss, 1)}</div>
            </div>
            <div class="order-stat-card">
              <div class="order-stat-label">RISK / REWARD</div>
              <div class="order-stat-number font-serif">${analysis.risk_reward}:1</div>
            </div>
          </div>
          <p style="font-size: 0.82rem; color: var(--ft-muted); margin-top: 12px; line-height: 1.4; font-style: italic;">
            <strong>Editorial Rationale:</strong> ${analysis.reason || 'Consolidating position. Rebalance according to strategic asset allocation bounds.'}
          </p>
        </div>
      `;
    }
  } catch (err) {
    body.innerHTML = `<div class="text-center text-danger" style="padding: 40px;">Failed to load deep dive analysis.</div>`;
  }
}

// Upload Daily CSV File
async function uploadCSVFile(file) {
  const formData = new FormData();
  formData.append('file', file);

  showToast(`Ingesting and parsing ${file.name}...`, 'info');

  try {
    const res = await fetch('/api/upload', {
      method: 'POST',
      body: formData
    });
    const data = await res.json();
    if (data.success) {
      const uploadModal = document.getElementById('upload-modal');
      if (uploadModal) uploadModal.classList.remove('open');
      state.activeFile = data.active_file || state.activeFile;
      state.availableFiles = data.files || state.availableFiles;
      state.holdings = data.holdings || [];
      state.metrics = data.metrics || {};
      renderFileSwitcher();
      renderKPICards();
      renderSummaryDashboard();
      renderCategoryFocusCards();
      renderHoldingsTable();
      updateSortHeaderIndicators();
      runRebalanceSimulation();
      showToast(data.message || 'Daily CSV statement parsed and analyzed!', 'success');
    } else {
      showToast(data.error || 'Failed to parse CSV.', 'error');
    }
  } catch (err) {
    showToast('Upload error. Please verify the CSV statement.', 'error');
  }
}

// Copy Orders to Clipboard
function copyOrdersToClipboard() {
  const plan = state.rebalancePlan;
  if (!plan || !plan.orders) return;

  const totalBuy = plan.summary?.total_buy_amount ?? plan.summary?.total_buy_value ?? 0;
  const cashDeployed = plan.summary?.cash_deployed_from_arbitrage ?? plan.summary?.deploy_cash_value ?? 0;
  const stratName = plan.strategy?.name || plan.strategy_name || 'Strategic Rebalance';

  const lines = [
    `=== QuantRebalance Trade Orders Sheet (FT Edition) ===`,
    `Strategy: ${stratName}`,
    `Total Buy Amount: ${formatINR(totalBuy)}`,
    `Cash from Arbitrage Buffer: ${formatINR(cashDeployed)}`,
    ``,
    `Action | Instrument | Category | Units | Price | Amount | Priority`
  ];

  plan.orders.forEach(o => {
    if (o.action !== 'HOLD' && o.action !== 'HOLD BUFFER') {
      lines.push(`${o.action} | ${o.instrument} | ${o.recommendation_category || ''} | ${o.order_quantity} | ₹${o.price} | ₹${o.order_amount} | ${o.priority}`);
    }
  });

  navigator.clipboard.writeText(lines.join('\n')).then(() => {
    showToast('Orders copied to clipboard!', 'success');
  }).catch(() => {
    showToast('Could not copy to clipboard.', 'error');
  });
}

// Export Orders to CSV
function exportOrdersToCSV() {
  const plan = state.rebalancePlan;
  if (!plan || !plan.orders) return;

  const rows = [
    ['Action', 'Instrument', 'Recommendation Category', 'Asset Class', 'Current Units', 'Order Units', 'Price (INR)', 'Order Amount (INR)', 'Priority', 'Target 1', 'Target 2', 'Stop Loss']
  ];

  plan.orders.forEach(o => {
    rows.push([
      o.action,
      `"${o.instrument}"`,
      `"${o.recommendation_category || ''}"`,
      `"${o.asset_class}"`,
      o.current_quantity,
      o.order_quantity,
      o.price,
      o.order_amount,
      o.priority,
      o.target_1 || '',
      o.target_2 || '',
      o.stop_loss || ''
    ]);
  });

  const csvText = rows.map(e => e.join(',')).join('\n');
  const blob = new Blob([csvText], { type: 'text/csv;charset=utf-8;' });
  const blobUrl = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.setAttribute('href', blobUrl);
  link.setAttribute('download', `rebalance_orders_${new Date().toISOString().split('T')[0]}.csv`);
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(blobUrl);
  showToast('Orders exported to CSV file!', 'success');
}

/* =============================================================================
   STRATEGY LAB & BACKTESTING CONTROLLER
   ============================================================================= */

async function loadStrategyLab() {
  await Promise.all([
    loadStrategyLeaderboard(),
    loadRecommendationsHistory()
  ]);
}

async function loadStrategyLeaderboard() {
  try {
    const res = await fetch('/api/strategies/leaderboard');
    const data = await res.json();
    if (data.success && data.leaderboard) {
      state.strategyLab.leaderboard = data.leaderboard;
      renderLeaderboardKPIs(data.leaderboard.summary, data.leaderboard.strategies);
      renderLeaderboardCards(data.leaderboard.strategies);
      renderThematicModelCards(data.leaderboard.thematic_models);
    }
  } catch (err) {
    console.error('Error loading leaderboard:', err);
    showToast('Failed to load strategy leaderboard', 'error');
  }
}

async function loadRecommendationsHistory() {
  try {
    const { timeframe, statusFilter, strategyFilter } = state.strategyLab;
    let url = `/api/recommendations/history?days=${timeframe}&limit=200`;
    if (statusFilter && statusFilter !== 'all') url += `&status=${encodeURIComponent(statusFilter)}`;
    if (strategyFilter && strategyFilter !== 'all') url += `&strategy=${encodeURIComponent(strategyFilter)}`;

    const res = await fetch(url);
    const data = await res.json();
    if (data.success) {
      state.strategyLab.history = data.history || [];
      renderRecommendationsHistoryTable(state.strategyLab.history);
    }
  } catch (err) {
    console.error('Error loading recommendation history:', err);
  }
}

function renderLeaderboardKPIs(summary, strategies) {
  if (!summary) return;

  const topStrat = strategies && strategies.length > 0 ? strategies[0] : null;
  const topNameEl = document.getElementById('kpi-top-strat-name');
  const topWeightEl = document.getElementById('kpi-top-strat-weight');
  const topBadgeEl = document.getElementById('kpi-top-strat-badge');
  const tabTopBadge = document.getElementById('badge-top-strategy');

  if (topStrat) {
    if (topNameEl) topNameEl.textContent = topStrat.name;
    if (topWeightEl) topWeightEl.textContent = `Dynamic Weight: ${topStrat.dynamic_weight}% (${topStrat.win_rate_pct}% Win Rate)`;
    if (topBadgeEl) topBadgeEl.textContent = `Rank #1`;
    if (tabTopBadge) tabTopBadge.textContent = `#1 ${topStrat.name.split(' ')[0]}: ${topStrat.dynamic_weight}%`;
  }

  const winrateValEl = document.getElementById('kpi-winrate-val');
  const winrateCountsEl = document.getElementById('kpi-winrate-counts');
  if (winrateValEl) winrateValEl.textContent = `${summary.overall_win_rate}%`;
  if (winrateCountsEl) winrateCountsEl.textContent = `${summary.total_target_hits} Targets Hit / ${summary.total_stop_hits} Stops`;

  const profitFactorEl = document.getElementById('kpi-profit-factor-val');
  const activeCallsEl = document.getElementById('kpi-active-calls-val');
  if (profitFactorEl) profitFactorEl.textContent = `${summary.profit_factor}x`;
  if (activeCallsEl) activeCallsEl.textContent = `${summary.active_calls} Active Calls Monitored`;
}

function renderLeaderboardCards(strategies) {
  const container = document.getElementById('leaderboard-cards-container');
  if (!container) return;

  if (!strategies || strategies.length === 0) {
    container.innerHTML = `
      <div class="empty-state" style="grid-column: 1 / -1; padding: 30px; text-align: center;">
        <p class="font-serif" style="font-size: 1.1rem;">No strategy performance records found yet.</p>
        <p class="text-muted" style="font-size: 0.82rem; margin-top: 6px;">Click <strong>"Run 90D Backtest"</strong> to evaluate historical calls.</p>
      </div>`;
    return;
  }

  container.innerHTML = strategies.map(strat => {
    const rank = strat.composite_rank;
    const rankClass = rank <= 3 ? `rank-${rank}` : '';
    const badgeClass = rank === 1 ? 'rank-badge-1' : (rank === 2 ? 'rank-badge-2' : (rank === 3 ? 'rank-badge-3' : 'rank-badge-other'));
    const retClass = strat.avg_return_pct >= 0 ? 'text-success' : 'text-danger';

    return `
      <div class="leaderboard-card ${rankClass}">
        <div>
          <div class="card-rank-header">
            <span class="rank-badge ${badgeClass}">RANK #${rank}</span>
            <span class="badge ${strat.win_rate_pct >= 60 ? 'badge-success' : 'badge-neutral'}">
              Score: ${strat.composite_score}/100
            </span>
          </div>

          <div class="card-strat-name font-serif">${strat.name}</div>

          <div class="win-rate-wrapper">
            <div class="win-rate-header">
              <span>Empirical Win Rate</span>
              <strong class="${strat.win_rate_pct >= 50 ? 'text-success' : 'text-warning'}">${strat.win_rate_pct}%</strong>
            </div>
            <div class="win-rate-track">
              <div class="win-rate-fill" style="width: ${Math.min(strat.win_rate_pct, 100)}%;"></div>
            </div>
          </div>

          <div class="metrics-row">
            <div class="metric-item">
              <span class="metric-item-label">Avg Return</span>
              <span class="metric-item-val ${retClass}">${formatPct(strat.avg_return_pct, true)}</span>
            </div>
            <div class="metric-item">
              <span class="metric-item-label">Profit Factor</span>
              <span class="metric-item-val">${strat.profit_factor}x</span>
            </div>
            <div class="metric-item">
              <span class="metric-item-label">Sharpe Ratio</span>
              <span class="metric-item-val">${strat.sharpe_ratio}</span>
            </div>
            <div class="metric-item">
              <span class="metric-item-label">Dynamic Weight</span>
              <span class="metric-item-val text-success font-serif">${strat.dynamic_weight}%</span>
            </div>
          </div>
        </div>

        <div class="tuning-box">
          <strong>Self-Iterative Insight:</strong> ${strat.tuning_recommendation || 'Balanced performance. Maintain allocation.'}
        </div>
      </div>
    `;
  }).join('');
}

function renderThematicModelCards(thematicModels) {
  const container = document.getElementById('theme-models-cards-container');
  if (!container) return;

  if (!thematicModels || thematicModels.length === 0) {
    container.innerHTML = `<div class="text-muted" style="padding: 15px;">No thematic models available.</div>`;
    return;
  }

  container.innerHTML = thematicModels.map(tm => {
    const isProfitable = tm.avg_return_pct >= 0;
    return `
      <div class="theme-alpha-card">
        <div class="theme-card-header">
          <span class="theme-card-name font-serif">${tm.name}</span>
          <span class="badge ${tm.win_rate_pct >= 50 ? 'badge-success' : 'badge-neutral'}">${tm.win_rate_pct}% Win</span>
        </div>
        <div style="font-size: 0.78rem; display: flex; justify-content: space-between; margin-top: 6px;">
          <span class="text-muted">Avg Return: <strong class="${isProfitable ? 'text-success' : 'text-danger'}">${formatPct(tm.avg_return_pct, true)}</strong></span>
          <span class="text-muted">Factor: <strong>${tm.profit_factor}x</strong></span>
        </div>
        <div style="font-size: 0.72rem; color: var(--ft-muted); margin-top: 4px;">
          ${tm.target1_hits + tm.target2_hits} Targets Hit · ${tm.stop_loss_hits} Stops · ${tm.active_signals} Active
        </div>
      </div>
    `;
  }).join('');
}

function renderRecommendationsHistoryTable(history) {
  const tbody = document.getElementById('history-tbody');
  if (!tbody) return;

  if (!history || history.length === 0) {
    tbody.innerHTML = `
      <tr>
        <td colspan="11" class="text-center" style="padding: 30px;">
          <p class="font-serif">No tracked recommendations matching current filter criteria.</p>
          <span class="text-muted" style="font-size: 0.78rem;">Click <strong>"Daily Snapshot"</strong> or <strong>"Run 90D Backtest"</strong> to track signals.</span>
        </td>
      </tr>`;
    return;
  }

  tbody.innerHTML = history.map(r => {
    const status = r.status || 'ACTIVE';
    let badgeHtml = '';
    if (status === 'TARGET_2_HIT') {
      badgeHtml = `<span class="badge-milestone badge-milestone-t2">🎯 TARGET 2 HIT</span>`;
    } else if (status === 'TARGET_1_HIT') {
      badgeHtml = `<span class="badge-milestone badge-milestone-t1">✓ TARGET 1 HIT</span>`;
    } else if (status === 'STOP_LOSS_HIT') {
      badgeHtml = `<span class="badge-milestone badge-milestone-stop">🛑 STOPPED OUT</span>`;
    } else if (status === 'EXPIRED') {
      badgeHtml = `<span class="badge-milestone badge-milestone-expired">EXPIRED (90D)</span>`;
    } else {
      badgeHtml = `<span class="badge-milestone badge-milestone-active">● IN PROGRESS</span>`;
    }

    const ret = r.realized_return_pct !== null && r.realized_return_pct !== undefined ? r.realized_return_pct : 0.0;
    const retClass = ret > 0 ? 'text-success' : (ret < 0 ? 'text-danger' : '');

    return `
      <tr>
        <td style="white-space: nowrap; font-size: 0.78rem;">${r.snapshot_date}</td>
        <td>
          <div style="font-weight: 700; color: var(--ft-ink);">${r.symbol}</div>
          <div style="font-size: 0.72rem; color: var(--ft-muted);">${r.instrument_name || ''}</div>
        </td>
        <td>
          <div style="font-size: 0.8rem; font-weight: 600;">${r.recommendation_category || r.strategy_key}</div>
          <div style="font-size: 0.7rem; color: var(--ft-muted);">${r.recommendation_theme || ''}</div>
        </td>
        <td class="text-center">
          <span class="badge ${r.action.includes('BUY') ? 'badge-success' : 'badge-neutral'}">${r.action}</span>
        </td>
        <td class="text-right font-mono" style="font-weight: 600;">${formatINR(r.price_at_rec, 2)}</td>
        <td class="text-right font-mono" style="font-weight: 600;">
          ${r.current_price ? formatINR(r.current_price, 2) : '—'}
        </td>
        <td class="text-center font-mono text-success" style="font-size: 0.78rem;">
          ${r.target_1 ? formatINR(r.target_1, 2) : '—'}
        </td>
        <td class="text-center font-mono text-success" style="font-size: 0.78rem;">
          ${r.target_2 ? formatINR(r.target_2, 2) : '—'}
        </td>
        <td class="text-center font-mono text-danger" style="font-size: 0.78rem;">
          ${r.stop_loss ? formatINR(r.stop_loss, 2) : '—'}
        </td>
        <td class="text-right font-mono ${retClass}" style="font-weight: 700;">
          ${formatPct(ret, true)}
        </td>
        <td class="text-center">${badgeHtml}</td>
      </tr>
    `;
  }).join('');
}

async function takeDailySnapshot() {
  const btn = document.getElementById('btn-take-snapshot');
  if (btn) btn.disabled = true;
  showToast('Recording daily recommendation snapshot...', 'info');

  try {
    const res = await fetch('/api/recommendations/snapshot', { method: 'POST' });
    const data = await res.json();
    if (data.success) {
      showToast('Daily recommendations recorded and evaluated!', 'success');
      await loadStrategyLab();
    } else {
      showToast(`Snapshot error: ${data.error}`, 'error');
    }
  } catch (err) {
    showToast(`Network error: ${err.message}`, 'error');
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function runBacktestEvaluation() {
  const btn = document.getElementById('btn-run-evaluation');
  if (btn) btn.disabled = true;
  showToast('Evaluating all recommendations against latest market data...', 'info');

  try {
    const res = await fetch('/api/backtest/run', { method: 'POST' });
    const data = await res.json();
    if (data.success) {
      showToast('Milestone evaluation completed!', 'success');
      await loadStrategyLab();
    } else {
      showToast(`Evaluation error: ${data.error}`, 'error');
    }
  } catch (err) {
    showToast(`Network error: ${err.message}`, 'error');
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function seedHistoricalSimulation() {
  const btn = document.getElementById('btn-seed-simulation');
  if (btn) btn.disabled = true;
  showToast('Running retrospective 90-day simulation with historical candles...', 'info');

  try {
    const res = await fetch('/api/backtest/seed', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ days: 90 })
    });
    const data = await res.json();
    if (data.success) {
      showToast('90-Day retrospective simulation completed & evaluated!', 'success');
      await loadStrategyLab();
    } else {
      showToast(`Simulation error: ${data.error}`, 'error');
    }
  } catch (err) {
    showToast(`Network error: ${err.message}`, 'error');
  } finally {
    if (btn) btn.disabled = false;
  }
}
