import {
  tweenNumber,
  syncSegmentThumb,
  bindPullToRefresh,
  createSheetController,
  triggerShake,
  animateContentReveal,
  prefersReducedMotion,
} from './motion.js';
import {
  calcCas33Pct,
  calcDebtBuybackImpact,
  calcFcfCoverX,
  parseAnnouncementText,
  runThreeSecondVerdict,
  TERMINAL_LOAN_RATE,
} from './verifier.js';

const STORAGE_KEYS = {
  theme: 'soe_radar_theme_v1',
  lastSeen: 'soe_radar_last_seen_v1',
  ghToken: 'soe_radar_gh_pat_v1',
  favorites: 'soe_radar_favorites_v1',
};

const FAV_SORT_MODES = [
  { id: 'added', label: '按收藏' },
  { id: 'score', label: '按评分↓' },
  { id: 'pb', label: '按PB↑' },
  { id: 'ret', label: '按收益↓' },
];

const TRIAGE_SORT_MODES = [
  { id: 'default', label: '综合↓' },
  { id: 'score', label: '评分↓' },
  { id: 'spread', label: '息差↓' },
  { id: 'pb', label: 'PB↑' },
];

const POOL_SORT_MODES = [
  { id: 'default', label: '综合推荐', short: '综合↓' },
  { id: 'score', label: '评分最高', short: '评分↓' },
  { id: 'pb', label: 'PB最低', short: 'PB↑' },
  { id: 'dy', label: '股息最高', short: '股息↓' },
  { id: 'spread', label: '息差最高', short: '息差↓' },
  { id: 'chg', label: '涨幅最高', short: '涨幅↓' },
];

const TRACKER_SORT_MODES = [
  { id: 'default', label: '进度优先', short: '进度优先' },
  { id: 'score', label: '评分最高', short: '评分↓' },
  { id: 'support', label: '支撑最强', short: '支撑↓' },
  { id: 'cushion', label: '折价最深', short: '安全垫↑' },
  { id: 'spread', label: '息差最高', short: '息差↓' },
];

const TAB_TITLES = {
  triage: '今日分诊',
  pools: '六池矩阵',
  tracker: '六级追踪',
  verifier: '3秒排雷',
};

const TAB_ORDER = {
  triage: 0,
  pools: 1,
  tracker: 2,
  verifier: 3,
};

const STAGE_SHORT = ['1提议', '2预案', '3签约', '4实买', '5买完', '6注销★'];

function loadFavoritesStore() {
  try {
    const raw = localStorage.getItem(STORAGE_KEYS.favorites);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {};
  } catch {
    return {};
  }
}

function saveFavoritesStore(map) {
  try {
    localStorage.setItem(STORAGE_KEYS.favorites, JSON.stringify(map));
  } catch {
    // ignore quota error
  }
}

const state = {
  data: null,
  stockMap: new Map(),
  auditShardCache: new Map(),
  favorites: loadFavoritesStore(),
  onlyFavorites: false,
  favSort: 'added',
  favClearArmed: false,
  activeTab: 'triage',
  tabScrollTop: { triage: 0, pools: 0, tracker: 0, verifier: 0 },
  isSyncing: false,
  hasRenderedTriage: false,
  activePool: 'core_benefit',
  activeSixNet: null,
  ownFilter: 'all',
  onlyBelowNav: false,
  // Unified smart filter dimensions (shared across Tab 2 & Tab 3 where applicable)
  qualityFilter: 'all', // 'all' | 'score80' | 'no_red'
  onlyHighDiv: false,   // dy_pct >= 4.0
  onlyPosSpread: false, // spread_bp > 0
  onlyRealBuy: false,   // buyback.stage >= 3 || purpose === 'cancel'
  onlyPlatform: false,  // Boolean(platform_tag)
  poolSort: 'default',
  fwSubFilter: 'all',   // 'all' | 'fin' | 'rail' | 'risk'
  // Tab 1 Triage filters
  triageFilter: 'all',  // 'all' | 'clean80' | 'real' | 'central' | 'local'
  triageSort: 'default',
  triageExpanded: false,
  alertFilter: 'all',   // 'all' | 'dilution' | 'cashflow' | 'stalled'
  // Tab 3 Tracker buyback-specific filters
  trackerFilter: 'all',
  trackerStage: null,   // null | 1..6 (from clicking funnel columns)
  onlyCancel: false,    // buyback.purpose === 'cancel'
  onlyCushion: false,   // price_vs_avg_pct <= 5
  onlyStrongSup: false, // free_float_support_pct >= 1.5
  trackerSort: 'default',
  poolLimit: 60,
  fwLimit: 40,
  trackerLimit: 50,
  searchQuery: '',
  liveSyncedAt: null,
  liveSyncedCount: 0,
  diffCodes: new Set(),
  diffSummary: '',
  prevSeenBackup: null,
  verifierStock: null,
  verifierAutoFilled: false,
  verifierPrevMetrics: null,
  verifierClearBackup: null,
  tokenClearArmed: false,
  openStockCode: null,
  auditSim: {
    simulateMode: false,
    factorOverrides: {},
    fraudOverrides: {},
    expanded: {},
    showWaccBasis: false,
    showScanScope: false,
    lastScore: null,
  },
};

let stockSheetCtrl = null;
let settingsSheetCtrl = null;
let toastTimer = null;
let toastHideTimer = null;

function isBelowNavStock(s) {
  return Boolean(s && (s.is_below_nav || (s.pb != null && s.pb > 0 && s.pb < 1.0)));
}

function getAuditScore(s) {
  return s?.audit?.score ?? s?.audit_score ?? null;
}

function getAuditRedCount(s) {
  return s?.audit?.red_count ?? s?.audit_red_count ?? 0;
}

function matchesSmartSearch(s, rawQuery) {
  const tokens = String(rawQuery || '')
    .trim()
    .toLowerCase()
    .split(/[\s,，、]+/)
    .filter(Boolean);
  if (tokens.length === 0) return true;
  const hay = [
    s.code,
    s.name,
    s.group,
    s.industry,
    s.ownership_label,
    s.platform_tag,
    s.verdict?.label,
    s.buyback?.purpose_label,
    s.buyback?.stage_label,
  ]
    .filter(Boolean)
    .join(' ')
    .toLowerCase();

  return tokens.every((tk) => {
    if (tk === '破净') return isBelowNavStock(s);
    if (tk === '高息' || tk === '高股息') return (s.dy_pct ?? -1) >= 4.0;
    if (tk === '满分') return getAuditScore(s) === 100 && getAuditRedCount(s) === 0;
    if (tk === '零红灯' || tk === '无红灯') return getAuditRedCount(s) === 0;
    if (tk === '红灯') return getAuditRedCount(s) > 0;
    if (tk === '正息差') return (s.spread_bp ?? -999) > 0;
    if (tk === '收藏') return isStarred(s.code);
    return hay.includes(tk);
  });
}

function matchesSharedCore(s, { includeFav = true, includeQuality = true } = {}) {
  if (state.ownFilter === 'central' && s.ownership === 'local') return false;
  if (state.ownFilter === 'local' && s.ownership !== 'local') return false;
  if (state.onlyBelowNav && !isBelowNavStock(s)) return false;
  if (includeFav && state.onlyFavorites && !isStarred(s.code)) return false;
  if (includeQuality) {
    if (state.qualityFilter === 'score80' && !((getAuditScore(s) ?? -1) >= 80 && getAuditRedCount(s) === 0)) return false;
    if (state.qualityFilter === 'no_red' && getAuditRedCount(s) > 0) return false;
  }
  return true;
}

function matchesPoolSmartChips(s, skipKey = null) {
  if (skipKey !== 'quality') {
    if (state.qualityFilter === 'score80' && !((getAuditScore(s) ?? -1) >= 80 && getAuditRedCount(s) === 0)) return false;
    if (state.qualityFilter === 'no_red' && getAuditRedCount(s) > 0) return false;
  }
  if (skipKey !== 'high_div' && state.onlyHighDiv && (s.dy_pct ?? -1) < 4.0) return false;
  if (skipKey !== 'pos_spread' && state.onlyPosSpread && (s.spread_bp ?? -999) <= 0) return false;
  if (skipKey !== 'real_buy' && state.onlyRealBuy && !((s.buyback?.stage || 0) >= 3 || s.buyback?.purpose === 'cancel')) return false;
  if (skipKey !== 'platform' && state.onlyPlatform && !s.platform_tag) return false;
  return true;
}

function matchesTrackerSmartChips(s, skipKey = null) {
  if (skipKey !== 'quality') {
    if (state.qualityFilter === 'score80' && !((getAuditScore(s) ?? -1) >= 80 && getAuditRedCount(s) === 0)) return false;
    if (state.qualityFilter === 'no_red' && getAuditRedCount(s) > 0) return false;
  }
  if (skipKey !== 'cancel' && state.onlyCancel && s.buyback?.purpose !== 'cancel') return false;
  if (skipKey !== 'cushion' && state.onlyCushion && !(s.buyback?.price_vs_avg_pct != null && s.buyback.price_vs_avg_pct <= 5)) return false;
  if (skipKey !== 'support' && state.onlyStrongSup && (s.buyback?.free_float_support_pct ?? -1) < 1.5) return false;
  return true;
}

function sortStocksByMode(list, mode) {
  if (mode === 'default') return list;
  const arr = [...list];
  if (mode === 'score') {
    arr.sort(
      (a, b) =>
        (getAuditScore(b) ?? -1) - (getAuditScore(a) ?? -1) ||
        getAuditRedCount(a) - getAuditRedCount(b) ||
        (b.spread_bp ?? -999) - (a.spread_bp ?? -999)
    );
  } else if (mode === 'pb') {
    arr.sort((a, b) => {
      const pa = a.pb != null && a.pb > 0 ? a.pb : 999;
      const pb = b.pb != null && b.pb > 0 ? b.pb : 999;
      return pa - pb || (getAuditScore(b) ?? -1) - (getAuditScore(a) ?? -1);
    });
  } else if (mode === 'dy') {
    arr.sort((a, b) => (b.dy_pct ?? -1) - (a.dy_pct ?? -1) || (getAuditScore(b) ?? -1) - (getAuditScore(a) ?? -1));
  } else if (mode === 'spread') {
    arr.sort((a, b) => (b.spread_bp ?? -9999) - (a.spread_bp ?? -9999) || (getAuditScore(b) ?? -1) - (getAuditScore(a) ?? -1));
  } else if (mode === 'chg') {
    arr.sort((a, b) => (b.chg_pct ?? -999) - (a.chg_pct ?? -999));
  } else if (mode === 'support') {
    arr.sort((a, b) => (b.buyback?.free_float_support_pct ?? -1) - (a.buyback?.free_float_support_pct ?? -1));
  } else if (mode === 'cushion') {
    arr.sort((a, b) => {
      const ca = a.buyback?.price_vs_avg_pct != null ? a.buyback.price_vs_avg_pct : 999;
      const cb = b.buyback?.price_vs_avg_pct != null ? b.buyback.price_vs_avg_pct : 999;
      return ca - cb;
    });
  }
  return arr;
}

function captureFilterSnapshot() {
  return {
    ownFilter: state.ownFilter,
    onlyBelowNav: state.onlyBelowNav,
    onlyFavorites: state.onlyFavorites,
    qualityFilter: state.qualityFilter,
    onlyHighDiv: state.onlyHighDiv,
    onlyPosSpread: state.onlyPosSpread,
    onlyRealBuy: state.onlyRealBuy,
    onlyPlatform: state.onlyPlatform,
    activeSixNet: state.activeSixNet,
    searchQuery: state.searchQuery,
    poolSort: state.poolSort,
    trackerFilter: state.trackerFilter,
    trackerStage: state.trackerStage,
    onlyCancel: state.onlyCancel,
    onlyCushion: state.onlyCushion,
    onlyStrongSup: state.onlyStrongSup,
    trackerSort: state.trackerSort,
  };
}

function restoreFilterSnapshot(snap) {
  Object.assign(state, snap);
  const sIn = document.getElementById('pool-search');
  const sClr = document.getElementById('pool-search-clear');
  if (sIn) sIn.value = state.searchQuery;
  if (sClr) sClr.hidden = !state.searchQuery;
  const seg = document.getElementById('tracker-segment');
  seg?.querySelectorAll('.segment-btn').forEach((b) => b.classList.toggle('active', b.dataset.filter === state.trackerFilter));
  renderPools();
  renderTracker();
}

function isStarred(code) {
  return Boolean(code && state.favorites[code]);
}

function getFavoriteCount() {
  if (!state.data) return Object.keys(state.favorites).length;
  let cnt = 0;
  for (const code of Object.keys(state.favorites)) {
    if (state.stockMap.has(code)) cnt++;
  }
  return cnt;
}

function computeFavTracking(s, rec) {
  const basePrice = rec?.basePrice;
  const retPct =
    basePrice != null && basePrice > 0 && s.price != null
      ? Number((((s.price - basePrice) / basePrice) * 100).toFixed(2))
      : null;

  const alerts = [];
  const curScore = s.audit?.score ?? s.audit_score;
  const curRed = s.audit?.red_count ?? s.audit_red_count ?? 0;
  if (curRed > (rec?.baseRedCount || 0)) {
    alerts.push({ tone: 'alert', text: '新触红灯' });
  } else if (curScore != null && rec?.baseScore != null && Math.abs(curScore - rec.baseScore) >= 4) {
    const diff = curScore - rec.baseScore;
    alerts.push({ tone: diff > 0 ? 'good' : 'alert', text: `评分${diff > 0 ? '+' : ''}${diff}` });
  }
  if ((s.buyback?.stage || 0) > (rec?.baseStage || 0) && s.buyback.stage >= 3) {
    alerts.push({ tone: 'good', text: `晋级${s.buyback.stage}级` });
  }
  if (s.is_below_nav && rec?.basePb != null && rec.basePb >= 1.0) {
    alerts.push({ tone: 'good', text: '新破净' });
  } else if (s.pb != null && s.pb >= 1.25 && rec?.basePb != null && rec.basePb < 1.25) {
    alerts.push({ tone: 'alert', text: '入止盈区' });
  }
  return { retPct, alerts };
}

function syncStarUIInPlace(code, starred, playMotion = true) {
  const sel = `[data-toggle-star="${CSS.escape(code)}"]`;
  document.querySelectorAll(sel).forEach((btn) => {
    btn.classList.toggle('is-starred', starred);
    btn.setAttribute('aria-pressed', String(starred));
    btn.setAttribute('aria-label', starred ? '移出收藏夹' : '加入收藏夹');
    if (playMotion && !prefersReducedMotion()) {
      const cls = starred ? 'pop' : 'unpop';
      btn.classList.remove('pop', 'unpop');
      void btn.offsetWidth;
      btn.classList.add(cls);
    }
  });

  // Update cross-tab ★ favorite toggle pill counters in place without tearing down 60+ list rows
  const totalFavs = getFavoriteCount();
  const cFav2 = document.getElementById('qf-cnt-fav');
  const favBtn2 = document.getElementById('btn-filter-fav');
  if (cFav2) cFav2.textContent = String(totalFavs);
  if (favBtn2) favBtn2.hidden = totalFavs === 0;

  if (state.data) {
    const activePlans = state.data.stocks.filter((x) => x.pool_id !== 'firewall' && x.buyback.stage >= 1);
    const favPlanCnt = activePlans.filter((x) => isStarred(x.code)).length;
    const tcFav = document.getElementById('tqf-cnt-fav');
    const favBtn3 = document.getElementById('btn-tracker-fav');
    if (tcFav) tcFav.textContent = String(favPlanCnt);
    if (favBtn3) favBtn3.hidden = totalFavs === 0;
  }

  // Keep Tab 1 Watchlist Cockpit & Tab 4 Quick-Pick Chips fresh without disturbing open Detail Sheet or Tab 2/3 list scroll!
  renderTriage();
  renderVerifierQuickPicks();
  if (state.onlyFavorites) {
    renderPools();
    renderTracker();
  }
}

function toggleFavorite(code) {
  const s = state.stockMap.get(code);
  if (!s) return;
  if (state.favorites[code]) {
    const backup = { ...state.favorites[code] };
    delete state.favorites[code];
    saveFavoritesStore(state.favorites);
    if (getFavoriteCount() === 0) state.onlyFavorites = false;
    syncStarUIInPlace(code, false, true);
    showToast(`已移出收藏夹 · ${s.name}`, '撤销', () => {
      state.favorites[code] = backup;
      saveFavoritesStore(state.favorites);
      syncStarUIInPlace(code, true, true);
    });
  } else {
    const nowCst = new Date(Date.now() + 8 * 3600000);
    const addedAt = `${String(nowCst.getUTCMonth() + 1).padStart(2, '0')}-${String(nowCst.getUTCDate()).padStart(2, '0')}`;
    state.favorites[code] = {
      addedAt,
      order: Date.now(),
      basePrice: s.price ?? null,
      basePb: s.pb ?? null,
      baseScore: s.audit?.score ?? s.audit_score ?? null,
      baseStage: s.buyback?.stage ?? 0,
      baseRedCount: s.audit?.red_count ?? s.audit_red_count ?? 0,
    };
    saveFavoritesStore(state.favorites);
    if (navigator.vibrate) navigator.vibrate(10);
    syncStarUIInPlace(code, true, true);
    // Ensure live quote sync for this newly tracked stock immediately if not yet live
    if (s.freshness?.quote !== 'live') {
      syncDirectLiveQuotes([code]).then((n) => {
        if (n > 0) {
          renderTriage();
          tweenVisibleStockPrices([s]);
        }
      });
    }
    showToast(`已加入重点跟踪 · ${s.name}${s.price != null ? `（基准 ¥${s.price.toFixed(2)}）` : ''}`, null, null, 2200);
  }
}

