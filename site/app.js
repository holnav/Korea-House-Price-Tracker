// 집값 트래커 — 정적 파일만으로 동작한다. 데이터 형식은 scripts/build_*.py 참고.
const PYEONG = 3.305785;      // 1평(㎡)
const NET_RATIO = 0.75;       // 공급면적 대비 전용면적 추정 비율
const FEW = 5;                // 이보다 거래가 적으면 주의를 표시한다
const MIN_GROWTH = 3;         // 상승률은 양쪽 기간 모두 이만큼 거래가 있어야 계산한다
const MAX_PERIOD = 24;        // 평균 기간의 최댓값(개월). build_prices.py의 RECENT와 같다
const APT_ZOOM = 13;          // 단지는 이만큼 확대했을 때부터 그린다
const $ = (id) => document.getElementById(id);

const saved = (() => { try { return JSON.parse(localStorage.getItem("hpt")) || {}; } catch { return {}; } })();
const DEFAULTS = { basis: "net", period: 3, range: 36, metric: "price", gap: 12, side: 408 };
const valid = {
  basis: (v) => ["net", "gross"].includes(v),
  period: (v) => Number.isInteger(v) && v >= 1 && v <= MAX_PERIOD,
  range: (v) => [12, 36, 60, 120, 999].includes(v) || (/^\d{6}$/.test(v?.from) && /^\d{6}$/.test(v?.to)),   // 개월 수 또는 {from, to}
  metric: (v) => ["price", "growth", "peak"].includes(v),
  gap: (v) => Number.isInteger(v) && v >= 1 && v <= 600,   // 몇 개월 전과 견줄지
  side: (v) => Number.isFinite(v),
};
const state = { level: "sido", split: false, pyeong: typeof saved.pyeong === "string" ? saved.pyeong : "25", sel: { type: "nation" } };
for (const k in DEFAULTS) state[k] = valid[k](saved[k]) ? saved[k] : DEFAULTS[k];
const save = () => { try { localStorage.setItem("hpt", JSON.stringify(Object.fromEntries(["pyeong", ...Object.keys(DEFAULTS)].map((k) => [k, state[k]])))); } catch { /* 저장 불가 환경 */ } };

// ---------- 데이터 ----------
const cache = new Map();
let version = "";
function load(path) {
  if (!cache.has(path)) {
    const p = fetch(`data/${path}${version && `?v=${version}`}`).then((r) => {
      if (!r.ok) throw new Error(`${path} (${r.status})`);
      return r.json();
    });
    p.catch(() => cache.delete(path));
    cache.set(path, p);
  }
  return cache.get(path);
}

let meta, nation;
const regions = new Map();    // 코드 → {code, name, level, parent, box, kids}
const NATION = { code: "0", name: "전국", level: "nation", parent: null, box: [33.1, 125.8, 38.6, 129.7], kids: [], index: 0 };

function indexRegions(raw) {
  regions.set("0", NATION);
  const put = (level, code, name, parent, box) => {
    // 일반구가 없는 시군구는 city와 sgg 코드가 같다. 하나로 합쳐 쓴다.
    if (regions.has(code)) return;
    const r = { code, name, level, parent: regions.get(parent), box, kids: [], index: regions.size };
    regions.set(code, r);
    r.parent.kids.push(r);
  };
  for (const [c, n, b] of raw.sido) put("sido", c, n, "0", b);
  for (const [c, n, p, b] of raw.city) put("city", c, n, p, b);
  for (const [c, n, p, b] of raw.sgg) put("sgg", c, n.split(" ").pop(), p, b);
  for (const [c, n, p, b] of raw.emd) put("emd", c, n, p, b);
}
const lineage = (r) => { const out = []; for (let x = r; x; x = x.parent) out.unshift(x); return out; };
const fullName = (r) => lineage(r).slice(1).map((x) => x.name).filter((n, i, a) => n !== a[i - 1]).join(" ");
const sidoOf = (r) => lineage(r)[1].code;

/** 지역의 최근 24개월 [월, 건수, 평당가×10, 비교 거래, ...] 배열. 지도와 목록에 쓴다. */
async function regionSeries(r) {
  if (r.level === "emd") return (await load(`prices/emd/${sidoOf(r)}.json`))[r.code] || [];
  return nation[r.level][r.code] || [];
}

/** 고른 지역이나 단지의 전체 기간 배열. 골랐을 때 그 부분만 불러온다. */
async function fullSeries(sel, r) {
  if (sel.type === "apt") return (await load(`prices/hist/apt/${sel.sgg}.json`))[sel.id] || [];
  if (r.level === "nation") return (await load("prices/hist/nation.json"))["0"];
  const path = r.level === "emd" ? `emd/${r.parent.code}` : sidoOf(r);
  return (await load(`prices/hist/${path}.json`))[r.code] || [];
}

/** from 이상 to 미만 달의 평균 평당가(만원)와 건수 */
function stat(series, from, to = Infinity) {
  let n = 0, sum = 0, linked = 0;
  for (let i = 0; i < series.length; i += 4) {
    if (series[i] >= from && series[i] < to) { n += series[i + 1]; sum += series[i + 1] * series[i + 2]; linked += series[i + 3]; }
  }
  return { n, linked, unit: n ? toUnit(sum / n) : null };
}
/** 저장된 값(전용 기준 만원/평 × 10)을 고른 평수 기준의 평당가로 */
const toUnit = (v) => (v / 10) * (state.basis === "gross" ? NET_RATIO : 1);
const recent = (series) => stat(series, meta.months.length - state.period);

// 평당가 추이는 scripts/price_index.py가 같은 단지·같은 면적의 가격 변화를 이어 만든 것 하나뿐이다.
// 큰 숫자 = 그 추이의 최근 평균, 그래프 = 그 추이, 상승률 = 그 추이의 두 기간 평균의 비율이라 서로 어긋나지 않는다.
const maxGap = () => Math.max(1, meta.months.length - state.period);
const gapNow = () => Math.min(state.gap, maxGap());
/** 견주는 두 기간의 길이. 겹치면 변화가 작아 보이므로 간격보다 길지 않게 한다. */
const span = (gap) => Math.min(state.period, gap);
const canCompare = (gap) => meta.months.length >= gap + span(gap);
const gapName = (gap) => (gap % 12 ? `${gap}개월` : `${gap / 12}년`);

/** 지역의 상승률은 scripts/build_prices.py가 미리 계산해 둔다. 지역 번호 순서로 늘어선 0.1% 단위 값이다. */
const loadGrowth = async (gap) => (canCompare(gap) ? (await load(`prices/growth/${gap}.json`))[span(gap) - 1].split(",") : []);
const pickGrowth = (table, r) => (table[r.index] ? +table[r.index] / 10 : null);

