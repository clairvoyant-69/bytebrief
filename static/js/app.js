'use strict';
const API = {
  news: '/api/news',
  metrics: '/api/metrics',
  summary: '/api/scrape-summary',
  health: '/health',
  thumbs: '/api/thumbnails/batch',
};

const CATEGORIES = [
  { id: 'all', name: 'All Stories', desc: 'Every cached story across all topics.' },
  { id: 'AI & ML', name: 'AI & ML', desc: 'Models, agents, and applied machine learning.' },
  { id: 'Dev & Engineering', name: 'Dev & Engineering', desc: 'Languages, tooling, and engineering practice.' },
  { id: 'Show & Ask HN', name: 'Show & Ask HN', desc: 'Community launches and questions.' },
  { id: 'Security & Infra', name: 'Security & Infra', desc: 'Vulnerabilities, privacy, and infrastructure.' },
  { id: 'Science & Hardware', name: 'Science & Hardware', desc: 'Physics, chips, robotics and space.' },
  { id: 'Tech Culture', name: 'Tech Culture', desc: 'Everything else shaping the tech world.' },
];

const POLL_SECONDS = 90;

const state = {
  view: 'home',
  category: 'all',
  stories: [], storyIndex: new Map(), savedIndex: new Map(),
  metrics: {},
  lastUpdated: null, lastError: null,
  refreshing: false,
  autoRefresh: true,
  countdown: POLL_SECONDS,
  countdownTimer: null,
  pollInFlight: false,
  search: '',
  sort: 'velocity',
  booted: false,
  currentReaderId: null,
  apiMode: 'auto',
  velTiers: new Map(),
};

function hash32(str) {
  let h = 2166136261;
  for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 16777619); }
  return h >>> 0;
}
function mulberry32(a) {
  return function () {
    a |= 0; a = a + 0x6D2B79F5 | 0;
    let t = Math.imul(a ^ a >>> 15, 1 | a);
    t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t;
    return ((t ^ t >>> 14) >>> 0) / 4294967296;
  };
}
function arcPath(cx, cy, r, a0, a1) {
  const x0 = cx + r * Math.cos(a0), y0 = cy + r * Math.sin(a0);
  const x1 = cx + r * Math.cos(a1), y1 = cy + r * Math.sin(a1);
  const large = (a1 - a0) > Math.PI ? 1 : 0;
  return `M ${x0.toFixed(1)} ${y0.toFixed(1)} A ${r.toFixed(1)} ${r.toFixed(1)} 0 ${large} 1 ${x1.toFixed(1)} ${y1.toFixed(1)}`;
}
function artSVG(seedStr, w = 760, h = 300) {
  const rng = mulberry32(hash32(seedStr));
  let s = '';
  const cx = w * (0.30 + rng() * 0.4), cy = h * (0.38 + rng() * 0.26);
  for (let i = 0; i < 9; i++) {
    const rad = h * 0.16 + (i / 9) * h * 0.9 * (0.75 + rng() * 0.45);
    const dash = rng() > 0.72 ? ` stroke-dasharray="${(2 + rng() * 6).toFixed(1)} ${(4 + rng() * 10).toFixed(1)}"` : '';
    s += `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${rad.toFixed(1)}" fill="none" stroke="currentColor" stroke-opacity="${(0.06 + rng() * 0.10).toFixed(2)}" stroke-width="1"${dash}/>`;
  }
  const s0 = rng() * Math.PI * 2, sr = h * (0.34 + rng() * 0.5);
  s += `<path d="${arcPath(cx, cy, sr, s0, s0 + 0.9 + rng() * 1.5)}" fill="none" stroke="var(--signal)" stroke-width="1.75"/>`;
  const k0 = rng() * Math.PI * 2, kr = h * (0.5 + rng() * 0.55);
  s += `<path d="${arcPath(cx, cy, kr, k0, k0 + 0.5 + rng() * 1.1)}" fill="none" stroke="var(--klein)" stroke-opacity="0.75" stroke-width="1.25"/>`;
  for (let x = 18; x < w - 18; x += 18) {
    s += `<path d="M${x} ${h - 6} v${rng() > 0.87 ? -10 : -5}" stroke="currentColor" stroke-opacity="0.28" stroke-width="1"/>`;
  }
  for (let i = 0; i < 13; i++) {
    s += `<circle cx="${(rng() * w).toFixed(1)}" cy="${(rng() * h).toFixed(1)}" r="1.3" fill="currentColor" fill-opacity="0.38"/>`;
  }
  return `<svg viewBox="0 0 ${w} ${h}" class="w-full h-full text-ink" preserveAspectRatio="xMidYMid slice" aria-hidden="true">${s}</svg>`;
}

function thumbSVG(seedStr, w = 96, h = 64) {
  const rng = mulberry32(hash32('thumb:' + (seedStr || '')));
  const unit = Math.min(w, h);
  const cx = w * (0.34 + rng() * 0.32), cy = h * (0.36 + rng() * 0.30);
  let s = '';
  const step = Math.max(5, Math.round(w / 15));
  for (let x = step; x < w; x += step) {
    const top = h * (0.55 + rng() * 0.30);
    s += `<line x1="${x}" y1="${h}" x2="${x}" y2="${top.toFixed(1)}" stroke="currentColor" stroke-opacity="0.22" stroke-width="1"/>`;
  }
  s += `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${(unit * 0.3).toFixed(1)}" fill="currentColor" fill-opacity="0.055"/>`;
  for (let i = 0; i < 3; i++) {
    const rad = unit * (0.16 + i * 0.17) * (0.85 + rng() * 0.3);
    s += `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${rad.toFixed(1)}" fill="none" stroke="currentColor" stroke-opacity="${(0.32 - i * 0.07).toFixed(2)}" stroke-width="1"/>`;
  }
  const a0 = rng() * Math.PI * 2;
  s += `<path d="${arcPath(cx, cy, unit * 0.42, a0, a0 + 0.8 + rng() * 1.2)}" fill="none" stroke="var(--signal)" stroke-width="${Math.max(1.6, unit / 38).toFixed(2)}"/>`;
  const k0 = rng() * Math.PI * 2;
  s += `<circle cx="${(cx + Math.cos(k0) * unit * 0.42).toFixed(1)}" cy="${(cy + Math.sin(k0) * unit * 0.42).toFixed(1)}" r="${Math.max(1.8, unit / 26).toFixed(2)}" fill="var(--klein)"/>`;
  s += `<path d="M0 ${h} L${(w * 0.3).toFixed(1)} ${h}" stroke="var(--signal)" stroke-width="${Math.max(1.5, unit / 45).toFixed(2)}"/>`;
  for (let i = 0; i < 4; i++) {
    s += `<circle cx="${(rng() * w).toFixed(1)}" cy="${(rng() * h).toFixed(1)}" r="1" fill="currentColor" fill-opacity="0.3"/>`;
  }
  return `<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="xMidYMid slice" aria-hidden="true">${s}</svg>`;
}

const THUMB_ROUND_MS = 1400;
const THUMB_MAX_ROUNDS = 10;
const thumbCache = new Map();
let thumbTimer = null;
let thumbRounds = 0;

function initThumbnails() {
  const main = document.getElementById('main');
  if (!main) return;
  new MutationObserver(() => scheduleThumbHydration())
    .observe(main, { childList: true, subtree: true });
  scheduleThumbHydration(500);
}
function scheduleThumbHydration(delay = 180) {
  thumbRounds = 0;
  clearTimeout(thumbTimer);
  thumbTimer = setTimeout(() => { hydrateThumbs(); paintThumbs(); }, delay);
}
function paintThumbs() {
  document.querySelectorAll('[data-thumb-id]').forEach(slot => {
    if (slot.dataset.thumbDone) return;
    const info = thumbCache.get(slot.dataset.thumbId);
    if (!info) return;
    slot.dataset.thumbDone = '1';
    if (!info.url) return;  // Tier 4 fallback: keep generated SVG art.
    const img = new Image();
    img.className = 'thumb-img';
    img.loading = 'lazy';
    img.decoding = 'async';
    img.referrerPolicy = 'no-referrer';
    img.alt = '';
    img.onerror = () => img.remove();
    img.onload = () => {
      const hero = slot.closest('.hero-reader');
      if (!hero || !img.naturalWidth) return;
      const ratio = img.naturalWidth / Math.max(img.naturalHeight, 1);
      hero.style.aspectRatio = String(Math.min(Math.max(ratio, 1.2), 3.4));
      const blur = hero.querySelector('.hero-blur');
      if (blur) blur.style.backgroundImage = `url("${info.url.replace(/"/g, '%22')}")`;
    };
    img.src = info.url;
    slot.appendChild(img);
  });
}
async function hydrateThumbs() {
  const ids = [...new Set([...document.querySelectorAll('[data-thumb-id]')]
    .map(el => el.dataset.thumbId))]
    .filter(id => id && !thumbCache.has(id)).slice(0, 12);
  if (!ids.length || thumbRounds > THUMB_MAX_ROUNDS) return;
  const items = ids.map(id => {
    const story = findStory(id);
    return {
      id,
      url: (story && story.url) || `https://news.ycombinator.com/item?id=${id}`,
      category: (story && story.category) || '',
    };
  });
  let payload = null;
  try {
    const res = await fetch(API.thumbs, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items }),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    payload = await res.json();
  } catch {
    return;  // Keep generated SVG cards when offline or thumbnails disabled.
  }
  Object.entries(payload.thumbnails || {}).forEach(([id, info]) => thumbCache.set(id, info));
  paintThumbs();
  if ((payload.pending || []).length) {
    thumbRounds += 1;
    clearTimeout(thumbTimer);
    thumbTimer = setTimeout(hydrateThumbs, THUMB_ROUND_MS);
  }
}