// --- Helpers ---
function esc(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function fmtNum(v, digits = 2, suffix = '') {
  if (v == null || Number.isNaN(Number(v))) return '--';
  return `${Number(v).toFixed(digits)}${suffix}`;
}

function fmtSigned(v, digits = 2, suffix = '') {
  if (v == null || Number.isNaN(Number(v))) return '--';
  const n = Number(v);
  return `${n > 0 ? '+' : ''}${n.toFixed(digits)}${suffix}`;
}

function chgClass(v) {
  if (v == null || Number(v) === 0) return 'flat';
  return Number(v) > 0 ? 'up' : 'down';
}

function badgeClass(level) {
  if (level === 'green') return 'badge-green';
  if (level === 'amber') return 'badge-amber';
  if (level === 'red') return 'badge-red';
  if (level === 'blue') return 'badge-blue';
  return 'badge-gray';
}

function tencentSym(code) {
  if (code.startsWith('sh') || code.startsWith('sz') || code.startsWith('bj')) return code;
  if (code.startsWith('6') || code.startsWith('9') || code.startsWith('5')) return `sh${code}`;
  if (code.startsWith('8') || code.startsWith('4')) return `bj${code}`;
  return `sz${code}`;
}

function getBeijingClock() {
  const now = new Date();
  const utc = now.getTime() + now.getTimezoneOffset() * 60000;
  const cst = new Date(utc + 8 * 3600000);
  const hh = String(cst.getHours()).padStart(2, '0');
  const mm = String(cst.getMinutes()).padStart(2, '0');
  const day = cst.getDay();
  const mins = cst.getHours() * 60 + cst.getMinutes();
  const isWeekday = day >= 1 && day <= 5;
  let phase = '休市快照';
  if (isWeekday && ((mins >= 570 && mins <= 690) || (mins >= 780 && mins <= 900))) {
    phase = '盘中交易';
  } else if (isWeekday && mins >= 960 && mins <= 1320) {
    phase = '公告高峰';
  } else if (isWeekday && mins > 900 && mins < 960) {
    phase = '盘后清算';
  }
  return { hm: `${hh}:${mm}`, phase, isWeekday };
}

function showToast(msg, actionLabel = null, onAction = null, duration = 3400) {
  const toast = document.getElementById('toast');
  const msgEl = document.getElementById('toast-msg');
  const btn = document.getElementById('toast-action');
  if (!toast || !msgEl) return;

  clearTimeout(toastTimer);
  clearTimeout(toastHideTimer);
  msgEl.textContent = msg;
  if (actionLabel && onAction) {
    btn.textContent = actionLabel;
    btn.hidden = false;
    btn.onclick = () => {
      onAction();
      hideToast();
    };
  } else {
    btn.hidden = true;
    btn.onclick = null;
  }

  toast.hidden = false;
  requestAnimationFrame(() => toast.classList.add('show'));
  toastTimer = setTimeout(hideToast, duration);
}

function hideToast() {
  const toast = document.getElementById('toast');
  if (!toast) return;
  toast.classList.remove('show');
  clearTimeout(toastHideTimer);
  toastHideTimer = setTimeout(() => {
    if (!toast.classList.contains('show')) toast.hidden = true;
  }, prefersReducedMotion() ? 10 : 230);
}

// --- Theme Management (Follow iOS Auto + 1-tap override with smooth icon rotation) ---
function initTheme() {
  const saved = localStorage.getItem(STORAGE_KEYS.theme) || 'auto';
  applyTheme(saved, false);
  document.getElementById('theme-toggle-btn')?.addEventListener('click', () => {
    const cur = document.documentElement.getAttribute('data-theme') || 'auto';
    const next = cur === 'auto' ? 'dark' : cur === 'dark' ? 'light' : 'auto';
    applyTheme(next, true);
  });
}

function applyTheme(mode, notify) {
  document.documentElement.setAttribute('data-theme', mode);
  localStorage.setItem(STORAGE_KEYS.theme, mode);
  const icon = document.getElementById('theme-icon');
  if (icon) {
    if (mode === 'dark') {
      icon.innerHTML = '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"></path>';
    } else if (mode === 'light') {
      icon.innerHTML =
        '<circle cx="12" cy="12" r="4"></circle><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"></path>';
    } else {
      icon.innerHTML =
        '<circle cx="12" cy="12" r="9"></circle><path d="M12 3v18"></path><path d="M12 3a9 9 0 0 1 0 18z" fill="currentColor" stroke="none"></path>';
    }
    if (notify && !prefersReducedMotion()) {
      icon.classList.remove('theme-icon-spin');
      void icon.offsetWidth;
      icon.classList.add('theme-icon-spin');
    }
  }
  if (notify) {
    const names = { auto: '跟随 iOS 系统外观', dark: '深色驾驶舱模式', light: '浅色通透模式' };
    showToast(names[mode] || mode, null, null, 1800);
  }
}

// --- Zero-Config Direct Tencent Live Quote Sync via JSONP Script Injection ---
function loadTencentBatch(symbols) {
  return new Promise((resolve) => {
    const script = document.createElement('script');
    script.src = `https://qt.gtimg.cn/q=${symbols.join(',')}&_t=${Date.now()}`;
    script.charset = 'gbk';
    const timer = setTimeout(() => {
      cleanup();
      resolve(0);
    }, 6500);
    function cleanup() {
      clearTimeout(timer);
      script.remove();
    }
    script.onload = () => {
      cleanup();
      resolve(symbols.length);
    };
    script.onerror = () => {
      cleanup();
      resolve(0);
    };
    document.head.appendChild(script);
  });
}

async function syncDirectLiveQuotes(targetCodes = null) {
  if (!state.data) return 0;
  const stocks = state.data.stocks || [];
  let chosen;
  if (Array.isArray(targetCodes) && targetCodes.length > 0) {
    chosen = targetCodes.map((c) => state.stockMap.get(c)).filter(Boolean);
  } else {
    // Prioritize ALL starred favorites first + open stock + visible pool + green triage + active buybacks
    const prioSet = new Set();
    if (state.openStockCode) prioSet.add(state.openStockCode);
    for (const fc of Object.keys(state.favorites)) {
      if (state.stockMap.has(fc)) prioSet.add(fc);
    }
    for (const s of stocks) {
      if (s.pool_id === state.activePool || s.verdict.level === 'green' || s.buyback.stage >= 3) {
        prioSet.add(s.code);
        if (prioSet.size >= 180) break;
      }
    }
    chosen = [...prioSet].map((c) => state.stockMap.get(c)).filter(Boolean);
  }

  const syms = chosen.map((s) => tencentSym(s.code));
  const benchSyms = targetCodes ? [] : ['sh000300', 'sh000001', 'sh561960'];
  const all = [...syms, ...benchSyms];

  const batches = [];
  for (let i = 0; i < all.length; i += 45) {
    batches.push(loadTencentBatch(all.slice(i, i + 45)));
  }
  await Promise.all(batches);

  let updated = 0;
  for (const s of chosen) {
    const sym = tencentSym(s.code);
    const raw = window[`v_${sym}`];
    if (!raw || typeof raw !== 'string') continue;
    const f = raw.split('~');
    if (f.length < 47) continue;
    const px = parseFloat(f[3]);
    const prev = parseFloat(f[4]);
    const chg = parseFloat(f[32]);
    const pe = parseFloat(f[39]);
    const pb = parseFloat(f[46]);
    const mcap = parseFloat(f[45]);
    if (Number.isFinite(px) && px > 0) {
      s._prevPrice = s.price;
      s.price = Number(px.toFixed(3));
      if (Number.isFinite(prev) && prev > 0) s.prev_close = prev;
      if (Number.isFinite(chg)) s.chg_pct = Number(chg.toFixed(2));
      if (Number.isFinite(pe) && pe !== 0) s.pe = Number(pe.toFixed(2));
      if (Number.isFinite(pb) && pb > 0) {
        s.pb = Number(pb.toFixed(2));
      } else if (s.bps && s.bps > 0) {
        s.pb = Number((s.price / s.bps).toFixed(2));
      }
      s.is_below_nav = s.pb != null && s.pb > 0 && s.pb < 1.0;
      if (Number.isFinite(mcap) && mcap > 0) {
        s.total_mcap_yi = Number(mcap.toFixed(1));
        s.true_float_mcap_yi = Number((s.total_mcap_yi * (1 - (s.lockup_ratio || 0.483))).toFixed(1));
      }
      if (s.dps && s.dps > 0) {
        s.dy_pct = Number(((s.dps / s.price) * 100).toFixed(2));
        if (s.audit && s.audit.cn30y_yield != null) {
          s.audit.spread_30y = Number((s.dy_pct - s.audit.cn30y_yield).toFixed(2));
        }
      }
      s.cas33_pct = calcCas33Pct(s.pb);
      const imp = calcDebtBuybackImpact(s.pb, s.pe, s.dy_pct, 0.05);
      s.spread_bp = imp.spreadBp;
      s.delta_bvps_5pct = imp.deltaBvps;
      s.delta_eps_pre_5pct = imp.deltaEpsPre;
      s.delta_eps_post_5pct = imp.deltaEpsPost;
      if (s.buyback?.avg_buy_price > 0) {
        s.buyback.price_vs_avg_pct = Number((((s.price - s.buyback.avg_buy_price) / s.buyback.avg_buy_price) * 100).toFixed(1));
      }
      s.freshness.quote = 'live';
      updated++;
    }
  }

  if (!targetCodes) {
    const updateBench = (key, sym) => {
      const raw = window[`v_${sym}`];
      if (!raw) return;
      const f = raw.split('~');
      const px = parseFloat(f[3]);
      const chg = parseFloat(f[32]);
      if (Number.isFinite(px) && px > 0 && state.data.benchmarks[key]) {
        state.data.benchmarks[key]._prevPrice = state.data.benchmarks[key].price;
        state.data.benchmarks[key].price = Number(px.toFixed(2));
        if (Number.isFinite(chg)) state.data.benchmarks[key].chg_pct = Number(chg.toFixed(2));
      }
    };
    updateBench('csi300', 'sh000300');
    updateBench('sse', 'sh000001');
    updateBench('soe_return_etf', 'sh561960');
  }

  if (updated > 0) {
    state.liveSyncedAt = getBeijingClock().hm;
    state.liveSyncedCount = updated;
  }
  return updated;
}

async function ensureStockAuditLoaded(code, forceRetry = false) {
  const s = state.stockMap.get(code);
  if (!s || (s.audit && !forceRetry)) return s;
  const bucket = /\d$/.test(code) ? code.slice(-1) : '0';
  let shard = forceRetry ? null : state.auditShardCache.get(bucket);
  s._auditError = false;
  if (!shard) {
    try {
      const ver = encodeURIComponent(state.data?.meta?.snapshot_id || '1');
      const res = await fetch(`./data/d${bucket}.json?v=${ver}`, { cache: forceRetry ? 'no-store' : 'default' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      shard = await res.json();
      state.auditShardCache.set(bucket, shard);
    } catch (err) {
      console.warn(`Audit shard d${bucket}.json load failed:`, err);
      s._auditError = true;
      return s;
    }
  }
  const detail = shard?.[code];
  if (detail) {
    s.audit = detail.audit;
    if (s.dy_pct != null && s.audit?.cn30y_yield != null) {
      s.audit.spread_30y = Number((s.dy_pct - s.audit.cn30y_yield).toFixed(2));
    }
    s.note = detail.note || '';
    s.firewall_reasons = detail.firewall_reasons || [];
    s.red_lights = detail.red_lights || [];
    if (s.buyback) s.buyback.recent_notices = detail.recent_notices || [];
    s._auditError = false;
  } else {
    s._auditError = true;
  }
  return s;
}

// --- Visit Diff Fingerprint (Purely objective diff since last visit) ---
function computeVisitDiff(data) {
  const prevRaw = localStorage.getItem(STORAGE_KEYS.lastSeen);
  const currentMap = {};
  for (const s of data.stocks) {
    currentMap[s.code] = {
      p: s.pool_id,
      st: s.buyback?.stage || 0,
      rl: (s.red_lights || []).map((r) => r.type).sort().join(','),
    };
  }

  state.diffCodes = new Set();
  state.diffSummary = '';

  if (!prevRaw) {
    // First visit: record baseline quietly, highlight only real cross-pool migrations from doc
    localStorage.setItem(STORAGE_KEYS.lastSeen, JSON.stringify({ at: data.meta.generated_at_cst, map: currentMap }));
    return;
  }

  try {
    const prev = JSON.parse(prevRaw);
    const pMap = prev.map || {};
    let migCount = 0;
    let stgCount = 0;
    let rlCount = 0;

    for (const s of data.stocks) {
      const old = pMap[s.code];
      const cur = currentMap[s.code];
      if (!old) continue;
      if (old.p !== cur.p) {
        state.diffCodes.add(s.code);
        migCount++;
      } else if (cur.st > old.st && cur.st >= 3) {
        state.diffCodes.add(s.code);
        stgCount++;
      } else if (cur.rl && cur.rl !== old.rl) {
        state.diffCodes.add(s.code);
        rlCount++;
      }
    }

    if (state.diffCodes.size > 0) {
      const parts = [];
      if (stgCount) parts.push(`${stgCount}只晋级实买`);
      if (migCount) parts.push(`${migCount}只跨池迁移`);
      if (rlCount) parts.push(`${rlCount}只新触红灯`);
      state.diffSummary = `较上次打开新增：${parts.join(' · ')}`;
      state.prevSeenBackup = prevRaw;
    }
  } catch {
    // ignore corrupt storage
  }
}

function tweenVisibleStockPrices(stocks) {
  if (!stocks || prefersReducedMotion()) return;
  for (const s of stocks) {
    if (s._prevPrice == null || s.price == null || Math.abs(s._prevPrice - s.price) < 1e-4) continue;
    const prev = s._prevPrice;
    const cur = s.price;
    document.querySelectorAll(`[data-live-px="${CSS.escape(s.code)}"]`).forEach((el) => {
      tweenNumber(el, prev, cur, (v) => v.toFixed(2), 320, { flash: true });
    });
    s._prevPrice = cur;
  }
}

function markDiffRead() {
  if (!state.data) return;
  const currentMap = {};
  for (const s of state.data.stocks) {
    currentMap[s.code] = {
      p: s.pool_id,
      st: s.buyback?.stage || 0,
      rl: (s.red_lights || []).map((r) => r.type).sort().join(','),
    };
  }
  const backup = state.prevSeenBackup || localStorage.getItem(STORAGE_KEYS.lastSeen);
  const finish = () => {
    localStorage.setItem(STORAGE_KEYS.lastSeen, JSON.stringify({ at: state.data.meta.generated_at_cst, map: currentMap }));
    state.diffCodes = new Set();
    state.diffSummary = '';
    renderAll();
    showToast('已标记全部新变化为已阅', '撤销', () => {
      if (backup) {
        localStorage.setItem(STORAGE_KEYS.lastSeen, backup);
        computeVisitDiff(state.data);
        renderAll();
      }
    });
  };

  const banner = document.getElementById('diff-banner-el');
  if (banner && !prefersReducedMotion()) {
    banner.classList.add('is-closing');
    setTimeout(finish, 180);
  } else {
    finish();
  }
}

// --- Data Loading ---
async function loadDashboard(isRefresh = false) {
  if (state.isSyncing) return '正在同步中…';
  state.isSyncing = true;
  updateFreshnessPill('syncing', '正在同步最新快照…');
  try {
    const res = await fetch(`./data/dashboard.json?t=${Date.now()}`, { cache: 'no-store' });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    state.data = data;
    state.stockMap = new Map(data.stocks.map((s) => [s.code, s]));
    if (!isRefresh) computeVisitDiff(data);
    renderAll();

    // Follow up immediately with zero-config direct Tencent live quotes!
    const liveCount = await syncDirectLiveQuotes();
    if (liveCount > 0) {
      renderAll();
      tweenVisibleStockPrices(state.data.stocks);
      updateFreshnessPill('live', `直连实时 ${state.liveSyncedAt} · ${getBeijingClock().phase}`, isRefresh);
      return `已同步 ${liveCount} 只实时行情`;
    } else {
      updateFreshnessPill('eod', `盘后快照 ${data.meta.generated_at_cst.slice(5)}`, isRefresh);
      return `已拉取最新快照 (${data.meta.latest_trade_date})`;
    }
  } catch (err) {
    const pill = document.getElementById('freshness-pill');
    if (state.data) {
      updateFreshnessPill('error', `本地缓存 ${state.data.meta.latest_trade_date}`);
      triggerShake(pill);
      throw err;
    }
    document.getElementById('triage-content').innerHTML =
      '<div class="empty-state">数据加载失败，请下拉重试或检查网络连接。</div>';
    updateFreshnessPill('error', '离线模式');
    triggerShake(pill);
    throw err;
  } finally {
    state.isSyncing = false;
  }
}

function updateFreshnessPill(mode, text, pulseComplete = false) {
  const pill = document.getElementById('freshness-pill');
  const dot = document.getElementById('freshness-dot');
  const txt = document.getElementById('freshness-text');
  if (dot) dot.className = `freshness-dot ${mode}`;
  if (txt) txt.textContent = text;
  if (pill && pulseComplete && mode === 'live' && !prefersReducedMotion()) {
    pill.classList.add('just-synced');
    setTimeout(() => pill.classList.remove('just-synced'), 1100);
  }
}

// --- Render All Views ---
function renderAll() {
  if (!state.data) return;
  const dot = document.getElementById('triage-dot');
  if (dot) dot.hidden = state.diffCodes.size === 0;

  renderTriage();
  renderPools();
  renderTracker();
  renderVerifier();
  if (state.openStockCode) {
    renderStockSheet(state.openStockCode);
  }
}

// --- Shared Mini Components ---
function renderMiniStageDots(stage, purpose, isStalled) {
  let html = '<span class="mini-stage-dots" title="六级回购状态">';
  for (let i = 1; i <= 6; i++) {
    const on = i <= stage;
    const tone = isStalled || purpose === 'incentive' ? 'warn' : stage >= 3 ? 'real' : '';
    html += `<span class="mini-dot ${on ? `on ${tone}` : ''}"></span>`;
  }
  html += '</span>';
  return html;
}

function renderOwnNavTags(s) {
  const isCentral = s.ownership !== 'local';
  const ownTag = `<span class="${isCentral ? 'tag-central' : 'tag-local'}">${isCentral ? '央企' : '国企'}</span>`;
  const isNav = s.is_below_nav || (s.pb != null && s.pb > 0 && s.pb < 1.0);
  const navTag = isNav ? '<span class="tag-nav">破净</span>' : '';
  return `${ownTag}${navTag}`;
}

function renderScoreBadge(s) {
  if (!s) return '';
  const score = s.audit?.score ?? s.audit_score;
  if (score == null) return '';
  const level = s.audit?.level ?? s.audit_level ?? (score >= 80 ? 'safe' : score >= 60 ? 'warning' : 'danger');
  const redCnt = s.audit?.red_count ?? s.audit_red_count ?? 0;
  const label = redCnt > 0 ? '0分·红灯' : `${score}分`;
  const tip =
    redCnt > 0
      ? `详情页质地评分 0/100（触发${redCnt}项造假红灯一票否决）`
      : `详情页财务质地体检 ${score}/100`;
  return `<span class="tag-score is-${esc(level)} num" title="${esc(tip)}">${label}</span>`;
}

function renderStarBtn(code, extraClass = '') {
  const starred = isStarred(code);
  return `
    <button class="star-btn ${starred ? 'is-starred' : ''} ${extraClass}" type="button" data-toggle-star="${esc(code)}" aria-label="${starred ? '移出收藏夹' : '加入收藏夹'}" aria-pressed="${starred}">
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <polygon points="12 2.4 15.09 8.66 22 9.67 17 14.54 18.18 21.42 12 18.17 5.82 21.42 7 14.54 2 9.67 8.91 8.66 12 2.4"></polygon>
      </svg>
    </button>
  `;
}

function renderStockRow(s, extraSub = '', favMetaHtml = '') {
  const changed = state.diffCodes.has(s.code);
  const pbTxt = s.pb != null ? `PB ${s.pb.toFixed(2)}x` : 'PB --';
  const spTxt =
    s.spread_bp != null
      ? `${s.spread_bp >= 0 ? '+' : ''}${s.spread_bp}bp`
      : s.dy_pct != null
      ? `股息 ${s.dy_pct.toFixed(1)}%`
      : '';
  const chg = s.chg_pct;
  const chgStr = chg != null ? `${chg > 0 ? '+' : ''}${chg.toFixed(2)}%` : '--';

  return `
    <div class="stock-row pressable ${changed ? 'is-changed' : ''}" role="button" tabindex="0" data-open-stock="${esc(s.code)}">
      <div class="stock-left">
        <div class="stock-name-line">
          <span class="traffic-dot ${esc(s.verdict.level)}"></span>
          <span class="stock-name">${esc(s.name)}</span>
          ${renderOwnNavTags(s)}
          ${renderScoreBadge(s)}
        </div>
        <div class="stock-meta-line">
          <span class="stock-code num">${esc(s.code)}</span>
          ${changed ? '<span class="badge badge-new">新变化</span>' : ''}
          ${favMetaHtml || `<span class="badge ${badgeClass(s.verdict.level)}">${esc(s.verdict.label)}</span>${s.platform_tag ? `<span class="badge badge-blue">${esc(s.platform_tag)}</span>` : ''}${extraSub ? `<span>${esc(extraSub)}</span>` : `<span>${esc(s.industry)}</span>`}`}
        </div>
      </div>
      <div class="stock-right">
        <div class="stock-price-line">
          <span class="stock-price num" data-live-px="${esc(s.code)}">${fmtNum(s.price, 2)}</span>
          <span class="chg-pill num ${chgClass(chg)}">${chgStr}</span>
        </div>
        <div class="stock-metrics-sub num">
          <span>${pbTxt}</span>
          ${spTxt ? `<span>· ${spTxt}</span>` : ''}
        </div>
        ${s.buyback.stage > 0 ? `<div class="stock-dots-line">${renderMiniStageDots(s.buyback.stage, s.buyback.purpose, s.buyback.is_stalled)}</div>` : ''}
      </div>
      ${renderStarBtn(s.code)}
    </div>
  `;
}

// =========================================================================
// TAB 1: 今日分诊 (Macro Thermometers + Favorites Watchlist + Exception Cockpit)
// =========================================================================
function renderTriage() {
  const d = state.data;
  const container = document.getElementById('triage-content');
  if (!d || !container) return;

  const b = d.benchmarks;
  const th = d.thermometer;
  const cr = th.cancel_ratio;
  const rl = th.relending;
  const lm = th.long_money;

  const activeCancelPct = cr.sasac_pool_cancel_pct ?? cr.baseline_2026_pct;
  const cancelTone = activeCancelPct >= 70 ? 'ok' : activeCancelPct >= 42 ? 'accent' : 'warn';

  // Build favorites watchlist (only appears when user has starred >=1 stock!)
  const favEntries = Object.entries(state.favorites)
    .map(([code, rec]) => {
      const s = state.stockMap.get(code);
      if (!s) return null;
      return { s, rec, track: computeFavTracking(s, rec) };
    })
    .filter(Boolean);

  if (state.favSort === 'score') {
    favEntries.sort((a, b) => (b.s.audit?.score ?? b.s.audit_score ?? -1) - (a.s.audit?.score ?? a.s.audit_score ?? -1));
  } else if (state.favSort === 'pb') {
    favEntries.sort((a, b) => (a.s.pb ?? 999) - (b.s.pb ?? 999));
  } else if (state.favSort === 'ret') {
    favEntries.sort((a, b) => (b.track.retPct ?? -999) - (a.track.retPct ?? -999));
  } else {
    favEntries.sort((a, b) => (b.rec.order || 0) - (a.rec.order || 0));
  }

  // Build triage queues from live stocks so pull-to-refresh keeps them current
  const allGreen = d.stocks.filter(
    (s) => s.verdict.level === 'green' && (s.pool_id === 'core_benefit' || s.pool_id === 'redline_unlock')
  );
  const gemCount = d.stocks.filter(
    (s) => s.pool_id !== 'firewall' && isBelowNavStock(s) && (getAuditScore(s) ?? -1) >= 80 && getAuditRedCount(s) === 0
  ).length;

  let greenFiltered = allGreen;
  if (state.triageFilter === 'clean80') {
    greenFiltered = allGreen.filter((s) => (getAuditScore(s) ?? -1) >= 80 && getAuditRedCount(s) === 0);
  } else if (state.triageFilter === 'real') {
    greenFiltered = allGreen.filter((s) => (s.buyback?.stage || 0) >= 3);
  } else if (state.triageFilter === 'central') {
    greenFiltered = allGreen.filter((s) => s.ownership !== 'local');
  } else if (state.triageFilter === 'local') {
    greenFiltered = allGreen.filter((s) => s.ownership === 'local');
  }
  greenFiltered = sortStocksByMode(greenFiltered, state.triageSort);
  const greenList = state.triageExpanded ? greenFiltered : greenFiltered.slice(0, 8);

  const migrations = d.triage.migrations || [];
  const redAlerts = d.triage.red_lights || [];
  const stalled = d.triage.stalled_plans || [];

  let html = '';

  // Optional "Since last visit" Diff Banner (only shows when non-empty)
  if (state.diffSummary) {
    html += `
      <div class="diff-banner" id="diff-banner-el">
        <span class="diff-text">${esc(state.diffSummary)}</span>
        <button class="diff-btn pressable" type="button" id="mark-diff-read-btn">标为已阅</button>
      </div>
    `;
  }

  // Monthly First-3-Trading-Days Alert (only shows during monthly disclosure window!)
  if (d.meta.deep_monthly_mode) {
    html += `
      <div class="diff-banner" style="background: var(--ok-bg); border-color: rgba(10,138,75,0.28);">
        <span class="diff-text">📅 月初前3交易日强扫窗口：系统已强化扫描月度回购实买进展公告</span>
      </div>
    `;
  }

  // 1. Live Benchmark Ribbon
  html += `
    <div class="bench-ribbon">
      <div class="bench-cell">
        <div class="bench-label">沪深300</div>
        <div class="bench-val num" id="bench-csi-px">${fmtNum(b.csi300?.price, 2)}</div>
        <div class="bench-chg num ${b.csi300?.chg_pct >= 0 ? 'txt-up' : 'txt-down'}">${fmtSigned(b.csi300?.chg_pct, 2, '%')}</div>
      </div>
      <div class="bench-cell">
        <div class="bench-label">${esc(b.soe_return_etf?.name || '央企回报ETF')}</div>
        <div class="bench-val num" id="bench-etf-px">${fmtNum(b.soe_return_etf?.price, 3)}</div>
        <div class="bench-chg num ${b.soe_return_etf?.chg_pct >= 0 ? 'txt-up' : 'txt-down'}">${fmtSigned(b.soe_return_etf?.chg_pct, 2, '%')}</div>
      </div>
      <div class="bench-cell">
        <div class="bench-label">中债10Y / 贷款线</div>
        <div class="bench-val num">${fmtNum(b.bonds?.cn10y, 2, '%')}</div>
        <div class="bench-chg num txt-muted">专贷 ${TERMINAL_LOAN_RATE.toFixed(2)}%</div>
      </div>
    </div>
  `;

  // 1.5 Personal Starred Watchlist Cockpit (ONLY renders when user has starred >= 1 stock!)
  if (favEntries.length > 0) {
    const scores = favEntries.map((e) => e.s.audit?.score ?? e.s.audit_score).filter((v) => v != null);
    const avgScore = scores.length ? Math.round(scores.reduce((a, c) => a + c, 0) / scores.length) : null;
    const navCnt = favEntries.filter((e) => isBelowNavStock(e.s)).length;
    const redCnt = favEntries.filter((e) => getAuditRedCount(e.s) > 0).length;
    const sortObj = FAV_SORT_MODES.find((m) => m.id === state.favSort) || FAV_SORT_MODES[0];

    html += `
      <div class="section-header">
        <div class="section-title"><span style="color:#f59e0b;">★</span>我的重点跟踪</div>
        <div class="fav-header-right">
          <button class="fav-sort-btn pressable" type="button" id="btn-cycle-fav-sort" title="切换收藏排序">${esc(sortObj.label)} ⇅</button>
          <span class="section-meta num">${favEntries.length} 只</span>
        </div>
      </div>
      <div class="stock-list">
        <div class="fav-summary-strip num">
          <span>均分 <strong>${avgScore ?? '--'}</strong> · 破净 <strong>${navCnt}</strong> 只${redCnt > 0 ? ` · <strong class="txt-danger">红灯 ${redCnt}</strong>` : ''}</span>
          <span style="color:var(--text-tertiary);">自收藏基准实时跟踪</span>
        </div>
        ${favEntries
          .map(({ s, rec, track }) => {
            const retCls = track.retPct == null || track.retPct === 0 ? 'flat' : track.retPct > 0 ? 'up' : 'down';
            const retTxt =
              rec.basePrice != null && track.retPct != null
                ? `基准 ${rec.basePrice.toFixed(2)} → ${track.retPct > 0 ? '+' : ''}${track.retPct.toFixed(2)}%`
                : rec.addedAt
                ? `${rec.addedAt} 收藏`
                : '已收藏';
            const alertTags = track.alerts
              .slice(0, 2)
              .map((al) => `<span class="fav-delta-tag ${al.tone}">${esc(al.text)}</span>`)
              .join('');
            const favMetaHtml = `
              <span class="fav-delta-tag ${retCls} num">${esc(retTxt)}</span>
              ${alertTags}
              <span class="badge ${badgeClass(s.verdict.level)}">${esc(s.verdict.label)}</span>
            `;
            return renderStockRow(s, '', favMetaHtml);
          })
          .join('')}
      </div>
    `;
  }

  // 2. Dual Macro Thermometer Card (with 1-Tap Full A-Share SOE Coverage Jump Chips)
  html += `
    <div class="card">
      <div class="card-head-row">
        <div>
          <div class="card-title">制度兑现宏观温度计</div>
          <div class="card-sub">全A股国央企覆盖 · 点选标签直达六池筛选</div>
        </div>
        <span class="badge badge-blue">${esc(d.meta.latest_trade_date)}</span>
      </div>
      <div class="coverage-jump-row num">
        <button class="coverage-jump-chip pressable" type="button" data-jump-filter="all">全A股 ${d.meta.universe_count}</button>
        <button class="coverage-jump-chip is-central pressable" type="button" data-jump-filter="central">央企 ${d.meta.central_count ?? '--'}</button>
        <button class="coverage-jump-chip is-local pressable" type="button" data-jump-filter="local">国企 ${d.meta.local_count ?? '--'}</button>
        <button class="coverage-jump-chip is-nav pressable" type="button" data-jump-filter="nav">破净 ${d.meta.below_nav_count ?? '--'} ↗</button>
        <button class="coverage-jump-chip is-gem pressable" type="button" data-jump-filter="gem">破净高分 ${gemCount} ↗</button>
        ${favEntries.length > 0 ? `<button class="coverage-jump-chip is-fav pressable" type="button" data-jump-filter="fav">★ 收藏 ${favEntries.length} ↗</button>` : ''}
      </div>

      <div class="thermo-grid">
        <div class="thermo-item">
          <div class="thermo-top">
            <span class="thermo-name">央企预案「全注销」占比仪</span>
            <span class="thermo-big num ${activeCancelPct >= 70 ? 'txt-ok' : 'txt-info'}">${fmtNum(activeCancelPct, 1, '%')}</span>
          </div>
          <div class="gauge-track">
            <div class="gauge-fill ${cancelTone}" id="thermo-cancel-fill" data-target-pct="${Math.max(0, Math.min(100, activeCancelPct || 0)).toFixed(1)}" style="clip-path: inset(0 ${(100 - Math.max(0, Math.min(100, state.hasRenderedTriage ? (activeCancelPct || 0) : 0))).toFixed(1)}% 0 0 round 999px);"></div>
            <div class="gauge-notch" style="left: 42%" title="2026全市场基线 42%"></div>
            <div class="gauge-notch target" style="left: 70%" title="2027Q1强兑现门槛 70%"></div>
          </div>
          <div class="thermo-foot num">
            <span>2026基线 42% · 实时池 ${cr.sasac_pool_cancel_count}/${cr.sasac_pool_plan_count}份</span>
            <span class="txt-ok">强兑现门槛 ≥70%</span>
          </div>
        </div>

        <div class="thermo-item">
          <div class="thermo-top">
            <span class="thermo-name">再贷款签约 → 放款转化率</span>
            <span class="thermo-big num">${fmtNum(rl.conversion_pct, 1, '%')}</span>
          </div>
          <div class="gauge-track">
            <div class="gauge-fill accent" id="thermo-relend-fill" data-target-pct="${Math.max(0, Math.min(100, rl.conversion_pct || 0)).toFixed(1)}" style="clip-path: inset(0 ${(100 - Math.max(0, Math.min(100, state.hasRenderedTriage ? (rl.conversion_pct || 0) : 0))).toFixed(1)}% 0 0 round 999px);"></div>
          </div>
          <div class="thermo-foot num">
            <span>已放款 ${rl.disbursed_yi}亿 / 签约 ${rl.signed_yi}亿 (缺口${rl.gap_yi}亿)</span>
            <span>${esc(rl.freshness)}</span>
          </div>
        </div>

        <div class="macro-pills-row num">
          <div class="macro-mini">
            <div class="macro-mini-label">2027险资净增</div>
            <div class="macro-mini-val">~${lm.insurer_2027_est_yi}亿</div>
          </div>
          <div class="macro-mini">
            <div class="macro-mini-label">诚通国新净买</div>
            <div class="macro-mini-val">${lm.chengtong_guoxin_yi}亿+</div>
          </div>
          <div class="macro-mini">
            <div class="macro-mini-label">十五五六张网</div>
            <div class="macro-mini-val">${lm.six_nets_trillion}万亿</div>
          </div>
        </div>
      </div>
    </div>
  `;

  // 3. Actionable Green Triage Queue (with Inline Smart Filters & Sort!)
  if (allGreen.length > 0) {
    const clean80Cnt = allGreen.filter((s) => (getAuditScore(s) ?? -1) >= 80 && getAuditRedCount(s) === 0).length;
    const realCnt = allGreen.filter((s) => (s.buyback?.stage || 0) >= 3).length;
    const cenCnt = allGreen.filter((s) => s.ownership !== 'local').length;
    const locCnt = allGreen.filter((s) => s.ownership === 'local').length;
    const tSortObj = TRIAGE_SORT_MODES.find((m) => m.id === state.triageSort) || TRIAGE_SORT_MODES[0];

    html += `
      <div class="section-header">
        <div class="section-title"><span class="traffic-dot green"></span>高成色主战场 · 破净正息差</div>
        <div class="fav-header-right">
          <button class="fav-sort-btn pressable" type="button" id="btn-cycle-triage-sort" title="切换主战场排序">${esc(tSortObj.label)} ⇅</button>
          <span class="section-meta num">${greenFiltered.length} 只</span>
        </div>
      </div>
      <div class="inline-filter-row" id="triage-filter-strip">
        <div class="inline-filter-scroll num">
          <button class="smart-chip pressable ${state.triageFilter === 'all' ? 'active' : ''}" type="button" data-triage-filter="all">全部 <span class="smart-chip-cnt">${allGreen.length}</span></button>
          <button class="smart-chip tone-ok pressable ${state.triageFilter === 'clean80' ? 'active' : ''}" type="button" data-triage-filter="clean80">零红灯≥80分 <span class="smart-chip-cnt">${clean80Cnt}</span></button>
          <button class="smart-chip pressable ${state.triageFilter === 'real' ? 'active' : ''}" type="button" data-triage-filter="real">真进场 <span class="smart-chip-cnt">${realCnt}</span></button>
          <button class="smart-chip pressable ${state.triageFilter === 'central' ? 'active' : ''}" type="button" data-triage-filter="central">央企 <span class="smart-chip-cnt">${cenCnt}</span></button>
          <button class="smart-chip pressable ${state.triageFilter === 'local' ? 'active' : ''}" type="button" data-triage-filter="local">国企 <span class="smart-chip-cnt">${locCnt}</span></button>
        </div>
      </div>
      <div class="stock-list">
        ${
          greenList.length === 0
            ? '<div class="empty-state">该条件下暂无高成色主战场标的，点击「全部」恢复</div>'
            : greenList.map((s) => renderStockRow(s, s.buyback.stage >= 3 ? s.buyback.stage_label : s.group)).join('') +
              (greenFiltered.length > 8
                ? `<button type="button" class="load-more-btn pressable" id="btn-toggle-triage-more">${state.triageExpanded ? '收起至前 8 只重点' : `展开全部 ${greenFiltered.length} 只主战场标的`}</button>`
                : '')
        }
      </div>
    `;
  }

  // 4. Cross-Pool Migrations Queue (only if non-empty)
  if (migrations.length > 0) {
    html += `
      <div class="section-header">
        <div class="section-title"><span class="traffic-dot blue"></span>跨池迁移异动</div>
        <span class="section-meta num">${migrations.length} 只跨线</span>
      </div>
      <div class="stock-list">
        ${migrations
          .slice(0, 6)
          .map((m) => {
            const s = state.stockMap.get(m.code);
            return `
              <div class="stock-row pressable" role="button" tabindex="0" data-open-stock="${esc(m.code)}">
                <div class="stock-left">
                  <div class="stock-name-line">
                    <span class="stock-name">${esc(m.name)}</span>
                    ${s ? renderOwnNavTags(s) : ''}
                    ${s ? renderScoreBadge(s) : ''}
                  </div>
                  <div class="stock-meta-line">
                    <span class="stock-code num">${esc(m.code)}</span>
                    <span class="badge badge-blue">${esc(m.from_name)} → ${esc(m.to_name)}</span>
                    <span>${esc(m.reason)}</span>
                  </div>
                </div>
                <div class="stock-right num">
                  <span class="stock-price">${s ? fmtNum(s.pb, 2, 'x') : '--'}</span>
                  <span class="stock-metrics-sub">PB</span>
                </div>
                ${renderStarBtn(m.code)}
              </div>
            `;
          })
          .join('')}
      </div>
    `;
  }

  // 5. Three Red-Light & Stalled Warnings Queue (with inline alert-type filter chips!)
  if (redAlerts.length > 0 || stalled.length > 0) {
    const dilAlerts = redAlerts.filter((r) => r.type === 'dilution');
    const cfAlerts = redAlerts.filter((r) => r.type !== 'dilution');
    const totalAlerts = redAlerts.length + stalled.length;
    const shownRed =
      state.alertFilter === 'dilution'
        ? dilAlerts
        : state.alertFilter === 'cashflow'
        ? cfAlerts
        : state.alertFilter === 'stalled'
        ? []
        : redAlerts.slice(0, 6);
    const shownStalled =
      state.alertFilter === 'stalled'
        ? stalled
        : state.alertFilter === 'all'
        ? stalled.slice(0, 3)
        : [];
    const alertTypesCount = [dilAlerts.length > 0, cfAlerts.length > 0, stalled.length > 0].filter(Boolean).length;

    html += `
      <div class="section-header">
        <div class="section-title"><span class="traffic-dot red"></span>三大红灯与履约警示</div>
        <span class="section-meta num">${totalAlerts} 项提醒</span>
      </div>
      ${
        alertTypesCount > 1
          ? `
        <div class="inline-filter-row">
          <div class="inline-filter-scroll num">
            <button class="smart-chip pressable ${state.alertFilter === 'all' ? 'active' : ''}" type="button" data-alert-filter="all">全部 <span class="smart-chip-cnt">${totalAlerts}</span></button>
            ${dilAlerts.length ? `<button class="smart-chip tone-warn pressable ${state.alertFilter === 'dilution' ? 'active' : ''}" type="button" data-alert-filter="dilution">净稀释红灯 <span class="smart-chip-cnt">${dilAlerts.length}</span></button>` : ''}
            ${cfAlerts.length ? `<button class="smart-chip tone-warn pressable ${state.alertFilter === 'cashflow' ? 'active' : ''}" type="button" data-alert-filter="cashflow">现流还本 <span class="smart-chip-cnt">${cfAlerts.length}</span></button>` : ''}
            ${stalled.length ? `<button class="smart-chip tone-warn pressable ${state.alertFilter === 'stalled' ? 'active' : ''}" type="button" data-alert-filter="stalled">履约拖延 <span class="smart-chip-cnt">${stalled.length}</span></button>` : ''}
          </div>
        </div>
      `
          : ''
      }
      <div class="stock-list">
        ${shownRed
          .map(
            (r) => {
              const s = state.stockMap.get(r.code);
              return `
              <div class="stock-row pressable" role="button" tabindex="0" data-open-stock="${esc(r.code)}">
                <div class="stock-left">
                  <div class="stock-name-line">
                    <span class="traffic-dot ${r.type === 'dilution' ? 'red' : 'amber'}"></span>
                    <span class="stock-name">${esc(r.name)}</span>
                    ${s ? renderOwnNavTags(s) : ''}
                    ${s ? renderScoreBadge(s) : ''}
                  </div>
                  <div class="stock-meta-line">
                    <span class="stock-code num">${esc(r.code)}</span>
                    <span class="badge ${r.type === 'dilution' ? 'badge-red' : 'badge-amber'}">${esc(r.label)}</span>
                    <span>${esc(r.detail)}</span>
                  </div>
                </div>
                <div class="stock-right num">
                  <span class="stock-price">${fmtNum(r.pb, 2, 'x')}</span>
                  <span class="stock-metrics-sub">PB</span>
                </div>
                ${renderStarBtn(r.code)}
              </div>
            `;
            }
          )
          .join('')}
        ${shownStalled
          .map((st) => {
            const s = state.stockMap.get(st.code);
            return `
              <div class="stock-row pressable" role="button" tabindex="0" data-open-stock="${esc(st.code)}">
                <div class="stock-left">
                  <div class="stock-name-line">
                    <span class="traffic-dot amber"></span>
                    <span class="stock-name">${esc(st.name)}</span>
                    ${s ? renderOwnNavTags(s) : ''}
                    ${s ? renderScoreBadge(s) : ''}
                  </div>
                  <div class="stock-meta-line">
                    <span class="stock-code num">${esc(st.code)}</span>
                    <span class="badge badge-amber">履约拖延黄牌</span>
                    <span>时间已过 ${st.time_elapsed_pct}%，实买进度仅 ${st.progress_pct ?? 0}% (&lt;25%)</span>
                  </div>
                </div>
                ${renderStarBtn(st.code)}
              </div>
            `;
          })
          .join('')}
      </div>
    `;
  }

  // 6. Collapsible 5-Step SOP & 4-Ministry Policy Drawer ("此刻没用的，就不出现")
  html += `
    <div>
      <button class="disclosure-trigger pressable" type="button" id="sop-toggle" aria-expanded="false">
        <div>
          <div class="card-title" style="font-size:14.5px;">5步投研风控闭环 (SOP) &amp; 四部委政策口径</div>
          <div class="card-sub">展开查阅46号令5000万免责边界、1.0%再贷款与止盈轮动纪律</div>
        </div>
        <svg class="chevron-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" width="18" height="18"><path d="m6 9 6 6 6-6"></path></svg>
      </button>
      <div class="disclosure-body" id="sop-body" data-open="false">
        <div class="disclosure-inner">
          <div class="sop-list">
            ${d.sop_steps
              .map(
                (st) => `
              <div class="sop-item">
                <span class="sop-num">${st.step}</span>
                <div>
                  <div class="sop-title">${esc(st.title)}</div>
                  <div class="sop-desc">${esc(st.desc)}</div>
                </div>
              </div>
            `
              )
              .join('')}
            <div style="border-top:0.5px solid var(--border); padding-top:10px; margin-top:4px; display:flex; flex-direction:column; gap:8px;">
              <div class="micro-label">2026年底四部委制度生效底表</div>
              ${d.policies
                .map(
                  (p) => `
                <div style="font-size:12px; background:var(--bg-subtle); padding:9px 11px; border-radius:10px;">
                  <div style="font-weight:650;">${esc(p.dept)} · ${esc(p.title)} <span style="color:var(--text-tertiary); font-weight:500;">(${esc(p.date)})</span></div>
                  <div style="color:var(--text-secondary); margin-top:2px;">${esc(p.key_params)}</div>
                </div>
              `
                )
                .join('')}
            </div>
          </div>
        </div>
      </div>
    </div>
  `;

  const isFirstTriage = !state.hasRenderedTriage;
  container.innerHTML = html;
  state.hasRenderedTriage = true;

  if (isFirstTriage) {
    animateContentReveal(container);
    requestAnimationFrame(() => {
      ['thermo-cancel-fill', 'thermo-relend-fill'].forEach((id) => {
        const el = document.getElementById(id);
        if (!el) return;
        const pct = parseFloat(el.dataset.targetPct || '0') || 0;
        el.style.clipPath = `inset(0 ${(100 - pct).toFixed(1)}% 0 0 round 999px)`;
      });
    });
  }

  // Tween live benchmark numbers if updated
  if (b.csi300?._prevPrice != null && b.csi300._prevPrice !== b.csi300.price) {
    tweenNumber(document.getElementById('bench-csi-px'), b.csi300._prevPrice, b.csi300.price, (v) => v.toFixed(2));
  }
  if (b.soe_return_etf?._prevPrice != null && b.soe_return_etf._prevPrice !== b.soe_return_etf.price) {
    tweenNumber(document.getElementById('bench-etf-px'), b.soe_return_etf._prevPrice, b.soe_return_etf.price, (v) => v.toFixed(3));
  }

  document.getElementById('mark-diff-read-btn')?.addEventListener('click', markDiffRead);
  bindDisclosure('sop-toggle', 'sop-body');
}

// Shared Conditional Active-Filter Pill Bar (smooth 0fr <-> 1fr disclosure, 0px collapsed gap!)
function renderActiveFilterBar(barEl, scope, pills) {
  if (!barEl) return;
  const wrap = barEl.closest('.active-bar-wrap');
  if (!pills.length) {
    if (wrap) {
      wrap.setAttribute('data-open', 'false');
    } else {
      barEl.hidden = true;
    }
    // Keep pills briefly while collapsing smoothly so height doesn't snap before 0fr finishes
    clearTimeout(barEl._clearTimer);
    barEl._clearTimer = setTimeout(() => {
      if (!wrap || wrap.getAttribute('data-open') === 'false') {
        barEl.innerHTML = '';
      }
    }, prefersReducedMotion() ? 10 : 220);
    return;
  }
  clearTimeout(barEl._clearTimer);
  barEl.hidden = false;
  barEl.innerHTML = `
    <div class="active-filter-pills">
      ${pills
        .map(
          (p) =>
            `<button class="active-pill pressable" type="button" data-remove-filter="${esc(p.key)}"><span>${esc(p.label)}</span><span class="active-pill-x">✕</span></button>`
        )
        .join('')}
    </div>
    <button class="filter-reset-btn pressable" type="button" data-reset-filters="${esc(scope)}">重置</button>
  `;
  if (wrap) {
    requestAnimationFrame(() => wrap.setAttribute('data-open', 'true'));
  }
}

// =========================================================================
// TAB 2: 六池矩阵 (全实业池 + 6 Industrial Pools + Smart Filters + Direct Sort + Firewall)
// =========================================================================
function renderPools() {
  const d = state.data;
  if (!d) return;

  const nonFw = d.stocks.filter((s) => s.pool_id !== 'firewall');
  const totalFavs = getFavoriteCount();

  // 0. Update Ownership, Below-NAV & Favorites Filter Counters (Tab 2)
  const cAll = document.getElementById('qf-cnt-all');
  const cCen = document.getElementById('qf-cnt-central');
  const cLoc = document.getElementById('qf-cnt-local');
  const cNav = document.getElementById('qf-cnt-nav');
  const cFav = document.getElementById('qf-cnt-fav');
  const favBtn2 = document.getElementById('btn-filter-fav');
  if (cAll) cAll.textContent = String(d.stocks.length);
  if (cCen) cCen.textContent = String(d.stocks.filter((s) => s.ownership !== 'local').length);
  if (cLoc) cLoc.textContent = String(d.stocks.filter((s) => s.ownership === 'local').length);
  if (cNav) cNav.textContent = String(d.stocks.filter((s) => isBelowNavStock(s)).length);
  if (cFav) cFav.textContent = String(totalFavs);
  if (favBtn2) favBtn2.hidden = totalFavs === 0;

  document.querySelectorAll('[data-own-filter]').forEach((b) => {
    b.classList.toggle('active', b.dataset.ownFilter === state.ownFilter);
  });
  document.querySelectorAll('[data-nav-toggle]').forEach((btn) => {
    btn.classList.toggle('active', state.onlyBelowNav);
    btn.setAttribute('aria-pressed', String(state.onlyBelowNav));
  });
  document.querySelectorAll('[data-fav-toggle]').forEach((btn) => {
    btn.classList.toggle('active', state.onlyFavorites);
    btn.setAttribute('aria-pressed', String(state.onlyFavorites));
  });

  const matchesPoolAll = (s) => matchesSharedCore(s, { includeFav: true, includeQuality: false }) && matchesPoolSmartChips(s);

  // 0.5 Smart Institutional Quality & Catalyst Chip Strip (with live dynamic hit counts!)
  const smartWrap = document.getElementById('pool-smart-chips');
  if (smartWrap) {
    const qRaw = state.searchQuery.trim();
    const baseScope = (qRaw || state.onlyFavorites ? d.stocks : nonFw).filter(
      (s) => matchesSharedCore(s, { includeFav: true, includeQuality: false }) && (!qRaw || matchesSmartSearch(s, qRaw))
    );
    const cntScore80 = baseScope.filter((s) => matchesPoolSmartChips(s, 'quality') && (getAuditScore(s) ?? -1) >= 80 && getAuditRedCount(s) === 0).length;
    const cntNoRed = baseScope.filter((s) => matchesPoolSmartChips(s, 'quality') && getAuditRedCount(s) === 0).length;
    const cntHighDiv = baseScope.filter((s) => matchesPoolSmartChips(s, 'high_div') && (s.dy_pct ?? -1) >= 4.0).length;
    const cntPosSp = baseScope.filter((s) => matchesPoolSmartChips(s, 'pos_spread') && (s.spread_bp ?? -999) > 0).length;
    const cntRealBuy = baseScope.filter((s) => matchesPoolSmartChips(s, 'real_buy') && ((s.buyback?.stage || 0) >= 3 || s.buyback?.purpose === 'cancel')).length;
    const cntPlat = baseScope.filter((s) => matchesPoolSmartChips(s, 'platform') && Boolean(s.platform_tag)).length;

    const chips = [
      { key: 'score80', label: '质地≥80分', cnt: cntScore80, active: state.qualityFilter === 'score80', tone: 'tone-ok' },
      { key: 'no_red', label: '零红灯', cnt: cntNoRed, active: state.qualityFilter === 'no_red', tone: 'tone-ok' },
      { key: 'high_div', label: '股息≥4%', cnt: cntHighDiv, active: state.onlyHighDiv, tone: '' },
      { key: 'pos_spread', label: '正息差', cnt: cntPosSp, active: state.onlyPosSpread, tone: '' },
      { key: 'real_buy', label: '实买/注销', cnt: cntRealBuy, active: state.onlyRealBuy, tone: 'tone-ok' },
      { key: 'platform', label: '诚通/国新', cnt: cntPlat, active: state.onlyPlatform, tone: '' },
    ];
    smartWrap.innerHTML = chips
      .map(
        (c) => `
        <button class="smart-chip ${c.tone} pressable ${c.active ? 'active' : ''}" type="button" data-pool-chip="${c.key}" aria-pressed="${c.active}">
          <span>${c.label}</span>
          <span class="smart-chip-cnt num">${c.cnt}</span>
        </button>
      `
      )
      .join('');
  }

  // 1. Six-Nets Cross-Slicing Chips (with dynamically updated filtered counts!)
  const netWrap = document.getElementById('sixnet-chips');
  if (netWrap) {
    netWrap.innerHTML = d.six_nets
      .map((n) => {
        const active = state.activeSixNet === n.id;
        const dynNetCnt = nonFw.filter((s) => matchesPoolAll(s) && (s.six_nets || []).includes(n.id)).length;
        return `
          <button class="chip-btn pressable ${active ? 'active' : ''}" type="button" data-sixnet="${esc(n.id)}">
            <span>${esc(n.name)}</span>
            <span class="chip-count num">${dynNetCnt}</span>
          </button>
        `;
      })
      .join('');
  }

  const netCard = document.getElementById('sixnet-catalyst-card');
  const netInner = document.getElementById('sixnet-catalyst-inner');
  const netHint = document.getElementById('sixnet-active-hint');
  if (state.activeSixNet) {
    const net = d.six_nets.find((n) => n.id === state.activeSixNet);
    if (net && netCard && netInner) {
      netInner.innerHTML = `
        <div class="context-banner" style="background:var(--accent-bg); color:var(--text-primary); margin-top:4px;">
          <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
            <strong>${esc(net.name)} · ${esc(net.scale_label)} (${esc(net.category)})</strong>
            <span class="num" style="font-size:11.5px;">均PB ${fmtNum(net.avg_pb, 2, 'x')} · 均涨 ${fmtSigned(net.avg_chg_pct, 2, '%')}</span>
          </div>
          <div style="font-size:12px; color:var(--text-secondary); margin-top:3px;">${esc(net.highlight)} — ${esc(net.evidence)}</div>
        </div>
      `;
      netCard.setAttribute('data-open', 'true');
      if (netHint) netHint.textContent = '再点已选标签可取消';
    }
  } else {
    netCard?.setAttribute('data-open', 'false');
    if (netHint) netHint.textContent = '点选交叉过滤';
  }

  // 2. Pool Selector Pills (prepend 全实业池 cross-pool view before the 6 pools!)
  const mainPools = d.pools.filter((p) => p.id !== 'firewall');
  const allMainFiltered = nonFw.filter((s) => matchesPoolAll(s));
  const poolFilteredMap = new Map();
  poolFilteredMap.set('all_main', allMainFiltered);
  for (const p of mainPools) {
    poolFilteredMap.set(p.id, d.stocks.filter((s) => s.pool_id === p.id && matchesPoolAll(s)));
  }

  // Smart auto-switch ("系统能判断的，不留给用户"): if current single pool has 0 matches under active filter, switch cleanly!
  if (!state.searchQuery.trim() && !state.activeSixNet && !state.onlyFavorites && state.activePool !== 'all_main') {
    const curMatches = poolFilteredMap.get(state.activePool) || [];
    if (curMatches.length === 0) {
      const firstNonEmpty = mainPools.find((p) => (poolFilteredMap.get(p.id) || []).length > 0);
      if (firstNonEmpty) {
        state.activePool = firstNonEmpty.id;
        showToast(`已自动切至含匹配标的的「${firstNonEmpty.name}」池`, null, null, 2000);
      } else if (allMainFiltered.length > 0) {
        state.activePool = 'all_main';
      }
    }
  }

  const displayPools = [
    {
      id: 'all_main',
      name: '全实业池',
      short: '跨六池汇总',
      strategy: '汇总全部非防火墙上市国央企实业标的，便于跨池对比评分、股息、PB与息差。',
    },
    ...mainPools,
  ];

  const pillsWrap = document.getElementById('pool-pills');
  if (pillsWrap) {
    pillsWrap.innerHTML = displayPools
      .map((p) => {
        const active = !state.searchQuery && !state.activeSixNet && !state.onlyFavorites && state.activePool === p.id;
        const subset = poolFilteredMap.get(p.id) || [];
        const dynCnt = subset.length;
        const chgVals = subset.map((s) => s.chg_pct).filter((v) => v != null && Number.isFinite(v));
        const pbVals = subset.map((s) => s.pb).filter((v) => v != null && v > 0 && Number.isFinite(v));
        const chg = chgVals.length ? chgVals.reduce((a, b) => a + b, 0) / chgVals.length : p.avg_chg_pct;
        const avgPb = pbVals.length ? pbVals.reduce((a, b) => a + b, 0) / pbVals.length : p.avg_pb;
        return `
          <button class="pool-pill pressable ${active ? 'active' : ''}" type="button" data-pool="${esc(p.id)}">
            <div class="pool-pill-top">
              <span class="pool-pill-name">${esc(p.name)}</span>
              <span class="pool-pill-cnt num">${dynCnt}</span>
            </div>
            <div class="pool-pill-stat num ${chg >= 0 ? 'txt-up' : 'txt-down'}">
              ${dynCnt > 0 ? fmtSigned(chg, 2, '%') : '--'} <span style="color:var(--text-tertiary); font-weight:500;">PB ${dynCnt > 0 ? fmtNum(avgPb, 2) : '--'}</span>
            </div>
          </button>
        `;
      })
      .join('');
  }

  // 2.5 Conditional Active-Filter Pill Bar (ONLY shows when >=1 filter is active!)
  const activePills = [];
  if (state.ownFilter === 'central') activePills.push({ key: 'own', label: '央企' });
  if (state.ownFilter === 'local') activePills.push({ key: 'own', label: '国企' });
  if (state.onlyBelowNav) activePills.push({ key: 'nav', label: '破净' });
  if (state.onlyFavorites) activePills.push({ key: 'fav', label: '★ 收藏' });
  if (state.qualityFilter === 'score80') activePills.push({ key: 'quality', label: '质地≥80分' });
  if (state.qualityFilter === 'no_red') activePills.push({ key: 'quality', label: '零红灯' });
  if (state.onlyHighDiv) activePills.push({ key: 'high_div', label: '股息≥4%' });
  if (state.onlyPosSpread) activePills.push({ key: 'pos_spread', label: '正息差' });
  if (state.onlyRealBuy) activePills.push({ key: 'real_buy', label: '实买/注销' });
  if (state.onlyPlatform) activePills.push({ key: 'platform', label: '诚通/国新' });
  if (state.activeSixNet) {
    const netObj = d.six_nets.find((n) => n.id === state.activeSixNet);
    activePills.push({ key: 'sixnet', label: `六张网·${netObj?.name || ''}` });
  }
  if (state.searchQuery.trim()) activePills.push({ key: 'search', label: `搜“${state.searchQuery.trim()}”` });
  renderActiveFilterBar(document.getElementById('pool-active-bar'), 'pools', activePills);

  // 2.8 Sync Pool Direct Sort Drawer
  const pSortObj = POOL_SORT_MODES.find((m) => m.id === state.poolSort) || POOL_SORT_MODES[0];
  const pSortLbl = document.getElementById('pool-sort-label');
  const pSortBtn = document.getElementById('pool-sort-toggle');
  const pSortOpts = document.getElementById('pool-sort-options');
  if (pSortLbl) pSortLbl.textContent = pSortObj.short;
  if (pSortBtn) pSortBtn.classList.toggle('is-custom', state.poolSort !== 'default');
  if (pSortOpts) {
    pSortOpts.innerHTML = POOL_SORT_MODES.map(
      (m) => `<button type="button" class="sort-opt-btn pressable ${state.poolSort === m.id ? 'active' : ''}" data-pool-sort="${m.id}">${esc(m.label)}</button>`
    ).join('');
  }

  // 3. Filter & Sort Stocks across ALL 1,318 SOEs
  const q = state.searchQuery.trim();
  const listEl = document.getElementById('pool-list');
  const ctxEl = document.getElementById('pool-context-banner');
  let filtered = [];

  if (q) {
    filtered = d.stocks.filter((s) => matchesPoolAll(s) && matchesSmartSearch(s, q));
    ctxEl.innerHTML = `全口径检索 “<strong>${esc(q)}</strong>” 命中 <strong class="num">${filtered.length}</strong> 只（支持空格多词组合，如“上海 破净”）`;
  } else if (state.onlyFavorites) {
    filtered = d.stocks.filter((s) => matchesPoolAll(s));
    ctxEl.innerHTML = `<strong>★ 我的收藏夹</strong>（命中 <strong class="num">${filtered.length}</strong> 只）：跨六池与防火墙汇总你星标关注的全部国央企`;
  } else if (state.activeSixNet) {
    filtered = nonFw.filter((s) => matchesPoolAll(s) && (s.six_nets || []).includes(state.activeSixNet));
    const netObj = d.six_nets.find((n) => n.id === state.activeSixNet);
    ctxEl.innerHTML = `「${esc(netObj?.name)}」实业国央企主干 <strong class="num">${filtered.length}</strong> 只（已自动隔离防火墙标的）`;
  } else {
    const poolMeta = displayPools.find((p) => p.id === state.activePool) || displayPools[0];
    filtered = poolFilteredMap.get(poolMeta.id) || [];
    ctxEl.innerHTML = `<strong>${esc(poolMeta.name)} · ${esc(poolMeta.short)}</strong>（<strong class="num">${filtered.length}</strong>只）：${esc(poolMeta.strategy)}`;
  }

  filtered = sortStocksByMode(filtered, state.poolSort);

  if (filtered.length === 0) {
    listEl.innerHTML = `
      <div class="empty-state">
        当前组合条件下暂无匹配国央企标的
        ${activePills.length > 0 ? '<div style="margin-top:10px;"><button type="button" class="filter-reset-btn pressable" data-reset-filters="pools">一键清空筛选条件</button></div>' : ''}
      </div>
    `;
  } else {
    const shown = filtered.slice(0, state.poolLimit);
    const rem = filtered.length - shown.length;
    listEl.innerHTML =
      shown
        .map((s) => {
          const extra =
            s.pool_id === 'firewall'
              ? s.firewall_short || '防火墙隔离'
              : `${s.group} · 负债${fmtNum(s.debt_ratio, 0, '%')}`;
          return renderStockRow(s, extra);
        })
        .join('') +
      (rem > 0
        ? `<button type="button" class="load-more-btn pressable" id="btn-load-more-pool">加载更多（剩余 ${rem} 只）</button>`
        : '');
  }

  // 4. Firewall Collapsed Section (respects all filters + sort + sub-category breakdown!)
  const fwAll = d.stocks.filter((s) => s.pool_id === 'firewall' && matchesPoolAll(s));
  const fwFin = fwAll.filter((s) => s.regulator === 'mof_fin');
  const fwRail = fwAll.filter((s) => s.regulator === 'mof_rail');
  const fwRisk = fwAll.filter((s) => s.regulator !== 'mof_fin' && s.regulator !== 'mof_rail');
  const fwStocks = sortStocksByMode(
    state.fwSubFilter === 'fin'
      ? fwFin
      : state.fwSubFilter === 'rail'
      ? fwRail
      : state.fwSubFilter === 'risk'
      ? fwRisk
      : fwAll,
    state.poolSort
  );

  const fwSub = document.getElementById('firewall-sub');
  const fwSubBar = document.getElementById('firewall-subfilters');
  const fwList = document.getElementById('firewall-list');
  if (fwSub) {
    fwSub.textContent = `已隔离 ${fwAll.length} 只对照组（金融行 ${fwFin.length} · 国铁 ${fwRail.length} · 风控 ${fwRisk.length}），点此展开核验`;
  }
  if (fwSubBar) {
    fwSubBar.innerHTML = `
      <div class="subfilter-pills num">
        <button type="button" class="sub-pill pressable ${state.fwSubFilter === 'all' ? 'active' : ''}" data-fw-sub="all">全部 ${fwAll.length}</button>
        <button type="button" class="sub-pill pressable ${state.fwSubFilter === 'fin' ? 'active' : ''}" data-fw-sub="fin">金融行 ${fwFin.length}</button>
        <button type="button" class="sub-pill pressable ${state.fwSubFilter === 'rail' ? 'active' : ''}" data-fw-sub="rail">国铁集团 ${fwRail.length}</button>
        <button type="button" class="sub-pill pressable ${state.fwSubFilter === 'risk' ? 'active' : ''}" data-fw-sub="risk">60bp风控 ${fwRisk.length}</button>
      </div>
    `;
  }
  if (fwList) {
    const fwShown = fwStocks.slice(0, state.fwLimit);
    const fwRem = fwStocks.length - fwShown.length;
    fwList.innerHTML =
      fwShown.length === 0
        ? '<div class="empty-state">当前条件下无隔离对照标的</div>'
        : fwShown
            .map((s) => renderStockRow(s, s.platform_tag || s.firewall_short || '防火墙排除'))
            .join('') +
          (fwRem > 0
            ? `<button type="button" class="load-more-btn pressable" id="btn-load-more-fw">加载更多隔离标的（剩余 ${fwRem} 只）</button>`
            : '');
  }

  requestAnimationFrame(() =>
    syncSegmentThumb(document.getElementById('pool-own-group'), document.getElementById('pool-own-thumb'), '.qf-btn.active')
  );
}

// =========================================================================
// TAB 3: 六级追踪 (Interactive 6-Stage Funnel + Smart Buyback Filters + Direct Sort)
// =========================================================================
function renderTracker() {
  const d = state.data;
  if (!d) return;

  const sasac = d.stocks.filter((s) => s.pool_id !== 'firewall');
  const allActivePlans = sasac.filter((s) => s.buyback.stage >= 1);

  // Sync Tab 3 Ownership, Below-NAV & Favorites Filter Counters
  const tcAll = document.getElementById('tqf-cnt-all');
  const tcCen = document.getElementById('tqf-cnt-central');
  const tcLoc = document.getElementById('tqf-cnt-local');
  const tcNav = document.getElementById('tqf-cnt-nav');
  const tcFav = document.getElementById('tqf-cnt-fav');
  const favBtn3 = document.getElementById('btn-tracker-fav');
  const totalFavs = getFavoriteCount();
  const favPlanCnt = allActivePlans.filter((s) => isStarred(s.code)).length;
  if (tcAll) tcAll.textContent = String(allActivePlans.length);
  if (tcCen) tcCen.textContent = String(allActivePlans.filter((s) => s.ownership !== 'local').length);
  if (tcLoc) tcLoc.textContent = String(allActivePlans.filter((s) => s.ownership === 'local').length);
  if (tcNav) tcNav.textContent = String(allActivePlans.filter((s) => isBelowNavStock(s)).length);
  if (tcFav) tcFav.textContent = String(favPlanCnt);
  if (favBtn3) favBtn3.hidden = totalFavs === 0;

  // Base scope after Ownership + NAV + Favorites (used to compute smart chip counts)
  const corePlans = allActivePlans.filter((s) => matchesSharedCore(s, { includeFav: true, includeQuality: false }));

  // 1-Tap Buyback Quality & Cushion Chips
  const tChipsEl = document.getElementById('tracker-smart-chips');
  if (tChipsEl) {
    const cntCancel = corePlans.filter((s) => matchesTrackerSmartChips(s, 'cancel') && s.buyback?.purpose === 'cancel').length;
    const cntCushion = corePlans.filter((s) => matchesTrackerSmartChips(s, 'cushion') && s.buyback?.price_vs_avg_pct != null && s.buyback.price_vs_avg_pct <= 5).length;
    const cntSup = corePlans.filter((s) => matchesTrackerSmartChips(s, 'support') && (s.buyback?.free_float_support_pct ?? -1) >= 1.5).length;
    const cntS80 = corePlans.filter((s) => matchesTrackerSmartChips(s, 'quality') && (getAuditScore(s) ?? -1) >= 80 && getAuditRedCount(s) === 0).length;
    const cntNoRed = corePlans.filter((s) => matchesTrackerSmartChips(s, 'quality') && getAuditRedCount(s) === 0).length;

    const tChips = [
      { key: 'cancel', label: '全注销减资', cnt: cntCancel, active: state.onlyCancel, tone: 'tone-ok' },
      { key: 'cushion', label: '±5%安全垫', cnt: cntCushion, active: state.onlyCushion, tone: 'tone-ok' },
      { key: 'support', label: '支撑≥1.5%', cnt: cntSup, active: state.onlyStrongSup, tone: '' },
      { key: 'score80', label: '质地≥80分', cnt: cntS80, active: state.qualityFilter === 'score80', tone: 'tone-ok' },
      { key: 'no_red', label: '零红灯', cnt: cntNoRed, active: state.qualityFilter === 'no_red', tone: '' },
    ];
    tChipsEl.innerHTML = tChips
      .map(
        (c) => `
        <button class="smart-chip ${c.tone} pressable ${c.active ? 'active' : ''}" type="button" data-tracker-chip="${c.key}" aria-pressed="${c.active}">
          <span>${c.label}</span>
          <span class="smart-chip-cnt num">${c.cnt}</span>
        </button>
      `
      )
      .join('');
  }

  const activePlans = corePlans.filter((s) => matchesTrackerSmartChips(s));

  // Funnel counts reflect current attribute & buyback quality filters!
  const counts = [0, 0, 0, 0, 0, 0];
  for (const s of activePlans) {
    const idx = Math.min(6, Math.max(1, s.buyback.stage)) - 1;
    counts[idx]++;
  }

  const funnelEl = document.getElementById('tracker-funnel');
  if (funnelEl) {
    funnelEl.innerHTML = `
      <div class="card-head-row" style="margin-bottom:4px;">
        <div>
          <div class="card-title">全市场国央企回购增持六级漏斗</div>
          <div class="card-sub">${state.trackerStage ? `已锁定「${STAGE_SHORT[state.trackerStage - 1]}」阶段 · 再点该柱取消` : '点击任意阶段柱可精准筛选 · 3–6级为真进场闭环'}</div>
        </div>
        <span class="badge badge-green num">${counts[2] + counts[3] + counts[4] + counts[5]} 只真进场</span>
      </div>
      <div class="funnel-bars">
        ${STAGE_SHORT.map((lbl, i) => {
          const stg = i + 1;
          const isSel = state.trackerStage === stg;
          const isDim = state.trackerStage != null && !isSel;
          return `
            <button type="button" class="funnel-col ${i >= 2 ? 'real' : ''} ${isSel ? 'active' : ''} ${isDim ? 'is-dim' : ''}" data-funnel-stage="${stg}" aria-pressed="${isSel}">
              <div class="funnel-num num">${counts[i]}</div>
              <div class="funnel-lbl">${lbl}</div>
            </button>
          `;
        }).join('')}
      </div>
    `;
  }

  let list = activePlans;
  if (state.trackerStage != null) {
    list = list.filter((s) => s.buyback.stage === state.trackerStage);
  } else if (state.trackerFilter === 'real') {
    list = list.filter((s) => s.buyback.stage >= 3);
  } else if (state.trackerFilter === 'weak') {
    list = list.filter((s) => s.buyback.stage <= 2);
  } else if (state.trackerFilter === 'warn') {
    list = list.filter((s) => s.buyback.is_stalled || (s.buyback.dilution_flags || []).length > 0 || s.buyback.purpose === 'incentive');
  }

  // Conditional Active-Filter Bar for Tracker
  const tActivePills = [];
  if (state.ownFilter === 'central') tActivePills.push({ key: 'own', label: '央企' });
  if (state.ownFilter === 'local') tActivePills.push({ key: 'own', label: '国企' });
  if (state.onlyBelowNav) tActivePills.push({ key: 'nav', label: '破净' });
  if (state.onlyFavorites) tActivePills.push({ key: 'fav', label: '★ 收藏' });
  if (state.trackerStage != null) tActivePills.push({ key: 'stage', label: STAGE_SHORT[state.trackerStage - 1] });
  if (state.onlyCancel) tActivePills.push({ key: 'cancel', label: '全注销减资' });
  if (state.onlyCushion) tActivePills.push({ key: 'cushion', label: '±5%安全垫' });
  if (state.onlyStrongSup) tActivePills.push({ key: 'support', label: '支撑≥1.5%' });
  if (state.qualityFilter === 'score80') tActivePills.push({ key: 'quality', label: '质地≥80分' });
  if (state.qualityFilter === 'no_red') tActivePills.push({ key: 'quality', label: '零红灯' });
  renderActiveFilterBar(document.getElementById('tracker-active-bar'), 'tracker', tActivePills);

  // Sync Tracker Direct Sort Bar & Context
  const tSortObj = TRACKER_SORT_MODES.find((m) => m.id === state.trackerSort) || TRACKER_SORT_MODES[0];
  const tSortLbl = document.getElementById('tracker-sort-label');
  const tSortBtn = document.getElementById('tracker-sort-toggle');
  const tSortOpts = document.getElementById('tracker-sort-options');
  const tCtx = document.getElementById('tracker-context-banner');
  if (tSortLbl) tSortLbl.textContent = tSortObj.short;
  if (tSortBtn) tSortBtn.classList.toggle('is-custom', state.trackerSort !== 'default');
  if (tSortOpts) {
    tSortOpts.innerHTML = TRACKER_SORT_MODES.map(
      (m) => `<button type="button" class="sort-opt-btn pressable ${state.trackerSort === m.id ? 'active' : ''}" data-tracker-sort="${m.id}">${esc(m.label)}</button>`
    ).join('');
  }
  if (tCtx) {
    const cancelHit = list.filter((s) => s.buyback.purpose === 'cancel').length;
    tCtx.innerHTML = `当前命中 <strong class="num">${list.length}</strong> 份存续计划（其中全注销减资 <strong class="num">${cancelHit}</strong> 份）`;
  }

  if (state.trackerSort === 'default') {
    list = [...list].sort(
      (a, b) =>
        b.buyback.stage - a.buyback.stage ||
        (a.ownership === 'central' ? 0 : 1) - (b.ownership === 'central' ? 0 : 1) ||
        (b.spread_bp ?? -999) - (a.spread_bp ?? -999)
    );
  } else {
    list = sortStocksByMode(list, state.trackerSort);
  }

  const listEl = document.getElementById('tracker-list');
  if (!listEl) return;

  if (list.length === 0) {
    listEl.innerHTML = `
      <div class="empty-state">
        该筛选维度下暂无存续回购/增持计划
        ${tActivePills.length > 0 ? '<div style="margin-top:10px;"><button type="button" class="filter-reset-btn pressable" data-reset-filters="tracker">一键清空筛选条件</button></div>' : ''}
      </div>
    `;
    requestAnimationFrame(() => {
      syncSegmentThumb(document.getElementById('tracker-segment'), document.getElementById('tracker-thumb'));
      syncSegmentThumb(document.getElementById('tracker-own-group'), document.getElementById('tracker-own-thumb'), '.qf-btn.active');
    });
    return;
  }

  const shown = list.slice(0, state.trackerLimit);
  const rem = list.length - shown.length;

  listEl.innerHTML =
    shown
      .map((s) => {
        const bb = s.buyback;
        const isBadPurpose = bb.purpose === 'incentive' || (bb.dilution_flags || []).length > 0;
        const stepTone = isBadPurpose || bb.is_stalled ? 'warn' : bb.stage >= 3 ? 'real' : '';
        const cushion = bb.price_vs_avg_pct;
        const cushionTxt =
          cushion != null
            ? `${cushion > 0 ? '+' : ''}${cushion}% ${Math.abs(cushion) <= 5 ? '(±5%安全垫)' : ''}`
            : '--';

        return `
          <div class="tracker-card pressable" role="button" tabindex="0" data-open-stock="${esc(s.code)}">
            <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:8px;">
              <div style="min-width:0; flex:1;">
                <div style="display:flex; align-items:center; flex-wrap:wrap; gap:5px;">
                  <span class="stock-name">${esc(s.name)}</span>
                  <span class="stock-code num">${esc(s.code)}</span>
                  ${renderOwnNavTags(s)}
                  ${renderScoreBadge(s)}
                  <span class="badge ${bb.purpose === 'cancel' ? 'badge-green' : isBadPurpose ? 'badge-red' : 'badge-amber'}">${esc(bb.purpose_label)}</span>
                </div>
                <div class="card-sub">${esc(bb.stage_label)} ${bb.update_date ? `· 更新 ${esc(bb.update_date)}` : ''}</div>
              </div>
              <div style="display:flex; align-items:center; gap:6px; flex-shrink:0;">
                <div style="text-align:right;" class="num">
                  <div style="font-weight:700;">PB ${fmtNum(s.pb, 2, 'x')}</div>
                  <div style="font-size:11.5px; color:var(--text-secondary);">息差 ${s.spread_bp != null ? `${s.spread_bp >= 0 ? '+' : ''}${s.spread_bp}bp` : '--'}</div>
                </div>
                ${renderStarBtn(s.code)}
              </div>
            </div>

            <div class="stage-rail">
              ${STAGE_SHORT.map((lbl, idx) => {
                const num = idx + 1;
                const done = num <= bb.stage;
                const current = num === bb.stage;
                return `
                  <div class="stage-step ${done ? `done ${stepTone}` : ''} ${current ? 'current' : ''}">
                    <div class="stage-bar"></div>
                    <div class="stage-step-lbl">${lbl}</div>
                  </div>
                `;
              }).join('')}
            </div>

            ${bb.is_stalled ? '<div class="badge badge-amber" style="align-self:flex-start;">⚠ 履约拖延：时间已过半但实买不足25%</div>' : ''}
            ${(bb.dilution_flags || []).length ? `<div class="badge badge-red" style="align-self:flex-start;">🚨 ${esc(bb.dilution_flags[0])}</div>` : ''}

            <div class="tracker-metrics num">
              <div class="tm-cell">
                <span class="tm-k">下限 / 实买</span>
                <span class="tm-v">${bb.min_amount_yi != null ? `${bb.min_amount_yi}亿` : '--'} / ${bb.actual_amount_yi != null ? `${bb.actual_amount_yi}亿` : '--'}</span>
              </div>
              <div class="tm-cell">
                <span class="tm-k">流通盘支撑 (≥1.5%)</span>
                <span class="tm-v ${bb.free_float_support_pct >= 1.5 ? 'txt-ok' : ''}">${bb.free_float_support_pct != null ? `${bb.free_float_support_pct}%` : '--'}</span>
              </div>
              <div class="tm-cell">
                <span class="tm-k">现价 vs 实买均价</span>
                <span class="tm-v ${cushion != null && cushion <= 5 ? 'txt-ok' : ''}">${cushionTxt}</span>
              </div>
            </div>
          </div>
        `;
      })
      .join('') +
    (rem > 0
      ? `<button type="button" class="load-more-btn pressable" style="border-radius:14px; border:0.5px solid var(--border);" id="btn-load-more-tracker">加载更多回购追踪（剩余 ${rem} 只）</button>`
      : '');

  requestAnimationFrame(() => {
    syncSegmentThumb(document.getElementById('tracker-segment'), document.getElementById('tracker-thumb'));
    syncSegmentThumb(document.getElementById('tracker-own-group'), document.getElementById('tracker-own-thumb'), '.qf-btn.active');
  });
}

// =========================================================================
// TAB 4: 3秒排雷 (Auto-Fill + Paste Announcement NLP + Instant Morphing Verdict)
// =========================================================================
function renderVerifierQuickPicks() {
  const wrap = document.getElementById('verifier-quick-picks');
  if (!wrap || !state.data) return;

  const picked = [];
  const seen = new Set();
  const pushStock = (s, isFav = false) => {
    if (!s || seen.has(s.code)) return;
    seen.add(s.code);
    picked.push({ s, isFav });
  };

  // 1. User's starred stocks come first so watchlist targets can be audited in 1 tap
  Object.entries(state.favorites)
    .sort((a, b) => (b[1]?.order || 0) - (a[1]?.order || 0))
    .slice(0, 6)
    .forEach(([code]) => {
      const s = state.stockMap.get(code);
      if (s) pushStock(s, true);
    });

  // 2. Representative active-buyback SOEs across stages (stage >= 3 prioritized)
  const seedCodes = ['600970', '600028', '000932', '601800', '001872', '001965'];
  for (const code of seedCodes) {
    if (picked.length >= 9) break;
    const s = state.stockMap.get(code);
    if (s) pushStock(s, isStarred(code));
  }
  if (picked.length < 9) {
    const active = state.data.stocks
      .filter((s) => s.pool_id !== 'firewall' && (s.buyback?.stage || 0) >= 3 && !seen.has(s.code))
      .sort((a, b) => (b.buyback?.stage || 0) - (a.buyback?.stage || 0) || (getAuditScore(b) ?? -1) - (getAuditScore(a) ?? -1));
    for (const s of active) {
      if (picked.length >= 9) break;
      pushStock(s, false);
    }
  }

  const curCode = state.verifierStock?.code;
  wrap.innerHTML = picked
    .map(({ s, isFav }) => {
      const active = s.code === curCode;
      const stg = s.buyback?.stage || 0;
      const tone = isFav ? 'tone-fav' : stg >= 3 ? 'tone-ok' : '';
      return `
        <button class="smart-chip ${tone} pressable ${active ? 'active' : ''}" type="button" data-quick-verify="${esc(s.code)}" aria-pressed="${active}">
          <span>${isFav ? '★ ' : ''}${esc(s.name)}</span>
          ${stg >= 1 ? `<span class="smart-chip-cnt num">${stg}级</span>` : ''}
        </button>
      `;
    })
    .join('');
}

function renderVerifier() {
  const resultEl = document.getElementById('verifier-result');
  if (!resultEl) return;

  // Default to 中材国际 (600970) if no stock picked yet so user sees a real calibrated example immediately
  if (!state.verifierStock && state.stockMap.size > 0) {
    selectVerifierStock(state.stockMap.get('600970') || state.data.stocks[0], false, { autoFill: true });
  }

  renderVerifierQuickPicks();

  const minAmtYi = parseFloat(document.getElementById('v-min-amt')?.value || '0') || 0;
  const purpose = document.getElementById('v-purpose')?.value || 'cancel';
  const stage = parseInt(document.getElementById('v-stage')?.value || '3', 10);
  const dilutionPct = parseFloat(document.getElementById('v-dilution')?.value || '0') || 0;

  const res = runThreeSecondVerdict({
    stock: state.verifierStock,
    minAmtYi,
    purpose,
    stage,
    dilutionPct,
  });
  const m = res.metrics;

  const supportPct = m.supportPct ?? 0;
  const supportBar = Math.max(0, Math.min(100, (supportPct / 3.0) * 100));
  const coverX = m.fcfCover;
  const coverBar = coverX != null ? Math.max(0, Math.min(100, (coverX / 3.0) * 100)) : 0;

  // Mount DOM scaffold ONCE so verdict hero color, GPU clip-path gauges, and numbers morph smoothly in place!
  if (!resultEl.dataset.mounted) {
    resultEl.innerHTML = `
      <div class="verdict-hero" id="vr-hero">
        <div style="display:flex; align-items:center; justify-content:space-between; gap:8px;">
          <span class="badge" id="vr-stock-badge"></span>
          <span class="num" id="vr-pb-spread" style="font-size:12px; font-weight:600;"></span>
        </div>
        <div class="verdict-title" id="vr-title" style="margin-top:6px;"></div>
        <div class="verdict-desc" id="vr-desc"></div>
      </div>

      <div class="check-rows">
        <div class="check-row">
          <div class="check-row-top">
            <span class="thermo-name">1. 会计净资产增厚 (CAS 33 &amp; 举债注销)</span>
            <span class="badge num" id="vr-pb-badge"></span>
          </div>
          <div class="thermo-foot num" id="vr-cas-foot"></div>
        </div>

        <div class="check-row">
          <div class="check-row-top">
            <span class="thermo-name">2. 真实自由流通盘支撑度 (门槛 ≥1.5%)</span>
            <span class="badge num" id="vr-sup-badge"></span>
          </div>
          <div class="gauge-track">
            <div class="gauge-fill" id="vr-sup-fill"></div>
            <div class="gauge-notch target" style="left:50%" title="1.5%有效支撑线"></div>
          </div>
          <div class="thermo-foot num" id="vr-sup-foot"></div>
        </div>

        <div class="check-row">
          <div class="check-row-top">
            <span class="thermo-name">3. 净股本变动审计 (必须 &lt;0%)</span>
            <span class="badge num" id="vr-net-badge"></span>
          </div>
          <div class="thermo-foot" id="vr-net-foot"></div>
        </div>

        <div class="check-row">
          <div class="check-row-top">
            <span class="thermo-name">4. 跨周期3年余量FCF还本覆盖 (安全 ≥1.0x)</span>
            <span class="badge num" id="vr-cov-badge"></span>
          </div>
          <div class="gauge-track">
            <div class="gauge-fill" id="vr-cov-fill"></div>
            <div class="gauge-notch target" style="left:33.3%" title="1.0x还本安全线"></div>
          </div>
          <div class="thermo-foot">
            <span>防“借新债发股息”：按跨周期中枢现金流扣除分红后验算3年还本能力</span>
          </div>
        </div>
      </div>
    `;
    resultEl.dataset.mounted = '1';
  }

  const hero = document.getElementById('vr-hero');
  const stockBadge = document.getElementById('vr-stock-badge');
  const pbSpread = document.getElementById('vr-pb-spread');
  const titleEl = document.getElementById('vr-title');
  const descEl = document.getElementById('vr-desc');
  const pbBadge = document.getElementById('vr-pb-badge');
  const casFoot = document.getElementById('vr-cas-foot');
  const supBadge = document.getElementById('vr-sup-badge');
  const supFill = document.getElementById('vr-sup-fill');
  const supFoot = document.getElementById('vr-sup-foot');
  const netBadge = document.getElementById('vr-net-badge');
  const netFoot = document.getElementById('vr-net-foot');
  const covBadge = document.getElementById('vr-cov-badge');
  const covFill = document.getElementById('vr-cov-fill');

  if (hero) hero.className = `verdict-hero ${res.level}`;
  if (stockBadge) {
    stockBadge.className = `badge ${badgeClass(res.level)}`;
    stockBadge.textContent = state.verifierStock ? `${state.verifierStock.name} ${state.verifierStock.code}` : '基准模型';
  }
  if (pbSpread) {
    pbSpread.textContent = `PB ${fmtNum(m.pb, 2, 'x')} · 息差 ${m.impact.spreadBp != null ? `${m.impact.spreadBp >= 0 ? '+' : ''}${m.impact.spreadBp}bp` : '--'}`;
  }
  if (titleEl) titleEl.textContent = res.title;
  if (descEl) descEl.textContent = res.summary;

  if (pbBadge) {
    pbBadge.className = `badge ${m.pb < 1 ? 'badge-green' : 'badge-amber'} num`;
    pbBadge.textContent = m.pb < 1 ? '破净正增厚' : 'PB≥1 净摊薄';
  }
  if (casFoot) {
    casFoot.innerHTML = `
      <span>集团增持每1元调增资本公积 <strong>${fmtSigned(m.cas33, 1, '%')}</strong></span>
      <span>ΔBVPS <strong>${fmtSigned(m.impact.deltaBvps, 2, '%')}</strong> / 税前ΔEPS <strong>${fmtSigned(m.impact.deltaEpsPre, 2, '%')}</strong></span>
    `;
  }

  const prev = state.verifierPrevMetrics;
  if (supBadge) {
    supBadge.className = `badge ${supportPct >= 1.5 ? 'badge-green' : 'badge-amber'} num`;
    if (prev && prev.supportPct != null) {
      tweenNumber(supBadge, prev.supportPct, supportPct, (v) => `${v.toFixed(2)}%`, 240, { flash: false });
    } else {
      supBadge.textContent = fmtNum(supportPct, 2, '%');
    }
  }
  if (supFill) {
    supFill.className = `gauge-fill ${supportPct >= 1.5 ? 'ok' : 'warn'}`;
    supFill.style.clipPath = `inset(0 ${(100 - supportBar).toFixed(1)}% 0 0 round 999px)`;
  }
  if (supFoot) {
    supFoot.innerHTML = `
      <span>总市值 ${fmtNum(m.mcap, 0, '亿')} · 锁仓 ${(m.lockup * 100).toFixed(1)}% · 真实流通 ${fmtNum(m.mcap * (1 - m.lockup), 0, '亿')}</span>
      <span>强支撑 ≥3.0%</span>
    `;
  }

  if (netBadge) {
    netBadge.className = `badge ${m.netShareChange < 0 ? 'badge-green' : 'badge-red'} num`;
    if (prev && prev.netShareChange != null) {
      tweenNumber(netBadge, prev.netShareChange, m.netShareChange, (v) => fmtSigned(v, 2, '%'), 240, { flash: false });
    } else {
      netBadge.textContent = fmtSigned(m.netShareChange, 2, '%');
    }
  }
  if (netFoot) {
    netFoot.innerHTML = `<span>${m.netShareChange < 0 ? '真实缩股：增厚每股盈利与股息含金量' : '触发净稀释红灯：激励或定增/转债反噬缩股'}</span>`;
  }

  if (covBadge) {
    covBadge.className = `badge ${coverX != null && coverX >= 1.0 ? 'badge-green' : 'badge-red'} num`;
    if (coverX == null) {
      covBadge.textContent = '--';
    } else if (prev && prev.coverX != null) {
      tweenNumber(covBadge, prev.coverX, coverX, (v) => `${v.toFixed(2)}x`, 240, { flash: false });
    } else {
      covBadge.textContent = `${coverX}x`;
    }
  }
  if (covFill) {
    covFill.className = `gauge-fill ${coverX != null && coverX >= 1.0 ? 'ok' : 'danger'}`;
    covFill.style.clipPath = `inset(0 ${(100 - coverBar).toFixed(1)}% 0 0 round 999px)`;
  }

  state.verifierPrevMetrics = { supportPct, netShareChange: m.netShareChange, coverX };
}

function selectVerifierStock(stock, rerender = true, opts = {}) {
  const { autoFill = false, clearPaste = false } = typeof opts === 'boolean' ? { autoFill: opts } : opts;
  state.verifierStock = stock;
  const bar = document.getElementById('verifier-selected-bar');
  const inp = document.getElementById('verifier-stock-input');
  const clr = document.getElementById('verifier-stock-clear');
  const vPaste = document.getElementById('verifier-paste');
  const vTags = document.getElementById('verifier-extracted-tags');

  if (inp && stock) inp.value = `${stock.name} (${stock.code})`;
  if (clr) clr.hidden = !(inp && inp.value);

  if (clearPaste && vPaste && vPaste.value) {
    vPaste.value = '';
    if (vTags) vTags.hidden = true;
  }

  let autoFillLabel = '';
  const hasPaste = Boolean(vPaste && vPaste.value.trim());
  if (autoFill && stock && !hasPaste) {
    const bb = stock.buyback || {};
    const amtEl = document.getElementById('v-min-amt');
    const purEl = document.getElementById('v-purpose');
    const stgEl = document.getElementById('v-stage');
    const dilEl = document.getElementById('v-dilution');

    if ((bb.stage || 0) >= 1) {
      const realAmt =
        bb.min_amount_yi != null && bb.min_amount_yi > 0
          ? bb.min_amount_yi
          : bb.actual_amount_yi != null && bb.actual_amount_yi > 0
          ? bb.actual_amount_yi
          : Number(Math.max(1, (stock.true_float_mcap_yi || (stock.total_mcap_yi || 200) * 0.5) * 0.015).toFixed(1));
      if (amtEl) amtEl.value = String(realAmt);
      const mappedPurpose =
        bb.purpose === 'cancel'
          ? 'cancel'
          : bb.purpose === 'incentive'
          ? 'incentive'
          : 'convert_or_stabilize';
      if (purEl) purEl.value = mappedPurpose;
      if (stgEl) stgEl.value = String(Math.min(6, Math.max(1, bb.stage)));
      if (dilEl) dilEl.value = (bb.dilution_flags || []).length > 0 ? '3' : '0';
      state.verifierAutoFilled = true;
      autoFillLabel = `已带入真实${bb.stage}级回购参数`;
    } else {
      const estAmt = Number(
        Math.max(1, (stock.true_float_mcap_yi || (stock.total_mcap_yi || 200) * 0.5) * 0.015).toFixed(1)
      );
      if (amtEl) amtEl.value = String(estAmt);
      if (purEl) purEl.value = 'cancel';
      if (stgEl) stgEl.value = '3';
      if (dilEl) dilEl.value = '0';
      state.verifierAutoFilled = true;
      autoFillLabel = '按1.5%流通盘门槛预设';
    }
  } else {
    state.verifierAutoFilled = false;
  }

  if (bar && stock) {
    bar.hidden = false;
    bar.innerHTML = `
      <span style="display:inline-flex; align-items:center; flex-wrap:wrap; gap:5px;">
        已带入 <strong>${esc(stock.name)}</strong> ${renderOwnNavTags(stock)} ${renderScoreBadge(stock)}
        <span class="num">PB ${fmtNum(stock.pb, 2, 'x')} · 市值 ${fmtNum(stock.total_mcap_yi, 0, '亿')}</span>
        ${autoFillLabel ? `<span class="badge badge-blue">${esc(autoFillLabel)}</span>` : ''}
      </span>
      <span class="badge ${badgeClass(stock.verdict.level)}">${esc(stock.verdict.label)}</span>
    `;
  }
  if (rerender) renderVerifier();
}

// =========================================================================
// DRAGGABLE STOCK DETAIL SHEET (csn100a-pwa Audit Parity + SOE Dividend Craft)
// =========================================================================
function computeAuditView(s) {
  const a = s.audit;
  if (!a) return null;
  const sim = state.auditSim;

  const effFactors = (a.factors || []).map((f) => ({
    ...f,
    effPassed: sim.factorOverrides[f.id] !== undefined ? Boolean(sim.factorOverrides[f.id]) : Boolean(f.passed),
  }));
  const effFrauds = (a.frauds || []).map((f) => ({
    ...f,
    effTriggered: sim.fraudOverrides[f.id] !== undefined ? Boolean(sim.fraudOverrides[f.id]) : Boolean(f.triggered),
  }));

  const rawScore = effFactors.reduce((sum, f) => sum + (f.effPassed ? f.weight : 0), 0);
  const passCount = effFactors.filter((f) => f.effPassed).length;
  const missed = effFactors.filter((f) => !f.effPassed).map((f) => f.title);
  const triggeredLabels = effFrauds.filter((f) => f.effTriggered).map((f) => f.label);
  const redCount = triggeredLabels.length;
  const sp = a.roic_spread;
  const hasFirewall = (s.firewall_reasons || []).length > 0;

  let score = rawScore;
  let level = 'safe';
  let pill = '安全过关 · 质地扎实';
  let title = '基本面六要素达标且无造假红灯';
  let advice = a.verdict_advice;

  if (redCount > 0) {
    score = 0;
    level = 'danger';
    pill = '触发造假红灯 · 一票否决';
    title = '存在财务排雷红灯，严禁向下补仓';
    advice = `触发红灯（${triggeredLabels.join('、')}）。无论破净多便宜都应先核实公告与财报细节，绝不盲目抄底。`;
  } else if (hasFirewall) {
    level = 'danger';
    pill = '防火墙隔离 · 非实业稳市池';
    title = '触发监管管辖或银行60bp风控隔离';
    advice = `${s.firewall_reasons[0]}。财务体检得分 ${rawScore}/100，仅供参考对照，不混入国资委回购注销事件池。`;
  } else if (rawScore < 70 || (sp != null && sp <= -0.3)) {
    level = 'warning';
    pill = '体检偏弱 · 谨慎看待';
    title = '基本面或赚钱效率未过安全线';
    const missStr = missed.length ? `（未达标：${missed.join('、')}）` : '';
    const spStr = sp != null && sp <= -0.3 ? `，且${a.roic_source || '回报率'}跑输资金成本` : '';
    advice = `得分 ${rawScore}/100${missStr}${spStr}。建议结合负债红线剔除或行业盈利拐点右侧观察，不宜越跌越补。`;
  } else if (sp != null && sp < 0.3) {
    level = 'warning';
    pill = '基本面尚可 · 回报打平';
    title = '财报稳健但赚钱效率仅与成本打平';
    advice = `得分 ${rawScore}/100，无造假红灯，但${a.roic_source || '回报率'}与资金成本基本打平（${fmtSigned(sp, 1, '%')}），严守破净与正息差安全边际。`;
  } else {
    const spStr = sp != null ? `，赚钱效率跑赢资金成本 +${sp.toFixed(1)}%` : '';
    advice = `得分 ${rawScore}/100${spStr}，财报健康无红灯，具备央企红利长期跟踪与分批配置底气。`;
  }

  const hasOverrides =
    Object.keys(sim.factorOverrides).length > 0 || Object.keys(sim.fraudOverrides).length > 0;

  return { effFactors, effFrauds, score, passCount, redCount, level, pill, title, advice, hasOverrides };
}

async function openStockDetail(code) {
  const s = state.stockMap.get(code);
  if (!s) return;
  state.openStockCode = code;
  state.auditSim = {
    simulateMode: false,
    factorOverrides: {},
    fraudOverrides: {},
    expanded: {},
    showWaccBasis: false,
    showScanScope: false,
    lastScore: s.audit?.score ?? s.audit_score ?? null,
  };
  renderStockSheet(code);
  document.getElementById('stock-sheet-body')?.scrollTo({ top: 0 });
  stockSheetCtrl.open();

  // Lazily fetch the 10-way sharded audit detail (~20KB gzipped) + live quote for this stock
  const tasks = [];
  if (!s.audit) tasks.push(ensureStockAuditLoaded(code));
  if (s.freshness?.quote !== 'live') tasks.push(syncDirectLiveQuotes([code]));
  if (tasks.length > 0) {
    await Promise.all(tasks);
    if (state.openStockCode === code) {
      state.auditSim.lastScore = s.audit?.score ?? null;
      renderStockSheet(code);
    }
  }
}

function renderStockSheet(code) {
  const s = state.stockMap.get(code);
  const head = document.getElementById('stock-sheet-head');
  const body = document.getElementById('stock-sheet-body');
  if (!s || !body || !head) return;

  const bb = s.buyback;
  const a = s.audit;
  const computed = computeAuditView(s);
  const sim = state.auditSim;
  const poolObj = state.data.pools.find((p) => p.id === s.pool_id);

  const isCentral = s.ownership !== 'local';
  const ownDetail =
    s.regulator === 'mof_fin'
      ? (isCentral ? '央企·金融' : '国企·金融')
      : s.regulator === 'mof_rail'
      ? '央企·国铁'
      : isCentral
      ? '央企'
      : '国企';
  const isBelowNav = s.is_below_nav || (s.pb != null && s.pb > 0 && s.pb < 1.0);

  // --- Sticky Drawer Header (Name, Code, 央企/国企, 破净 Badge, Live Price & Close) ---
  head.innerHTML = `
    <div class="sheet-head-row">
      <div class="sheet-head-left">
        <div class="sheet-title-line">
          <h2 id="sheet-stock-title">${esc(s.name)}</h2>
          <span class="stock-code num">${esc(s.code)}</span>
          <span class="${s.pool_id === 'firewall' ? 'own-badge is-firewall' : isCentral ? 'tag-central' : 'tag-local'}" style="font-size:11px; padding:2px 7px;">${esc(ownDetail)}</span>
          ${isBelowNav ? `<span class="pb-badge num" title="${s.bps ? `每股净资产 ¥${s.bps.toFixed(2)}` : '市净率低于1倍'}">破净 ${fmtNum(s.pb, 2, 'x')}</span>` : ''}
        </div>
        <div class="sheet-price-line num">
          <strong class="${s.chg_pct >= 0 ? 'txt-up' : 'txt-down'}">${fmtNum(s.price, 2)}</strong>
          <span class="chg-pill ${chgClass(s.chg_pct)}">${fmtSigned(s.chg_pct, 2, '%')}</span>
          <span>PB ${fmtNum(s.pb, 2, 'x')}</span>
          <span>·</span>
          <span>${esc(poolObj?.name || s.industry)}</span>
        </div>
      </div>
      <div class="sheet-head-actions">
        ${renderStarBtn(s.code, 'icon-btn pressable')}
        <button type="button" id="btn-close-stock-sheet" class="icon-btn pressable" aria-label="关闭体检面板">✕</button>
      </div>
    </div>
  `;
  document.getElementById('btn-close-stock-sheet')?.addEventListener('click', () => stockSheetCtrl.close());
  head.querySelector('[data-toggle-star]')?.addEventListener('click', (e) => {
    e.stopPropagation();
    toggleFavorite(s.code);
  });

  const wasSkeleton = Boolean(body.querySelector('.skeleton-card'));

  if (!a) {
    if (s._auditError) {
      body.innerHTML = `
        <div class="card content-reveal" style="text-align:center; padding:22px 16px;">
          <div class="card-title">深度财报分片暂未加载</div>
          <div class="card-sub" style="margin-top:6px;">已展示基础估值（PB ${fmtNum(s.pb, 2, 'x')} · 股息 ${fmtNum(s.dy_pct, 2, '%')} · 负债率 ${fmtNum(s.debt_ratio, 1, '%')}）</div>
          <button type="button" class="btn-primary pressable" id="btn-retry-audit" style="margin-top:14px;">重新加载深度体检</button>
        </div>
      `;
      document.getElementById('btn-retry-audit')?.addEventListener('click', async () => {
        s._auditError = false;
        renderStockSheet(code);
        await ensureStockAuditLoaded(code, true);
        if (state.openStockCode === code) renderStockSheet(code);
      });
      return;
    }
    body.innerHTML = '<div class="skeleton-card"></div><div class="skeleton-card"></div><div class="skeleton-card"></div>';
    return;
  }

  const anomalies = a?.anomalies || [];
  const scanDims = a?.anomaly_scan_dimensions || [];
  const spread30y = a?.spread_30y;
  const cn30y = a?.cn30y_yield ?? state.data.benchmarks?.bonds?.cn30y ?? 1.92;
  const spread30yLabel =
    spread30y == null
      ? '暂缺股息'
      : spread30y >= 1.5
      ? '高股息安全垫厚'
      : spread30y > 0
      ? '跑赢30Y国债'
      : spread30y > -1.0
      ? '略低于30Y国债'
      : '偏成长低息';

  const chevronSvg =
    '<svg class="chevron-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" width="15" height="15"><path d="m6 9 6 6 6-6"></path></svg>';

  body.innerHTML = `
    <!-- 1. 1-Second Verdict Banner (csn100a-pwa parity + animated score + F10 link) -->
    ${
      computed && a
        ? `
      <div class="audit-verdict-card is-${computed.level}" id="audit-verdict-card">
        <div class="audit-verdict-top">
          <div class="audit-verdict-badges">
            <span class="badge ${computed.level === 'safe' ? 'badge-green' : computed.level === 'danger' ? 'badge-red' : 'badge-amber'}">${esc(computed.pill)}</span>
            <span class="badge ${badgeClass(s.verdict.level)}">${esc(s.verdict.label)}</span>
            ${computed.hasOverrides ? '<span class="badge badge-blue">已模拟微调</span>' : ''}
          </div>
          <div class="audit-score-box num">
            <strong id="audit-score-val">${computed.score}</strong>
            <span>/100</span>
          </div>
        </div>
        <div class="audit-verdict-title">${esc(computed.title)}</div>
        <p class="audit-verdict-advice">${esc(computed.advice)}</p>
        <div class="audit-verdict-foot">
          <span>${esc(a.source)} · ${esc(a.report_label)}（六要素 ${computed.passCount}/6 · 红灯 ${computed.redCount}/4）</span>
          <a class="f10-link pressable" href="${esc(a.f10_url)}" target="_blank" rel="noopener noreferrer">东财F10 ↗</a>
        </div>
      </div>
    `
        : ''
    }

    <!-- 1.5 Dark-Cockpit 12-Dimension Anomaly Triage -->
    ${
      anomalies.length === 0
        ? `
      <div class="anomaly-clear-wrap" id="audit-anomaly-section">
        <button type="button" class="anomaly-clear-bar pressable" id="btn-scan-scope" aria-expanded="${sim.showScanScope}">
          <span><strong class="txt-ok">✓ 异常提醒：未发现重大异常</strong> <span style="color:var(--text-secondary); font-size:11.5px;">· 已通过 ${scanDims.length || 12} 项财报与央企红利陷阱扫描</span></span>
          ${chevronSvg}
        </button>
        <div class="disclosure-body" id="scan-scope-body" data-open="${sim.showScanScope}">
          <div class="disclosure-inner">
            <div class="anomaly-scope-grid">
              ${scanDims.map((dim) => `<span class="anomaly-scope-chip">✓ ${esc(dim)}</span>`).join('')}
            </div>
          </div>
        </div>
      </div>
    `
        : `
      <div class="audit-section" id="audit-anomaly-section">
        <div class="audit-section-head">
          <h3 style="color:${anomalies.some((x) => x.severity === 'critical') ? 'var(--danger)' : 'var(--warn)'};">⚠ 暗舱异常提醒 (${anomalies.length})</h3>
          <span class="audit-sub-hint">点开看证据与避坑建议</span>
        </div>
        ${anomalies
          .map((an) => {
            const k = `a-${an.id}`;
            const open = Boolean(sim.expanded[k]);
            const bCls = an.severity === 'critical' ? 'badge-red' : an.severity === 'warning' ? 'badge-amber' : 'badge-blue';
            return `
              <div class="anomaly-card is-${esc(an.severity)}">
                <button type="button" class="anomaly-card-btn pressable" data-expand-key="${esc(k)}" aria-expanded="${open}">
                  <div class="anomaly-card-head">
                    <span style="font-size:13px; font-weight:650;">${esc(an.title)}</span>
                    <div class="check-item-right">
                      <span class="badge ${bCls}">${esc(an.severity_label)}</span>
                      ${chevronSvg}
                    </div>
                  </div>
                  <div class="anomaly-card-meta num">
                    <span>${esc(an.category)}</span>
                    <span>·</span>
                    <strong style="color:var(--text-primary);">${esc(an.metric)}</strong>
                  </div>
                </button>
                <div class="disclosure-body" data-expand-body="${esc(k)}" data-open="${open}">
                  <div class="disclosure-inner">
                    <div class="anomaly-card-body">
                      <div>${esc(an.evidence)}</div>
                      <div class="anomaly-tip"><strong>💡 避坑建议：</strong>${esc(an.action_tip)}</div>
                    </div>
                  </div>
                </div>
              </div>
            `;
          })
          .join('')}
      </div>
    `
    }

    <!-- 2. Core Dividend, Annual Payout, 30Y Gov Bond Spread & ROIC vs WACC (4-KPI Grid) -->
    <div class="audit-kpi-grid num" id="audit-dividend-grid">
      <div class="audit-kpi-card">
        <div class="metric-k">个股股息率</div>
        <div class="audit-kpi-val ${s.dy_pct != null && s.dy_pct >= cn30y ? 'txt-up' : ''}">${fmtNum(s.dy_pct, 2, '%')}</div>
        <div class="metric-s">${s.dps ? `近12月派息 ¥${fmtNum(s.dps, 2)}` : '按最新披露口径'}</div>
      </div>

      <div class="audit-kpi-card">
        <div class="metric-k">年度分红率</div>
        <div class="audit-kpi-val">${a?.payout_ratio != null ? `${fmtNum(a.payout_ratio, 1, '%')}` : '--'}</div>
        <div class="metric-s">${a?.payout_year ? `${esc(a.payout_year)}年现金分红占净利` : '暂缺完整年度分红'}</div>
      </div>

      <div class="audit-kpi-card">
        <div class="metric-k">较30Y中债利差</div>
        <div class="audit-kpi-val ${spread30y != null ? (spread30y > 0 ? 'txt-up' : 'txt-down') : ''}">${fmtSigned(spread30y, 2, '%')}</div>
        <div class="metric-s" style="white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">30Y ${fmtNum(cn30y, 2, '%')} · ${esc(spread30yLabel)}</div>
      </div>

      <button type="button" class="audit-kpi-card is-clickable pressable" id="btn-wacc-basis" aria-expanded="${sim.showWaccBasis}">
        <div class="metric-k" style="display:flex; align-items:center; justify-content:space-between;">
          <span>赚钱效率 vs 成本</span>
          ${chevronSvg}
        </div>
        <div class="audit-kpi-val ${a?.roic_spread != null ? (a.roic_spread >= 0.3 ? 'txt-up' : a.roic_spread <= -0.3 ? 'txt-down' : '') : ''}">
          ${a?.roic != null ? `${fmtNum(a.roic, 1, '%')}` : '--'}<span class="audit-wacc-small"> / ${fmtNum(a?.wacc, 1, '%')}</span>
        </div>
        <div class="metric-s">${a?.roic_spread != null ? `${esc(a.roic_source)} 较成本 ${fmtSigned(a.roic_spread, 1, '%')}` : `估算WACC ${fmtNum(a?.wacc, 1, '%')}`}</div>
      </button>
    </div>

    ${
      a?.wacc_basis
        ? `
      <div class="disclosure-body" id="wacc-basis-body" data-open="${sim.showWaccBasis}" style="margin-top:-6px;">
        <div class="disclosure-inner">
          <div class="audit-wacc-note">${esc(a.wacc_basis)}</div>
        </div>
      </div>
    `
        : ''
    }

    <!-- 2.5 SOE Dividend & Stabilizer Enrichment (1.0% Re-lending, CAS 33, 6-Stage Buyback & Stress Sliders) -->
    <div class="card" style="padding:13px 14px; display:flex; flex-direction:column; gap:10px;">
      <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
        <span class="card-title" style="font-size:13.5px;">央企稳市套利 &amp; 六级回购进度</span>
        <span class="badge ${bb.stage >= 3 ? 'badge-green' : 'badge-gray'}">${esc(bb.stage_label)}</span>
      </div>

      <div class="macro-pills-row num" style="border-top:none; padding-top:0;">
        <div class="macro-mini">
          <div class="macro-mini-label">1.6%专贷息差</div>
          <div class="macro-mini-val ${s.spread_bp != null && s.spread_bp >= 200 ? 'txt-ok' : ''}">${s.spread_bp != null ? `${s.spread_bp >= 0 ? '+' : ''}${s.spread_bp}bp` : '--'}</div>
        </div>
        <div class="macro-mini">
          <div class="macro-mini-label">CAS 33 资本公积</div>
          <div class="macro-mini-val ${s.cas33_pct != null && s.cas33_pct > 0 ? 'txt-ok' : s.cas33_pct < 0 ? 'txt-danger' : ''}">${fmtSigned(s.cas33_pct, 1, '%')}</div>
        </div>
        <div class="macro-mini">
          <div class="macro-mini-label">5%注销 ΔBVPS</div>
          <div class="macro-mini-val">${fmtSigned(s.delta_bvps_5pct, 2, '%')}</div>
        </div>
      </div>

      <div class="stage-rail">
        ${STAGE_SHORT.map((lbl, idx) => {
          const num = idx + 1;
          const done = num <= bb.stage;
          const cur = num === bb.stage;
          const tone = bb.is_stalled || bb.purpose === 'incentive' ? 'warn' : bb.stage >= 3 ? 'real' : '';
          return `<div class="stage-step ${done ? `done ${tone}` : ''} ${cur ? 'current' : ''}"><div class="stage-bar"></div><div class="stage-step-lbl">${lbl}</div></div>`;
        }).join('')}
      </div>

      <div class="thermo-foot num">
        <span>真实流通 ${fmtNum(s.true_float_mcap_yi, 0, '亿')} (锁仓${(s.lockup_ratio * 100).toFixed(0)}%) · 1.5%需买 ${s.true_float_mcap_yi ? (s.true_float_mcap_yi * 0.015).toFixed(2) : '--'}亿</span>
        <span>3年FCF还本 ${s.fcf_cover_x != null ? `${s.fcf_cover_x}x` : '--'}</span>
      </div>

      ${
        bb.stage > 0
          ? `<div class="thermo-foot num" style="padding-top:6px; border-top:0.5px solid var(--border);">
              <span>用途：${esc(bb.purpose_label)} · 支撑度 ${bb.free_float_support_pct != null ? `${bb.free_float_support_pct}%` : '--'}</span>
              <span>实买均价 ${bb.avg_buy_price != null ? `¥${bb.avg_buy_price}` : '--'}</span>
            </div>`
          : ''
      }
    </div>

    <!-- 3. Core Supply/Demand & Business Logic -->
    ${
      a?.business
        ? `
      <div class="audit-section" id="audit-business-logic">
        <div class="audit-section-head">
          <h3>核心供需与商业逻辑</h3>
          <span class="audit-sub-hint num">${esc(s.industry)} · PE ${fmtNum(s.pe, 1, 'x')} · 区间超额 ${fmtSigned(s.excess_0717_pp ?? s.excess_6m_pp, 1, 'pp')}</span>
        </div>
        <div class="biz-card">
          <div class="biz-row"><span class="biz-tag">实际控制</span><p>${esc(a.business.ownership_summary)}</p></div>
          <div class="biz-row"><span class="biz-tag">需求驱动</span><p>${esc(a.business.demand)}</p></div>
          <div class="biz-row"><span class="biz-tag">供给壁垒</span><p>${esc(a.business.supply)}</p></div>
          <div class="biz-row"><span class="biz-tag">商业闭环</span><p>${esc(a.business.model)}</p></div>
          ${s.note ? `<div class="biz-row"><span class="biz-tag">底表备注</span><p>${esc(s.note)}</p></div>` : ''}
        </div>
      </div>
    `
        : ''
    }

    <!-- 4. Four Financial Fraud Red Flags (一票否决) -->
    ${
      computed
        ? `
      <div class="audit-section" id="audit-fraud-section">
        <div class="audit-section-head">
          <h3 style="color:${computed.redCount > 0 ? 'var(--danger)' : 'inherit'};">造假排雷四红灯</h3>
          <span class="audit-sub-hint">中任意一条一票否决 · 点任意项看明细</span>
        </div>
        <div class="check-list">
          ${computed.effFrauds
            .map((f) => {
              const k = `r-${f.id}`;
              const open = Boolean(sim.expanded[k]);
              const bCls = f.effTriggered ? 'badge-red' : f.status === 'info' ? 'badge-gray' : 'badge-green';
              const bTxt = f.effTriggered ? '触发红灯' : f.status === 'info' ? '未披露' : '安全';
              return `
                <div class="check-item ${f.effTriggered ? 'is-danger' : ''}">
                  <div class="check-item-row">
                    <span class="sim-check-slot ${sim.simulateMode ? 'is-shown' : ''}">
                      <input type="checkbox" data-sim-fraud="${esc(f.id)}" ${f.effTriggered ? 'checked' : ''} aria-label="模拟切换 ${esc(f.label)}" />
                    </span>
                    <button type="button" class="check-item-btn pressable" data-expand-key="${esc(k)}" aria-expanded="${open}">
                      <div class="check-item-title">
                        <span class="${f.effTriggered ? 'txt-danger' : 'txt-ok'}">${f.effTriggered ? '✕' : '✓'}</span>
                        <span>${esc(f.title)}</span>
                      </div>
                      <div class="check-item-right">
                        <span class="badge ${bCls}">${esc(bTxt)}</span>
                        ${chevronSvg}
                      </div>
                    </button>
                  </div>
                  <div class="disclosure-body" data-expand-body="${esc(k)}" data-open="${open}">
                    <div class="disclosure-inner">
                      <div class="check-item-reason">${esc(f.reason)}</div>
                    </div>
                  </div>
                </div>
              `;
            })
            .join('')}
        </div>
      </div>

      <!-- 5. Six Fundamental Safety Factors (满100分 · 70分过关) -->
      <div class="audit-section" id="audit-factors-section">
        <div class="audit-section-head">
          <h3>基本面六要素体检</h3>
          <span class="audit-sub-hint">满100分 · 70分以上过关</span>
        </div>
        <div class="check-list">
          ${computed.effFactors
            .map((f) => {
              const k = `f-${f.id}`;
              const open = Boolean(sim.expanded[k]);
              const bCls = f.effPassed ? 'badge-green' : f.status === 'info' ? 'badge-gray' : 'badge-amber';
              return `
                <div class="check-item ${!f.effPassed ? 'is-warn' : ''}">
                  <div class="check-item-row">
                    <span class="sim-check-slot ${sim.simulateMode ? 'is-shown' : ''}">
                      <input type="checkbox" data-sim-factor="${esc(f.id)}" ${f.effPassed ? 'checked' : ''} aria-label="模拟切换 ${esc(f.title)}" />
                    </span>
                    <button type="button" class="check-item-btn pressable" data-expand-key="${esc(k)}" aria-expanded="${open}">
                      <div class="check-item-title">
                        <span class="${f.effPassed ? 'txt-ok' : 'txt-warn'}">${f.effPassed ? '✓' : '!'}</span>
                        <span>${esc(f.title)} <small class="check-rule-sub">(${esc(f.short_rule)})</small></span>
                      </div>
                      <div class="check-item-right">
                        <span class="badge ${bCls}">${esc(f.badge)}</span>
                        ${chevronSvg}
                      </div>
                    </button>
                  </div>
                  <div class="disclosure-body" data-expand-body="${esc(k)}" data-open="${open}">
                    <div class="disclosure-inner">
                      <div class="check-item-reason">${esc(f.reason)}</div>
                    </div>
                  </div>
                </div>
              `;
            })
            .join('')}
        </div>
      </div>
    `
        : ''
    }

    <!-- 6. Collapsible Interactive Stress-Test Drawer (hidden until tapped) -->
    <div>
      <button class="disclosure-trigger pressable" type="button" id="stress-toggle" aria-expanded="false">
        <div>
          <div class="card-title" style="font-size:14px;">滑块推演与周期现金流压测</div>
          <div class="card-sub">拖动 PB、举债注销比例与周期FCF景气乘数，实时验算还本安全</div>
        </div>
        ${chevronSvg}
      </button>
      <div class="disclosure-body" id="stress-body" data-open="false">
        <div class="disclosure-inner">
          <div class="sop-list">
            <div class="slider-group">
              <div class="slider-row">
                <div class="slider-head"><span>情景市净率 PB</span><strong class="num" id="st-pb-val">${fmtNum(s.pb || 0.85, 2, 'x')}</strong></div>
                <input class="ios-slider" id="st-pb" type="range" min="0.25" max="${Math.max(2.5, (s.pb || 1) * 1.4).toFixed(2)}" step="0.02" value="${(s.pb || 0.85).toFixed(2)}" />
              </div>
              <div class="slider-row">
                <div class="slider-head"><span>举债回购注销比例 f</span><strong class="num" id="st-frac-val">5.0%</strong></div>
                <input class="ios-slider" id="st-frac" type="range" min="1" max="10" step="0.5" value="5" />
              </div>
              <div class="slider-row">
                <div class="slider-head"><span>周期景气 / 运价 FCF 乘数</span><strong class="num" id="st-cyc-val">1.00x (中枢)</strong></div>
                <input class="ios-slider" id="st-cyc" type="range" min="0.30" max="1.60" step="0.05" value="1.00" />
              </div>
            </div>
            <div id="stress-output" class="metric-grid-2 num" style="margin-top:8px;"></div>
          </div>
        </div>
      </div>
    </div>

    <!-- 7. Recent Exchange Notices -->
    ${
      bb.recent_notices?.length
        ? `<div class="card" style="padding:13px 14px;">
            <div class="card-title" style="font-size:13.5px; margin-bottom:8px;">近期交易所相关公告</div>
            <div class="notice-list">
              ${bb.recent_notices
                .map(
                  (n) => `
                <a class="notice-link pressable" href="${esc(n.url || '#')}" target="_blank" rel="noopener noreferrer">
                  <span>${esc(n.title)}</span>
                  <span class="notice-date num">${esc(n.date)} · 点击查看东方财富公告原文 ↗</span>
                </a>
              `
                )
                .join('')}
            </div>
          </div>`
        : ''
    }

    <!-- Footer: Subtle Optional Manual Simulation Toggle + Send to 3s Verifier -->
    <div class="audit-drawer-footer">
      <button type="button" id="btn-toggle-simulate" class="pill-btn pressable ${sim.simulateMode ? 'active' : ''}">
        ${sim.simulateMode ? '退出模拟纠正' : '手动模拟纠正'}
      </button>
      ${
        computed?.hasOverrides
          ? `<button type="button" id="btn-restore-audit" class="pill-btn active-gold pressable">恢复系统判断</button>`
          : ''
      }
      <button type="button" id="send-to-verifier-btn" class="pill-btn pressable" style="margin-left:auto;">带入3秒排雷 ↗</button>
    </div>
  `;

  if (wasSkeleton) {
    animateContentReveal(body);
  }

  // Smooth score tween if score changed during manual simulation
  if (computed) {
    const scoreEl = document.getElementById('audit-score-val');
    if (sim.lastScore != null && sim.lastScore !== computed.score) {
      tweenNumber(scoreEl, sim.lastScore, computed.score, (v) => String(Math.round(v)), 280);
    }
    sim.lastScore = computed.score;
  }

  // Bind WACC basis & Scan scope toggles
  document.getElementById('btn-wacc-basis')?.addEventListener('click', (e) => {
    sim.showWaccBasis = !sim.showWaccBasis;
    e.currentTarget.setAttribute('aria-expanded', String(sim.showWaccBasis));
    document.getElementById('wacc-basis-body')?.setAttribute('data-open', String(sim.showWaccBasis));
  });

  document.getElementById('btn-scan-scope')?.addEventListener('click', (e) => {
    sim.showScanScope = !sim.showScanScope;
    e.currentTarget.setAttribute('aria-expanded', String(sim.showScanScope));
    document.getElementById('scan-scope-body')?.setAttribute('data-open', String(sim.showScanScope));
  });

  // Bind expandable rows (anomalies, frauds, factors) in place for zero-jank spring reveal
  body.querySelectorAll('[data-expand-key]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const k = btn.dataset.expandKey;
      const next = !sim.expanded[k];
      sim.expanded[k] = next;
      btn.setAttribute('aria-expanded', String(next));
      body.querySelector(`[data-expand-body="${CSS.escape(k)}"]`)?.setAttribute('data-open', String(next));
    });
  });

  // Bind manual simulation toggles
  document.getElementById('btn-toggle-simulate')?.addEventListener('click', () => {
    sim.simulateMode = !sim.simulateMode;
    renderStockSheet(code);
  });

  document.getElementById('btn-restore-audit')?.addEventListener('click', () => {
    sim.factorOverrides = {};
    sim.fraudOverrides = {};
    renderStockSheet(code);
    showToast('已恢复系统体检判断', null, null, 1800);
  });

  body.querySelectorAll('[data-sim-fraud]').forEach((chk) => {
    chk.addEventListener('change', (e) => {
      sim.fraudOverrides[e.target.dataset.simFraud] = e.target.checked;
      renderStockSheet(code);
    });
  });

  body.querySelectorAll('[data-sim-factor]').forEach((chk) => {
    chk.addEventListener('change', (e) => {
      sim.factorOverrides[e.target.dataset.simFactor] = e.target.checked;
      renderStockSheet(code);
    });
  });

  bindDisclosure('stress-toggle', 'stress-body');
  bindStressSliders(s);

  document.getElementById('send-to-verifier-btn')?.addEventListener('click', () => {
    selectVerifierStock(s, true, { autoFill: true, clearPaste: true });
    stockSheetCtrl.close();
    switchTab('verifier', { resetScroll: true });
    showToast(`已将「${s.name}」带入3秒排雷`, null, null, 1800);
  });
}