/** 단지의 상승률. 지역은 같은 계산을 build_prices.py가 미리 해 둔다. */
function aptGrowth(series, gap) {
  if (!canCompare(gap)) return null;
  const len = meta.months.length, k = span(gap);
  const now = stat(series, len - k, len), old = stat(series, len - gap - k, len - gap);
  return now.linked >= MIN_GROWTH && old.linked >= MIN_GROWTH ? (now.unit / old.unit - 1) * 100 : null;
}
/** 고점 대비: 지금 평균이, 같은 길이로 낸 평균 가운데 가장 높았던 때보다 얼마나 낮은지. {g: %, end: 고점이 끝나는 달} */
const loadPeak = async () => ((await load("prices/peak.json"))[state.period - 1] || "").split(",");
function peakOf(series) {
  const len = meta.months.length, k = state.period, sums = [[0, 0, 0]];
  for (let m = 0, i = 0; m < len; m++) {
    const [n, sum, linked] = sums[m];
    if (series[i] === m) { sums.push([n + series[i + 1], sum + series[i + 1] * series[i + 2], linked + series[i + 3]]); i += 4; } else sums.push([n, sum, linked]);
  }
  let best = null, now = null, end = 0;
  for (let e = k; e <= len; e++) {
    const a = sums[e], b = sums[e - k];
    now = a[2] - b[2] >= MIN_GROWTH ? (a[1] - b[1]) / (a[0] - b[0]) : null;
    if (now != null && (best == null || now > best)) { best = now; end = e; }
  }
  return now == null ? null : { g: (now / best - 1) * 100, end };
}
const signed = (g) => (g == null ? "거래 부족" : `${g > 0 ? "+" : g < 0 ? "−" : ""}${Math.abs(g).toFixed(1)}%`);

// ---------- 표기 ----------
const num = new Intl.NumberFormat("ko-KR");
const won = (man) => {          // 만원 → "11억 330만원"
  const v = Math.round(man), eok = Math.floor(v / 10000), rest = v % 10000;
  return eok ? `${num.format(eok)}억${rest ? ` ${num.format(rest)}만` : ""}원` : `${num.format(rest)}만원`;
};
const perPyeong = (u) => (u == null ? "거래 없음" : `${num.format(Math.round(u))}만원`);
const ym = (s) => `${s.slice(0, 4)}년 ${+s.slice(4)}월`;
const basisName = () => (state.basis === "net" ? "전용면적" : "공급면적(추정)");

function el(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k in e && k !== "list") e[k] = v;
    else e.setAttribute(k, v);
  }
  e.append(...kids.filter((x) => x != null && x !== false));
  return e;
}
function svg(tag, attrs = {}, text) {
  const e = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) k === "style" ? (e.style.cssText = v) : e.setAttribute(k, v);
  if (text != null) e.textContent = text;
  return e;
}

// ---------- 지도 ----------
const map = L.map("map", { renderer: L.canvas({ padding: 0.5 }), preferCanvas: true, zoomControl: false, minZoom: 6, maxZoom: 18,
  maxBounds: [[31, 121.5], [41, 134.5]], maxBoundsViscosity: 0.8, inertiaMaxSpeed: 1500 });   // 세게 끌어도 한국을 벗어나지 않게
L.control.zoom({ position: "topright", zoomInTitle: "확대", zoomOutTitle: "축소" }).addTo(map);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> · 경계: 국토교통부(브이월드)',
}).addTo(map);
// 고른 곳으로는 애니메이션 없이 바로 옮긴다. 확대·축소 애니메이션이 이미 진행 중이면 Leaflet이 이동 요청을 버리거나
// 끝날 때 원래 자리로 되돌리므로, 직후에 끝나는 애니메이션이 있으면 한 번 더 옮긴다.
let lastMove = null, moving = false;
function moveTo(bounds, options, again = false) {
  if (!again) lastMove = { bounds, options, until: performance.now() + 600 };
  moving = true;
  map.fitBounds(bounds, { ...options, animate: false });
  moving = false;
}
map.on("zoomend", () => {
  if (moving || !lastMove || performance.now() > lastMove.until) return;
  const { bounds, options } = lastMove;
  lastMove = null;
  setTimeout(() => moveTo(bounds, options, true));
});
const fit = (box) => moveTo([[box[0], box[1]], [box[2], box[3]]], { padding: [24, 24], maxZoom: 15 });
fit(NATION.box);

new ResizeObserver(() => map.invalidateSize({ pan: false })).observe($("map"));

const layer = L.layerGroup().addTo(map);
const shapes = new Map();     // 현재 지도에 그려진 코드 → 폴리곤
const outline = L.layerGroup().addTo(map);
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
let colors = {}, breaks = [];

/** arc 묶음을 구역별 위경도 고리로 푼다 */
function decode(topo, level) {
  if (!topo.lines) {
    topo.lines = topo.arcs.map((a) => {
      const pts = []; let x = 0, y = 0;
      for (let i = 0; i < a.length; i += 2) { x += a[i]; y += a[i + 1]; pts.push([y / 1e5, x / 1e5]); }
      return pts;
    });
  }
  return Object.entries(topo.regions[level]).map(([code, rings]) => [code, rings.map((ring) => ring.flatMap((i) => {
    const line = i < 0 ? [...topo.lines[~i]].reverse() : topo.lines[i];
    return line.slice(0, -1);
  }))]);
}

function readColors() {
  const set = (name, n) => Array.from({ length: n }, (_, i) => css(`--${name}${i}`));
  colors = { price: set("r", 6), growth: set("d", 8), peak: set("d", 5), flat: css("--flat"), edge: css("--edge"), ink: css("--ink"), none: css("--none"), noneEdge: css("--none-edge") };
}
/**
 * 색 구간은 시군구 분포로 정해 지역 단위가 함께 쓴다. 단위를 바꿔도 같은 색은 같은 값이다.
 * 단지 평당가는 한 동네 안에서 비교할 수 있도록 화면에 보이는 단지의 분포로 정한다.
 */