function counterTo(el, to) {
  if (!el) return;
  const from = parseFloat(el.dataset.v || '0') || 0;
  el.dataset.v = to == null ? '' : String(to);
  if (to == null) { el.textContent = '—'; return; }
  if (window.anime) {
    const stateObj = { v: from };
    anime({ targets: stateObj, v: to, round: 1, duration: 650, easing: 'easeOutCubic',
            update: () => { el.textContent = stateObj.v.toLocaleString('en-US'); } });
  } else {
    el.textContent = to.toLocaleString('en-US');
  }
}

function magnetize(root) {
  root.querySelectorAll('.mag').forEach(el => {
    if (el.dataset.mag) return; el.dataset.mag = '1';
    let raf = null, tx = 0, ty = 0, x = 0, y = 0, hover = false;
    const step = () => {
      if (!hover && Math.abs(x) < 0.05 && Math.abs(y) < 0.05) {
        el.style.transform = ''; raf = null; return;
      }
      x += (tx - x) * 0.16; y += (ty - y) * 0.16;
      el.style.transform = `translate(${x.toFixed(2)}px,${y.toFixed(2)}px)`;
      raf = requestAnimationFrame(step);
    };
    const kick = () => { if (!raf) raf = requestAnimationFrame(step); };
    el.addEventListener('pointermove', e => {
      const rect = el.getBoundingClientRect();
      tx = ((e.clientX - rect.left) / rect.width - 0.5) * 6;
      ty = ((e.clientY - rect.top) / rect.height - 0.5) * 6;
      hover = true; kick();
    });
    el.addEventListener('pointerleave', () => { tx = 0; ty = 0; hover = false; kick(); });
  });
}

async function fetchJSON(url) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

let toastTimer = null;
function toast(msg, kind = 'info') {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.style.borderLeftColor = kind === 'success' ? 'var(--status-success, var(--acid))' : kind === 'error' ? 'var(--status-error, var(--signal))' : 'var(--accent-primary, var(--hair-strong))';
  el.classList.remove('hidden');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add('hidden'), 2800);
}

const BOOKMARK_KEY = 'bytebrief-bookmarks';
function loadBookmarks() {
  try { return JSON.parse(localStorage.getItem(BOOKMARK_KEY)) || {}; } catch { return {}; }
}
function saveBookmarks(bm) { localStorage.setItem(BOOKMARK_KEY, JSON.stringify(bm)); }
let bookmarks = loadBookmarks();

function asSavedStory(bookmark) {
  return {
    ...bookmark,
    url: bookmark.url || '',
    domain: bookmark.domain || '',
    category: bookmark.category || 'Tech Culture',
    velocity_score: null,
    time: bookmark.time || null,
    ingestion_method: 'saved-bookmark',
  };
}
function findStory(id) {
  return state.storyIndex.get(id)
    || state.savedIndex.get(id)
    || (bookmarks[id] ? asSavedStory(bookmarks[id]) : null);
}

function toggleBookmark(story) {
  if (bookmarks[story.id]) delete bookmarks[story.id];
  else bookmarks[story.id] = {
    id: story.id, title: story.title, url: story.url, domain: story.domain,
    by: story.by, score: story.score, descendants: story.descendants,
    time: story.time, category: story.category, savedAt: Date.now(),
  };
  saveBookmarks(bookmarks);
  renderAll();
  if (state.currentReaderId === story.id) setReaderBm();
}

