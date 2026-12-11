// Hatteras sea-level-rise exposure map. Static: MapLibre GL JS + PMTiles + Chart.js, no build step.
import * as maplibregl from '../lib/maplibre-gl.mjs';

const pmtiles = window.pmtiles;
const basemaps = window.basemaps;
const Chart = window.Chart;

// ---- constants -------------------------------------------------------------------------
const COLORS = {
  chronic: '#d7191c',
  water: '#1d5c96',
  waterEdge: '#0b355e',
  waterBase: '#9cc8e8',   // light base under the stacked levels, so the water reads blue
  land: '#d8c595',
  bldg: '#8a6a3d',
};
const STEP_ALPHA = 0.09;          // each stacked half-foot level adds this much blue
const PLAY_MS = 450;              // one year per tick at 1×
const SPEEDS = [0.5, 1, 2, 4];    // speed button cycles these; starts at 1×
const CDP_BOUNDS = [[-75.70709, 35.20432], [-75.66736, 35.23583]];
const MAX_BOUNDS = [[-75.80, 35.15], [-75.56, 35.29]];
const RULE_CODE = { building: 'b', parcel: 'p' };
const SHORT = { 'Low': 'Low', 'Intermediate-Low': 'Int-Low', 'Intermediate': 'Intermediate',
                'Intermediate-High': 'Int-High', 'High': 'High' };
const CAT_LABEL = { improved: 'Improved', vacant: 'Vacant land', exempt: 'Tax-exempt / public' };
const REDUCED_MOTION = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

const abs = (p) => new URL(p, document.baseURI).href;
const $ = (id) => document.getElementById(id);
const fmtUSD = (v) => '$' + Math.round(v).toLocaleString('en-US');
const fmtM = (v) => '$' + (v / 1e6).toFixed(1) + 'M';
const fmtN = (v) => v.toLocaleString('en-US');

// ---- data ---------------------------------------------------------------------------------
const app = await (await fetch('data/app.json')).json();
// Parcel table (first year reached per scenario): colours the parcels and feeds the CSV. Not awaited
// here, so the map does not wait for it.
const parcelTableReady = fetch('data/parcels.json').then((r) => r.json());
let parcelTable = null;
const SCEN = app.scenarios.map((s) => s.key);
const CODE = Object.fromEntries(app.scenarios.map((s) => [s.key, s.code]));
const BY_CODE = Object.fromEntries(app.scenarios.map((s) => [s.code, s.key]));
const Y0 = app.years[0];
const Y1 = app.years[app.years.length - 1];

// ---- state (URL hash: s=I&y=2025&r=b&v=zoom/lat/lng) --------------------------------------
const state = { ...app.default, view: null };
(function readHash() {
  const h = new URLSearchParams(location.hash.slice(1));
  if (BY_CODE[h.get('s')]) state.scenario = BY_CODE[h.get('s')];
  const y = parseInt(h.get('y'), 10);
  if (y >= Y0 && y <= Y1) state.year = y;
  if (h.get('r') === 'p') state.rule = 'parcel';
  if (h.get('r') === 'b') state.rule = 'building';
  const v = (h.get('v') || '').split('/').map(Number);
  if (v.length === 3 && v.every(Number.isFinite)) state.view = { zoom: v[0], center: [v[2], v[1]] };
})();

let hashTimer = null;
function writeHash() {
  clearTimeout(hashTimer);
  hashTimer = setTimeout(() => {
    const c = map.getCenter();
    const h = new URLSearchParams({
      s: CODE[state.scenario], y: state.year, r: RULE_CODE[state.rule],
      v: `${map.getZoom().toFixed(2)}/${c.lat.toFixed(5)}/${c.lng.toFixed(5)}`,
    });
    history.replaceState(null, '', '#' + h.toString());
  }, 150);
}

// ---- map --------------------------------------------------------------------------------
const protocol = new pmtiles.Protocol();
maplibregl.addProtocol('pmtiles', protocol.tile);