let localBreaks = false, changeTable = [];   // changeTable: 지역별 상승률 또는 고점 대비
async function computeBreaks() {
  localBreaks = false;
  if (state.metric === "price") {
    const sorted = (list) => list.filter((u) => u != null).sort((a, b) => a - b);
    let v = [], view = map.getBounds();
    if (drawn.level === "apt") v = sorted([...shapes.values()].filter((p) => view.intersects(p.getBounds())).map((p) => valueOf(p.item)));
    localBreaks = v.length >= 12;
    if (!localBreaks) v = sorted(Object.values(nation.sgg).map((s) => recent(s).unit));
    const cut = [1, 2, 3, 4, 5].map((i) => v[Math.floor((v.length * i) / 6)]);
    const unit = cut[4] - cut[0] >= 800 ? 100 : 10;
    breaks = cut.map((u) => Math.round(u / unit) * unit);
  } else {
    const peak = state.metric === "peak";
    changeTable = peak ? await loadPeak() : await loadGrowth(gapNow());
    const v = Object.keys(nation.sgg).map((c) => pickGrowth(changeTable, regions.get(c))).filter((g) => g != null).map(Math.abs).sort((a, b) => a - b);
    // 0을 경계로 오르면 빨강, 내리면 파랑. 정도는 밝기 네 단계로 나눈다.
    const top = (v[Math.floor(v.length * 0.85)] || 3) / 3;
    const k = [0.5, 1, 2, 3, 4, 5, 6, 8, 10, 15, 20, 30, 50].find((x) => x >= top) || 100;
    breaks = (peak ? [-3, -2, -1, 0] : [-3, -2, -1, 0, 1, 2, 3]).map((n) => n * k);
  }
}
const valueOf = (it) => (state.metric === "price" ? recent(it.series).unit : it.change());
const lineWeight = () => (drawn.level !== "emd" ? 1 : map.getZoom() >= 11 ? 1 : map.getZoom() >= 9 ? 0.5 : 0.15);   // 멀리서 볼 때 선이 색을 덮지 않게
const fillOf = (v) => (v == null ? colors.none
  : state.metric === "growth" && Math.abs(v) < 0.05 ? colors.flat   // 0.0%로 보이는 값은 오른 것도 내린 것도 아니다
  : colors[state.metric][breaks.filter((b) => (state.metric === "peak" && b === 0 ? v > -0.05 : v >= b)).length]);
// 값이 없는 곳도 어디에 있는지 보이고 누를 수 있게 회색으로 칠한다
const style = (v) => ({ color: v == null && drawn.level === "apt" ? colors.noneEdge : colors.edge, weight: lineWeight(), opacity: 0.9,
  fillColor: fillOf(v), fillOpacity: v == null ? 0.32 : state.metric === "price" ? 0.72 : 0.8 });
map.on("zoomend", () => { if (drawn.level === "emd") { const w = lineWeight(); for (const p of shapes.values()) p.setStyle({ weight: w }); } });
const shownLevel = () => (state.level === "city" && state.split ? "sgg" : state.level);

/** it = {key, rings, title, series, change(), go} */
function addShape(it) {
  if (shapes.has(it.key)) return;
  const p = L.polygon(it.rings, style(valueOf(it)));
  p.item = it;
  p.bindTooltip(() => {
    const s = recent(it.series), price = `${perPyeong(s.unit)}${s.unit == null ? "" : " /평"}`;
    const lead = state.metric === "price" ? price : state.metric === "growth" ? `${gapName(gapNow())}간 ${signed(it.change())}` : peakText(it.change());
    return el("div", {}, el("b", {}, lead), it.title, state.metric === "price" ? "" : ` · ${price}`, s.n ? ` · ${num.format(s.n)}건` : "");
  }, { sticky: true, direction: "top", offset: [0, -8] });
  p.on("click", () => select({ ...it.go }, { move: false }).catch(fail));
  p.on("mouseover", () => p.setStyle(valueOf(it) == null ? { fillOpacity: 0.55 } : { fillOpacity: 0.95 }));
  p.on("mouseout", () => p.setStyle(style(valueOf(it))));
  shapes.set(it.key, p);
  layer.addLayer(p);
}
function addRegions(pairs, seriesOf) {
  for (const [code, rings] of pairs) {
    addShape({ key: code, rings, title: fullName(regions.get(code)), series: seriesOf[code] || [],
      change: () => pickGrowth(changeTable, regions.get(code)), go: { type: "region", code } });
  }
}

// ---------- 단지 땅 모양 ----------
const peakText = (g) => (g == null ? "거래 부족" : g > -0.05 ? "지금이 고점" : `고점보다 ${signed(g)}`);
/** 지금 고른 색 기준(상승률 또는 고점 대비)의 값 */
const aptChange = (series) => (state.metric === "peak" ? peakOf(series)?.g ?? null : aptGrowth(series, gapNow()));
const hasAptGeo = (sgg) => meta.aptGeo.includes(sgg);
function aptRings(geo, row) {
  return (geo[row[6]] || []).map((a) => {
    const pts = []; let x = 0, y = 0;
    for (let i = 0; i < a.length; i += 2) { x += a[i]; y += a[i + 1]; pts.push([y / 1e6, x / 1e6]); }
    return pts;
  });
}
const aptKey = (sgg, id) => `${sgg}/${id}`;

const boxBounds = (b) => [[b[0], b[1]], [b[2], b[3]]];
let drawn = { level: "", metric: "" }, drawing = 0;
async function draw() {
  const level = shownLevel(), full = state.metric !== "price", job = ++drawing;
  const stale = () => job !== drawing;
  const near = level !== "apt" || map.getZoom() >= APT_ZOOM;
  $("hint").hidden = near;
  if (drawn.level !== level || drawn.metric !== state.metric || !near) {
    layer.clearLayers(); shapes.clear(); drawn = { level, metric: state.metric };
  }
  const view = map.getBounds();
  if (level === "apt" && near) {
    await Promise.all(meta.aptGeo.filter((sgg) => view.intersects(boxBounds(regions.get(sgg).box))).map(async (sgg) => {
      const [geo, rows, hist] = await Promise.all([load(`geo/apt/${sgg}.json`), load(`prices/apt/${sgg}.json`), full && load(`prices/hist/apt/${sgg}.json`)]);
      if (stale()) return;
      // 같은 땅에 옛 단지와 새 단지가 겹치면 최근에 거래된 쪽이 위에 오게 한다
      for (const row of [...rows].sort((a, b) => (a[5].at(-4) ?? -1) - (b[5].at(-4) ?? -1))) {
        const rings = aptRings(geo, row);
        if (rings.length) addShape({ key: aptKey(sgg, row[0]), rings, title: `${row[1]} (${row[3]})`, series: row[5],
          change: () => aptChange(hist?.[row[0]] || []), go: { type: "apt", sgg, id: row[0] } });
      }
    }));
  } else if (level === "emd") {
    // 읍면동은 화면에 걸친 시도만 불러온다
    await Promise.all(NATION.kids.filter((s) => view.intersects(boxBounds(s.box))).map(async (s) => {
      const [topo, prices] = await Promise.all([load(`geo/emd/${s.code}.json`), load(`prices/emd/${s.code}.json`)]);
      if (!stale() && !shapes.has(Object.keys(topo.regions.emd)[0])) addRegions(decode(topo, "emd"), prices);
    }));
  } else if (level !== "apt") {
    const topo = await load("geo/nation.json");
    if (!stale()) addRegions(decode(topo, level), nation[level]);
  }
  if (stale()) return;
  if (level === "apt" || styledApt) await restyle();   // 단지 단위는 색 구간과 범례가 달라서, 들어가고 나올 때 새로 맞춘다
  drawOutline();
}
function drawOutline() {
  outline.clearLayers();
  const { sel } = state;
  const p = sel.type === "region" ? shapes.get(sel.code) : sel.type === "apt" ? shapes.get(aptKey(sel.sgg, sel.id)) || shapes.get(sel.emd) : null;
  // 고른 단지는 다른 단위의 지도를 보고 있어도 표시한다
  const rings = sel.type === "apt" && sel.rings?.length ? sel.rings : p?.getLatLngs();
  if (rings) for (const [c, w] of [[colors.edge, 7], [colors.ink, 3]]) outline.addLayer(L.polygon(rings, { color: c, weight: w, fill: false, interactive: false }));
}
/** "26.7~12 / 25.7~12" 처럼 견준 두 기간 */
function comparedMonths(gap) {
  const len = meta.months.length, k = span(gap), short = (m) => `${m.slice(2, 4)}.${+m.slice(4)}`;
  const part = (end) => { const a = meta.months[end - k], b = meta.months[end - 1]; return a === b ? short(a) : `${short(a)}~${a.slice(0, 4) === b.slice(0, 4) ? +b.slice(4) : short(b)}`; };
  return canCompare(gap) ? `${part(len - gap)} → ${part(len)}` : "자료 부족";
}
/** 색 기준이나 기간이 바뀌었을 때 구간·색·범례를 새로 맞춘다 */
let styledApt = false;
async function restyle() {
  styledApt = drawn.level === "apt";
  await computeBreaks();
  if (drawn.metric === state.metric) for (const p of shapes.values()) p.setStyle(style(valueOf(p.item)));
  const ramp = colors[state.metric], { metric } = state;
  const nd = el("i", { className: "none" });
  $("legend").className = `legend ${state.metric}`;
  $("legend").replaceChildren(metric === "growth" ? `${gapName(gapNow())}간 상승률(%) · ${comparedMonths(gapNow())}` : metric === "peak" ? `고점 대비(%) · ${ym(meta.months[0])} 이후 고점` : `평당가(만원, ${state.basis === "net" ? "전용" : "공급 추정"})${localBreaks ? " · 보이는 단지끼리 비교" : ""}`,
    el("div", {}, ...ramp.map((c) => { const i = el("i"); i.style.background = c; return i; })),
    el("div", { className: "ticks" }, ...breaks.map((b) => el("span", {}, metric === "growth" && b > 0 ? `+${b}` : metric === "peak" && b === 0 ? "고점" : num.format(b)))),
    el("div", { className: "nd" }, nd, metric === "price" ? "거래 없음" : "거래 부족", drawn.level === "apt" ? " · 평균 기간을 늘리면 줄어듭니다" : ""));
}
map.on("moveend", () => { if (meta && (drawn.level === "emd" || drawn.level === "apt")) draw().catch(fail); });