const HTML_ESCAPES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
function escapeHTML(str) {
  return str == null ? '' : String(str).replace(/[&<>"']/g, ch => HTML_ESCAPES[ch]);
}
function timeAgo(ts) {
  if (!ts) return '—';
  const diff = Date.now() / 1000 - ts;
  if (diff < 90) return 'now';
  if (diff < 3600) return `${Math.round(diff / 60)}m`;
  if (diff < 86400) return `${Math.round(diff / 3600)}h`;
  return `${Math.round(diff / 86400)}d`;
}
function hhmm(ts) {
  if (!ts) return '--:--';
  const d = new Date(ts * 1000);
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}
function fmtVel(v) { return v == null ? '—' : Number(v).toFixed(1); }
function newBadge(story) {
  return story.time && (Date.now() / 1000 - story.time) < 120
    ? '<span class="new-dot" title="New story"></span><span class="font-mono text-[9px] tracking-widest uppercase" style="color:var(--acid)">new</span>' : '';
}

const TIER_LABEL = { t1: 'hot', t2: 'rising', t3: 'flow' };
function computeVelTiers(list) {
  const vals = list.filter(s => s.velocity_score != null).map(s => s.velocity_score);
  const tiers = new Map();
  if (vals.length) {
    const max = Math.max(...vals) || 1;
    for (const story of list) {
      if (story.velocity_score == null) continue;
      const ratio = story.velocity_score / max;
      if (ratio >= 0.62) tiers.set(story.id, 't1');
      else if (ratio >= 0.30) tiers.set(story.id, 't2');
    }
  }
  state.velTiers = tiers;
  return tiers;
}
function tierBadge(id, lg = false) {
  const cls = state.velTiers.get(id);
  if (!cls) return '';
  const icon = cls === 't1' ? 'flame' : cls === 't2' ? 'trending-up' : 'waves';
  return `<span class="vtier ${cls}${lg ? ' lg' : ''}"><i data-lucide="${icon}" style="width:9px;height:9px"></i>${TIER_LABEL[cls]}</span>`;
}

function rowTags(story) {
  const tier = state.velTiers.get(story.id);
  const badge = tier === 't1' || tier === 't2' ? tierBadge(story.id) : '';
  return `${badge}${newBadge(story)}`;
}

function wireRow(story, idx) {
  const bm = bookmarks[story.id];
  const tier = state.velTiers.get(story.id);
  const hot = tier === 't1', warm = tier === 't2';
  const depth = idx <= 8 ? '' : idx <= 16 ? ' depth-mid' : ' depth-far';
  return `
  <div class="wire-row fade-in${depth}${hot ? ' hot' : warm ? ' warm' : ''}" data-reader-id="${escapeHTML(story.id)}" role="button" tabindex="0"
       aria-label="${escapeHTML(story.title)} — open reader">
    <span class="thumb thumb-row" aria-hidden="true" data-thumb-id="${escapeHTML(story.id)}">${thumbSVG(story.id)}</span>
    <span class="row-idx" aria-hidden="true">${String(idx).padStart(2, '0')}</span>
    <span class="row-time">${hhmm(story.time)}</span>
    <span class="row-main">
      <span class="row-title${hot ? ' em' : ''}">${escapeHTML(story.title)}</span>
    </span>
    <span class="flex items-center gap-2">
      <span class="row-meta">${rowTags(story)}${story.score != null ? `<span class="pts-arrow" aria-hidden="true">▲</span><span${hot ? ' class="hotPts"' : ''}>${story.score}</span>` : '—'} · ${escapeHTML(story.domain || 'hn')}</span>
      <button class="row-bm mag ${bm ? 'saved' : ''}" data-bm-id="${escapeHTML(story.id)}"
              title="${bm ? 'Remove bookmark' : 'Bookmark'}" aria-label="${bm ? 'Remove bookmark' : 'Bookmark this story'}">
        <i data-lucide="bookmark" class="w-3 h-3" fill="${bm ? 'currentColor' : 'none'}"></i>
      </button>
    </span>
  </div>`;
}

function leadBlock(story, isLead) {
  const bm = bookmarks[story.id];
  const label = isLead ? 'lead · highest velocity' : 'lead story';
  return `
  <article class="lead-panel tilt" data-tilt>
    <div class="flex flex-wrap items-center gap-2.5 mb-3">
      ${tierBadge(story.id, true)}
      <span class="chip active">${escapeHTML(story.category)}</span>
      <span class="label">${label}</span>
      ${newBadge(story)}
      <span class="label ml-auto tabnum">${hhmm(story.time)} local</span>
    </div>
    <button class="block w-full text-left group cursor-pointer" data-reader-id="${escapeHTML(story.id)}">
      <h2 class="font-serif leading-[1.02] tracking-[-0.02em] group-hover:text-signal transition-colors"
          style="font-size:clamp(1.9rem,3.4vw,2.9rem)"
          id="leadTitle">${escapeHTML(story.title)}</h2>
    </button>
    <div class="hero-art mt-4" style="background:var(--panel-2)">
      <span class="hero-blur" aria-hidden="true">${artSVG(story.id)}</span>
      <span class="hero-sharp" style="display:block;height:clamp(6.5rem,15vw,9.5rem)">${artSVG(story.id)}</span>
    </div>
    <div class="flex flex-wrap items-center gap-x-4 gap-y-1 mt-3 font-mono text-[11px] text-dim">
      ${story.by ? `<span>by ${escapeHTML(story.by)}</span>` : ''}
      <span class="tabnum">${story.score != null ? `▲ ${story.score}` : '—'} pts</span>
      <span class="tabnum">${story.descendants != null ? `${story.descendants} comments` : '—'}</span>
      <span class="tabnum" title="velocity (heuristic)">⚡ ${fmtVel(story.velocity_score)}</span>
      <span>${escapeHTML(story.domain || 'news.ycombinator.com')}</span>
      <button class="row-bm mag ${bm ? '!opacity-100 text-signal' : ''}" style="opacity:${bm ? 1 : 0.55}; color:${bm ? 'var(--signal)' : 'var(--ink-dim)'}"
              data-bm-id="${escapeHTML(story.id)}" aria-label="${bm ? 'Remove bookmark' : 'Bookmark this story'}">
        <i data-lucide="bookmark" class="w-3.5 h-3.5" fill="${bm ? 'currentColor' : 'none'}"></i>
      </button>
    </div>
  </article>`;
}

function secondaryCard(story, n) {
  const bm = bookmarks[story.id];
  const tier = state.velTiers.get(story.id);
  const accent = tier === 't1' ? 'var(--brand-orange, var(--signal))' : tier === 't2' ? 'var(--klein)' : 'var(--hair-strong)';
  const v = story.velocity_score != null ? story.velocity_score.toFixed(1) : null;
  return `
  <article class="card tilt group" data-tilt style="border-top:2.5px solid ${accent}">
    <div class="flex items-center gap-2 mb-2">
      <span class="row-idx !text-[11.5px]">${String(n).padStart(2, '0')}</span>
      ${tierBadge(story.id)}
      ${newBadge(story)}
      <span class="row-meta ml-auto !text-[10.5px]">${v ? `<span style="color:${tier === 't1' ? 'var(--signal)' : tier === 't2' ? 'var(--klein)' : 'var(--ink-dim)'}" class="font-semibold">⚡ ${v}</span> · ` : ''}${story.score != null ? `▲${story.score}` : '—'}</span>
    </div>
    <button class="card-btn block w-full text-left" data-reader-id="${escapeHTML(story.id)}">
      <span class="thumb thumb-card pop-sm" data-thumb-id="${escapeHTML(story.id)}">${thumbSVG(story.id, 240, 135)}</span>
      <h3 class="font-serif leading-[1.08] group-hover:text-signal transition-colors mt-2.5" style="font-size:1.32rem">${escapeHTML(story.title)}</h3>
    </button>
    <div class="flex items-center gap-x-2.5 mt-2 font-mono text-[10px] text-faint tabnum">
      <span>${escapeHTML(story.category)}</span><span>·</span><span>${timeAgo(story.time)}</span>
      <button class="row-bm mag ml-auto ${bm ? '!opacity-100' : ''}" style="color:${bm ? 'var(--signal)' : 'var(--ink-faint)'}"
              data-bm-id="${escapeHTML(story.id)}" aria-label="Bookmark">
        <i data-lucide="bookmark" class="w-3 h-3" fill="${bm ? 'currentColor' : 'none'}"></i>
      </button>
    </div>
  </article>`;
}

function deskRow(story, n) {
  const v = story.velocity_score != null ? story.velocity_score.toFixed(1) : null;
  const tier = state.velTiers.get(story.id);
  return `
  <div class="desk-row${tier === 't1' ? ' hot' : tier === 't2' ? ' warm' : ''}" data-reader-id="${escapeHTML(story.id)}" role="button" tabindex="0">
    <span class="desk-n" aria-hidden="true">${String(n).padStart(2, '0')}</span>
    <span class="thumb thumb-desk" aria-hidden="true" data-thumb-id="${escapeHTML(story.id)}">${thumbSVG(story.id)}</span>
    <span class="desk-t">${escapeHTML(story.title)}</span>
    <span class="desk-v">${v ? `<span class="val">⚡${v}</span>` : (story.score != null ? `▲${story.score}` : '—')}${tier ? tierBadge(story.id) : ''}</span>
  </div>`;
}
function railSavedRow(id, bookmark) {
  return `
  <div class="desk-row !grid-cols-[1.9rem_minmax(0,1fr)_auto]" data-reader-id="${escapeHTML(id)}" role="button" tabindex="0">
    <span class="thumb thumb-desk" aria-hidden="true" data-thumb-id="${escapeHTML(id)}">${thumbSVG(id)}</span>
    <span class="desk-t">${escapeHTML(bookmark.title)}</span>
    <span class="desk-v" style="color:var(--ink-dim)">${timeAgo((bookmark.savedAt || 0) / 1000)}</span>
  </div>`;
}

function updateSavedBadge() {
  const n = Object.keys(bookmarks).length;
  ['savedCount', 'savedCountM'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.textContent = n;
  });
  const savedView = document.getElementById('savedViewCount');
  if (savedView) savedView.textContent = `${n} saved`;
  const bmCell = document.getElementById('mBookmarks');
  bmCell.dataset.v = String(n);
  bmCell.textContent = String(n);
}

const popularByVelocity = stories =>
  [...stories].filter(s => s.velocity_score != null).sort((a, b) => b.velocity_score - a.velocity_score);

const popularByScore = stories =>
  [...stories].filter(s => s.score != null).sort((a, b) => b.score - a.score);

function skeletonWireRows(n = 10) {
  let out = '';
  for (let i = 0; i < n; i++) {
    out += `
    <div class="wire-row" style="cursor:default">
      <span class="skel" style="width:3.15rem;height:2.1rem"></span>
      <span class="skel" style="width:1.4rem;height:0.7rem"></span>
      <span class="skel" style="width:2.6rem;height:0.7rem"></span>
      <span class="skel" style="height:0.7rem; opacity:${1 - i * 0.07}"></span>
      <span class="skel" style="width:3rem;height:0.7rem"></span>
    </div>`;
  }
  return out;
}

function renderWire() {
  const stories = state.stories;
  computeVelTiers(stories);
  const byVelocity = popularByVelocity(stories);
  const wiredEl = document.getElementById('wireList');
  wiredEl.innerHTML = stories.length
    ? stories.slice(0, 24).map((s, i) => wireRow(s, i + 1)).join('')
    : (state.lastError ? '' : skeletonWireRows());

  const leadEl = document.getElementById('leadWrap');
  const empty = document.getElementById('homeEmpty');
  if (stories.length) {
    const lead = byVelocity[0] || stories[0];
    const used = new Set([lead.id]);
    const subs = [];
    for (const candidate of [...byVelocity, ...popularByScore(stories), ...stories]) {
      if (subs.length >= 3) break;
      if (!used.has(candidate.id)) {
        used.add(candidate.id);
        subs.push(candidate);
      }
    }
    leadEl.innerHTML = leadBlock(lead, byVelocity[0]?.id === lead.id);
    document.getElementById('secGrid').innerHTML =
      subs.length ? subs.map((s, i) => secondaryCard(s, i + 2)).join('') : '';
    empty.classList.add('hidden');
  } else {
    leadEl.innerHTML = `
      <div class="skel" style="height:2.6rem;width:78%"></div>
      <div class="skel mt-3" style="height:2rem;width:52%"></div>
      <div class="border border-hair mt-4" style="background:var(--panel-2)">
        <div class="skel" style="height:clamp(7rem,16vw,10.5rem); opacity:.6; animation:none"></div>
      </div>
      <div class="skel mt-4" style="height:0.7rem;width:60%"></div>`;
    document.getElementById('secGrid').innerHTML = '';
    if (!state.lastError) {
      empty.classList.remove('hidden');
      empty.innerHTML = 'Syncing the three-tier pipeline — the wire fills in automatically.';
    }
  }
  const err = document.getElementById('homeError');
  err.classList.toggle('hidden', !(state.lastError && !stories.length));
  if (state.lastError && !stories.length) {
    err.innerHTML = `${escapeHTML(state.lastError)} <button class="underline font-mono text-xs" data-action="retry">retry</button>`;
  }

  const desk = (byVelocity.length ? byVelocity : popularByScore(stories)).slice(0, 6);
  document.getElementById('velDesk').innerHTML = desk.length
    ? desk.map((s, i) => deskRow(s, i + 1)).join('')
    : '<div class="label py-4">— no engagement metrics yet</div>';
  document.getElementById('velDeskNote').textContent = byVelocity.length ? '⚡ velocity' : '▲ by score (velocity n/a)';

  document.getElementById('sideCountWire').textContent = stories.length;

  const savedIds = Object.keys(bookmarks).sort((a, b) => (bookmarks[b].savedAt || 0) - (bookmarks[a].savedAt || 0));
  document.getElementById('railSaved').innerHTML = savedIds.slice(0, 5).map(id => railSavedRow(id, bookmarks[id])).join('')
    || '<div class="label py-4">— empty</div>';

  counterTo(document.getElementById('mStories'), state.metrics?.total_stories ?? null);
  counterTo(document.getElementById('mPoints'), state.metrics?.total_points ?? null);
  counterTo(document.getElementById('mComments'), state.metrics?.total_comments ?? null);

  updateSavedBadge();
  magnetize(document.getElementById('view-home'));
  lucide.createIcons();
  revealOnce();
}

function sortStories(stories, mode) {
  const sorted = [...stories];
  if (mode === 'hn') return sorted;
  if (mode === 'velocity') return sorted.sort((a, b) => (b.velocity_score ?? -1) - (a.velocity_score ?? -1));
  if (mode === 'score') return sorted.sort((a, b) => (b.score ?? -1) - (a.score ?? -1));
  if (mode === 'comments') return sorted.sort((a, b) => (b.descendants ?? -1) - (a.descendants ?? -1));
  if (mode === 'newest') return sorted.sort((a, b) => (b.time ?? 0) - (a.time ?? 0));
  return sorted;
}
function filteredStories() {
  let list = state.stories;
  if (state.category !== 'all') list = list.filter(s => s.category === state.category);
  if (state.search) {
    const q = state.search.toLowerCase();
    list = list.filter(s =>
      (s.title || '').toLowerCase().includes(q) ||
      (s.by || '').toLowerCase().includes(q) ||
      (s.domain || '').toLowerCase().includes(q));
  }
  return sortStories(list, state.sort);
}

function categoryCounts() {
  const counts = { all: state.stories.length };
  for (const story of state.stories) counts[story.category] = (counts[story.category] || 0) + 1;
  return counts;
}

function renderCategories() {
  computeVelTiers(state.stories);
  const list = filteredStories();
  const activeCat = CATEGORIES.find(c => c.id === state.category) || CATEGORIES[0];
  document.getElementById('catHeading').textContent = activeCat.name;
  document.getElementById('catStoryGrid').innerHTML = list.map((s, i) => wireRow(s, i + 1)).join('');

  const catDD = document.getElementById('catDD');
  const catLabel = document.getElementById('catDDLabel');
  const catCount = document.getElementById('catDDCount');
  const catList = document.getElementById('catDDList');
  const counts = categoryCounts();
  const countFor = id => counts[id] || 0;
  if (catDD && catLabel && catCount && catList) {
    catLabel.textContent = activeCat.name;
    catCount.textContent = String(countFor(activeCat.id));
    catDD.classList.toggle('is-filtered', activeCat.id !== 'all');
    catList.innerHTML = CATEGORIES.map(cat => {
      const n = countFor(cat.id);
      const selected = state.category === cat.id;
      return `<button type="button" class="dd-item cat-dd-item" data-cat-opt="${escapeHTML(cat.id)}" role="option" aria-selected="${selected}">
        <span class="cat-dd-main">
          <span class="t">${escapeHTML(cat.name)}</span>
        </span>
        <span class="cat-dd-right">
          <span class="cat-dd-n tabnum${n === 0 ? ' zero' : ''}">${n}</span>
          <i data-lucide="check" class="w-3.5 h-3.5 tick" aria-hidden="true"></i>
        </span>
      </button>`;
    }).join('');
  }
  document.getElementById('catEmpty').classList.toggle('hidden', list.length > 0);
  updateSavedBadge();
  magnetize(document.getElementById('view-categories'));
  lucide.createIcons();
}

function renderSaved() {
  const ids = Object.keys(bookmarks).sort((a, b) => (bookmarks[b].savedAt || 0) - (bookmarks[a].savedAt || 0));
  state.savedIndex = new Map(ids.map(id => [id, asSavedStory(bookmarks[id])]));
  updateSavedBadge();
  state.velTiers = new Map();
  document.getElementById('savedGrid').innerHTML = ids.map((id, i) => wireRow(state.savedIndex.get(id), i + 1)).join('');
  document.getElementById('savedEmpty').classList.toggle('hidden', ids.length > 0);
  const inFeed = new Set(state.stories.map(s => s.id));
  const missing = ids.filter(id => !inFeed.has(id)).length;
  const note = document.getElementById('savedMissingNote');
  note.classList.toggle('hidden', missing === 0);
  if (missing > 0) note.textContent = `${missing} saved article${missing > 1 ? 's are' : ' is'} no longer in the current cached feed — data shown is from when it was saved.`;
  magnetize(document.getElementById('view-saved'));
  lucide.createIcons();
}

function renderAll() { renderCurrentView(); }
function renderRailTopics() {
  const el = document.getElementById('railTopics');
  if (!el) return;
  const counts = categoryCounts();
  el.innerHTML = CATEGORIES.map(cat => {
    const n = counts[cat.id] || 0;
    const active = state.view === 'categories' && state.category === cat.id;
    return `<button class="rail-topic" data-goto-cat="${escapeHTML(cat.id)}" aria-current="${active}">
      <span class="rail-topic-name">${escapeHTML(cat.name)}</span>
      <span class="rail-topic-n">${n}</span>
    </button>`;
  }).join('');
}
function renderRailDiscussed() {
  const el = document.getElementById('railDiscussed');
  if (!el) return;
  const rows = [...state.stories]
    .filter(s => s.descendants != null)
    .sort((a, b) => b.descendants - a.descendants)
    .slice(0, 3);
  el.innerHTML = rows.length ? rows.map(s => `
    <button class="rail-story" data-reader-id="${escapeHTML(s.id)}">
      <span class="rail-story-t">${escapeHTML(s.title)}</span>
      <span class="rail-story-m">${s.descendants} comments</span>
    </button>`).join('') : '<div class="label py-2">—</div>';
}
function renderCurrentView() {
  renderRailTopics();
  renderRailDiscussed();
  const topicsSection = document.getElementById('railTopicsSection');
  if (topicsSection) topicsSection.classList.toggle('hidden', state.view !== 'categories');
  if (state.view === 'home') renderWire();
  else if (state.view === 'categories') renderCategories();
  else renderSaved();
}
function revealOnce() {
  if (state.booted) return;
  state.booted = true;
  if (window.gsap) {
    gsap.from('[data-reveal]', { y: 16, opacity: 0, duration: 0.7, ease: 'power3.out', stagger: 0.06, clearProps: 'transform,opacity' });
    // Avoid clearProps:'all' so the inline font-size clamp stays intact.
    gsap.from('#leadTitle', { y: 26, opacity: 0, duration: 0.8, ease: 'power3.out', delay: 0.15, clearProps: 'transform,opacity' });
  }
}

function goHome() { navTo('home'); }
function navTo(view) {
  state.view = view;
  const catDD = document.getElementById('catDD');
  const catDDBtn = document.getElementById('catDDBtn');
  if (catDD && catDDBtn) {
    catDD.classList.remove('open');
    catDDBtn.setAttribute('aria-expanded', 'false');
  }
  document.body.classList.remove('cat-dd-open');
  ['home', 'categories', 'saved'].forEach(v =>
    document.getElementById(`view-${v}`).classList.toggle('hidden', v !== view));
  document.querySelectorAll('.navBtn').forEach(btn =>
    btn.setAttribute('aria-current', btn.dataset.nav === view ? 'page' : 'false'));
  renderCurrentView();
  window.scrollTo({ top: 0 });
}

function setAuto(on) {
  state.autoRefresh = on;
  localStorage.setItem('bytebrief-auto', on ? 'on' : 'off');
  updateAutoRefreshState();
}
function fmtCountdown() {
  if (!state.autoRefresh) return 'paused';
  const s = Math.max(state.countdown, 0);
  return s >= 60 ? `next ${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}` : `next ${s}s`;
}
function updateAutoRefreshState() {
  const btn = document.getElementById('autoToggle');
  btn.textContent = `auto · ${state.autoRefresh ? 'on' : 'off'}`;
  btn.setAttribute('aria-pressed', String(state.autoRefresh));
  btn.classList.toggle('active', state.autoRefresh);
  const hudState = document.getElementById('hudState');
  const hudDot = document.getElementById('hudDot');
  const hudNext = document.getElementById('hudNext');
  if (state.autoRefresh) {
    hudState.textContent = 'Live'; hudDot.classList.add('live'); hudDot.classList.remove('paused');
  } else {
    hudState.textContent = 'Paused'; hudDot.classList.remove('live'); hudDot.classList.add('paused');
  }
  hudNext.textContent = fmtCountdown();
  if (state.autoRefresh) startTimers(); else stopTimers();
}
function startTimers() {
  stopTimers();
  state.countdown = POLL_SECONDS;
  const hudNext = document.getElementById('hudNext');
  state.countdownTimer = setInterval(() => {
    state.countdown -= 1;
    hudNext.textContent = fmtCountdown();
    if (state.countdown <= 0) { state.countdown = POLL_SECONDS; pollNews(); }
  }, 1000);
}
function stopTimers() { clearInterval(state.countdownTimer); state.countdownTimer = null; }

async function pollNews(silent = true) {
  if (state.pollInFlight) return;
  state.pollInFlight = true;
  try {
    const mode = state.apiMode || 'auto';
    const payload = await fetchJSON(`${API.news}?${new URLSearchParams([['mode', mode]]).toString()}`);
    if (payload.status === 'ok') {
      const previous = new Set(state.stories.map(s => s.id));
      state.stories = payload.stories || [];
      state.storyIndex = new Map(state.stories.map(s => [s.id, s]));
      state.metrics = payload.metrics || {};
      state.lastUpdated = payload.last_updated;
      state.refreshing = payload.refreshing;
      state.lastError = null;
      const genuinelyNew = state.stories.length && !state.stories.every(s => previous.has(s.id));
      if (genuinelyNew && previous.size > 0 && !silent) {
        const added = state.stories.filter(s => !previous.has(s.id)).length;
        toast(`${added} new stor${added > 1 ? 'ies' : 'y'} arrived`, 'success');
      }
      renderCurrentView();
    } else if (payload.message) {
      state.lastError = payload.message;
      renderCurrentView();
    }
  } catch (err) {
    console.error('Poll cycle failed:', err);
    state.pollFailures = (state.pollFailures || 0) + 1;
    if (state.pollFailures === 3) toast('Some updates have failed; showing last cached data.', 'error');
  } finally {
    state.pollInFlight = false;
  }
}

let manualInFlight = false;
async function manualRefresh() {
  if (manualInFlight) return;
  manualInFlight = true;
  const btn = document.getElementById('refreshBtn');
  btn.disabled = true;
  btn.classList.add('is-busy');
  try {
    const payload = await fetchJSON(`${API.news}?refresh=true`);
    if (payload.status === 'ok') toast('Refresh queued or served from newest snapshot.', 'success');
    else toast('Unable to refresh right now.', 'error');
  } catch {
    toast('Refresh request failed.', 'error');
  } finally {
    setTimeout(() => { manualInFlight = false; btn.disabled = false; btn.classList.remove('is-busy'); pollNews(); }, 800);
  }
}

async function copyBriefing() {
  const visible = filteredStories().slice(0, 15);
  if (!visible.length) { toast('No stories to include in the briefing.', 'info'); return; }
  const lines = visible.map((s, i) => {
    const bits = [
      `${i + 1}. [${s.title}](${s.url || 'https://news.ycombinator.com/item?id=' + s.id})`,
      `   category: ${s.category} | source: ${s.domain || 'news.ycombinator.com'}`,
      `   ${s.score != null ? `points: ${s.score} | ` : ''}${s.descendants != null ? `comments: ${s.descendants} | ` : ''}${s.velocity_score != null ? `velocity: ${s.velocity_score}` : '(engagement unavailable)'}`,
    ];
    return bits.filter(Boolean).join('\n');
  });
  const md = `# ByteBrief briefing\n\n${new Date().toUTCString()}\n\n` + lines.join('\n\n') + '\n';
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(md);
      toast('Briefing copied to clipboard.', 'success');
    } else {
      const ta = document.createElement('textarea');
      ta.value = md; ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.appendChild(ta); ta.select();
      document.execCommand('copy'); document.body.removeChild(ta);
      toast('Briefing copied (fallback).', 'success');
    }
  } catch {
    toast('Copy failed — browser blocked clipboard access.', 'error');
  }
}