const fyKey = (tier, sc = state.scenario, rule = state.rule) => `${RULE_CODE[rule]}${tier}_${CODE[sc]}`;
const levelFilter = (lv) => ['all', ['>=', ['get', 'level_ft'], lv - 0.01], ['<=', ['get', 'level_ft'], lv + 0.01]];

// Smooth playback: changing a layer filter or a data-driven colour makes MapLibre rebuild every tile of
// the source, so water and parcels used to arrive late and patchily each year. Instead every high-tide
// level any scenario reaches gets its own fixed-filter layers, and only the current level's opacity is
// non-zero (a constant opacity change just repaints; zero-opacity layers are skipped). Parcels are
// coloured through feature-state, which also needs no rebuild.
const LEVELS = [...new Set(SCEN.flatMap((sc) => app.heights[sc].chronic_level.map((v) => +v.toFixed(1))))]
  .sort((a, b) => a - b);
const lvId = (kind, lv) => `water-${kind}-${lv.toFixed(1)}`;
const LEVEL_PAINT = {
  base: { prop: 'fill-opacity', on: 0.55 },
  chronic: { prop: 'fill-opacity', on: STEP_ALPHA },
  edge: { prop: 'line-opacity', on: 1 },
};
const levelLayers = (kind) => LEVELS.map((lv) => ({
  id: lvId(kind, lv), source: 'water', 'source-layer': 'water_fine', filter: levelFilter(lv),
  ...(kind === 'edge'
    ? { type: 'line', paint: { 'line-color': COLORS.waterEdge, 'line-opacity': 0, 'line-opacity-transition': { duration: 0 },
                               'line-width': ['interpolate', ['linear'], ['zoom'], 12, 0.4, 16, 1.1] } }
    : { type: 'fill', paint: { 'fill-color': kind === 'base' ? COLORS.waterBase : COLORS.water, 'fill-opacity': 0,
                               'fill-opacity-transition': { duration: 0 }, 'fill-antialias': false } }),
}));
const baseLevelLayers = levelLayers('base');
const chronicLevelLayers = levelLayers('chronic');
const edgeLevelLayers = levelLayers('edge');

const IMAGERY_TILES =
  'https://services.nconemap.gov/secure/rest/services/Imagery/Orthoimagery_Latest_cached/ImageServer/tile/{z}/{y}/{x}';

const baseLayers = basemaps.layers('protomaps', basemaps.namedFlavor('white'))
  .filter((l) => l.type !== 'symbol');   // decision: no basemap labels

const stepLayers = app.steps.map((s, i) => ({
  id: `water-step-${i}`, type: 'fill', source: 'water', 'source-layer': 'water_steps',
  filter: ['==', ['get', 'step_ft'], s],
  paint: { 'fill-color': COLORS.water, 'fill-opacity': 0, 'fill-opacity-transition': { duration: 300 },
           'fill-antialias': false },
}));