// ---------- 선택 ----------
async function select(sel, { move = true, push = true } = {}) {
  state.sel = sel;
  const region = sel.type === "nation" ? NATION : regions.get(sel.type === "apt" ? sel.sgg : sel.code);
  let target = region;
  if (sel.type === "apt") {
    const row = (await load(`prices/apt/${sel.sgg}.json`)).find((a) => a[0] === sel.id);
    if (state.sel !== sel) return;
    if (!row) { select({ type: "region", code: sel.sgg }); return; }
    sel.row = row; sel.emd = row[2];
    target = regions.get(row[2]) || region;
    sel.rings = hasAptGeo(sel.sgg) ? aptRings(await load(`geo/apt/${sel.sgg}.json`), row) : [];
    if (state.sel !== sel) return;
  }
  if (move) {
    // 고른 곳이 지도에서 구분되어 보이도록 단위를 맞춘다
    if (sel.rings?.length) state.level = "apt";
    else if (target.level !== "nation") {
      state.level = target.level === "sgg" ? "city" : target.level;
      if (target.level !== "emd") state.split = target.level === "sgg";
    }
    syncControls();
    if (sel.rings?.length) moveTo(L.latLngBounds(sel.rings.flat()), { padding: [90, 90], maxZoom: 16 });
    else fit(target.box);
  }
  if (push) {
    const hash = sel.type === "nation" ? "" : sel.type === "apt" ? `#a=${sel.sgg}/${encodeURIComponent(sel.id)}` : `#r=${sel.code}`;
    if (location.hash !== hash) history.pushState(null, "", hash || location.pathname + location.search);
  }
  await Promise.all([draw(), renderPanel(true)]);
}
function fromHash() {
  const h = decodeURIComponent(location.hash.slice(1));
  if (h.startsWith("r=") && regions.has(h.slice(2))) return { type: "region", code: h.slice(2) };
  const m = /^a=(\d{5})\/(.+)$/.exec(h);
  if (m && regions.has(m[1])) return { type: "apt", sgg: m[1], id: m[2] };
  return { type: "nation" };
}

// ---------- 정보 패널 ----------
async function renderPanel(top) {
  const sel = state.sel, panel = $("panel");
  const isApt = sel.type === "apt";
  const region = sel.type === "nation" ? NATION : regions.get(isApt ? sel.emd || sel.sgg : sel.code);
  const series = await fullSeries(sel, region);
  const list = isApt ? null : await childList(region);
  const table = isApt ? null : await loadGrowth(state.metric === "growth" ? gapNow() : 12);
  if (state.sel !== sel) return;

  const now = recent(series);
  const gap = state.metric === "growth" ? gapNow() : 12;
  const peak = peakOf(series);
  const change = isApt ? aptGrowth(series, gap) : pickGrowth(table, region);
  const crumbs = lineage(region).slice(0, isApt ? undefined : -1);

  const parts = [
    crumbs.length > 0 && el("nav", { className: "crumb", "aria-label": "상위 지역" }, ...crumbs.flatMap((r, i) => [
      i > 0 && el("span", { "aria-hidden": "true" }, "›"),
      el("button", { type: "button", onclick: () => select(r === NATION ? { type: "nation" } : { type: "region", code: r.code }) }, r.name)])),
    el("h2", {}, isApt ? sel.row[1] : region.name),
    isApt && !sel.rings.length && meta.aptGeo.length > 0 && el("p", { className: "sub" }, "지번으로 땅 모양을 찾지 못해 지도에는 동을 표시합니다."),
    isApt && el("p", { className: "sub" }, [sel.row[3], sel.row[4] && `${sel.row[4]}년 준공`].filter(Boolean).join(" · ")),
    el("p", { className: "herolabel" }, `평균 평당가 · ${basisName()} 기준`),
  ];
  if (now.unit == null) {
    parts.push(el("p", { className: "hero", style: "font-size:28px" }, "최근 거래 없음"),
      el("p", { className: "facts" }, `최근 ${state.period}개월 동안 신고된 아파트 매매가 없습니다.${series.length ? " 평균 기간을 늘리거나 아래 추이를 확인하세요." : ""}`));
  } else {
    parts.push(el("p", { className: "hero" }, num.format(Math.round(now.unit)), el("span", {}, "만원/평")),
      el("p", { className: "facts" }, `최근 ${state.period}개월 `, el("b", {}, `${num.format(now.n)}건`), " 평균",
        change != null && ` · ${gapName(gap)} 전보다 `, change != null && el("b", {}, Math.abs(change) < 0.05 ? "변동 없음" : `${change > 0 ? "▲" : "▼"} ${Math.abs(change).toFixed(1)}%`)));
    if (change != null) parts.push(el("p", { className: "sub" }, `${comparedMonths(gap)}의 평균 평당가를 비교했습니다.`));
    if (peak) {
      const a = meta.months[peak.end - state.period], b = meta.months[peak.end - 1], short = (m) => `${m.slice(2, 4)}.${+m.slice(4)}`;
      parts.push(el("p", { className: "facts" }, peak.g > -0.05 ? `${state.period}개월 평균으로는 ${ym(meta.months[0])} 이후 지금이 가장 높습니다.` : `고점(${a === b ? short(a) : `${short(a)}~${short(b)}`})보다 `,
        peak.g > -0.05 ? "" : el("b", {}, `▼ ${Math.abs(peak.g).toFixed(1)}%`)));
    }
    if (now.n < FEW) parts.push(el("p", { className: "note" }, `거래가 ${now.n}건뿐이라 평균이 실제 시세와 다를 수 있습니다.`));
    if (state.period <= meta.open.length) parts.push(el("p", { className: "note" }, "신고가 아직 들어오는 중인 달만으로 낸 평균이라 앞으로 바뀔 수 있습니다."));
    parts.push(calculator(now.unit));
  }
  if (series.length) parts.push(...trend(series));
  if (list) parts.push(...list);
  panel.replaceChildren(...parts.filter(Boolean));
  if (top) panel.scrollTop = 0;
  drawCharts();
  document.title = `${isApt ? sel.row[1] : region.name} · 집값 트래커`;
}