function setTheme(dark) {
  document.documentElement.classList.toggle('dark', dark);
  localStorage.setItem('bytebrief-theme', dark ? 'dark' : 'light');
  const btn = document.getElementById('themeToggle');
  if (btn) {
    const next = dark ? 'Switch to light theme' : 'Switch to dark theme';
    btn.setAttribute('aria-pressed', dark ? 'true' : 'false');
    btn.setAttribute('aria-label', next);
    btn.title = next;
  }
}
function toggleTheme() {
  const targetDark = !document.documentElement.classList.contains('dark');
  setTheme(targetDark);
  if (typeof window.themeFxPlay === 'function') window.themeFxPlay(targetDark);
}

const readerEl = document.getElementById('reader');
const readerOverlay = document.getElementById('readerOverlay');
const paletteEl = document.getElementById('palette');
const paletteInput = document.getElementById('paletteInput');
const paletteList = document.getElementById('paletteList');

function setReaderBm() {
  const btn = document.getElementById('readerBm');
  const story = state.currentReaderId && findStory(state.currentReaderId);
  const saved = story && !!bookmarks[story.id];
  btn.classList.toggle('active', saved);
  btn.querySelector('i')?.setAttribute('fill', saved ? 'currentColor' : 'none');
}
function renderReaderBody(story) {
  const id = story.id;
  const href = story.url || `https://news.ycombinator.com/item?id=${id}`;
  const meta = [
    ['source', escapeHTML(story.domain || (story.ingestion_method === 'saved-bookmark' ? 'saved bookmark' : 'news.ycombinator.com'))],
    ['author', escapeHTML(story.by || '—')],
    ['published', story.time ? `${timeAgo(story.time)} ago` : '—'],
    ['points', story.score != null ? String(story.score) : '—'],
    ['comments', story.descendants != null ? String(story.descendants) : '—'],
    ['velocity', fmtVel(story.velocity_score)],
    ['tier', escapeHTML(story.ingestion_method || 'cache')],
  ].map(([k, v]) => `<div class="meta-cell"><span class="label">${k}</span><span class="meta-v tabnum">${v}</span></div>`).join('');
  document.getElementById('readerBody').innerHTML = `
    <div class="hero-art hero-reader" aria-hidden="true">
      <span class="hero-blur">${thumbSVG(id, 440, 100)}</span>
      <span class="hero-sharp" data-thumb-id="${escapeHTML(id)}">${thumbSVG(id, 440, 100)}</span>
    </div>
    <div class="flex flex-wrap items-center gap-2.5 mt-5 mb-2.5">
      <span class="chip active">${escapeHTML(story.category)}</span>
      ${newBadge(story)}
      <span class="label ml-auto tabnum">${hhmm(story.time)} local</span>
    </div>
    <h2 class="font-serif leading-[1.08] tracking-[-0.02em]" id="readerTitle" style="font-size:clamp(1.8rem,3vw,2.5rem)">${escapeHTML(story.title)}</h2>
    <div class="flex flex-wrap items-center gap-2 mt-4">
      <a href="${escapeHTML(href)}" target="_blank" rel="noopener noreferrer" class="chip chip-strong">
        read original <i data-lucide="arrow-up-right" class="w-3 h-3"></i></a>
      <a href="https://news.ycombinator.com/item?id=${encodeURIComponent(id)}" target="_blank" rel="noopener noreferrer" class="chip">
        <i data-lucide="message-square" class="w-3 h-3"></i>discussion</a>
    </div>
    <div class="mt-7">
      <div class="reader-tabs" role="tablist" aria-label="Extraction from the article">
        <button class="reader-tab" role="tab" data-summary-tab="summary" aria-selected="true">summary</button>
        <button class="reader-tab" role="tab" data-summary-tab="takeaways" aria-selected="false">key takeaways<span class="tab-count" id="takeawayCount"></span></button>
      </div>
      <div id="readerSummary" class="reader-pane" role="tabpanel" aria-label="Summary">
        <div class="skel" style="height:0.8rem;width:94%"></div>
        <div class="skel mt-2.5" style="height:0.8rem;width:100%"></div>
        <div class="skel mt-2.5" style="height:0.8rem;width:68%"></div>
      </div>
      <div id="readerTakeaways" class="reader-pane hidden" role="tabpanel" aria-label="Key takeaways">
        <p class="font-mono text-xs text-faint">Reading the article…</p>
      </div>
      <p class="label mt-3" id="summaryNote">generating summary…</p>
    </div>
    <div class="mt-8">
      <div class="flex flex-wrap items-baseline gap-x-3 gap-y-1 mb-3 pb-2" style="border-bottom:1px solid var(--hair)">
        <h3 class="reader-sec-title">Lifecycle</h3>
        <span class="label ml-auto tabnum" id="lifeMeta">sampling…</span>
      </div>
      <div id="readerLifecycle">
        <div class="border border-hair overflow-hidden" style="background:var(--panel-2)"><div class="skel" style="height:64px;animation:none;opacity:.5"></div></div>
      </div>
    </div>
    <div class="mt-8">
      <div class="label mb-2">story meta</div>
      <div class="meta-grid">${meta}</div>
    </div>`;
  lucide.createIcons();
  setReaderTab('summary');
  loadReaderSummary(id, story);
  loadReaderLifecycle(id);
}