function syncSliderTrack(input) {
  if (!input) return;
  const min = parseFloat(input.min || '0');
  const max = parseFloat(input.max || '100');
  const val = parseFloat(input.value || '0');
  const pct = max > min ? ((val - min) / (max - min)) * 100 : 0;
  input.style.setProperty('--slider-pct', `${Math.max(0, Math.min(100, pct)).toFixed(1)}%`);
}

function bindStressSliders(s) {
  const pbIn = document.getElementById('st-pb');
  const frIn = document.getElementById('st-frac');
  const cycIn = document.getElementById('st-cyc');
  const out = document.getElementById('stress-output');
  if (!pbIn || !frIn || !cycIn || !out) return;

  // Mount output metric boxes ONCE so dragging sliders updates text & color at pure 60fps without DOM teardown
  out.innerHTML = `
    <div class="metric-box" style="background:var(--bg-subtle);">
      <div class="metric-k">CAS 33 资本公积</div>
      <div class="metric-v" id="st-out-cas">--</div>
      <div class="metric-s" id="st-out-bvps">--</div>
    </div>
    <div class="metric-box" style="background:var(--bg-subtle);">
      <div class="metric-k">3年余量FCF还本</div>
      <div class="metric-v" id="st-out-cov">--</div>
      <div class="metric-s" id="st-out-cov-sub">--</div>
    </div>
  `;

  const casEl = document.getElementById('st-out-cas');
  const bvpsEl = document.getElementById('st-out-bvps');
  const covEl = document.getElementById('st-out-cov');
  const covSubEl = document.getElementById('st-out-cov-sub');

  function updateStress() {
    syncSliderTrack(pbIn);
    syncSliderTrack(frIn);
    syncSliderTrack(cycIn);

    const pb = parseFloat(pbIn.value);
    const frac = parseFloat(frIn.value) / 100;
    const cyc = parseFloat(cycIn.value);

    document.getElementById('st-pb-val').textContent = `${pb.toFixed(2)}x`;
    document.getElementById('st-frac-val').textContent = `${(frac * 100).toFixed(1)}%`;
    document.getElementById('st-cyc-val').textContent = `${cyc.toFixed(2)}x ${cyc < 0.7 ? '(低谷压测)' : cyc > 1.25 ? '(景气高位)' : '(中枢)'}`;

    const cas33 = calcCas33Pct(pb);
    const peScaled = s.pe && s.pb ? (s.pe / s.pb) * pb : 9.5;
    const imp = calcDebtBuybackImpact(pb, peScaled, s.dy_pct ?? 3.8, frac);
    const baseFcf = s.is_cyclical ? (s.cyc_fcf_mid_yi ?? s.fcf_yi ?? 20) : (s.fcf_yi ?? 20);
    const stressedFcf = baseFcf * cyc;
    const loanYi = (s.total_mcap_yi || 300) * frac;
    const cover = calcFcfCoverX(stressedFcf, s.annual_div_yi || 0, loanYi);

    if (casEl) {
      casEl.className = `metric-v ${cas33 >= 0 ? 'txt-ok' : 'txt-danger'}`;
      casEl.textContent = fmtSigned(cas33, 1, '%');
    }
    if (bvpsEl) bvpsEl.textContent = `ΔBVPS ${fmtSigned(imp.deltaBvps, 2, '%')}`;
    if (covEl) {
      covEl.className = `metric-v ${cover != null && cover >= 1 ? 'txt-ok' : 'txt-danger'}`;
      covEl.textContent = cover != null ? `${cover}x` : '--';
    }
    if (covSubEl) {
      covSubEl.textContent = cover != null && cover >= 1 ? '还本安全 (≥1.0x)' : '触发还本红灯 (<1.0x)';
    }
  }

  pbIn.addEventListener('input', updateStress);
  frIn.addEventListener('input', updateStress);
  cycIn.addEventListener('input', updateStress);
  updateStress();
}