function calculator(unit) {
  const out = el("output"), hint = el("p");
  const input = el("input", { type: "number", min: "1", max: "1000", step: "any", inputMode: "decimal", value: state.pyeong, "aria-label": "평수" });
  const update = () => {
    const p = parseFloat(input.value);
    const ok = p > 0 && p <= 1000;
    out.textContent = ok ? won(p * Math.round(unit)) : "평수를 입력하세요";
    hint.textContent = !ok ? "" : state.basis === "net"
      ? `전용 ${num.format(+(p * PYEONG).toFixed(1))}㎡. 흔히 말하는 34평은 공급 기준이라 전용으로는 약 25평입니다.`
      : `공급 ${num.format(+(p * PYEONG).toFixed(1))}㎡. 전용률 75%로 환산한 추정값입니다.`;
  };
  input.addEventListener("input", () => { state.pyeong = input.value; save(); update(); });
  update();
  return el("div", { className: "calc" }, el("label", {}, input, `평 × ${num.format(Math.round(unit))}만원`), out, hint);
}

async function childList(region) {
  const { metric } = state, moved = metric !== "price", n = gapNow();
  let title, rows;
  if (region.level === "emd") {
    const sgg = region.parent.code;
    const [apts, hist] = await Promise.all([load(`prices/apt/${sgg}.json`), moved && load(`prices/hist/apt/${sgg}.json`)]);
    title = "아파트 단지";
    rows = apts.filter((a) => a[2] === region.code).map((a) => ({ name: a[1], sub: a[4] ? `${a[4]}년 준공` : a[3], s: recent(a[5]),
      g: moved ? aptChange(hist[a[0]] || []) : null, go: { type: "apt", sgg, id: a[0] } }));
  } else {
    title = "하위 지역";
    const table = !moved ? null : metric === "peak" ? await loadPeak() : await loadGrowth(n);
    rows = await Promise.all(region.kids.map(async (r) => ({ name: r.name, s: recent(await regionSeries(r)),
      g: moved ? pickGrowth(table, r) : null, go: { type: "region", code: r.code } })));
  }
  if (!rows.length) return region.level === "emd" ? [el("h3", {}, title), el("p", { className: "muted" }, "거래된 아파트 단지가 없습니다.")] : null;
  // 고점 대비는 많이 내린 곳부터, 나머지는 높은 곳부터
  const rank = (r) => (moved ? (metric === "peak" && r.g != null ? -r.g : r.g) : r.s.unit) ?? -Infinity;
  rows.sort((a, b) => rank(b) - rank(a) || (b.s.unit ?? 0) - (a.s.unit ?? 0));
  const ul = el("ul", { className: "list" });
  const figures = (r) => (moved ? [metric === "peak" && r.g > -0.05 && r.g != null ? "고점" : signed(r.g), perPyeong(r.s.unit)] : [perPyeong(r.s.unit), r.s.n ? `${num.format(r.s.n)}건` : `최근 ${state.period}개월`]);
  const show = (from, to) => ul.append(...rows.slice(from, to).map((r) => {
    const [main, small] = figures(r);
    return el("li", {}, el("button", { type: "button", onclick: () => select(r.go).catch(fail) },
      el("span", {}, r.name, r.sub && el("small", {}, r.sub)), el("span", { className: "v" }, main, el("small", {}, small))));
  }));
  show(0, 20);
  const more = rows.length > 20 && el("button", { type: "button", className: "more", onclick: () => { show(20); more.remove(); } }, `${num.format(rows.length - 20)}곳 더 보기`);
  return [el("h3", {}, `${title} ${num.format(rows.length)}곳 `, el("span", { className: "muted", style: "font-weight:400" }, metric === "growth" ? `${gapName(n)}간 상승률 높은 순` : metric === "peak" ? "고점보다 많이 내린 순" : "평당가 높은 순")), ul, more];
}

// ---------- 그래프 ----------
let chartData = null;
const RANGES = [[12, "1년"], [36, "3년"], [60, "5년"], [120, "10년"], [999, "전체"]];