const map = new maplibregl.Map({
  container: 'map',
  style: {
    version: 8,
    sources: {
      protomaps: { type: 'vector', url: 'pmtiles://' + abs('data/basemap.pmtiles'),
                   attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors · <a href="https://protomaps.com">Protomaps</a>' },
      water: { type: 'vector', url: 'pmtiles://' + abs('data/water.pmtiles'), attribution: 'NOAA OCM' },
      overlays: { type: 'vector', url: 'pmtiles://' + abs('data/overlays.pmtiles'), promoteId: { parcels: 'id' },
                  attribution: 'Dare County · U.S. Census' },
      // NC OneMap orthoimagery, streamed (not stored). Hatteras tiles were flown 2020-02-15 at 0.5 m.
      imagery: { type: 'raster', tileSize: 256, maxzoom: 19, tiles: [IMAGERY_TILES],
                 attribution: 'NC CGIA / NC OneMap' },
    },
    layers: [
      ...baseLayers,
      { id: 'imagery', type: 'raster', source: 'imagery', layout: { visibility: 'none' } },   // Aerial button
      ...baseLevelLayers,
      ...stepLayers,
      ...chronicLevelLayers,
      { id: 'parcels-fill', type: 'fill', source: 'overlays', 'source-layer': 'parcels',
        paint: { 'fill-color': ['case', ['boolean', ['feature-state', 'reached'], false], COLORS.chronic, 'rgba(0,0,0,0)'],
                 'fill-opacity': 0 } },   // starts off; see LAYER_GROUPS
      ...edgeLevelLayers,
      { id: 'parcels-line', type: 'line', source: 'overlays', 'source-layer': 'parcels',
        paint: { 'line-color': '#5a5a5a', 'line-width': ['interpolate', ['linear'], ['zoom'], 12, 0.15, 16, 0.8] } },
      { id: 'parcel-selected', type: 'line', source: 'overlays', 'source-layer': 'parcels', filter: ['==', ['get', 'id'], -1],
        paint: { 'line-color': '#000', 'line-width': 2.5 } },
      { id: 'cdp-line', type: 'line', source: 'overlays', 'source-layer': 'study_area',
        paint: { 'line-color': '#000', 'line-width': 1.6, 'line-dasharray': [4, 2.5] } },
    ],
  },
  bounds: state.view ? undefined : CDP_BOUNDS,
  center: state.view?.center,
  zoom: state.view?.zoom,
  fitBoundsOptions: { padding: 30 },
  maxBounds: MAX_BOUNDS,
  minZoom: 11,
  maxZoom: 18,
  dragRotate: false,
  pitchWithRotate: false,
  touchPitch: false,
  attributionControl: false,   // sources are written in the bottom-right map key
});
map.touchZoomRotate.disableRotation();
map.keyboard.disableRotation();
map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'top-left');

// ---- legend: a button under the zoom buttons that opens the legend panel -----------------------
class LegendControl {
  onAdd() {
    const el = document.createElement('div');
    el.className = 'maplibregl-ctrl maplibregl-ctrl-group legend-ctrl';
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.textContent = 'Legend';
    btn.setAttribute('aria-expanded', 'false');
    btn.setAttribute('aria-controls', 'legend');
    btn.title = 'Show or hide the legend';
    el.append(btn, $('legend-template').content.cloneNode(true));
    btn.addEventListener('click', () => togglePanel(el, btn));
    return el;
  }
  onRemove() {}
}
map.addControl(new LegendControl(), 'top-left');

// Only one map panel (legend or layers) is open at a time.
function togglePanel(el, btn) {
  const open = !el.classList.contains('open');
  document.querySelectorAll('.legend-ctrl.open, .layers-ctrl.open').forEach((o) => {
    o.classList.remove('open'); o.querySelector('button').setAttribute('aria-expanded', 'false');
  });
  el.classList.toggle('open', open);
  btn.setAttribute('aria-expanded', String(open));
}

// ---- layers: a button under Legend that turns map layers on and off ---------------------------
const LAYER_GROUPS = [
  { label: 'Water at high tide',
    ids: [...baseLevelLayers, ...stepLayers, ...chronicLevelLayers, ...edgeLevelLayers].map((l) => l.id) },
  // Starts off. Toggled by opacity, not visibility, so a click still opens the parcel popup.
  { label: 'Parcels reached at high tide', ids: ['parcels-fill'], on: false,
    set: (on) => map.setPaintProperty('parcels-fill', 'fill-opacity', on ? 0.70 : 0) },
  { label: 'Parcel boundaries', ids: ['parcels-line'] },
  { label: 'Hatteras CDP outline', ids: ['cdp-line'] },
  { label: 'Basemap', ids: baseLayers.map((l) => l.id) },
];
class LayersControl {
  onAdd() {
    const el = document.createElement('div');
    el.className = 'maplibregl-ctrl maplibregl-ctrl-group layers-ctrl';
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.textContent = 'Layers';
    btn.setAttribute('aria-expanded', 'false');
    btn.setAttribute('aria-controls', 'layers-panel');
    btn.title = 'Turn map layers on or off';
    const panel = document.createElement('div');
    panel.className = 'layers';
    panel.id = 'layers-panel';
    for (const g of LAYER_GROUPS) {
      const lab = document.createElement('label');
      const box = document.createElement('input');
      box.type = 'checkbox';
      box.checked = g.on ?? true;
      box.addEventListener('change', () => {
        if (g.set) g.set(box.checked);
        else for (const id of g.ids) map.setLayoutProperty(id, 'visibility', box.checked ? 'visible' : 'none');
      });
      lab.append(box, g.label);
      panel.append(lab);
    }
    el.append(btn, panel);
    btn.addEventListener('click', () => togglePanel(el, btn));
    return el;
  }
  onRemove() {}
}
map.addControl(new LayersControl(), 'top-left');