// =========================================================================
// SETTINGS & LIVE SYNC SHEET (Freshness + iOS Install Tip + Optional Actions Dispatch)
// =========================================================================
function renderSettingsSheet() {
  const body = document.getElementById('settings-sheet-body');
  if (!body || !state.data) return;

  const isStandalone =
    window.matchMedia('(display-mode: standalone)').matches || window.navigator.standalone === true;
  const hasToken = Boolean(localStorage.getItem(STORAGE_KEYS.ghToken));
  const d = state.data;
  state.tokenClearArmed = false;

  body.innerHTML = `
    <h2 style="margin:0; font-size:19px; font-weight:750;">数据鲜度与随时更新</h2>

    <div class="card" style="padding:13px 14px; display:flex; flex-direction:column; gap:8px;">
      <div style="display:flex; justify-content:space-between; font-size:13px;">
        <span class="txt-muted">实时行情通道 (免配置)</span>
        <span class="badge ${state.liveSyncedAt ? 'badge-green' : 'badge-gray'} num">${state.liveSyncedAt ? `直连 ${state.liveSyncedAt}` : '待下拉同步'}</span>
      </div>
      <div style="display:flex; justify-content:space-between; font-size:13px;">
        <span class="txt-muted">Actions 盘后与公告快照</span>
        <span class="num" style="font-weight:600;">${esc(d.meta.generated_at_cst)}</span>
      </div>
      <div style="display:flex; justify-content:space-between; font-size:13px;">
        <span class="txt-muted">定时更新计划 (北京时间)</span>
        <span class="num" style="font-weight:600;">交易日 15:35 / 19:45 / 22:15</span>
      </div>
      <div style="display:flex; justify-content:space-between; font-size:13px;">
        <span class="txt-muted">中债10Y / 30Y 基准</span>
        <span class="num" style="font-weight:600;">${fmtNum(d.benchmarks.bonds?.cn10y, 2, '%')} / ${fmtNum(d.benchmarks.bonds?.cn30y, 2, '%')}</span>
      </div>
    </div>

    <button class="btn-primary pressable" type="button" id="manual-sync-now-btn">立即直连同步全部实时行情</button>

    <!-- Favorites Backup & Restore ("会丢东西的难误碰" + unified disclosure motion) -->
    <div class="card" style="padding:13px 14px; display:flex; flex-direction:column; gap:10px;">
      <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
        <div>
          <div class="card-title" style="font-size:14px;">★ 我的收藏夹数据（已关注 ${getFavoriteCount()} 只）</div>
          <div class="card-sub">换手机或清理缓存前可一键复制备份，支持粘贴备份或 6 位股票代码快速导入</div>
        </div>
      </div>
      <div style="display:flex; gap:8px; flex-wrap:wrap;">
        <button class="btn-secondary pressable" type="button" id="fav-export-btn" style="flex:1; min-width:120px;">复制收藏备份</button>
        <button class="btn-secondary pressable" type="button" id="fav-import-toggle-btn" aria-expanded="false" style="flex:1; min-width:120px;">
          <span>导入 / 恢复</span>
          <svg class="chevron-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" width="14" height="14"><path d="m6 9 6 6 6-6"></path></svg>
        </button>
      </div>
      <div id="fav-import-body" class="disclosure-body" data-open="false">
        <div class="disclosure-inner">
          <div style="display:flex; flex-direction:column; gap:8px; padding-top:2px;">
            <textarea id="fav-import-input" class="paste-area" rows="2" placeholder="粘贴备份 JSON，或直接输入代码如：600028 000786 600050"></textarea>
            <button class="btn-primary pressable" type="button" id="fav-import-apply-btn">确认导入到收藏夹</button>
          </div>
        </div>
      </div>
      ${
        getFavoriteCount() > 0
          ? `<button class="btn-danger-ghost pressable" type="button" id="clear-favs-btn">清空全部收藏</button>`
          : ''
      }
    </div>

    ${
      !isStandalone
        ? `<div class="context-banner">
            <strong>📱 固定到 iPhone 桌面：</strong>在 Safari 底部点击「分享 ⬆」→ 选择「添加到主屏幕」，即可获得全屏原生沉浸式图标与离线秒开体验。
          </div>`
        : ''
    }

    <!-- Optional Remote GitHub Actions Trigger -->
    <div class="card" style="padding:13px 14px; display:flex; flex-direction:column; gap:10px;">
      <div>
        <div class="card-title" style="font-size:14px;">可选：远程一键触发 GitHub Actions 全量重抓</div>
        <div class="card-sub">平时定时自动跑已完全够用；如需盘中/深夜立刻重抓全部财报与最新交易所公告，可在本机保存一次仅含 Actions 权限的 Fine-grained Token（仅存于你手机本地）。</div>
      </div>

      ${
        hasToken
          ? `<button class="btn-secondary pressable" type="button" id="dispatch-actions-btn">🚀 立即触发 GitHub Actions 更新</button>
             <button class="btn-danger-ghost pressable" type="button" id="clear-token-btn">清除本机保存的 Token</button>`
          : `<input id="gh-pat-input" class="search-input" style="padding-left:12px;" type="password" placeholder="粘贴 github_pat_... (Actions: Read &amp; Write)" />
             <button class="btn-secondary pressable" type="button" id="save-token-btn">保存到本机</button>`
      }
    </div>
  `;

  state.favClearArmed = false;

  bindDisclosure('fav-import-toggle-btn', 'fav-import-body');

  document.getElementById('fav-export-btn')?.addEventListener('click', async (e) => {
    const btn = e.currentTarget;
    const cnt = getFavoriteCount();
    if (cnt === 0) {
      triggerShake(btn);
      showToast('收藏夹暂无标的，点亮任意股票右侧 ☆ 即可加入');
      return;
    }
    const payload = JSON.stringify(state.favorites);
    try {
      await navigator.clipboard.writeText(payload);
      btn.classList.add('btn-copied');
      btn.textContent = `✓ 已复制 ${cnt} 只备份`;
      setTimeout(() => {
        btn.classList.remove('btn-copied');
        btn.textContent = '复制收藏备份';
      }, 1800);
      showToast(`已复制 ${cnt} 只收藏备份（含基准价与时间）`);
    } catch {
      const impBody = document.getElementById('fav-import-body');
      const impBtn = document.getElementById('fav-import-toggle-btn');
      const inp = document.getElementById('fav-import-input');
      if (impBody && inp) {
        impBody.setAttribute('data-open', 'true');
        impBtn?.setAttribute('aria-expanded', 'true');
        inp.value = payload;
        inp.select();
      }
      showToast('已展开备份文本，长按即可全选复制');
    }
  });

  document.getElementById('fav-import-apply-btn')?.addEventListener('click', () => {
    const inp = document.getElementById('fav-import-input');
    const raw = (inp?.value || '').trim();
    if (!raw) {
      triggerShake(inp);
      inp?.focus();
      showToast('请先粘贴备份或输入 6 位股票代码');
      return;
    }
    const backupAll = { ...state.favorites };
    let added = 0;
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        for (const [code, rec] of Object.entries(parsed)) {
          if (state.stockMap.has(code) && !state.favorites[code]) {
            state.favorites[code] = rec;
            added++;
          }
        }
      }
    } catch {
      // Fallback: extract 6-digit A-share codes directly
      const codes = raw.match(/\b\d{6}\b/g) || [];
      const nowCst = new Date(Date.now() + 8 * 3600000);
      const addedAt = `${String(nowCst.getUTCMonth() + 1).padStart(2, '0')}-${String(nowCst.getUTCDate()).padStart(2, '0')}`;
      for (const code of codes) {
        const s = state.stockMap.get(code);
        if (s && !state.favorites[code]) {
          state.favorites[code] = {
            addedAt,
            order: Date.now() + added,
            basePrice: s.price ?? null,
            basePb: s.pb ?? null,
            baseScore: s.audit?.score ?? s.audit_score ?? null,
            baseStage: s.buyback?.stage ?? 0,
            baseRedCount: s.audit?.red_count ?? s.audit_red_count ?? 0,
          };
          added++;
        }
      }
    }
    if (added === 0) {
      triggerShake(inp);
      showToast('未识别到新的有效国央企代码');
      return;
    }
    saveFavoritesStore(state.favorites);
    renderAll();
    renderSettingsSheet();
    showToast(`已成功导入 ${added} 只重点跟踪标的`, '撤销', () => {
      state.favorites = backupAll;
      saveFavoritesStore(state.favorites);
      renderAll();
      renderSettingsSheet();
    });
  });

  document.getElementById('clear-favs-btn')?.addEventListener('click', (e) => {
    const btn = e.currentTarget;
    if (!state.favClearArmed) {
      state.favClearArmed = true;
      btn.textContent = '再按一次确认清空全部收藏';
      setTimeout(() => {
        if (state.favClearArmed) {
          state.favClearArmed = false;
          btn.textContent = '清空全部收藏';
        }
      }, 3500);
      return;
    }
    const backupAll = { ...state.favorites };
    state.favorites = {};
    state.onlyFavorites = false;
    saveFavoritesStore(state.favorites);
    renderAll();
    renderSettingsSheet();
    showToast('已清空收藏夹', '撤销', () => {
      state.favorites = backupAll;
      saveFavoritesStore(state.favorites);
      renderAll();
      renderSettingsSheet();
    });
  });

  document.getElementById('manual-sync-now-btn')?.addEventListener('click', async () => {
    settingsSheetCtrl.close();
    try {
      const msg = await loadDashboard(true);
      showToast(msg);
    } catch {
      showToast('同步失败，已保留当前数据');
    }
  });

  document.getElementById('save-token-btn')?.addEventListener('click', () => {
    const inp = document.getElementById('gh-pat-input');
    const val = (inp?.value || '').trim();
    if (!val) {
      triggerShake(inp);
      inp?.focus();
      showToast('请先粘贴 GitHub Token');
      return;
    }
    localStorage.setItem(STORAGE_KEYS.ghToken, val);
    showToast('Token 已保存在本机');
    renderSettingsSheet();
  });

  document.getElementById('dispatch-actions-btn')?.addEventListener('click', async () => {
    const token = localStorage.getItem(STORAGE_KEYS.ghToken);
    if (!token) return;
    const btn = document.getElementById('dispatch-actions-btn');
    if (btn) {
      btn.disabled = true;
      btn.textContent = '正在请求 GitHub Actions…';
    }
    try {
      const res = await fetch(
        `https://api.github.com/repos/${state.data.meta.repo}/actions/workflows/update-and-deploy.yml/dispatches`,
        {
          method: 'POST',
          headers: {
            Accept: 'application/vnd.github+json',
            Authorization: `Bearer ${token}`,
            'Content-Type': 'application/json',
          },
          body: JSON.stringify({ ref: 'main' }),
        }
      );
      if (res.status === 204) {
        showToast('已触发云端全量抓取，约 1–2 分钟后下拉即可看到最新快照');
        settingsSheetCtrl.close();
      } else {
        showToast(`触发失败 (HTTP ${res.status})，请检查 Token 权限`);
        if (btn) {
          btn.disabled = false;
          btn.textContent = '🚀 立即触发 GitHub Actions 更新';
          triggerShake(btn);
        }
      }
    } catch {
      showToast('网络请求失败，请稍后重试');
      if (btn) {
        btn.disabled = false;
        btn.textContent = '🚀 立即触发 GitHub Actions 更新';
        triggerShake(btn);
      }
    }
  });

  // Safe double-tap confirmation to avoid accidental deletion ("会丢东西的难误碰")
  document.getElementById('clear-token-btn')?.addEventListener('click', (e) => {
    const btn = e.currentTarget;
    if (!state.tokenClearArmed) {
      state.tokenClearArmed = true;
      btn.textContent = '再按一次确认清除本机 Token';
      setTimeout(() => {
        if (state.tokenClearArmed) {
          state.tokenClearArmed = false;
          btn.textContent = '清除本机保存的 Token';
        }
      }, 3500);
      return;
    }
    const oldToken = localStorage.getItem(STORAGE_KEYS.ghToken);
    localStorage.removeItem(STORAGE_KEYS.ghToken);
    renderSettingsSheet();
    showToast('已清除本机 Token', '撤销', () => {
      if (oldToken) {
        localStorage.setItem(STORAGE_KEYS.ghToken, oldToken);
        renderSettingsSheet();
      }
    });
  });
}