function setReaderTab(name) {
  document.querySelectorAll('[data-summary-tab]').forEach(btn =>
    btn.setAttribute('aria-selected', String(btn.dataset.summaryTab === name)));
  const summaryEl = document.getElementById('readerSummary');
  const takeawaysEl = document.getElementById('readerTakeaways');
  if (summaryEl) summaryEl.classList.toggle('hidden', name !== 'summary');
  if (takeawaysEl) takeawaysEl.classList.toggle('hidden', name !== 'takeaways');
}

function paintSummary(id, payload) {
  if (state.currentReaderId !== id) return;
  const summaryEl = document.getElementById('readerSummary');
  const takeawaysEl = document.getElementById('readerTakeaways');
  if (!summaryEl || !takeawaysEl) return;
  summaryEl.innerHTML = payload.summary;
  takeawaysEl.innerHTML = payload.takeaways;
  const countEl = document.getElementById('takeawayCount');
  if (countEl) countEl.textContent = payload.count ? ` · ${payload.count}` : '';
  const noteEl = document.getElementById('summaryNote');
  if (noteEl && payload.note) noteEl.textContent = payload.note;
  setReaderTab(payload.defaultTab || 'summary');
}

const sessionSummaries = new Map();
async function loadReaderSummary(id, story) {
  const box = document.getElementById('readerSummary');
  if (!box) return;
  const cached = sessionSummaries.get(id);
  if (cached) { paintSummary(id, cached); return; }
  const url = story.url;
  if (!url || !/^https?:\/\//i.test(url)) {
    paintSummary(id, {
      summary: '<p class="font-mono text-xs text-faint">No link available to extract a summary from this story.</p>',
      takeaways: '<p class="font-mono text-xs text-faint">No link to extract key points from.</p>',
      count: 0, defaultTab: 'summary', note: 'no article link · nothing to extract',
    });
    return;
  }
  try {
    const res = await fetch(`${API.summary}?url=${encodeURIComponent(url)}&title=${encodeURIComponent(story.title || '')}`);
    const data = await res.json();
    const prose = (data.prose || []).filter(p => typeof p === 'string' && p.trim());
    const takeaways = data.takeaways || [];
    const words = data.summary_words || 0;
    const modeLabel = (data.label || (data.generation_mode === 'ai' ? 'ai summary' : 'extracted text')).toLowerCase();
    const payload = {
      summary: prose.length
        ? prose.map(p => `<p class="reader-p">${escapeHTML(p)}</p>`).join('')
        : `<p class="font-mono text-xs text-faint">${escapeHTML(data.message || 'No full-text summary could be extracted for this article.')}</p>`,
      takeaways: takeaways.length
        ? `<ol class="reader-points">${takeaways.map(t => `<li><span class="pt">▪</span><span>${escapeHTML(t)}</span></li>`).join('')}</ol>`
        : '<p class="font-mono text-xs text-faint">No key points could be extracted for this article.</p>',
      count: takeaways.length,
      defaultTab: prose.length ? 'summary' : (takeaways.length ? 'takeaways' : 'summary'),
      note: prose.length || takeaways.length
        ? `${modeLabel}${words ? ` · ~${words} words` : ''}`
        : 'extraction unavailable',
    };
    sessionSummaries.set(id, payload);
    paintSummary(id, payload);
  } catch {
    paintSummary(id, {
      summary: '<p class="font-mono text-xs text-faint">Extraction failed. Try again later.</p>',
      takeaways: '<p class="font-mono text-xs text-faint">Extraction failed. Try again later.</p>',
      count: 0, defaultTab: 'summary', note: 'extraction failed',
    });
  }
}