// ---- aerial: a separate on/off button under Layers; imagery sits above the basemap, under the water ----
class AerialControl {
  onAdd() {
    const el = document.createElement('div');
    el.className = 'maplibregl-ctrl maplibregl-ctrl-group aerial-ctrl';
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.textContent = 'Aerial';
    btn.setAttribute('aria-pressed', 'false');
    btn.title = 'Show or hide aerial imagery (NC OneMap, February 2020)';
    btn.addEventListener('click', () => {
      const on = btn.getAttribute('aria-pressed') !== 'true';
      btn.setAttribute('aria-pressed', String(on));
      map.setLayoutProperty('imagery', 'visibility', on ? 'visible' : 'none');
      $('imagery-credit').hidden = !on;
    });
    el.append(btn);
    return el;
  }
  onRemove() {}
}
map.addControl(new AerialControl(), 'top-left');

// ---- scale bar: alternating black/white, numbered ticks 0-5, "Miles" centred below ----------
// Four alternating quarter sections, labelled only at 0, half and full. Full length is 1 mile at
// the default view; zoomed in it steps down (0.5, 0.2, 0.1 … mile) so the bar always fits.
const BAR_MILES = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2];
function drawScaleBar() {
  const lat = map.getCenter().lat;
  const mPerPx = 40075016.686 * Math.cos(lat * Math.PI / 180) / (512 * 2 ** map.getZoom());
  const pxPerMile = 1609.344 / mPerPx;
  const maxW = Math.min(340, map.getContainer().clientWidth * 0.45);
  const len = [...BAR_MILES].reverse().find((m) => m * pxPerMile <= maxW) ?? BAR_MILES[0];
  const w = len * pxPerMile / 4;
  const pad = 12, top = 19, h = 7;
  const width = 4 * w + 2 * pad;
  let svg = `<svg width="${width.toFixed(0)}" height="47" viewBox="0 0 ${width.toFixed(1)} 47">`;
  for (let i = 0; i < 4; i++) {
    svg += `<rect x="${(pad + i * w).toFixed(2)}" y="${top}" width="${w.toFixed(2)}" height="${h}" ` +
           `fill="${i % 2 ? '#fff' : '#000'}" stroke="#000" stroke-width="1"/>`;
  }
  for (const i of [0, 2, 4]) {
    const x = pad + i * w;
    const v = i === 0 ? '0' : String(+(i * len / 4).toFixed(4));
    svg += `<line x1="${x.toFixed(2)}" y1="${top - 3}" x2="${x.toFixed(2)}" y2="${top}" stroke="#000"/>` +
           `<text x="${x.toFixed(2)}" y="${top - 8}" text-anchor="middle">${v}</text>`;
  }
  svg += `<text x="${(width / 2).toFixed(1)}" y="${top + h + 14}" text-anchor="middle">Miles</text></svg>`;
  $('scale-bar').innerHTML = svg;
}
map.on('move', drawScaleBar);
map.on('moveend', writeHash);