// --- Smooth Disclosure Helper ---
function bindDisclosure(btnId, bodyId) {
  const btn = document.getElementById(btnId);
  const body = document.getElementById(bodyId);
  if (!btn || !body) return;
  btn.onclick = () => {
    const open = body.getAttribute('data-open') === 'true';
    body.setAttribute('data-open', open ? 'false' : 'true');
    btn.setAttribute('aria-expanded', open ? 'false' : 'true');
  };
}

// --- Directional Tab Navigation + Per-Tab Scroll Memory (iOS UITabBarController craft) ---
function switchTab(target, { resetScroll = false } = {}) {
  const scroller = document.getElementById('main-scroll');
  if (state.activeTab === target) {
    scroller?.scrollTo({ top: 0, behavior: prefersReducedMotion() ? 'auto' : 'smooth' });
    return;
  }

  const prevTab = state.activeTab;
  if (scroller) {
    state.tabScrollTop[prevTab] = scroller.scrollTop;
  }
  const prevIdx = TAB_ORDER[prevTab] ?? 0;
  const nextIdx = TAB_ORDER[target] ?? 0;
  const movingRight = nextIdx >= prevIdx;

  state.activeTab = target;
  document.querySelectorAll('.tab-view').forEach((sec) => {
    const match = sec.dataset.tab === target;
    sec.hidden = !match;
    sec.classList.remove('active', 'enter-right', 'enter-left', 'enter-fade');
    if (match) {
      sec.classList.add('active');
      if (!prefersReducedMotion()) {
        void sec.offsetWidth;
        sec.classList.add(movingRight ? 'enter-right' : 'enter-left');
      }
    }
  });
  document.querySelectorAll('.tab-btn').forEach((btn) => {
    const match = btn.dataset.target === target;
    btn.classList.toggle('active', match);
    btn.setAttribute('aria-selected', match ? 'true' : 'false');
  });

  const titleEl = document.getElementById('nav-title');
  if (titleEl) {
    titleEl.textContent = TAB_TITLES[target] || '稳市雷达';
    if (!prefersReducedMotion()) {
      titleEl.classList.remove('title-glide-right', 'title-glide-left');
      void titleEl.offsetWidth;
      titleEl.classList.add(movingRight ? 'title-glide-right' : 'title-glide-left');
    }
  }

  if (scroller) {
    scroller.scrollTop = resetScroll ? 0 : (state.tabScrollTop[target] || 0);
  }

  if (target === 'pools') {
    requestAnimationFrame(() =>
      syncSegmentThumb(document.getElementById('pool-own-group'), document.getElementById('pool-own-thumb'), '.qf-btn.active')
    );
  } else if (target === 'tracker') {
    requestAnimationFrame(() => {
      syncSegmentThumb(document.getElementById('tracker-segment'), document.getElementById('tracker-thumb'));
      syncSegmentThumb(document.getElementById('tracker-own-group'), document.getElementById('tracker-own-thumb'), '.qf-btn.active');
    });
  }
}