const sessionLifecycle = new Map();

function lifecycleTrend(samples) {
  const pts = samples.filter(s => s.v != null);
  if (!pts.length) return { label: 'unsampled', color: 'var(--ink-faint)' };
  if (pts.length < 2) return { label: 'watching', color: 'var(--ink-dim)' };
  const a = pts[0].v, b = pts[pts.length - 1].v;
  const delta = (b - a) / (Math.abs(a) || 1);
  if (delta > 0.15) return { label: 'rising', color: 'var(--signal)' };
  if (delta < -0.15) return { label: 'cooling', color: 'var(--klein)' };
  return { label: 'plateau', color: 'var(--status-warning, var(--acid))' };
}

function lifeCurveSVG(samples, W = 300, H = 64) {
  const pts = samples.filter(s => s.v != null).map(s => ({ t: s.t, v: s.v }));
  if (!pts.length) return null;
  const pad = 6;
  const t0 = pts[0].t, t1 = Math.max(pts[pts.length - 1].t, t0 + 1);
  const vs = pts.map(p => p.v);
  let vmin = Math.min(...vs), vmax = Math.max(...vs);
  if (vmax - vmin < 1e-9) { vmax += Math.max(vmax * 0.05, 0.5); vmin -= Math.max(vmin * 0.05, 0.5); }
  const x = t => pad + ((t - t0) / (t1 - t0)) * (W - 2 * pad);
  const y = v => pad + (1 - (v - vmin) / (vmax - vmin)) * (H - 2 * pad);
  const line = pts.map((p, i) => `${i ? 'L' : 'M'}${x(p.t).toFixed(1)} ${y(p.v).toFixed(1)}`).join('');
  const area = pts.length > 1
    ? `${line} L${x(t1).toFixed(1)} ${(H - pad).toFixed(1)} L${x(t0).toFixed(1)} ${(H - pad).toFixed(1)} Z`
    : '';
  const last = pts[pts.length - 1], first = pts[0];
  const trend = lifecycleTrend(samples);
  const agoLabel = timeAgo(t0) === 'now' ? 'just now' : `${timeAgo(t0)} ago`;
  return `
  <svg viewBox="0 0 ${W} ${H + 16}" preserveAspectRatio="none" style="width:100%;height:auto;display:block" role="img" aria-label="velocity timeline">
    <line x1="${pad}" y1="${H - pad}" x2="${W - pad}" y2="${H - pad}" stroke="var(--hair)" stroke-width="1"/>
    ${area ? `<path class="life-area" d="${area}" fill="color-mix(in srgb, var(--signal) 9%, transparent)" stroke="none"/>` : ''}
    ${pts.length > 1
      ? `<path class="life-line" d="${line}" fill="none" stroke="${trend.color}" stroke-width="1.6" stroke-linejoin="round"/>`
      : ''}
    <circle cx="${x(first.t).toFixed(1)}" cy="${y(first.v).toFixed(1)}" r="2.2" fill="var(--ink-faint)"/>
    <circle cx="${x(last.t).toFixed(1)}" cy="${y(last.v).toFixed(1)}" r="3" fill="${trend.color}"/>
    <text class="life-tick" x="${pad}" y="${H + 11}" text-anchor="start">${escapeHTML(agoLabel)}</text>
    <text class="life-tick" x="${W - pad}" y="${H + 11}" text-anchor="end">now</text>
    <text class="life-tick" x="${x(last.t) < W - 60 ? x(last.t) + 6 : x(last.t) - 6}" y="${Math.max(y(last.v), 12)}" text-anchor="${x(last.t) < W - 60 ? 'start' : 'end'}">v ${last.v?.toFixed(1) || '—'}</text>
  </svg>`;
}

async function loadReaderLifecycle(id) {
  const box = document.getElementById('readerLifecycle');
  if (!box) return;
  const cached = sessionLifecycle.get(id);
  if (cached) { box.innerHTML = cached; animateLifeCurve(box); return; }
  try {
    const res = await fetch(`/api/story/${encodeURIComponent(String(id))}/lifecycle`);
    const data = await res.json();
    const html = renderLifecycleBlock(data);
    sessionLifecycle.set(id, html);
    if (state.currentReaderId === id) {
      box.innerHTML = html; animateLifeCurve(box);
      const metaEl = document.getElementById('lifeMeta');
      if (metaEl) metaEl.textContent = renderLifecycleMeta(data);
    }
  } catch {
    if (state.currentReaderId === id) {
      box.innerHTML = '<p class="font-mono text-xs text-faint">Lifecycle timeline unavailable right now.</p>';
    }
  }
}

function renderLifecycleMeta(data) {
  const samples = Array.isArray(data.samples) ? data.samples : [];
  const spanSec = samples.length > 1 ? samples[samples.length - 1].t - samples[0].t : 0;
  return samples.length > 1
    ? `${spanSec >= 3600 ? `${(spanSec / 3600).toFixed(1)}h` : `${Math.max(Math.round(spanSec / 60), 1)}m`} span · ${samples.length} samples`
    : (samples.length === 1 ? 'first sample on record' : 'awaiting first ingest cycle');
}

function renderLifecycleBlock(data) {
  const samples = Array.isArray(data.samples) ? data.samples : [];
  const trend = lifecycleTrend(samples);
  const meta = renderLifecycleMeta(data);
  const body = samples.length
    ? `<div class="border border-hair overflow-hidden life-plot" style="background:var(--panel-2)">${lifeCurveSVG(samples) || ''}</div>
       ${samples.length === 1 ? '<p class="font-mono text-[10px] text-faint mt-2">The curve fills in as the worker re-samples this story every ingest cycle.</p>' : ''}`
    : `<p class="font-mono text-xs text-faint">This story has not been sampled yet — the timeline exists from now on and grows with every refresh cycle.</p>`;
  return `<div class="flex flex-wrap items-baseline gap-x-3 mb-2">
      <span class="font-mono text-[9px] tracking-[0.12em] uppercase" style="color:${trend.color}">▮ ${escapeHTML(trend.label)}</span>
      <span class="label tabnum">${escapeHTML(meta)}</span>
      <span class="label ml-auto">cycles on record: ${escapeHTML(String(data.recorded_cycles ?? 0))}</span>
    </div>${body}`;
}