// ---- controls ----------------------------------------------------------------------------
$('scenario').innerHTML = SCEN.map((sc) =>
  `<label title="${sc}"><input type="radio" name="scenario" value="${sc}"> ${SHORT[sc]}</label>`).join('');
const RULE_HINT = {
  building: 'A lot with a main building (largest footprint ≥ 20 m²) counts when water touches that building; a lot without one counts when new water reaches its land.',
  parcel: 'Upper bound: a lot counts when new water reaches any part of it (or its main building).',
};

function syncControls() {
  document.querySelector(`input[name=scenario][value="${state.scenario}"]`).checked = true;
  document.querySelector(`input[name=rule][value="${state.rule}"]`).checked = true;
  $('year').value = state.year;
  $('rule-hint').textContent = RULE_HINT[state.rule];
}

document.querySelectorAll('input[name=scenario]').forEach((el) => el.addEventListener('change', () => {
  state.scenario = el.value; update();
}));
document.querySelectorAll('input[name=rule]').forEach((el) => el.addEventListener('change', () => {
  state.rule = el.value; update();
}));
$('year').addEventListener('input', () => { state.year = +$('year').value; update(); });

// ---- play ------------------------------------------------------------------------------------
// Drawn icons, not ▶/❚❚ characters: phones render those as colour emoji.
const ICON_PLAY = '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M4 2.5 13.5 8 4 13.5z" fill="currentColor"/></svg>';
const ICON_PAUSE = '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><rect x="3.5" y="2.5" width="3" height="11" fill="currentColor"/><rect x="9.5" y="2.5" width="3" height="11" fill="currentColor"/></svg>';
let playTimer = null;
let speed = 1;
const tickMs = () => PLAY_MS / speed;
function setPlaying(on) {
  clearInterval(playTimer);
  playTimer = null;
  $('play').innerHTML = on ? ICON_PAUSE : ICON_PLAY;
  $('play').setAttribute('aria-label', on ? 'Pause' : 'Play');
  if (!on) { announce(); return; }
  if (state.year >= Y1) { state.year = Y0; update(); }
  playTimer = setInterval(() => {
    if (state.year >= Y1) { setPlaying(false); return; }
    state.year += 1; update();
  }, tickMs());
}
$('play').addEventListener('click', () => setPlaying(!playTimer));

// Speed button: 0.5× → 1× → 2× → 4× → 0.5×. A change while playing takes effect at once.
function showSpeed() {
  $('speed').textContent = `${speed}×`;
  $('speed').setAttribute('aria-label', `Playback speed ${speed}×. Click to change.`);
}
$('speed').addEventListener('click', () => {
  speed = SPEEDS[(SPEEDS.indexOf(speed) + 1) % SPEEDS.length];
  showSpeed();
  if (playTimer) setPlaying(true);
});
showSpeed();

// ---- counter -------------------------------------------------------------------------------
// The total, the breakdown table and the chart's year line glide to each new year. While playing the
// glide is linear and lasts exactly one tick, so they move continuously instead of jumping and pausing.
const CATS = ['improved', 'vacant', 'exempt', 'all'];
$('breakdown').innerHTML =
  `<thead><tr><th></th><th>Parcels</th><th>Value</th></tr></thead><tbody>` +
  CATS.map((c) => `<tr class="${c === 'all' ? 'total' : ''}"><td>${c === 'all' ? 'All parcels' : CAT_LABEL[c]}</td>` +
    `<td id="bd-n-${c}"></td><td id="bd-v-${c}"></td></tr>`).join('') + '</tbody>';