function trend(series) {
  const box = el("div", { className: "chart", id: "chart" }), extra = el("div");
  const title = el("h3", {}), len = meta.months.length, firstMonth = meta.months[0], lastMonth = meta.months.at(-1);
  // 자료가 아직 그만큼 없는 기간의 버튼은 보이지 않게 한다
  const usable = RANGES.filter(([n]) => n < len || n === 999);
  const isCustom = () => typeof state.range === "object";
  const preset = () => (usable.find(([n]) => n === state.range) || usable.at(-1))[0];
  /** 그래프에 보일 [첫 달, 마지막 달] 번호 */
  function bounds() {
    if (!isCustom()) return [Math.max(0, len - preset()), len - 1];
    const clamp = (m) => (m < firstMonth ? 0 : m > lastMonth ? len - 1 : meta.months.indexOf(m));
    return [clamp(state.range.from), clamp(state.range.to)];
  }
  const custom = el("div", { className: "custom" });
  function drawCustom() {
    custom.hidden = !isCustom();
    if (custom.hidden) return;
    const [from, to] = bounds().map((i) => meta.months[i]);
    const picker = (which, value) => {
      const change = (m) => {
        const next = { from, to, [which]: m < firstMonth ? firstMonth : m > lastMonth ? lastMonth : m };
        // 시작이 끝보다 늦어지면 다른 쪽을 따라오게 한다
        if (next.from > next.to) next[which === "from" ? "to" : "from"] = next[which];
        state.range = next; save(); drawCustom(); render();
      };
      const name = which === "from" ? "시작" : "끝";
      const option = (v, text, now) => el("option", { value: v, selected: v === now }, text);
      const list = [...new Set(meta.months.map((m) => m.slice(0, 4)))];
      return [
        el("select", { "aria-label": `${name} 연도`, onchange: (e) => change(e.target.value + value.slice(4)) }, ...list.map((v) => option(v, `${v}년`, value.slice(0, 4)))),
        el("select", { "aria-label": `${name} 월`, onchange: (e) => change(value.slice(0, 4) + e.target.value) },
          ...Array.from({ length: 12 }, (_, i) => String(i + 1).padStart(2, "0")).filter((m) => value.slice(0, 4) + m >= firstMonth && value.slice(0, 4) + m <= lastMonth).map((m) => option(m, `${+m}월`, value.slice(4)))),
      ];
    };
    custom.replaceChildren(...picker("from", from), "부터", ...picker("to", to), "까지");
  }
  const choice = (value, name, checked, onchange) => el("label", {}, el("input", { type: "radio", name: "range", value, checked, onchange }), el("span", {}, name));
  const seg = el("fieldset", { className: "seg small" }, el("legend", {}, "그래프 기간"),
    ...usable.map(([n, name]) => choice(String(n), name, !isCustom() && n === preset(), () => { state.range = n; save(); drawCustom(); render(); })),
    choice("custom", "직접", isCustom(), () => { const [a, b] = bounds(); state.range = { from: meta.months[a], to: meta.months[b] }; save(); drawCustom(); render(); }));

  function render() {
    // 5년이 넘으면 석 달씩 묶는다.
    const [from, to] = bounds(), quarterly = to - from + 1 > 60;
    const slots = [], byMonth = new Map();
    meta.months.forEach((m, i) => {
      if (i < from || i > to) return;
      const y = m.slice(0, 4), q = Math.ceil(+m.slice(4) / 3), key = quarterly ? `${y}Q${q}` : m;
      let slot = slots.at(-1);
      if (slot?.key !== key) slots.push(slot = { key, year: +y, first: quarterly ? q === 1 : m.endsWith("01"), i: slots.length, label: quarterly ? `${y}년 ${q}분기` : ym(m), n: 0, sum: 0, unit: null, open: false });
      if (meta.open.includes(i)) slot.open = true;
      byMonth.set(i, slot);
    });
    for (let i = 0; i < series.length; i += 4) {
      const p = byMonth.get(series[i]);
      if (p) { p.n += series[i + 1]; p.sum += series[i + 1] * series[i + 2]; }
    }
    for (const p of slots) if (p.n) p.unit = toUnit(p.sum / p.n);
    title.textContent = quarterly ? "분기별 평균 평당가" : "월별 평균 평당가";
    chartData = { points: slots, box, width: 0 };
    if (!slots.some((p) => p.n)) {
      chartData = null;
      box.replaceChildren(el("p", { className: "muted" }, "이 기간에는 거래가 없습니다."));
      extra.replaceChildren();
      return;
    }
    const body = el("tbody", {}, ...slots.toReversed().map((p) => el("tr", {}, el("td", {}, p.label + (p.open ? " *" : "")), el("td", {}, p.unit == null ? "–" : perPyeong(p.unit)), el("td", {}, `${num.format(p.n)}건`))));
    extra.replaceChildren(...[slots.some((p) => p.open && p.n) && el("p", { className: "sub" }, "점선 구간은 거래 신고가 아직 들어오는 중이라 바뀔 수 있습니다."),
      el("details", {}, el("summary", {}, "표로 보기"), el("table", {}, el("thead", {}, el("tr", {}, el("th", {}, quarterly ? "계약 분기" : "계약월"), el("th", {}, "평당가"), el("th", {}, "거래"))), body))].filter(Boolean));
    drawCharts();
  }
  drawCustom();
  render();
  return [el("div", { className: "charthead" }, title, seg), custom, box, extra];
}
function niceStep(range, count) {
  const raw = range / count, mag = 10 ** Math.floor(Math.log10(raw));
  return [1, 2, 2.5, 5, 10].map((k) => k * mag).find((s) => s >= raw);
}
function drawCharts() {
  const box = chartData?.box;
  if (!box?.isConnected) return;
  const { points } = chartData, W = box.clientWidth, H = 180, V = 64, GAP = 30, L0 = 54, R = 12, T = 14;
  if (!W) return;
  const total = T + H + GAP + V + 22, band = (W - L0 - R) / points.length;
  const x = (i) => L0 + band * (i + 0.5);
  const vals = points.filter((p) => p.unit != null);
  let lo = Math.min(...vals.map((p) => p.unit)), hi = Math.max(...vals.map((p) => p.unit));
  if (hi - lo < hi * 0.04) { lo -= hi * 0.03; hi += hi * 0.03; }
  const step = Math.max(1, niceStep(hi - lo, 4));
  lo = Math.max(0, Math.floor(lo / step) * step); hi = Math.ceil(hi / step) * step;
  const y = (u) => T + H - ((u - lo) / (hi - lo)) * H;
  const base = T + H + GAP + V, maxN = Math.max(...points.map((p) => p.n));
  const s = svg("svg", { width: W, height: total, viewBox: `0 0 ${W} ${total}`, role: "img", tabindex: 0,
    "aria-label": `평균 평당가와 거래 건수. 최저 ${perPyeong(Math.min(...vals.map((p) => p.unit)))}, 최고 ${perPyeong(Math.max(...vals.map((p) => p.unit)))}. 자세한 값은 아래 표에 있습니다.` });

  const open = points.filter((p) => p.open);
  if (open.length) s.append(svg("rect", { x: L0 + band * open[0].i, y: T, width: band * open.length, height: base - T, style: "fill:var(--wash)" }));
  for (let v = lo; v <= hi + 1e-6; v += step) {
    s.append(svg("line", { x1: L0, x2: W - R, y1: y(v), y2: y(v), style: "stroke:var(--grid)" }),
      svg("text", { x: L0 - 8, y: y(v) + 4, "text-anchor": "end" }, num.format(Math.round(v))));
  }
  // 거래가 없는 달을 건너뛰는 구간은 흐린 선으로 이어 실제 값이 있는 달과 구분한다
  const at2 = (p) => `${x(p.i).toFixed(1)} ${y(p.unit).toFixed(1)}`;
  let solid = "", faint = "", dashed = "";
  vals.forEach((p, k) => {
    const q = vals[k - 1];
    const step = q && p.i - q.i === 1;
    if (q && p.open) dashed += `M${at2(q)}L${at2(p)}`;   // 신고가 아직 들어오는 달로 이어지는 구간
    else if (q && !step) faint += `M${at2(q)}L${at2(p)}`;
    solid += `${step && !p.open ? "L" : "M"}${at2(p)}`;
  });
  const line = "fill:none;stroke:var(--accent);stroke-width:2;stroke-linejoin:round;stroke-linecap:round";
  s.append(svg("path", { d: faint, style: `${line};opacity:.35` }), svg("path", { d: dashed, style: `${line};stroke-dasharray:2 5` }), svg("path", { d: solid, style: line }));
  const last = vals.at(-1), sparse = vals.length < points.length * 0.8;
  for (const p of vals) {
    if (p === last || sparse) s.append(svg("circle", { cx: x(p.i), cy: y(p.unit), r: 4, style: "fill:var(--accent);stroke:var(--surface);stroke-width:2" }));
  }
  s.append(svg("text", { x: L0, y: T + H + GAP - 8 }, `거래 건수 (최대 ${num.format(maxN)}건)`));
  const bw = Math.min(24, Math.max(1.5, band - (band > 5 ? 2 : 1)));
  for (const p of points) {
    if (!p.n) continue;
    const h = Math.max(2, (p.n / maxN) * (V - 4)), r = Math.min(4, bw / 2, h), X = x(p.i) - bw / 2, Y = base - h;
    s.append(svg("path", { d: `M${X} ${base}V${Y + r}Q${X} ${Y} ${X + r} ${Y}H${X + bw - r}Q${X + bw} ${Y} ${X + bw} ${Y + r}V${base}Z`, style: "fill:var(--accent);opacity:.55" }));
  }
  s.append(svg("line", { x1: L0, x2: W - R, y1: base, y2: base, style: "stroke:var(--axis)" }));
  // 연도 이름이 겹치지 않을 만큼 띄워 쓴다
  const yearWidth = band * (points[0].label.includes("분기") ? 4 : 12);
  const every = [1, 2, 5, 10].find((k) => k * yearWidth >= 46) || 10;
  if (!points.some((p) => p.first && p.year % every === 0)) s.append(svg("text", { x: x(0), y: base + 16, "text-anchor": "start" }, points[0].label));
  for (const p of points) if (p.first && p.year % every === 0) s.append(svg("text", { x: Math.min(x(p.i), W - R - 14), y: base + 16, "text-anchor": p.i < 2 ? "start" : "middle" }, `${p.year}년`));

  const hair = svg("line", { y1: T, y2: base, style: "stroke:var(--ink2);visibility:hidden" });
  const dot = svg("circle", { r: 5, style: "fill:var(--accent);stroke:var(--surface);stroke-width:2;visibility:hidden" });
  s.append(hair, dot);
  const tip = el("div", { className: "tip", hidden: true });
  let at = points.length - 1;
  const show = (i) => {
    at = Math.max(0, Math.min(points.length - 1, i));
    const p = points[at];
    hair.setAttribute("x1", x(at)); hair.setAttribute("x2", x(at)); hair.style.visibility = "visible";
    dot.style.visibility = p.unit == null ? "hidden" : "visible";
    if (p.unit != null) { dot.setAttribute("cx", x(at)); dot.setAttribute("cy", y(p.unit)); }
    tip.replaceChildren(el("b", {}, p.unit == null ? "거래 없음" : perPyeong(p.unit)), `${p.label} · ${num.format(p.n)}건`);
    tip.hidden = false;
    const w = tip.offsetWidth;
    tip.style.left = `${x(at) + 12 + w > W ? x(at) - 12 - w : x(at) + 12}px`;
  };
  const hide = () => { tip.hidden = true; hair.style.visibility = dot.style.visibility = "hidden"; };
  const pick = (e) => show(Math.floor((e.clientX - s.getBoundingClientRect().left - L0) / band));
  s.addEventListener("pointermove", pick);
  s.addEventListener("pointerdown", pick);
  s.addEventListener("pointerleave", hide);
  s.addEventListener("focus", () => { if (s.matches(":focus-visible")) show(at); });
  s.addEventListener("blur", hide);
  s.addEventListener("keydown", (e) => {
    const k = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
    if (k) { e.preventDefault(); show(at + k); }
  });
  box.replaceChildren(s, tip);
  chartData.width = W;
}
new ResizeObserver(() => { if (chartData && chartData.box.clientWidth !== chartData.width) drawCharts(); }).observe($("panel"));