function animateLifeCurve(box) {
  const path = box.querySelector('.life-line');
  if (path && window.anime) {
    try {
      const length = path.getTotalLength();
      path.style.strokeDasharray = length; path.style.strokeDashoffset = length;
      anime({ targets: path, strokeDashoffset: [length, 0], duration: 900, easing: 'easeOutCubic' });
    } catch {}
  }
}

function openReader(id) {
  const story = findStory(id);
  if (!story) return;
  state.currentReaderId = id;
  document.getElementById('readerKicker').textContent = story.domain || 'reader';
  document.getElementById('readerLink').href = story.url || `https://news.ycombinator.com/item?id=${id}`;
  renderReaderBody(story);
  scheduleThumbHydration(60);
  setReaderBm();
  readerEl.classList.add('open');
  readerOverlay.classList.remove('hidden');
  readerOverlay.classList.add('open');
  document.body.classList.add('locked');
  document.getElementById('readerClose').focus({ preventScroll: true });
  magnetize(readerEl);
}
function closeReader() {
  readerEl.classList.remove('open');
  readerOverlay.classList.remove('open');
  setTimeout(() => readerOverlay.classList.add('hidden'), 420);
  document.body.classList.remove('locked');
  state.currentReaderId = null;
}
readerOverlay.addEventListener('click', closeReader);
document.getElementById('readerClose').addEventListener('click', closeReader);
document.getElementById('readerBm').addEventListener('click', () => {
  const story = state.currentReaderId && findStory(state.currentReaderId);
  if (story) { toggleBookmark(story); setReaderBm(); }
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    if (!paletteEl.classList.contains('hidden')) closePalette();
    else if (readerEl.classList.contains('open')) closeReader();
  }
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); togglePalette(); }
});

const PALETTE_ACTIONS = [
  { g: 'NAV', label: 'Go to the Wire', hint: 'home', run: () => navTo('home') },
  { g: 'NAV', label: 'Go to Categories', hint: 'filter', run: () => navTo('categories') },
  { g: 'NAV', label: 'Go to Saved', hint: 'bookmarks', run: () => navTo('saved') },
  { g: 'ACT', label: 'Toggle theme', hint: 'dark / light', run: () => toggleTheme() },
  { g: 'ACT', label: 'Toggle auto-refresh', hint: '1.5m poll', run: () => setAuto(!state.autoRefresh) },
  { g: 'ACT', label: 'Copy briefing', hint: 'markdown', run: () => copyBriefing() },
  { g: 'ACT', label: 'Refresh now', hint: 'rate-limited', run: () => manualRefresh() },
];
let paletteSel = 0, paletteItems = [];
function openPalette() {
  paletteEl.classList.remove('hidden');
  paletteInput.value = '';
  renderPalette('');
  if (window.innerWidth < 768) document.body.classList.add('locked');
  setTimeout(() => paletteInput.focus(), 20);
}
function closePalette() {
  paletteEl.classList.add('hidden');
  document.activeElement?.blur?.();
  if (!readerEl.classList.contains('open')) document.body.classList.remove('locked');
}
function togglePalette() {
  paletteEl.classList.contains('hidden') ? openPalette() : closePalette();
}
function paletteMatch(q) {
  const query = q.trim().toLowerCase();
  const actions = PALETTE_ACTIONS.filter(a => !query || a.label.toLowerCase().includes(query));
  const items = actions.map(a => ({ ...a, kind: 'action' }));
  if (query) {
    const stories = state.stories.filter(s =>
      (s.title || '').toLowerCase().includes(query) ||
      (s.domain || '').toLowerCase().includes(query)).slice(0, 8);
    items.push(...stories.map(s => ({
      g: 'STORY', kind: 'story', label: s.title, hint: s.domain || 'hn', id: s.id,
    })));
  }
  return items;
}
function renderPalette(q) {
  paletteItems = paletteMatch(q);
  paletteSel = 0;
  paletteList.innerHTML = paletteItems.length ? paletteItems.map((item, i) => `
    <li class="palette-item ${i === paletteSel ? 'sel' : ''}" data-pi="${i}" role="option" aria-selected="${i === paletteSel}">
      <span class="g-label">${item.g}</span>
      <span class="text-sm truncate grow" style="min-width:0">${escapeHTML(item.label)}</span>
      <span class="font-mono text-[10px] text-faint whitespace-nowrap">${escapeHTML(item.hint || '')}</span>
    </li>`).join('')
    : '<li class="palette-item"><span class="g-label">—</span><span class="text-sm text-faint">No matches.</span></li>';
}
function paletteMove(delta) {
  if (!paletteItems.length) return;
  paletteSel = (paletteSel + delta + paletteItems.length) % paletteItems.length;
  paletteList.querySelectorAll('.palette-item').forEach((el, i) => {
    el.classList.toggle('sel', i === paletteSel);
    el.setAttribute('aria-selected', String(i === paletteSel));
  });
  paletteList.querySelectorAll('.palette-item')[paletteSel]?.scrollIntoView({ block: 'nearest' });
}
function paletteCommit() {
  const item = paletteItems[paletteSel];
  if (!item) return;
  closePalette();
  if (item.kind === 'story') openReader(item.id);
  else item.run();
}
paletteInput.addEventListener('input', () => renderPalette(paletteInput.value));
paletteInput.addEventListener('keydown', e => {
  if (e.key === 'ArrowDown') { e.preventDefault(); paletteMove(1); }
  else if (e.key === 'ArrowUp') { e.preventDefault(); paletteMove(-1); }
  else if (e.key === 'Enter') { e.preventDefault(); paletteCommit(); }
});
paletteList.addEventListener('click', e => {
  const target = e.target.closest('[data-pi]');
  if (target) { paletteSel = Number(target.dataset.pi); paletteCommit(); }
});
document.querySelector('[data-palette-close]').addEventListener('click', closePalette);

const searchDock = document.getElementById('searchDock');
const searchToggle = document.getElementById('searchToggle');
const searchField = document.getElementById('searchField');
const homeSearch = document.getElementById('homeSearch');
const homeSearchClear = document.getElementById('searchClose');
let homeSearchOpen = false, homeSearchTimer = null;

function setHomeSearchOpen(open) {
  homeSearchOpen = open;
  searchDock.classList.toggle('open', open);
  searchToggle.classList.toggle('on', open);
  searchToggle.setAttribute('aria-expanded', String(open));
  searchToggle.setAttribute('aria-label', open ? 'Close search' : 'Search stories');
  searchToggle.title = open ? 'Close search' : 'Search the wire';
  if (open) setTimeout(() => homeSearch.focus({ preventScroll: true }), 90);
}
function applySearchQuery(value) {
  state.search = value;
  searchField.classList.toggle('has-value', !!value);
  if (value && state.view !== 'categories') navTo('categories');
  else if (state.view === 'categories') renderCategories();
}
searchToggle.addEventListener('click', () => setHomeSearchOpen(!homeSearchOpen));
homeSearch.addEventListener('input', () => {
  searchField.classList.toggle('has-value', !!homeSearch.value);
  clearTimeout(homeSearchTimer);
  homeSearchTimer = setTimeout(() => applySearchQuery(homeSearch.value.trim()), 220);
});
homeSearch.addEventListener('keydown', e => {
  if (e.key === 'Enter') {
    e.preventDefault(); clearTimeout(homeSearchTimer);
    applySearchQuery(homeSearch.value.trim());
    homeSearch.blur();
  } else if (e.key === 'Escape') {
    e.preventDefault(); e.stopPropagation();
    clearTimeout(homeSearchTimer);
    homeSearch.value = '';
    applySearchQuery('');
    setHomeSearchOpen(false);
    homeSearch.blur();
  }
});
homeSearchClear.addEventListener('click', () => {
  homeSearch.value = ''; applySearchQuery(''); homeSearch.focus();
});
document.addEventListener('pointerdown', e => {
  if (homeSearchOpen && !searchDock.contains(e.target)) setHomeSearchOpen(false);
});

window.addEventListener('scroll', () => {
  const doc = document.documentElement;
  const max = doc.scrollHeight - doc.clientHeight;
  const pct = max > 0 ? (doc.scrollTop / max) * 100 : 0;
  document.getElementById('progress').style.width = `${pct.toFixed(2)}%`;
}, { passive: true });

document.addEventListener('click', e => {
  const sumTab = e.target.closest('[data-summary-tab]');
  if (sumTab) { e.preventDefault(); setReaderTab(sumTab.dataset.summaryTab); return; }
  const bmBtn = e.target.closest('[data-bm-id]');
  if (bmBtn) {
    e.preventDefault(); e.stopPropagation();
    const story = findStory(bmBtn.dataset.bmId);
    if (story) toggleBookmark(story);
    return;
  }
  if (e.target.closest('[data-palette-close]')) { closePalette(); return; }
  const retry = e.target.closest('[data-action="retry"]');
  if (retry) { pollNews(false); return; }
  const catChip = e.target.closest('[data-goto-cat]');
  if (catChip) { state.category = catChip.dataset.gotoCat; navTo('categories'); return; }
  const navBtn = e.target.closest('.navBtn, [data-nav]');
  if (navBtn) { e.preventDefault(); navTo(navBtn.dataset.nav); return; }
  const readerTrigger = e.target.closest('[data-reader-id]');
  if (readerTrigger) openReader(readerTrigger.dataset.readerId);
});