function counterTarget() {
  const i = state.year - Y0;
  const t = app.totals[state.scenario][state.rule].chronic;
  return { year: state.year, ...Object.fromEntries(CATS.flatMap((c) => [[`n_${c}`, t[c].parcels[i]], [`v_${c}`, t[c].value[i]]])) };
}
let shown = null, tween = null, markerYear = state.year;
function drawCounter(v) {
  $('counter-value').textContent = fmtUSD(v.v_all);
  $('counter-sub').textContent = `${fmtN(Math.round(v.n_all))} parcels · ${SHORT[state.scenario]} scenario`;
  for (const c of CATS) {
    $(`bd-n-${c}`).textContent = fmtN(Math.round(v[`n_${c}`]));
    $(`bd-v-${c}`).textContent = fmtM(v[`v_${c}`]);
  }
  markerYear = v.year;
  chart.draw();
}
// Screen readers hear the settled value, not every gliding frame, and nothing while playing.
function announce(target = counterTarget()) {
  $('counter-live').textContent = playTimer ? '' :
    `${fmtUSD(target.v_all)} in ${state.year}, ${fmtN(target.n_all)} parcels, ${state.scenario} scenario`;
}
function updateCounter() {
  const target = counterTarget();
  $('counter-year').textContent = state.year;
  announce(target);
  cancelAnimationFrame(tween);
  const from = shown ?? target, t0 = performance.now();
  const dur = REDUCED_MOTION || !shown ? 0 : playTimer ? tickMs() : 350;
  const ease = playTimer ? (k) => k : (k) => 1 - (1 - k) ** 3;
  const step = (t) => {
    const k = dur ? Math.min(1, (t - t0) / dur) : 1;
    const e = ease(k);
    shown = Object.fromEntries(Object.keys(target).map((key) => [key, from[key] + (target[key] - from[key]) * e]));
    drawCounter(shown);
    if (k < 1) tween = requestAnimationFrame(step);
  };
  step(t0);
  if (dur) tween = requestAnimationFrame(step);
}

// ---- chart ----------------------------------------------------------------------------------
const yearMarker = {
  id: 'yearMarker',
  afterDatasetsDraw(chart) {
    const x = chart.scales.x.getPixelForValue(markerYear - Y0);
    const { top, bottom } = chart.chartArea;
    const ctx = chart.ctx;
    ctx.save();
    ctx.strokeStyle = '#000'; ctx.lineWidth = 1; ctx.setLineDash([3, 3]);
    ctx.beginPath(); ctx.moveTo(x, top); ctx.lineTo(x, bottom); ctx.stroke();
    ctx.restore();
  },
};
Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
Chart.defaults.font.size = 12;
Chart.defaults.color = '#333';
const chart = new Chart($('chart'), {
  type: 'line',
  data: { labels: app.years, datasets: [] },
  options: {
    animation: false, maintainAspectRatio: false,
    interaction: { mode: 'index', intersect: false },
    elements: { point: { radius: 0, hoverRadius: 3 }, line: { tension: 0 } },
    scales: {
      x: { ticks: { maxRotation: 0, autoSkip: false,
                    callback: (v, i) => (app.years[i] % 25 === 0 ? app.years[i] : '') },
           grid: { display: false } },
      y: { stacked: true, beginAtZero: true, ticks: { callback: (v) => (v === 0 ? '' : '$' + v) },
           grid: { color: '#eee' } },
    },
    plugins: {
      legend: { position: 'bottom', labels: { boxWidth: 14, boxHeight: 10,
        filter: (item) => item.datasetIndex < 3 } },
      tooltip: { callbacks: { label: (c) => `${c.dataset.tip || c.dataset.label}: $${c.parsed.y.toFixed(1)}M` } },
    },
    onClick: (e, els, c) => {
      const i = c.scales.x.getValueForPixel(e.x);
      if (i >= 0 && i < app.years.length) { state.year = app.years[Math.round(i)]; update(); }
    },
  },
  plugins: [yearMarker],
});