// ---------- 검색 ----------
const squash = (s) => s.toLowerCase().replace(/[\s·.,()-]/g, "");
let regionIndex = [], aptIndex = null, options = [], active = -1;
function buildAptIndex(raw) {
  aptIndex = [];
  for (const [sgg, list] of Object.entries(raw)) {
    const where = fullName(regions.get(sgg));
    for (const [id, name, umd] of list) aptIndex.push({ name, sub: `${where} ${umd}`, key: squash(name), full: squash(`${where} ${umd} ${name}`), go: { type: "apt", sgg, id } });
  }
}
function find(index, words, limit) {
  const whole = words.join(""), hits = [];
  for (const it of index) {
    if (!words.every((w) => it.full.includes(w))) continue;
    const tail = words.at(-1);
    if (!it.key.includes(tail) && !it.key.includes(whole)) continue;   // 상위 지역 이름만 맞는 항목은 뺀다
    hits.push([it.key === whole || it.key === tail ? 0 : it.key.startsWith(tail) ? 1 : 2, it.rank || 0, it.key.length, it]);
  }
  hits.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2]);
  return hits.slice(0, limit).map((h) => h[3]);
}
function renderResults() {
  const words = $("q").value.trim().split(/\s+/).map(squash).filter(Boolean), box = $("results");
  options = []; active = -1;
  if (!words.length) return closeResults();
  const groups = [["지역", find(regionIndex, words, 8)], ["아파트", aptIndex ? find(aptIndex, words, 30) : []]];
  const out = [];
  for (const [title, items] of groups) {
    if (!items.length) continue;
    out.push(el("h2", {}, title));
    for (const it of items) {
      const o = el("div", { className: "opt", role: "option", id: `o${options.length}`, "aria-selected": "false",
        onpointerdown: (e) => e.preventDefault(), onclick: () => choose(it) }, it.name, el("small", {}, it.sub));
      options.push([o, it]); out.push(o);
    }
  }
  if (!aptIndex) out.push(el("p", {}, "아파트 목록을 불러오는 중…"));
  else if (!out.length) out.push(el("p", {}, "찾는 지역이나 아파트가 없습니다. 거래 기록이 없는 단지는 나오지 않습니다."));
  box.replaceChildren(...out);
  box.hidden = false;
  $("q").setAttribute("aria-expanded", "true");
  if (options.length) mark(0);
}
function mark(i) {
  options[active]?.[0].setAttribute("aria-selected", "false");
  active = (i + options.length) % options.length;
  const o = options[active][0];
  o.setAttribute("aria-selected", "true");
  o.scrollIntoView({ block: "nearest" });
  $("q").setAttribute("aria-activedescendant", o.id);
}
function closeResults() {
  $("results").hidden = true;
  $("q").setAttribute("aria-expanded", "false");
  $("q").removeAttribute("aria-activedescendant");
}
function choose(it) { closeResults(); $("q").value = ""; $("q").blur(); select({ ...it.go }).catch(fail); }
function ensureAptIndex() {
  if (!aptIndex) load("prices/apt-index.json").then((raw) => {
    if (aptIndex) return;
    buildAptIndex(raw);
    if (!$("results").hidden) renderResults();
  }).catch(fail);
}
$("q").addEventListener("focus", () => { ensureAptIndex(); if ($("q").value) renderResults(); });
$("q").addEventListener("input", () => { ensureAptIndex(); renderResults(); });
$("q").addEventListener("blur", closeResults);
$("q").addEventListener("keydown", (e) => {
  if (e.key === "Escape") return closeResults();
  if (e.isComposing || $("results").hidden || !options.length) return;   // 한글 조합 중의 Enter는 무시
  if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); mark(active + (e.key === "ArrowDown" ? 1 : -1)); }
  if (e.key === "Enter") { e.preventDefault(); choose(options[active][1]); }
});