const TILT_ON = !matchMedia('(prefers-reduced-motion: reduce)').matches
  && matchMedia('(hover: hover) and (pointer: fine)').matches;
let tiltEl = null, tiltPoint = null, tiltRaf = null;
function tiltReset(el) {
  el.style.setProperty('--rx', '0deg');
  el.style.setProperty('--ry', '0deg');
}
function tiltApply() {
  tiltRaf = null;
  if (!tiltEl || !tiltPoint) return;
  const rect = tiltEl.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const px = Math.min(Math.max((tiltPoint.clientX - rect.left) / rect.width, 0), 1);
  const py = Math.min(Math.max((tiltPoint.clientY - rect.top) / rect.height, 0), 1);
  tiltEl.style.setProperty('--mx', `${(px * 100).toFixed(1)}%`);
  tiltEl.style.setProperty('--my', `${(py * 100).toFixed(1)}%`);
  tiltEl.style.setProperty('--rx', `${((0.5 - py) * 3.4).toFixed(2)}deg`);
  tiltEl.style.setProperty('--ry', `${((px - 0.5) * 3.4).toFixed(2)}deg`);
}
if (TILT_ON) {
  document.addEventListener('pointermove', e => {
    if (!e.target.closest) return;
    const el = e.target.closest('[data-tilt]');
    if (el !== tiltEl) { if (tiltEl) tiltReset(tiltEl); tiltEl = el; }
    if (!el) return;
    tiltPoint = e;
    if (!tiltRaf) tiltRaf = requestAnimationFrame(tiltApply);
  }, { passive: true });
  document.addEventListener('pointerout', e => {
    if (tiltEl && !tiltEl.contains(e.relatedTarget)) { tiltReset(tiltEl); tiltEl = null; }
  }, { passive: true });
}

// Desktop/tablet (>=768px) keeps #telemetry in the masthead; mobile (<=767px) places it above <footer>.
const telemetryEl = document.getElementById('telemetry');
const telemetryHome = telemetryEl ? telemetryEl.parentElement : null;
const footerEl = document.querySelector('footer');
const mobileTelemetryMQ = window.matchMedia('(max-width: 767px)');

function syncTelemetryPlacement() {
  if (!telemetryEl || !telemetryHome || !footerEl) return;
  if (mobileTelemetryMQ.matches) {
    if (telemetryEl.nextElementSibling !== footerEl) {
      footerEl.parentNode.insertBefore(telemetryEl, footerEl);
    }
  } else if (telemetryEl.parentElement !== telemetryHome) {
    telemetryHome.appendChild(telemetryEl);
  }
}
syncTelemetryPlacement();
mobileTelemetryMQ.addEventListener('change', syncTelemetryPlacement);

document.addEventListener('DOMContentLoaded', () => {
  lucide.createIcons();
  const now = new Date();
  const days = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT'];
  document.getElementById('mastDate').textContent =
    `${now.toISOString().slice(0, 10)} · ${days[now.getUTCDay()]} · ${now.toISOString().slice(11, 19)}Z`;

  document.getElementById('sortSeg').addEventListener('click', e => {
    const btn = e.target.closest('[data-sort-btn]');
    if (!btn) return;
    state.sort = btn.dataset.sortBtn;
    document.querySelectorAll('#sortSeg [data-sort-btn]').forEach(b => b.setAttribute('aria-pressed', String(b === btn)));
    renderCategories();
  });

  const catDD = document.getElementById('catDD');
  const catDDBtn = document.getElementById('catDDBtn');
  const catDDList = document.getElementById('catDDList');
  function setCatDD(open) {
    if (!catDD || !catDDBtn) return;
    catDD.classList.toggle('open', open);
    catDDBtn.setAttribute('aria-expanded', String(open));
    let overlapsHud = false;
    if (open) {
      closeApiDD();
      setNavDD(false);
      const panel = document.getElementById('catDDPanel');
      if (panel) {
        const rect = catDDBtn.getBoundingClientRect();
        const avail = Math.max(180, Math.floor(window.innerHeight - rect.bottom - 14));
        const maxH = Math.min(avail, 320);
        panel.style.maxHeight = `${maxH}px`;
        overlapsHud = (rect.bottom + 6 + Math.min(panel.scrollHeight, maxH)) > (window.innerHeight - 60);
      }
    }
    document.body.classList.toggle('cat-dd-open', open && overlapsHud);
  }
  if (catDD && catDDBtn && catDDList) {
    catDDBtn.addEventListener('click', e => {
      e.stopPropagation();
      const willOpen = !catDD.classList.contains('open');
      setCatDD(willOpen);
      if (willOpen) {
        catDDList.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' });
      }
    });
    catDDBtn.addEventListener('keydown', e => {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        if (!catDD.classList.contains('open')) setCatDD(true);
        const opts = [...catDDList.querySelectorAll('[data-cat-opt]')];
        const cur = opts.find(o => o.getAttribute('aria-selected') === 'true') || opts[0];
        cur?.focus();
      }
    });
    catDDList.addEventListener('click', e => {
      const opt = e.target.closest('[data-cat-opt]');
      if (!opt) return;
      state.category = opt.dataset.catOpt;
      setCatDD(false);
      renderCategories();
      renderRailTopics();
    });
    catDDList.addEventListener('keydown', e => {
      const opts = [...catDDList.querySelectorAll('[data-cat-opt]')];
      const idx = opts.indexOf(document.activeElement);
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        opts[(idx + 1 + opts.length) % opts.length]?.focus();
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        opts[(idx - 1 + opts.length) % opts.length]?.focus();
      } else if (e.key === 'Home') {
        e.preventDefault();
        opts[0]?.focus();
      } else if (e.key === 'End') {
        e.preventDefault();
        opts[opts.length - 1]?.focus();
      } else if (e.key === 'Escape') {
        e.preventDefault();
        setCatDD(false);
        catDDBtn.focus();
      }
    });
    document.addEventListener('click', e => {
      if (catDD.classList.contains('open') && !catDD.contains(e.target)) setCatDD(false);
    });
    document.addEventListener('keydown', e => {
      if (e.key === 'Escape' && catDD.classList.contains('open')) setCatDD(false);
    });
  }

  const apiDD = document.getElementById('apiDD');
  document.getElementById('apiDDBtn').addEventListener('click', e => {
    e.stopPropagation();
    setNavDD(false);
    setCatDD(false);
    apiDD.classList.toggle('open');
    apiDD.querySelector('.dd-btn').setAttribute('aria-expanded', String(apiDD.classList.contains('open')));
  });
  apiDD.querySelectorAll('[data-api-mode]').forEach(item => {
    item.addEventListener('click', () => {
      const mode = item.dataset.apiMode;
      state.apiMode = mode;
      apiDD.querySelectorAll('[data-api-mode]').forEach(i => i.setAttribute('aria-selected', String(i === item)));
      document.getElementById('apiDDLabel').textContent = `api: ${mode}`;
      closeApiDD();
      state.stories = [];
      pollNews(false);
    });
  });
  function closeApiDD() {
    apiDD.classList.remove('open');
    apiDD.querySelector('.dd-btn').setAttribute('aria-expanded', 'false');
  }
  document.addEventListener('click', e => { if (apiDD.classList.contains('open') && !apiDD.contains(e.target)) closeApiDD(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') closeApiDD(); });

  const navDD = document.getElementById('navDD');
  const navMenuBtn = document.getElementById('navMenuBtn');
  function setNavDD(open) {
    navDD.classList.toggle('open', open);
    navMenuBtn.setAttribute('aria-expanded', String(open));
    navMenuBtn.setAttribute('aria-label', open ? 'Close views menu' : 'Open views menu');
    if (open) { closeApiDD(); setCatDD(false); }
  }
  navMenuBtn.addEventListener('click', e => {
    e.stopPropagation();
    setNavDD(!navDD.classList.contains('open'));
  });
  navDD.querySelectorAll('[data-nav]').forEach(btn => btn.addEventListener('click', () => setNavDD(false)));
  document.addEventListener('click', e => { if (navDD.classList.contains('open') && !navDD.contains(e.target)) setNavDD(false); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') setNavDD(false); });
  document.getElementById('refreshBtn').addEventListener('click', manualRefresh);
  document.getElementById('autoToggle').addEventListener('click', () => setAuto(!state.autoRefresh));
  document.getElementById('briefingBtn').addEventListener('click', copyBriefing);
  document.getElementById('themeToggle').addEventListener('click', toggleTheme);
  document.getElementById('clearSaved').addEventListener('click', () => {
    if (confirm('Remove all bookmarks?')) {
      bookmarks = {}; saveBookmarks(bookmarks);
      state.savedIndex.clear(); renderSaved(); renderCurrentView();
    }
  });

  setAuto(localStorage.getItem('bytebrief-auto') !== 'off');
  if (!document.documentElement.classList.contains('dark')) setTheme(false);
  renderRailTopics();
  renderRailDiscussed();
  initThumbnails();
  pollNews();
  window.__bbState = state;
});