let chartKey = null;
function updateChart() {
  if (chartKey === state.scenario + state.rule) return;   // year only: the counter glide redraws the year line
  chartKey = state.scenario + state.rule;
  const tt = (sc) => app.totals[sc][state.rule];
  const sum = (sc, k) => app.years.map((_, i) =>
    tt(sc).chronic.all[k][i] / 1e6);
  const others = SCEN.filter((sc) => sc !== state.scenario);
  chart.data.datasets = [
    { label: 'Land', data: sum(state.scenario, 'land'), stack: 'main', fill: 'origin',
      backgroundColor: COLORS.land, borderColor: '#b39c5e', borderWidth: 1 },
    { label: 'Building', data: sum(state.scenario, 'bldg'), stack: 'main', fill: '-1',
      backgroundColor: COLORS.bldg, borderColor: '#6b4f28', borderWidth: 1 },
    ...others.map((sc, k) => ({
      label: k === 0 ? 'Other scenarios (total)' : SHORT[sc], tip: `${SHORT[sc]} (total)`,
      data: sum(sc, 'value'), stack: 'o' + k, fill: false,
      borderColor: 'rgba(0,0,0,0.3)', borderWidth: 1, backgroundColor: 'rgba(0,0,0,0)',
    })),
  ];
  $('chart-scenario').textContent = SHORT[state.scenario];
  chart.update();
}

// ---- water + parcels ----------------------------------------------------------------------
let shownLevel = null;
function showLevel(lv) {
  if (lv === shownLevel) return;
  for (const [kind, { prop, on }] of Object.entries(LEVEL_PAINT)) {
    if (shownLevel != null) map.setPaintProperty(lvId(kind, shownLevel), prop, 0);
    map.setPaintProperty(lvId(kind, lv), prop, on);
  }
  shownLevel = lv;
}

// Feature-state 'reached' per parcel; only parcels whose status changed are touched.
let PCOL = null;
const reached = new Set();
parcelTableReady.then((t) => {
  parcelTable = t;
  PCOL = Object.fromEntries(t.columns.map((c, i) => [c, i]));
  if (map.isStyleLoaded()) updateParcels();
});
function updateParcels() {
  if (!parcelTable) return;   // applied when the table arrives
  const col = PCOL[fyKey('c')];
  for (const r of parcelTable.rows) {
    const id = r[PCOL.id], on = r[col] != null && r[col] <= state.year;
    if (on === reached.has(id)) continue;
    map.setFeatureState({ source: 'overlays', sourceLayer: 'parcels', id }, { reached: on });
    if (on) reached.add(id); else reached.delete(id);
  }
}

function updateMap() {
  const i = state.year - Y0;
  const h = app.heights[state.scenario];
  const ch = h.chronic_level[i];
  app.steps.forEach((s, k) => map.setPaintProperty(`water-step-${k}`, 'fill-opacity', s <= ch + 1e-6 ? STEP_ALPHA : 0));
  showLevel(+ch.toFixed(1));
  updateParcels();
  $('height-main').innerHTML =
    `High tide <b>${h.chronic_ft[i].toFixed(2)} ft</b>`;
  $('height-hint').textContent = `Above MHHW (1983–2001); +${h.rise_cm[i].toFixed(0)} cm since 2005`;
}

function update() {
  state.year = Math.max(Y0, Math.min(Y1, state.year));
  $('year-label').textContent = state.year;
  syncControls();
  if (map.isStyleLoaded()) updateMap();
  updateCounter();
  updateChart();
  if (popup.isOpen() && popupFeature) showPopup(popupFeature, popup.getLngLat());
  writeHash();
}

// ---- popup ------------------------------------------------------------------------------
const popup = new maplibregl.Popup({ maxWidth: '330px', closeButton: true });
let popupFeature = null;
const BASIS = {
  'main building': 'its main building',
  'land (no building)': 'its land (no building)',
  'land (no footprint)': 'its land (built lot, no footprint found)',
};

function status(p, sc = state.scenario) {
  if ((p[fyKey('c', sc)] ?? 9999) <= state.year) return ['chronic', 'reached at high tide'];
  return ['dry', 'not reached at high tide'];
}