// ---------- 조작부 ----------
function syncControls() {
  document.querySelector(`[name=level][value=${state.level}]`).checked = true;
  document.querySelector(`[name=basis][value=${state.basis}]`).checked = true;
  $("split").checked = state.split;
  $("splitwrap").hidden = state.level !== "city";
  $("period").value = String(state.period);
  $("metric").value = state.metric;
  $("gapwrap").hidden = state.metric !== "growth";
  $("gap").max = maxGap();
  $("gap").value = gapNow();
  $("gapmax").textContent = `(최대 ${maxGap()})`;
  $("aptlevel").hidden = !meta.aptGeo.length;
}
$("level").addEventListener("change", (e) => {
  state.level = e.target.value; syncControls();
  // 고른 곳이 있으면 그 지역으로 다가가서 보여준다
  const { sel } = state, r = sel.type === "nation" ? null : regions.get(sel.type === "apt" ? sel.emd || sel.sgg : sel.code);
  if (state.level === "apt" && sel.type === "apt" && sel.rings.length) {
    if (map.getZoom() < APT_ZOOM) moveTo(L.latLngBounds(sel.rings.flat()), { padding: [90, 90], maxZoom: 16 });
  } else if (state.level === "apt" && r && map.getZoom() < APT_ZOOM) {
    map.setView(L.latLngBounds(boxBounds(r.box)).getCenter(), APT_ZOOM + 1, { animate: false });
  } else if (state.level === "emd" && r && r.level !== "emd" && map.getZoom() < map.getBoundsZoom(boxBounds(r.box))) fit(r.box);
  draw().catch(fail);
});
$("split").addEventListener("change", (e) => { state.split = e.target.checked; draw().catch(fail); });
const refilter = () => { save(); syncControls(); Promise.all([restyle().then(draw), renderPanel(false)]).catch(fail); };
$("metric").addEventListener("change", (e) => { state.metric = e.target.value; refilter(); });
$("gap").addEventListener("change", (e) => { state.gap = Math.min(maxGap(), Math.max(1, Math.round(+e.target.value) || DEFAULTS.gap)); refilter(); });
$("basis").addEventListener("change", (e) => { state.basis = e.target.value; refilter(); });
$("period").addEventListener("change", (e) => { state.period = Math.min(MAX_PERIOD, meta.months.length, Math.max(1, Math.round(+e.target.value) || DEFAULTS.period)); refilter(); });
function goHome() { state.level = "sido"; state.split = false; syncControls(); fit(NATION.box); return select({ type: "nation" }); }
$("home").addEventListener("click", () => goHome().catch(fail));
$("reset").addEventListener("click", () => {
  Object.assign(state, DEFAULTS);
  setSide(DEFAULTS.side); save(); syncControls();
  restyle().then(goHome).catch(fail);
});

// ---------- 사이드바 크기 ----------
const grip = $("grip");
function setSide(px) {
  const max = Math.max(300, Math.min(900, innerWidth - 360));
  state.side = Math.round(Math.max(300, px));
  const width = Math.min(max, state.side);   // 창이 좁아졌을 때만 줄이고, 고른 값은 기억한다
  document.documentElement.style.setProperty("--side", `${width}px`);
  grip.setAttribute("aria-valuenow", width); grip.setAttribute("aria-valuemax", max);
}
grip.addEventListener("pointerdown", (e) => { e.preventDefault(); grip.focus({ preventScroll: true }); grip.setPointerCapture(e.pointerId); document.body.classList.add("resizing"); });
grip.addEventListener("pointermove", (e) => { if (grip.hasPointerCapture(e.pointerId)) setSide(Math.min(e.clientX, innerWidth - 360)); });
grip.addEventListener("lostpointercapture", () => { document.body.classList.remove("resizing"); save(); });
grip.addEventListener("dblclick", () => { setSide(DEFAULTS.side); save(); });
grip.addEventListener("keydown", (e) => {
  const step = { ArrowLeft: -24, ArrowRight: 24 }[e.key];
  if (step) { e.preventDefault(); setSide(state.side + step); save(); }
});
addEventListener("resize", () => setSide(state.side));
setSide(state.side);
addEventListener("popstate", () => select(fromHash(), { push: false }).catch(fail));
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => { readColors(); restyle().then(drawOutline).catch(fail); });

function fail(e) {
  console.error(e);
  $("panel").replaceChildren(el("p", { className: "note" }, `데이터를 불러오지 못했습니다. 잠시 후 새로고침해 주세요. (${e.message})`));
}

async function start() {
  meta = await fetch("data/prices/meta.json", { cache: "no-cache" }).then((r) => { if (!r.ok) throw new Error("meta.json"); return r.json(); });
  version = meta.build;
  const [raw, prices] = await Promise.all([load("geo/regions.json"), load("prices/nation.json")]);
  nation = prices;
  indexRegions(raw);
  const rank = { sido: 0, city: 1, sgg: 2, emd: 3 };
  regionIndex = [...regions.values()].filter((r) => r !== NATION).map((r) => ({ name: r.name, sub: fullName(r), key: squash(r.name), full: squash(fullName(r)), rank: rank[r.level], go: { type: "region", code: r.code } }));
  $("sample").hidden = !meta.sample;
  $("foot").textContent = `${meta.sample ? "샘플 데이터" : "국토교통부 아파트 매매 실거래가"} · ${ym(meta.months[0])}~${ym(meta.months.at(-1))} · ${meta.updated} 갱신. 평당가는 같은 단지·같은 면적의 가격 변화를 이어 계산해, 그달에 비싼 집이 많이 팔렸는지에 따라 출렁이지 않게 한 값입니다. 해제된 거래와, 공공임대 매각처럼 한 단지를 한꺼번에 넘긴 거래 ${num.format(meta.bulk)}건은 제외했습니다.`;
  readColors(); syncControls(); await restyle();
  map.invalidateSize();
  const first = fromHash();
  if (first.type === "nation") fit(NATION.box);
  await select(first, { push: false });
}
start().catch(fail);