// --- Event Wiring ---
function wireEvents() {
  // Bottom Tabs
  document.querySelectorAll('.tab-btn').forEach((btn) => {
    btn.addEventListener('click', () => switchTab(btn.dataset.target));
  });

  // Top Freshness Pill = 1-tap instant refresh (Desktop + Mobile convenient!)
  document.getElementById('freshness-pill')?.addEventListener('click', async () => {
    try {
      const msg = await loadDashboard(true);
      showToast(msg, null, null, 2000);
    } catch {
      showToast('刷新失败，请检查网络');
    }
  });

  // Settings Button (gear gently rotates while sheet is open)
  document.getElementById('settings-btn')?.addEventListener('click', (e) => {
    e.currentTarget.classList.add('is-open');
    renderSettingsSheet();
    settingsSheetCtrl.open();
  });

  // Global delegation for star toggles, opening stock detail sheets, smart filters, sorting, funnel & pagination
  const mainScroll = document.getElementById('main-scroll');
  mainScroll?.addEventListener('click', (e) => {
    const starBtn = e.target.closest('[data-toggle-star]');
    if (starBtn) {
      e.stopPropagation();
      toggleFavorite(starBtn.dataset.toggleStar);
      return;
    }
    if (e.target.closest('#btn-cycle-fav-sort')) {
      const idx = FAV_SORT_MODES.findIndex((m) => m.id === state.favSort);
      state.favSort = FAV_SORT_MODES[(idx + 1) % FAV_SORT_MODES.length].id;
      renderTriage();
      return;
    }
    const triageFilterBtn = e.target.closest('[data-triage-filter]');
    if (triageFilterBtn) {
      state.triageFilter = triageFilterBtn.dataset.triageFilter;
      state.triageExpanded = false;
      renderTriage();
      return;
    }
    if (e.target.closest('#btn-cycle-triage-sort')) {
      const idx = TRIAGE_SORT_MODES.findIndex((m) => m.id === state.triageSort);
      state.triageSort = TRIAGE_SORT_MODES[(idx + 1) % TRIAGE_SORT_MODES.length].id;
      renderTriage();
      return;
    }
    if (e.target.closest('#btn-toggle-triage-more')) {
      state.triageExpanded = !state.triageExpanded;
      renderTriage();
      return;
    }
    const alertFilterBtn = e.target.closest('[data-alert-filter]');
    if (alertFilterBtn) {
      state.alertFilter = alertFilterBtn.dataset.alertFilter;
      renderTriage();
      return;
    }
    const stockBtn = e.target.closest('[data-open-stock]');
    if (stockBtn) {
      openStockDetail(stockBtn.dataset.openStock);
      return;
    }
    const jumpBtn = e.target.closest('[data-jump-filter]');
    if (jumpBtn) {
      const mode = jumpBtn.dataset.jumpFilter;
      state.searchQuery = '';
      state.activeSixNet = null;
      state.activePool = 'all_main';
      state.onlyHighDiv = false;
      state.onlyPosSpread = false;
      state.onlyRealBuy = false;
      state.onlyPlatform = false;
      const sIn = document.getElementById('pool-search');
      const sClr = document.getElementById('pool-search-clear');
      if (sIn) sIn.value = '';
      if (sClr) sClr.hidden = true;
      if (mode === 'gem') {
        state.ownFilter = 'all';
        state.onlyBelowNav = true;
        state.onlyFavorites = false;
        state.qualityFilter = 'score80';
      } else if (mode === 'nav') {
        state.ownFilter = 'all';
        state.onlyBelowNav = true;
        state.onlyFavorites = false;
        state.qualityFilter = 'all';
      } else if (mode === 'fav') {
        state.ownFilter = 'all';
        state.onlyBelowNav = false;
        state.onlyFavorites = true;
        state.qualityFilter = 'all';
      } else {
        state.ownFilter = mode;
        state.onlyBelowNav = false;
        state.onlyFavorites = false;
        state.qualityFilter = 'all';
      }
      state.poolLimit = 60;
      state.fwLimit = 40;
      state.trackerLimit = 50;
      renderPools();
      renderTracker();
      switchTab('pools', { resetScroll: true });
      return;
    }
    const ownBtn = e.target.closest('[data-own-filter]');
    if (ownBtn) {
      state.ownFilter = ownBtn.dataset.ownFilter;
      state.poolLimit = 60;
      state.fwLimit = 40;
      state.trackerLimit = 50;
      renderPools();
      renderTracker();
      return;
    }
    if (e.target.closest('[data-nav-toggle]')) {
      state.onlyBelowNav = !state.onlyBelowNav;
      state.poolLimit = 60;
      state.fwLimit = 40;
      state.trackerLimit = 50;
      renderPools();
      renderTracker();
      return;
    }
    if (e.target.closest('[data-fav-toggle]')) {
      state.onlyFavorites = !state.onlyFavorites;
      state.poolLimit = 60;
      state.fwLimit = 40;
      state.trackerLimit = 50;
      renderPools();
      renderTracker();
      return;
    }
    const poolChip = e.target.closest('[data-pool-chip]');
    if (poolChip) {
      const key = poolChip.dataset.poolChip;
      if (key === 'score80' || key === 'no_red') {
        state.qualityFilter = state.qualityFilter === key ? 'all' : key;
      } else if (key === 'high_div') {
        state.onlyHighDiv = !state.onlyHighDiv;
      } else if (key === 'pos_spread') {
        state.onlyPosSpread = !state.onlyPosSpread;
      } else if (key === 'real_buy') {
        state.onlyRealBuy = !state.onlyRealBuy;
      } else if (key === 'platform') {
        state.onlyPlatform = !state.onlyPlatform;
      }
      state.poolLimit = 60;
      state.fwLimit = 40;
      state.trackerLimit = 50;
      renderPools();
      renderTracker();
      return;
    }
    const poolSortBtn = e.target.closest('[data-pool-sort]');
    if (poolSortBtn) {
      state.poolSort = poolSortBtn.dataset.poolSort;
      state.poolLimit = 60;
      document.getElementById('pool-sort-body')?.setAttribute('data-open', 'false');
      document.getElementById('pool-sort-toggle')?.setAttribute('aria-expanded', 'false');
      renderPools();
      return;
    }
    const fwSubBtn = e.target.closest('[data-fw-sub]');
    if (fwSubBtn) {
      state.fwSubFilter = fwSubBtn.dataset.fwSub;
      state.fwLimit = 40;
      renderPools();
      return;
    }
    const trackerChip = e.target.closest('[data-tracker-chip]');
    if (trackerChip) {
      const key = trackerChip.dataset.trackerChip;
      if (key === 'cancel') {
        state.onlyCancel = !state.onlyCancel;
      } else if (key === 'cushion') {
        state.onlyCushion = !state.onlyCushion;
      } else if (key === 'support') {
        state.onlyStrongSup = !state.onlyStrongSup;
      } else if (key === 'score80' || key === 'no_red') {
        state.qualityFilter = state.qualityFilter === key ? 'all' : key;
      }
      state.trackerLimit = 50;
      state.poolLimit = 60;
      renderTracker();
      renderPools();
      return;
    }
    const funnelBtn = e.target.closest('[data-funnel-stage]');
    if (funnelBtn) {
      const stg = parseInt(funnelBtn.dataset.funnelStage, 10);
      state.trackerStage = state.trackerStage === stg ? null : stg;
      state.trackerLimit = 50;
      renderTracker();
      return;
    }
    const trackerSortBtn = e.target.closest('[data-tracker-sort]');
    if (trackerSortBtn) {
      state.trackerSort = trackerSortBtn.dataset.trackerSort;
      state.trackerLimit = 50;
      document.getElementById('tracker-sort-body')?.setAttribute('data-open', 'false');
      document.getElementById('tracker-sort-toggle')?.setAttribute('aria-expanded', 'false');
      renderTracker();
      return;
    }
    const rmPill = e.target.closest('[data-remove-filter]');
    if (rmPill) {
      const key = rmPill.dataset.removeFilter;
      if (key === 'own') state.ownFilter = 'all';
      else if (key === 'nav') state.onlyBelowNav = false;
      else if (key === 'fav') state.onlyFavorites = false;
      else if (key === 'quality') state.qualityFilter = 'all';
      else if (key === 'high_div') state.onlyHighDiv = false;
      else if (key === 'pos_spread') state.onlyPosSpread = false;
      else if (key === 'real_buy') state.onlyRealBuy = false;
      else if (key === 'platform') state.onlyPlatform = false;
      else if (key === 'sixnet') state.activeSixNet = null;
      else if (key === 'search') {
        state.searchQuery = '';
        const sIn = document.getElementById('pool-search');
        const sClr = document.getElementById('pool-search-clear');
        if (sIn) sIn.value = '';
        if (sClr) sClr.hidden = true;
      } else if (key === 'stage') state.trackerStage = null;
      else if (key === 'cancel') state.onlyCancel = false;
      else if (key === 'cushion') state.onlyCushion = false;
      else if (key === 'support') state.onlyStrongSup = false;
      state.poolLimit = 60;
      state.fwLimit = 40;
      state.trackerLimit = 50;
      renderPools();
      renderTracker();
      return;
    }
    const resetBtn = e.target.closest('[data-reset-filters]');
    if (resetBtn) {
      const scope = resetBtn.dataset.resetFilters;
      const snap = captureFilterSnapshot();
      state.ownFilter = 'all';
      state.onlyBelowNav = false;
      state.onlyFavorites = false;
      state.qualityFilter = 'all';
      if (scope === 'pools') {
        state.onlyHighDiv = false;
        state.onlyPosSpread = false;
        state.onlyRealBuy = false;
        state.onlyPlatform = false;
        state.activeSixNet = null;
        state.searchQuery = '';
        const sIn = document.getElementById('pool-search');
        const sClr = document.getElementById('pool-search-clear');
        if (sIn) sIn.value = '';
        if (sClr) sClr.hidden = true;
      } else if (scope === 'tracker') {
        state.trackerStage = null;
        state.onlyCancel = false;
        state.onlyCushion = false;
        state.onlyStrongSup = false;
        state.trackerFilter = 'all';
        const segEl = document.getElementById('tracker-segment');
        segEl?.querySelectorAll('.segment-btn').forEach((b) => b.classList.toggle('active', b.dataset.filter === 'all'));
      }
      state.poolLimit = 60;
      state.fwLimit = 40;
      state.trackerLimit = 50;
      renderPools();
      renderTracker();
      showToast('已重置筛选条件', '撤销', () => restoreFilterSnapshot(snap));
      return;
    }
    const quickVerifyBtn = e.target.closest('[data-quick-verify]');
    if (quickVerifyBtn) {
      const stock = state.stockMap.get(quickVerifyBtn.dataset.quickVerify);
      if (stock) {
        selectVerifierStock(stock, true, { autoFill: true, clearPaste: true });
        const vSug = document.getElementById('verifier-suggest');
        if (vSug) vSug.hidden = true;
      }
      return;
    }
    if (e.target.closest('#btn-load-more-pool')) {
      state.poolLimit += 80;
      renderPools();
      return;
    }
    if (e.target.closest('#btn-load-more-fw')) {
      state.fwLimit += 60;
      renderPools();
      return;
    }
    if (e.target.closest('#btn-load-more-tracker')) {
      state.trackerLimit += 60;
      renderTracker();
      return;
    }
    const poolBtn = e.target.closest('[data-pool]');
    if (poolBtn) {
      state.activePool = poolBtn.dataset.pool;
      state.activeSixNet = null;
      state.onlyFavorites = false;
      state.searchQuery = '';
      const sIn = document.getElementById('pool-search');
      const sClr = document.getElementById('pool-search-clear');
      if (sIn) sIn.value = '';
      if (sClr) sClr.hidden = true;
      state.poolLimit = 60;
      renderPools();
      renderTracker();
      return;
    }
    const netBtn = e.target.closest('[data-sixnet]');
    if (netBtn) {
      const id = netBtn.dataset.sixnet;
      // Toggle off when tapped again ("按下去有回应，再按能收回")
      state.activeSixNet = state.activeSixNet === id ? null : id;
      state.onlyFavorites = false;
      state.poolLimit = 60;
      renderPools();
    }
  });
  mainScroll?.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    if (e.target.closest('button')) return;
    const stockBtn = e.target.closest('[data-open-stock]');
    if (stockBtn) {
      e.preventDefault();
      openStockDetail(stockBtn.dataset.openStock);
    }
  });

  // Pool Search
  const searchIn = document.getElementById('pool-search');
  const searchClr = document.getElementById('pool-search-clear');
  searchIn?.addEventListener('input', () => {
    state.searchQuery = searchIn.value;
    state.poolLimit = 60;
    if (searchClr) searchClr.hidden = !state.searchQuery;
    renderPools();
  });
  searchClr?.addEventListener('click', () => {
    searchIn.value = '';
    state.searchQuery = '';
    state.poolLimit = 60;
    searchClr.hidden = true;
    renderPools();
  });

  // Firewall & Direct Sort Drawers
  bindDisclosure('firewall-toggle', 'firewall-body');
  bindDisclosure('pool-sort-toggle', 'pool-sort-body');
  bindDisclosure('tracker-sort-toggle', 'tracker-sort-body');

  // Tracker Segmented Control
  const seg = document.getElementById('tracker-segment');
  seg?.addEventListener('click', (e) => {
    const btn = e.target.closest('.segment-btn');
    if (!btn) return;
    seg.querySelectorAll('.segment-btn').forEach((b) => b.classList.toggle('active', b === btn));
    state.trackerFilter = btn.dataset.filter;
    state.trackerStage = null;
    state.trackerLimit = 50;
    syncSegmentThumb(seg, document.getElementById('tracker-thumb'));
    renderTracker();
  });
  window.addEventListener('resize', () => {
    if (state.activeTab === 'pools') {
      syncSegmentThumb(document.getElementById('pool-own-group'), document.getElementById('pool-own-thumb'), '.qf-btn.active');
    } else if (state.activeTab === 'tracker') {
      syncSegmentThumb(seg, document.getElementById('tracker-thumb'));
      syncSegmentThumb(document.getElementById('tracker-own-group'), document.getElementById('tracker-own-thumb'), '.qf-btn.active');
    }
  });

  // 3-Second Verifier Wiring
  const vStockIn = document.getElementById('verifier-stock-input');
  const vStockClr = document.getElementById('verifier-stock-clear');
  const vSuggest = document.getElementById('verifier-suggest');
  vStockIn?.addEventListener('input', () => {
    const q = vStockIn.value.trim();
    if (vStockClr) vStockClr.hidden = !vStockIn.value;
    if (!q || !state.data) {
      vSuggest.hidden = true;
      return;
    }
    const hits = state.data.stocks
      .filter((s) => matchesSmartSearch(s, q))
      .slice(0, 8);
    if (!hits.length) {
      vSuggest.hidden = true;
      return;
    }
    vSuggest.hidden = false;
    vSuggest.innerHTML = hits
      .map(
        (s) => `
      <button class="suggest-item" type="button" data-pick-code="${esc(s.code)}">
        <span style="display:inline-flex; align-items:center; flex-wrap:wrap; gap:5px;"><strong>${esc(s.name)}</strong> <span class="stock-code num">${esc(s.code)}</span> ${renderOwnNavTags(s)} ${renderScoreBadge(s)}</span>
        <span class="badge ${badgeClass(s.verdict.level)}">PB ${fmtNum(s.pb, 2, 'x')}</span>
      </button>
    `
      )
      .join('');
  });

  vStockClr?.addEventListener('click', () => {
    if (vStockIn) {
      vStockIn.value = '';
      vStockIn.focus();
    }
    vStockClr.hidden = true;
    if (vSuggest) vSuggest.hidden = true;
  });

  vSuggest?.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-pick-code]');
    if (!btn) return;
    const stock = state.stockMap.get(btn.dataset.pickCode);
    if (stock) selectVerifierStock(stock, true, { autoFill: true });
    vSuggest.hidden = true;
  });

  document.addEventListener('click', (e) => {
    if (vSuggest && !vSuggest.hidden && !e.target.closest('#verifier-stock-input') && !e.target.closest('#verifier-suggest')) {
      vSuggest.hidden = true;
    }
  });

  const vPaste = document.getElementById('verifier-paste');
  const vTags = document.getElementById('verifier-extracted-tags');
  function handlePasteParse() {
    const parsed = parseAnnouncementText(vPaste.value);
    if (!parsed) {
      if (vTags) vTags.hidden = true;
      renderVerifier();
      return;
    }
    if (parsed.codeHint && state.stockMap.has(parsed.codeHint)) {
      selectVerifierStock(state.stockMap.get(parsed.codeHint), false);
    }
    if (parsed.minYi != null) document.getElementById('v-min-amt').value = parsed.minYi;
    document.getElementById('v-purpose').value = parsed.purpose;
    document.getElementById('v-stage').value = String(parsed.stage);
    document.getElementById('v-dilution').value = String(parsed.dilutionPct);

    if (vTags && parsed.tags.length) {
      vTags.hidden = false;
      vTags.innerHTML = parsed.tags
        .map((t) => `<span class="badge ${badgeClass(t.tone)}">${esc(t.text)}</span>`)
        .join('');
    }
    renderVerifier();
  }
  vPaste?.addEventListener('input', handlePasteParse);

  ['v-min-amt', 'v-purpose', 'v-stage', 'v-dilution'].forEach((id) => {
    document.getElementById(id)?.addEventListener('input', renderVerifier);
    document.getElementById(id)?.addEventListener('change', renderVerifier);
  });

  document.querySelectorAll('[data-demo]').forEach((btn) => {
    btn.addEventListener('click', () => {
      if (btn.dataset.demo === 'good') {
        const s = state.stockMap.get('600970') || state.data?.stocks[0];
        if (s) selectVerifierStock(s, false);
        vPaste.value =
          '关于签署股票回购专项借款合同及以集中竞价方式回购股份方案的公告：公司拟以不低于3.5亿元且不超过7亿元的自有资金及专项借款合同资金回购A股股份，所回购股份将全部注销并减少注册资本。';
      } else {
        const s = state.stockMap.get('600028') || state.data?.stocks[0];
        if (s) selectVerifierStock(s, false);
        vPaste.value =
          '关于取得金融机构贷款承诺函及拟回购股份用于员工持股计划暨向特定对象发行股票预案的公告：拟回购不低于5000万元且不超过5亿元，回购股份全部用于员工持股计划及股权激励。';
      }
      handlePasteParse();
    });
  });

  document.getElementById('verifier-clear-btn')?.addEventListener('click', () => {
    const prevText = vPaste.value;
    if (!prevText) return;
    vPaste.value = '';
    if (vTags) vTags.hidden = true;
    renderVerifier();
    showToast('已清空公告原文', '撤销', () => {
      vPaste.value = prevText;
      handlePasteParse();
    });
  });

  // Backdrop click dismisses whichever sheet is open (interruptible!)
  document.getElementById('sheet-backdrop')?.addEventListener('click', () => {
    stockSheetCtrl?.close();
    settingsSheetCtrl?.close();
  });

  // Global Escape key dismissal for Desktop & iPad keyboard users ("按下去有回应，再按能收回")
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    if (stockSheetCtrl?.isOpen()) {
      stockSheetCtrl.close();
      return;
    }
    if (settingsSheetCtrl?.isOpen()) {
      settingsSheetCtrl.close();
      return;
    }
    const vSug = document.getElementById('verifier-suggest');
    if (vSug && !vSug.hidden) {
      vSug.hidden = true;
    }
  });
}