function showPopup(f, lngLat) {
  const p = f.properties;
  const [tier, txt] = status(p);
  const fy = (v) => (v == null ? 'after 2100' : v);
  const rows = SCEN.map((sc) =>
    `<tr class="${sc === state.scenario ? 'cur' : ''}"><td>${SHORT[sc]}</td>` +
    `<td class="num">${fy(p[fyKey('c', sc)])}</td></tr>`).join('');
  const judged = state.rule === 'building' ? `Judged by ${BASIS[p.basis] || p.basis}.`
                                           : 'Judged by any part of the lot (upper bound).';
  popup.setLngLat(lngLat).setHTML(
    `<div class="pp"><h3>${p.addr || 'No address'}</h3>` +
    `<div class="meta">PIN ${p.pin} · ${p.cls}</div>` +
    `<table><tr><th>Land</th><td class="num">${fmtUSD(p.land)}</td></tr>` +
    `<tr><th>Building</th><td class="num">${fmtUSD(p.bldg)}</td></tr>` +
    `<tr><th>Land + building</th><td class="num"><b>${fmtUSD(p.val)}</b></td></tr></table>` +
    `<div class="meta" style="margin-top:6px">${state.year}, ${SHORT[state.scenario]}: ` +
    `${tier === 'dry' ? '' : `<span class="dot ${tier}"></span>`}${txt}. ${judged}</div>` +
    `<table class="fy"><tr><th>Scenario</th><th class="num">First year reached at high tide</th></tr>${rows}</table></div>`,
  ).addTo(map);
  popupFeature = f;
  map.setFilter('parcel-selected', ['==', ['get', 'id'], p.id]);
}
popup.on('close', () => { popupFeature = null; map.setFilter('parcel-selected', ['==', ['get', 'id'], -1]); });

map.on('click', 'parcels-fill', (e) => showPopup(e.features[0], e.lngLat));
map.on('mouseenter', 'parcels-fill', () => { map.getCanvas().style.cursor = 'pointer'; });
map.on('mouseleave', 'parcels-fill', () => { map.getCanvas().style.cursor = ''; });

// ---- CSV of affected parcels -------------------------------------------------------------
const csvCell = (v) => {
  const s = v == null ? '' : String(v);
  return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
};
$('download').addEventListener('click', async () => {
  await parcelTableReady;
  const col = Object.fromEntries(parcelTable.columns.map((c, i) => [c, i]));
  const header = ['PIN', 'Address', 'Category', 'Class', 'Land value', 'Building value', 'Land + building value',
    'Judged by', ...SCEN.map((sc) => `First year at high tide (${sc})`)];
  const out = [header];
  for (const r of parcelTable.rows) {
    const p = Object.fromEntries(parcelTable.columns.map((c, i) => [c, r[i]]));
    const [tier] = status(p);
    if (tier === 'dry') continue;
    out.push([p.pin, p.addr, p.cat, p.cls, p.land, p.bldg, p.val,
      state.rule === 'building' ? p.basis : 'any part of lot',
      ...SCEN.map((sc) => p[fyKey('c', sc)] ?? 'after 2100')]);
  }
  const blob = new Blob([out.map((r) => r.map(csvCell).join(',')).join('\r\n') + '\r\n'], { type: 'text/csv' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `hatteras_affected_${CODE[state.scenario]}_${state.year}_${state.rule}.csv`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  toast(`${out.length - 1} parcels downloaded`);
});

// ---- toast / sources ------------------------------------------------------------------------
function toast(msg) {
  const t = $('toast');
  t.textContent = msg; t.classList.add('show');
  setTimeout(() => t.classList.remove('show'), 1800);
}
$('sources-btn').addEventListener('click', () => {
  const box = $('sources');
  box.hidden = !box.hidden;
  $('sources-btn').setAttribute('aria-expanded', String(!box.hidden));
});

// ---- start -----------------------------------------------------------------------------------
map.on('load', () => { updateMap(); drawScaleBar(); document.body.dataset.ready = '1'; });
update();
drawScaleBar();