// --- Bootstrap ---
function init() {
  initTheme();

  const backdropEl = document.getElementById('sheet-backdrop');
  const appShellEl = document.getElementById('app-shell');

  stockSheetCtrl = createSheetController({
    sheetEl: document.getElementById('stock-sheet'),
    handleEl: document.getElementById('sheet-handle-zone'),
    extraDragEl: document.getElementById('stock-sheet-head'),
    bodyEl: document.getElementById('stock-sheet-body'),
    backdropEl,
    appShellEl,
    onClose: () => {
      state.openStockCode = null;
    },
  });

  settingsSheetCtrl = createSheetController({
    sheetEl: document.getElementById('settings-sheet'),
    handleEl: document.getElementById('settings-handle-zone'),
    bodyEl: document.getElementById('settings-sheet-body'),
    backdropEl,
    appShellEl,
    onClose: () => {
      document.getElementById('settings-btn')?.classList.remove('is-open');
    },
  });

  bindPullToRefresh({
    scrollEl: document.getElementById('main-scroll'),
    indicatorEl: document.getElementById('ptr-indicator'),
    ringEl: document.getElementById('ptr-ring-fg'),
    labelEl: document.getElementById('ptr-label'),
    onRefresh: () => loadDashboard(true),
  });

  wireEvents();

  if ('serviceWorker' in navigator) {
    const isLocal = location.hostname === 'localhost' || location.hostname === '127.0.0.1';
    if (isLocal) {
      navigator.serviceWorker.getRegistrations().then((regs) => regs.forEach((r) => r.unregister())).catch(() => {});
    } else {
      const hadController = Boolean(navigator.serviceWorker.controller);
      let swReloaded = false;
      navigator.serviceWorker.addEventListener('controllerchange', () => {
        if (hadController && !swReloaded) {
          swReloaded = true;
          location.reload();
        }
      });
      navigator.serviceWorker
        .register('./sw.js', { updateViaCache: 'none' })
        .then((reg) => {
          reg.update().catch(() => {});
          document.addEventListener('visibilitychange', () => {
            if (document.visibilityState === 'visible') reg.update().catch(() => {});
          });
        })
        .catch(() => {});
    }
  }

  loadDashboard(false).catch(() => {});
}

document.addEventListener('DOMContentLoaded', init);
