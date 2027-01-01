/* ════════════════════════════════════════════════════════════════
   Solar Land Scout · Andalucía — app
   Datos: window.SOLAR_PROPERTIES (agente) + window.GRID_LINES /
   window.GRID_SUBS (WFS oficial Agencia Andaluza de la Energía).
   ════════════════════════════════════════════════════════════════ */
"use strict";

/* ───────── Constantes ───────── */
const VERDICT = {
  VIABLE:    { color: "#10b981", label: "VIABLE" },
  REVISAR:   { color: "#f59e0b", label: "REVISAR" },
  DESCARTAR: { color: "#f43f5e", label: "DESCARTAR" },
  "SIN ANALIZAR": { color: "#64748b", label: "SIN ANALIZAR" }, // falló una fuente: hay que verla igual
};
const cap = (s) => s.charAt(0) + s.slice(1).toLowerCase();
const VOLTAGE_STYLE = {
  "400 kV": { color: "#e11d48", weight: 2.6 },
  "220 kV": { color: "#f97316", weight: 2.2 },
  "132 kV": { color: "#a855f7", weight: 1.7 },
  "66 kV":  { color: "#0284c7", weight: 1.2 },
  "50 kV":  { color: "#14b8a6", weight: 1.1 },
};
const ANDALUCIA_BOUNDS = L.latLngBounds([35.85, -7.6], [38.8, -1.55]);

/* Origen de cada parcela (portal, subasta, CSV propio, demo) */
const SOURCE_META = {
  "idealista":    { label: "Idealista",   color: "#84cc16" },
  "fotocasa":     { label: "Fotocasa",    color: "#0ea5e9" },
  "pisos.com":    { label: "pisos.com",   color: "#f97316" },
  "milanuncios":  { label: "Milanuncios", color: "#a855f7" },
  "subastas-boe": { label: "Subasta BOE", color: "#dc2626" },
  "demo":         { label: "Demo",        color: "#6366f1" },
  "manual":       { label: "Manual",      color: "#64748b" },
};
const sinfo = (p) => SOURCE_META[p.source] || { label: p.source || "—", color: "#64748b" };

/* Precisión de la coordenada (honesta: de dónde sale y cuánto fiarse) */
const PREC = {
  verificada: { icon: "✅", color: "#10b981" },
  exacta:     { icon: "📍", color: "#10b981" },
  anuncio:    { icon: "📍", color: "#0ea5e9" },
  mejorada:   { icon: "📍", color: "#14b8a6" },
  aproximada: { icon: "≈",  color: "#f59e0b" },
};
const pinfo = (p) => PREC[p.precision] || PREC.aproximada;
const isExact = (p) => ["exacta", "verificada"].includes(p.precision);

/* Lo que se sabe de la ubicación, en una palabra (columna y filtro) */
const PLACE = {
  verificada: { icon: "✅", label: "Verificada", color: "#047857", title: "Parcela real del Catastro, comprobada" },
  exacta:     { icon: "📍", label: "Exacta", color: "#047857", title: "La coordenada es la de la parcela" },
  ambigua:    { icon: "❔", label: "Ambigua", color: "#7c3aed", title: "Hay varias parcelas posibles: elige tú" },
  aproximada: { icon: "≈",  label: "Aproximada", color: "#b45309", title: "El punto no es el de la parcela: veredicto provisional" },
};
const placeOf = (p) => isExact(p) ? p.precision : (p.verification || {}).status === "ambigua" ? "ambigua" : "aproximada";

const fmtEur = (v) => v == null ? "—" : new Intl.NumberFormat("es-ES", { maximumFractionDigits: 0 }).format(v) + " €";
const fmtNum = (v, d = 1) => v == null ? "—" : new Intl.NumberFormat("es-ES", { maximumFractionDigits: d }).format(v);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtUnit = (v, unit, d = 1) => v == null ? "—" : fmtNum(v, d) + unit;
const fmtScore = (v) => v == null ? "?" : String(Math.round(v));
/* Los enlaces salen de anuncios: solo se abre http(s), nunca «javascript:». */
const safeUrl = (u) => /^https?:\/\//i.test(u || "") ? u : "";
const vinfo = (p) => VERDICT[p.verdict] || { color: "#64748b", label: p.verdict || "—" };

/* ───────── Datos ───────── */
const PROPS = (window.SOLAR_PROPERTIES || []).map((p) => ({ ...p, url: safeUrl(p.url), match_url: safeUrl(p.match_url) }));
/* Punto débil: el criterio de menor puntuación (los que descartan, primero). */
function worstOf(p) {
  const cs = (p.criteria || []).filter((c) => c.score != null);
  return cs.find((c) => c.hard_fail) ||
    cs.reduce((a, c) => (a == null || c.score < a.score ? c : a), null);
}
for (const p of PROPS) p.worst = worstOf(p);

/* ───────── Aviso de datos de demostración ───────── */
if (window.SOLAR_DATASET === "demo") {
  const b = document.getElementById("demo-banner");
  if (b) b.hidden = false;
}

/* ───────── Cabecera: estadísticas ───────── */
function renderStats() {
  const viables = PROPS.filter((p) => p.verdict === "VIABLE");
  const mw = viables.reduce((s, p) => s + (p.mw || 0), 0);
  // La que no se pudo analizar no tiene nota: no entra en la media como un cero.
  const scored = PROPS.filter((p) => p.score != null);
  const avg = scored.length ? scored.reduce((s, p) => s + p.score, 0) / scored.length : null;
  document.getElementById("stats").innerHTML = `
    <div class="stat"><b>${PROPS.length}</b><span>terrenos</span></div>
    <div class="stat viable"><b>${viables.length}</b><span>viables</span></div>
    <div class="stat mw" title="Potencia que cabría en los terrenos viables"><b>${fmtNum(mw, 0)}</b><span>MW viables</span></div>
    <div class="stat"><b>${fmtNum(avg, 0)}</b><span>score medio</span></div>`;
}

/* ───────── Mapa ───────── */
const map = L.map("map", { zoomControl: false, preferCanvas: true });
L.control.zoom({ position: "bottomright" }).addTo(map);
map.fitBounds(ANDALUCIA_BOUNDS, { padding: [10, 10] });

/* Mapas base del Instituto Geográfico Nacional (WMTS público, CC BY 4.0, sin
   clave). El callejero va atenuado con CSS para que destaque la red eléctrica;
   la ortofoto PNOA sirve para ver el terreno real de cada parcela. */
const IGN_ATTR = 'Mapa base: <a href="https://www.scne.es/" target="_blank" rel="noopener">© IGN / CNIG</a> (CC BY 4.0)';
const GRID_ATTR = 'Red: <a href="https://www.agenciaandaluzadelaenergia.es/MapMiea/" target="_blank" rel="noopener">Agencia Andaluza de la Energía</a>';
const ignWmts = (service, layer, format) =>
  `https://www.ign.es/wmts/${service}?request=GetTile&service=WMTS&VERSION=1.0.0` +
  `&Layer=${layer}&Style=default&Format=${format}&TileMatrixSet=GoogleMapsCompatible` +
  "&TileMatrix={z}&TileRow={y}&TileCol={x}";
const BASEMAPS = {
  "Mapa (IGN)": L.tileLayer(ignWmts("ign-base", "IGNBaseTodo", "image/png"), {
    attribution: `${IGN_ATTR} · ${GRID_ATTR}`, maxZoom: 19, maxNativeZoom: 17,
    className: "basemap-muted",
  }),
  "Ortofoto (PNOA)": L.tileLayer(ignWmts("pnoa-ma", "OI.OrthoimageCoverage", "image/jpeg"), {
    attribution: `Ortofoto PNOA ${IGN_ATTR.replace("Mapa base: ", "")} · ${GRID_ATTR}`,
    maxZoom: 19,
  }),
};
BASEMAPS["Mapa (IGN)"].addTo(map);
L.control.layers(BASEMAPS, null, { position: "bottomright", collapsed: true }).addTo(map);

const canvas = L.canvas({ padding: 0.4 });

/* Líneas eléctricas agrupadas por tensión */
const lineLayers = {};
for (const [v, st] of Object.entries(VOLTAGE_STYLE)) {
  lineLayers[v] = L.geoJSON(
    { type: "FeatureCollection",
      features: (window.GRID_LINES?.features || []).filter((f) => f.properties.v === v) },
    {
      renderer: canvas,
      style: { color: st.color, weight: st.weight, opacity: 0.75 },
      onEachFeature: (f, layer) =>
        layer.bindTooltip(
          `<b>${esc(f.properties.n)}</b><br><small>${esc(f.properties.v)} · ${esc(f.properties.p)}</small>`,
          { sticky: true, className: "sub-tip" }),
    }
  ).addTo(map);
}

/* Subestaciones */
const subLayer = L.layerGroup(
  (window.GRID_SUBS || []).map((s) =>
    L.circleMarker([s.lat, s.lon], {
      renderer: canvas, radius: 4, color: "#1e293b", weight: 1.4,
      fillColor: "#f8fafc", fillOpacity: 1,
    }).bindTooltip(
      `<b>SE ${esc(s.n)}</b><br><small>${esc(s.lv || s.v)} kV · ${esc(s.o)}</small>`,
      { sticky: true, className: "sub-tip" })
  )
).addTo(map);

/* De lejos, los puntos pequeños: si no, tapan las líneas y las parcelas */
function sizeSubs() {
  const z = map.getZoom(), radius = z <= 8 ? 1.8 : z <= 10 ? 3 : 4;
  subLayer.eachLayer((m) => { m.setStyle({ weight: z <= 8 ? 0.9 : 1.4 }); m.setRadius(radius); });
}
sizeSubs();
map.on("zoomend", sizeSubs);

/* Conmutadores de capas */
{
  const wrap = document.getElementById("layer-toggles");
  const rows = [];
  for (const [v, st] of Object.entries(VOLTAGE_STYLE)) {
    const n = lineLayers[v].getLayers().length;
    rows.push(`<label class="layer-row" data-layer="${v}">
      <input type="checkbox" checked><span class="layer-swatch" style="border-color:${st.color}"></span>
      ${v}<span class="layer-count">${n}</span></label>`);
  }
  rows.push(`<label class="layer-row" data-layer="__subs">
    <input type="checkbox" checked><span class="layer-swatch dot"></span>
    Subestaciones<span class="layer-count">${(window.GRID_SUBS || []).length}</span></label>`);
  wrap.innerHTML = rows.join("");
  wrap.addEventListener("change", (e) => {
    const row = e.target.closest(".layer-row");
    const layer = row.dataset.layer === "__subs" ? subLayer : lineLayers[row.dataset.layer];
    e.target.checked ? map.addLayer(layer) : map.removeLayer(layer);
  });

}

/* Leyenda: solo lo que hay en el mapa */
function renderLegend() {
  const rows = Object.values(VERDICT).flatMap((v) => {
    const n = PROPS.filter((p) => p.verdict === v.label).length;
    if (!n && v.label === "SIN ANALIZAR") return [];
    return [`<div class="legend-row"><span class="legend-pin" style="background:${v.color}">${n}</span>
      ${cap(v.label)}<span class="layer-count">${n} terreno${n === 1 ? "" : "s"}</span></div>`];
  });
  if (PROPS.some((p) => !isExact(p))) rows.push(
    `<div class="legend-row small"><span class="legend-pin solid"></span>Relleno: parcela localizada</div>`,
    `<div class="legend-row small"><span class="legend-pin hollow"></span>Hueco: ubicación aproximada, veredicto provisional</div>`);
  if (PROPS.some((p) => (p.candidate || []).length)) rows.push(
    `<div class="legend-row small"><span class="legend-tag">N1</span>De las mejores: se busca su parcela real</div>`);
  document.getElementById("verdict-legend").innerHTML = rows.join("");
}

/* Marcadores de propiedades */
const markers = new Map();
/* Hueco = ubicación aproximada (veredicto provisional); relleno = parcela
   exacta o verificada. La marca N1/N2 señala los candidatos a verificación. */
const candLabel = (p) => (p.candidate || []).join("·");
const makeIcon = (p) => L.divIcon({
  className: "",
  html: `<div class="prop-marker${isExact(p) ? "" : " hollow"}${p.precision === "verificada" ? " verified" : ""}" data-id="${esc(p.id)}" style="--vc:${vinfo(p).color}">${fmtScore(p.score)}${candLabel(p) ? `<span class="cand">${esc(candLabel(p))}</span>` : ""}</div>`,
  iconSize: [34, 34], iconAnchor: [17, 17],
});
const markerTitle = (p) => `${p.title} · ${cap(vinfo(p).label)}${p.provisional ? " (provisional)" : ""} · Ubicación: ${p.precision_label || "aproximada"}`;
for (const p of PROPS) {
  const m = L.marker([p.lat, p.lon], {
    icon: makeIcon(p), title: markerTitle(p), alt: markerTitle(p), zIndexOffset: 1000,
  }).addTo(map);
  m.on("click", () => openDetail(p));
  markers.set(p.id, m);
}
document.getElementById("map").addEventListener("keydown", (e) => {
  const id = e.target.querySelector?.(":scope > .prop-marker")?.dataset.id;
  if (id == null || !["Enter", " "].includes(e.key)) return;
  e.preventDefault();
  openDetail(PROPS.find((p) => p.id === id));
});
const propBounds = () => L.latLngBounds(PROPS.map((p) => [p.lat, p.lon]));

/* Que se vean todos: muchos anuncios comparten punto (el centro del pueblo) y otros
   se pisan de lejos. Cada marcador ocupa el hueco libre más cercano a su sitio, en
   píxeles, y una línea lo une con su punto real. La coordenada no se toca nunca. */
const legLayer = L.layerGroup().addTo(map);
function spreadMarkers() {
  legLayer.clearLayers();
  const zoom = map.getZoom(), gap = zoom <= 8 ? 24 : 32;
  map.getContainer().classList.toggle("far", zoom <= 8);
  const cells = new Map(), cell = (v) => Math.floor(v / gap);
  const free = (x, y) => {
    for (let i = -1; i <= 1; i++) for (let j = -1; j <= 1; j++)
      for (const q of cells.get(`${cell(x) + i},${cell(y) + j}`) || [])
        if (Math.hypot(q[0] - x, q[1] - y) < gap - 0.5) return false;
    return true;
  };
  // Primero las exactas, y entre ellas las mejores: son las que se quedan en su sitio.
  const shown = PROPS.filter((p) => map.hasLayer(markers.get(p.id)))
    .sort((a, b) => isExact(b) - isExact(a) || (b.score ?? -1) - (a.score ?? -1));
  for (const p of shown) {
    const at = map.project([p.lat, p.lon], zoom);
    let { x, y } = at;
    for (let ring = 1; !free(x, y); ring++) {
      const n = 6 * ring, far = (ring * gap) / 3;
      for (let i = 0; i < n; i++) {
        const a = (2 * Math.PI * i) / n - Math.PI / 2;
        x = at.x + far * Math.cos(a);
        y = at.y + far * Math.sin(a);
        if (free(x, y)) break;
      }
    }
    const k = `${cell(x)},${cell(y)}`;
    (cells.get(k) || cells.set(k, []).get(k)).push([x, y]);
    const moved = Math.hypot(x - at.x, y - at.y) > 1;
    const to = moved ? map.unproject([x, y], zoom) : L.latLng(p.lat, p.lon);
    markers.get(p.id).setLatLng(to);
    if (moved) {
      const color = vinfo(p).color;
      L.polyline([[p.lat, p.lon], to], { renderer: canvas, color, weight: 1.5, opacity: 0.8, interactive: false }).addTo(legLayer);
      L.circleMarker([p.lat, p.lon], { renderer: canvas, radius: 3, color: "#fff", weight: 1, fillColor: color, fillOpacity: 1, interactive: false }).addTo(legLayer);
    }
  }
}
map.on("zoomend", spreadMarkers);

document.getElementById("btn-fit-andalucia").onclick = () => map.flyToBounds(ANDALUCIA_BOUNDS, { padding: [10, 10] });
const layersPanel = document.getElementById("layers-panel");
document.getElementById("btn-layers").onclick = (e) =>
  e.currentTarget.setAttribute("aria-expanded", layersPanel.classList.toggle("open"));
document.getElementById("btn-fit-props").onclick = () => {
  if (PROPS.length) map.flyToBounds(propBounds(), clearOfPanel(70));
};
/* Encuadre que deja los puntos fuera del panel de capas, si al lado queda mapa donde verlos. */
function clearOfPanel(pad) {
  const covered = layersPanel.offsetWidth ? map.getSize().x - layersPanel.offsetLeft : 0;
  const right = map.getSize().x - covered >= 400 ? covered : 0;
  return { paddingTopLeft: [pad, pad], paddingBottomRight: [right + (right ? pad / 2 : pad), pad] };
}

function highlightMarker(id) {
  document.querySelectorAll(".prop-marker.selected").forEach((el) => el.classList.remove("selected"));
  document.querySelector(`.prop-marker[data-id="${CSS.escape(String(id))}"]`)?.classList.add("selected");
}

/* ───────── Pestañas ───────── */
const VIEWS = ["map", "list", "locator"];
const views = Object.fromEntries(VIEWS.map((k) => [k, document.getElementById("view-" + k)]));
const tabs = Object.fromEntries(VIEWS.map((k) => [k, document.getElementById("tab-" + k)]));
let VIEW = "map";
const inList = () => VIEW === "list";
function showView(which) {
  VIEW = which;
  for (const k of VIEWS) {
    views[k].classList.toggle("active", k === which);
    tabs[k].classList.toggle("active", k === which);
    tabs[k].setAttribute("aria-selected", k === which);
  }
  // Enseguida, no al rato: con el mapa a tamaño cero, un flyTo da coordenadas NaN.
  if (which === "map") map.invalidateSize({ animate: false });
  syncURL();
}
for (const k of VIEWS) tabs[k].onclick = () => { if (k === "locator") closeDetail(); showView(k); };

/* ───────── Agente geolocalizador (requiere webapp/server.py) ───────── */
let AGENT_ON = false;         // hay servidor local: se puede verificar
let CLAUDE_ON = false;        // y además puede lanzar el agente (Claude Code)
let CURRENT_DETAIL = null;   // {p, fromList} de la ficha abierta
// El servidor del agente solo existe en local: en la web publicada no se busca.
const IS_LOCAL = ["localhost", "127.0.0.1"].includes(location.hostname);
(IS_LOCAL ? fetch("/api/health") : Promise.reject(new Error("sin servidor local")))
  .then((r) => r.json()).then((d) => {
  AGENT_ON = !!d.ok;
  CLAUDE_ON = !!d.agent;
  // si ya hay una ficha abierta (deep-link), re-pintarla con el botón
  if (AGENT_ON && CURRENT_DETAIL && detail.classList.contains("open")) {
    openDetail(CURRENT_DETAIL.p, { fromList: CURRENT_DETAIL.fromList });
  }
}).catch(() => { AGENT_ON = false; });

function toast(msg, ms = 7000) {
  let t = document.getElementById("toast");
  if (!t) {
    t = document.createElement("div");
    t.id = "toast";
    t.setAttribute("role", "status");
    document.body.appendChild(t);
  }
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(t._h);
  t._h = setTimeout(() => t.classList.remove("show"), ms);
}

/* Una verificación tarda minutos y mientras se puede mirar otra ficha: al acabar
   solo se repinta la suya si sigue abierta, y no se lanza dos veces la misma. */
const RUNNING = new Set();
async function refineLocation(p, ref = "") {
  if (RUNNING.has(p.id)) return;
  RUNNING.add(p.id);
  const open = () => CURRENT_DETAIL?.p === p && detail.classList.contains("open");
  const repaint = () => { if (open()) openDetail(p, { fromList: inList(), keepScroll: true }); };
  repaint();
  let d;
  try {
    const r = await fetch("/api/geolocate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(ref ? { id: p.id, ref } : { id: p.id }),
    });
    d = await r.json();
  } catch {
    toast("⚠ No se pudo contactar con el verificador. Arranca la web con: python webapp/server.py");
    return;
  } finally {
    RUNNING.delete(p.id);
    if (!d) repaint();
  }
  const name = open() ? "" : `${p.title}: `;
  if (!d.ok) {
    if (d.verification && !ref) p.verification = d.verification;
    toast(`🤷 ${name}${d.message}`);
  } else {
    Object.assign(p, d.prop, { url: safeUrl(d.prop.url) });
    p.worst = worstOf(p);
    if (candOf === p) clearCandidates();
    toast(`✅ ${name}${d.message}`);
  }
  const m = markers.get(p.id);
  if (m) { m.setIcon(makeIcon(p)); m.options.title = markerTitle(p); if (m.getElement()) m.getElement().title = markerTitle(p); }
  renderStats();
  renderLegend();
  fillPlaces();
  renderList();
  repaint();
  if (d.ok && open() && VIEW === "map") map.flyTo([p.lat, p.lon], Math.max(map.getZoom(), 13), { duration: 0.8 });
}

/* Candidatas de una ubicación ambigua, para compararlas en el mapa */
const candLayer = L.layerGroup().addTo(map);
let candOf = null; // de qué parcela son las chinchetas que se ven
function clearCandidates() {
  candLayer.clearLayers();
  candOf = null;
}
function showCandidates(p, focus) {
  clearCandidates();
  candOf = p;
  const pts = [];
  ((p.verification || {}).candidates || []).forEach((c, i) => {
    if (c.lat == null) return;
    pts.push([c.lat, c.lon]);
    L.marker([c.lat, c.lon], {
      zIndexOffset: 2000,
      icon: L.divIcon({ className: "", html: `<div class="cand-pin${i === focus ? " on" : ""}">${i + 1}</div>`, iconSize: [28, 28], iconAnchor: [14, 14] }),
    }).bindTooltip(`Candidata ${i + 1} · ${esc(c.ref)}`).on("click", () => openDetail(p)).addTo(candLayer);
  });
  const c = p.verification.candidates[focus];
  closeDetail();
  showView("map");
  if (c && c.lat != null) map.flyTo([c.lat, c.lon], 16, { duration: 0.9 });
  else if (pts.length) map.fitBounds(pts, clearOfPanel(60));
}

/* Evidencias de la verificación de ubicación (cascada o agente) */
const VER_STATUS = {
  verificada: "✅ Parcela verificada",
  rechazada: "⚠ Propuesta rechazada por la validación",
  no_encontrada: "🔎 Parcela no localizada",
  ambigua: "❔ Ubicación ambigua: elige a mano",
  error: "⚠ Verificador no disponible",
};
function verificationBlock(p) {
  const v = p.verification || {};
  if (!v.status) return "";
  const ref = v.ref_catastral || (v.status === "verificada" ? p.ref_catastral : "");
  const refLink = ref
    ? `<a href="https://www1.sedecatastro.gob.es/Cartografia/mapa.aspx?refcat=${encodeURIComponent(ref)}" target="_blank" rel="noopener">${esc(ref)}</a>`
    : "";
  const METHOD = { pruebas: "ficha de pruebas", "a mano": "elección a mano", repetido: "otro anuncio de la misma finca" };
  const AGENT = { agente: "agente", pistas: "pistas del agente + ficha de pruebas" };
  const who = AGENT[v.method] ? `${AGENT[v.method]}${v.model ? " · " + esc(v.model) : ""}` : (v.method ? METHOD[v.method] || "reglas + Catastro" : "");
  const sede = (r) => `<a href="https://www1.sedecatastro.gob.es/Cartografia/mapa.aspx?refcat=${encodeURIComponent(r)}" target="_blank" rel="noopener">${esc(r)}</a>`;
  const cands = (v.candidates || []).map((c, i) => `<li>
      <div class="cand-head">${sede(c.ref)} <small>${fmtNum(c.surface_m2 / 10000, 2)} ha${(c.names || [])[0] ? " · " + esc(c.names[0]) : ""}</small></div>
      ${(c.evidence || []).length ? `<small>${c.evidence.map((e) => esc(e.replace(/ \(×[\d.]+\)$/, ""))).join(" · ")}</small>` : ""}
      <div class="cand-act">
        ${c.lat != null ? `<button type="button" class="btn small" data-see="${i}">Ver en el mapa</button>` : ""}
        ${AGENT_ON ? `<button type="button" class="btn small" data-pick="${esc(c.ref)}"${RUNNING.has(p.id) ? " disabled" : ""}>Es esta</button>` : ""}
      </div></li>`).join("");
  const u = v.usage || {};
  const usage = u.turns ? `${u.turns} turnos · ${fmtNum((u.input_tokens || 0) / 1000, 1)}k tokens de entrada · ${fmtNum(u.agent_time_s, 0)} s` : "";
  const ev = (v.evidence || []).map((e) => `<li>${esc(e)}</li>`).join("");
  const why = (v.reasons || []).map((e) => `<li>${esc(e)}</li>`).join("");
  return `<div class="ver-block ${esc(v.status)}">
    <div class="ver-head"><b>${VER_STATUS[v.status] || esc(v.status)}</b>${who ? ` <small>· ${who}</small>` : ""}${v.confidence && v.status === "verificada" ? ` <small>· confianza ${esc(v.confidence)}</small>` : ""}</div>
    ${refLink ? `<div>${v.status === "verificada" ? "Referencia catastral" : "Propuesta rechazada"}: ${refLink}${v.moved_km != null ? ` · a ${fmtNum(v.moved_km)} km del punto del anuncio` : ""}</div>` : ""}
    ${(v.parcels || []).length > 1 ? `<div>Finca de ${v.parcels.length} parcelas: ${v.parcels.map(sede).join(" · ")}</div>` : ""}
    ${cands ? `<p class="hint">Ninguna destaca lo suficiente. Compáralas con el plano o las fotos del anuncio.</p><ol class="cand-list">${cands}</ol>` : ""}
    ${ev ? `<ul class="ver-ev">${ev}</ul>` : ""}
    ${why ? `<ul class="ver-ev bad">${why}</ul>` : ""}
    ${v.previous ? `<small>Antes de verificar: ${esc(v.previous.verdict)} ${fmtNum(v.previous.score, 1)}/100 (provisional)</small>` : ""}
    ${usage ? `<small class="ver-usage">${usage}</small>` : ""}
  </div>`;
}

/* ───────── Panel de detalle ───────── */
const detail = document.getElementById("detail");
const backdrop = document.getElementById("detail-backdrop");

function critColor(score) {
  if (score == null) return "var(--txt-3)"; // no puntúa (p. ej., inundación sin estudiar)
  return score >= 70 ? VERDICT.VIABLE.color : score >= 45 ? VERDICT.REVISAR.color : VERDICT.DESCARTAR.color;
}

let backTo = null; // lo que tenía el foco antes de abrir la ficha
function openDetail(p, { fromList = false, keepScroll = false } = {}) {
  const body = document.getElementById("detail-body");
  const scroll = keepScroll ? body.scrollTop : 0;
  if (!detail.classList.contains("open")) backTo = document.activeElement;
  const hadFocus = keepScroll && body.contains(document.activeElement);
  if (candOf && candOf !== p) clearCandidates();
  CURRENT_DETAIL = { p, fromList };
  const v = vinfo(p);
  const C = 2 * Math.PI * 40;
  const crits = (p.criteria || []).map((c) => `
    <div class="crit" style="--c:${critColor(c.score)};--p:${c.score == null ? 0 : Math.max(2, c.score)}%">
      <div class="crit-top"><b>${esc(c.name)}</b>
        ${c.hard_fail ? '<span class="hf">DESCARTA</span>' : ""}
        ${c.would_discard ? '<span class="hf soft" title="Descartaría si la ubicación aproximada fuera la real">DESCARTARÍA</span>' : ""}
        <span class="pts">${c.score == null ? "<small>no puntúa</small>" : fmtNum(c.score, 0) + "<small>/100</small>"}</span></div>
      <div class="crit-bar"><i></i></div>
      <small>${esc(c.detail)}${c.source ? " · <em>" + esc(c.source) + "</em>" : ""}</small>
    </div>`).join("");

  const notes = p.notes || [];
  const busy = RUNNING.has(p.id);

  body.innerHTML = `
    <div class="detail-hero">
      <span class="verdict-pill" style="--c:${v.color}">${esc(v.label)}</span>
      ${p.provisional ? `<span class="tag-chip warn" title="${isExact(p) ? "La parcela del Catastro no cuadra con el anuncio" : "Ubicación aproximada: lo que depende del punto no descarta"}">Provisional</span>` : ""}
      ${candLabel(p) ? `<span class="tag-chip" title="${(p.candidate || []).length > 1 ? "Doble candidato: bueno con y sin los criterios de ubicación" : "Candidato a verificación de ubicación"}">${(p.candidate || []).length > 1 ? "Doble candidato" : "Candidato " + esc(candLabel(p))}</span>` : ""}
      <span class="src-chip" style="--c:${sinfo(p).color}"><i></i>${esc(sinfo(p).label)}</span>
      <h2>${esc(p.title)}</h2>
      <p class="muni">${esc(p.municipality)}${p.province ? ` (${esc(p.province)})` : ""} · id ${p.url
        ? `<a href="${esc(p.url)}" target="_blank" rel="noopener">${esc(p.id)}</a>`
        : esc(p.id)}</p>
      <div class="geo-block">
        <span class="prec-chip" style="--c:${pinfo(p).color}">${pinfo(p).icon} Ubicación: ${esc(p.precision_label || "aproximada")}${p.refined && p.moved_km ? ` · movida ${fmtNum(p.moved_km)} km` : ""}</span>
        ${p.match_url ? `<a class="geo-link" href="${esc(p.match_url)}" target="_blank" rel="noopener">ver anuncio gemelo</a>` : ""}
      </div>
      ${verificationBlock(p)}
      ${(!isExact(p) && AGENT_ON)
        ? `<button class="btn geo-btn" id="btn-geo"${busy ? " disabled" : ""}>${busy ? '<span class="spin"></span> Verificando (puede tardar unos minutos)…' : "🛰 Verificar ubicación"}</button>
           <p class="geo-status hint">La coordenada no es la de la parcela. Se compara el anuncio con todas las parcelas del municipio${CLAUDE_ON ? " y, si no basta, un agente (Claude Code) busca más pistas" : ""}; si una destaca, el terreno se vuelve a puntuar allí.</p>`
        : ""}
      <div class="hero-grid">
        <div class="score-donut">
          <svg width="92" height="92" viewBox="0 0 92 92">
            <circle cx="46" cy="46" r="40" fill="none" stroke="#e7ecf5" stroke-width="9"/>
            <circle cx="46" cy="46" r="40" fill="none" stroke="${v.color}" stroke-width="9"
              stroke-linecap="round" stroke-dasharray="${(C * (p.score || 0)) / 100} ${C}"/>
          </svg>
          <div class="val"><span>${fmtNum(p.score, 1)}</span><small>score</small></div>
        </div>
        <div class="kpis">
          <div class="kpi"><b>${fmtEur(p.price_eur)}</b><span>precio</span></div>
          <div class="kpi"><b>${fmtUnit(p.size_ha, " ha")}</b><span>superficie</span></div>
          <div class="kpi"><b>${p.price_m2 != null ? fmtNum(p.price_m2, 2) + " €/m²" : "—"}</b><span>€ / m²</span></div>
          <div class="kpi"><b>${p.mw == null ? "—" : `~${fmtNum(p.mw)} MW`}</b><span>potencia</span></div>
          <div class="kpi"><b>${fmtUnit(p.grid_km, " km")}</b><span>a subestación</span></div>
          <div class="kpi"><b>${esc(p.grid_sub || "—")}${p.grid_kv ? " · " + esc(p.grid_kv) : ""}</b><span>punto de red</span></div>
        </div>
      </div>
    </div>
    ${crits ? `<div class="detail-section"><h4>Criterios de viabilidad</h4>${crits}</div>` : ""}
    ${notes.length ? `<div class="detail-section"><h4>Avisos</h4>
      <ul class="note-list">${notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul></div>` : ""}
    <div class="detail-cta">
      ${p.url ? `<a class="btn primary" href="${esc(p.url)}" target="_blank" rel="noopener">
        <svg viewBox="0 0 24 24"><path d="M14 3h7v7h-2V6.4l-9.3 9.3-1.4-1.4L17.6 5H14V3ZM5 5h6v2H7v10h10v-4h2v6H5V5Z"/></svg>Ver anuncio</a>` : ""}
      <button class="btn" id="btn-goto-map">
        <svg viewBox="0 0 24 24"><path d="M12 2a7 7 0 0 1 7 7c0 5.2-7 13-7 13S5 14.2 5 9a7 7 0 0 1 7-7Zm0 9.5A2.5 2.5 0 1 0 12 6.5a2.5 2.5 0 0 0 0 5Z"/></svg>Ver en mapa</button>
      <a class="btn" href="https://www.google.com/maps?q=${p.lat},${p.lon}" target="_blank" rel="noopener">
        <svg viewBox="0 0 24 24"><path d="M12 2 2 7l10 5 10-5-10-5Zm-10 8v7l10 5 10-5v-7l-10 5-10-5Z"/></svg>Google Maps</a>
      <button class="btn" id="btn-share" title="Copia un enlace directo a esta parcela">
        <svg viewBox="0 0 24 24"><path d="M16 5a3 3 0 1 1 .7 1.9l-5.8 3.3a3 3 0 0 1 0 3.6l5.8 3.3A3 3 0 1 1 16 19c0-.3 0-.6.1-.9l-5.8-3.3a3 3 0 1 1 0-5.6l5.8-3.3A3 3 0 0 1 16 5Z"/></svg>Copiar enlace</button>
    </div>`;

  document.getElementById("btn-goto-map").onclick = () => {
    closeDetail();
    showView("map");
    map.flyTo([p.lat, p.lon], Math.max(map.getZoom(), 13), { duration: 0.9 });
  };

  const geoBtn = document.getElementById("btn-geo");
  if (geoBtn) geoBtn.onclick = () => refineLocation(p);
  document.querySelectorAll("#detail-body [data-see]").forEach((b) => { b.onclick = () => showCandidates(p, +b.dataset.see); });
  document.querySelectorAll("#detail-body [data-pick]").forEach((b) => { b.onclick = () => refineLocation(p, b.dataset.pick); });

  document.getElementById("btn-share").onclick = async (e) => {
    const btn = e.currentTarget; // tras el await ya es null
    const url = location.href.split(/[?#]/)[0] + "?sel=" + encodeURIComponent(p.id);
    try {
      await navigator.clipboard.writeText(url);
      btn.innerHTML = "✓ Copiado";
    } catch {
      prompt("Copia el enlace:", url);
    }
  };

  detail.classList.add("open");
  detail.setAttribute("aria-hidden", "false");
  backdrop.classList.toggle("show", fromList);
  highlightMarker(p.id);
  body.scrollTop = scroll;
  if (!keepScroll || hadFocus) document.getElementById("detail-close").focus({ preventScroll: true });
  if (VIEW === "map") uncover(p);
  syncURL();
}
/* Que la ficha no tape el marcador que se acaba de pulsar */
function uncover(p) {
  const m = markers.get(p.id), room = map.getSize().x - detail.offsetWidth;
  if (!m || !map.hasLayer(m) || room < 200) return;
  const { x } = map.latLngToContainerPoint(m.getLatLng());
  if (x > room - 30 && x <= map.getSize().x) map.panBy([x - room / 2, 0]);
}
function closeDetail() {
  if (!detail.classList.contains("open")) return;
  if (detail.contains(document.activeElement) && backTo?.isConnected) backTo.focus({ preventScroll: true });
  detail.classList.remove("open");
  detail.setAttribute("aria-hidden", "true");
  backdrop.classList.remove("show");
  document.querySelectorAll(".prop-marker.selected").forEach((el) => el.classList.remove("selected"));
  syncURL();
}
document.getElementById("detail-close").onclick = closeDetail;
backdrop.onclick = closeDetail;
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDetail(); });

/* ───────── Listado: filtros + ordenación ───────── */
const F = { search: "", verdicts: new Set(Object.keys(VERDICT)), muni: "", source: "", place: "", scoreMin: 0, priceMax: null, pricem2Max: null, haMin: null, gridMax: null };
let SORT = { key: "score", dir: -1 };

/* Campos numéricos: id en listado, id en mapa, clave en F y parámetro de URL */
const NUM_FIELDS = [
  { ids: ["f-price", "mf-price"], key: "priceMax", q: "pmax" },
  { ids: ["f-pricem2", "mf-pricem2"], key: "pricem2Max", q: "pm2" },
  { ids: ["f-ha", "mf-ha"], key: "haMin", q: "hamin" },
  { ids: ["f-grid", "mf-grid"], key: "gridMax", q: "gmax" },
];

/* Persistencia de filtros en la URL (compartible, sobrevive a F5) */
function syncURL() {
  const q = new URLSearchParams(location.search);
  const setOrDel = (k, v, def = "") => (v && v !== def ? q.set(k, v) : q.delete(k));
  setOrDel("q", F.search);
  setOrDel("muni", F.muni);
  setOrDel("src", F.source);
  setOrDel("ubi", F.place);
  setOrDel("smin", F.scoreMin ? String(F.scoreMin) : "");
  for (const { key, q: qk } of NUM_FIELDS)
    setOrDel(qk, F[key] != null ? String(F[key]) : "");
  setOrDel("verd", F.verdicts.size === Object.keys(VERDICT).length ? "" : [...F.verdicts].join(",") || "ninguno");
  setOrDel("sort", SORT.key === "score" && SORT.dir === -1 ? "" : `${SORT.key}:${SORT.dir === 1 ? "asc" : "desc"}`);
  setOrDel("view", VIEW, "map");
  setOrDel("sel", detail.classList.contains("open") ? CURRENT_DETAIL?.p.id : "");
  history.replaceState(null, "", location.pathname + (q.toString() ? "?" + q : "") + location.hash);
}

/* chips de veredicto (en listado #f-verdicts y en mapa #mf-verdicts) */
for (const boxId of ["f-verdicts", "mf-verdicts"]) {
  const box = document.getElementById(boxId);
  if (!box) continue;
  box.innerHTML = Object.values(VERDICT)
    .filter((v) => v.label !== "SIN ANALIZAR" || PROPS.some((p) => p.verdict === v.label)).map((v) =>
    `<button class="v-chip on" data-v="${v.label}" style="--c:${v.color}">
      <span class="dotc"></span>${cap(v.label)}</button>`).join("");
  box.addEventListener("click", (e) => {
    const b = e.target.closest(".v-chip");
    if (!b) return;
    const v = b.dataset.v;
    F.verdicts.has(v) ? F.verdicts.delete(v) : F.verdicts.add(v);
    renderList();
  });
}

/* municipios y orígenes (poblamos los selects de ambas vistas) */
function fillSelect(ids, values, labelFn) {
  for (const id of ids) {
    const sel = document.getElementById(id);
    if (!sel) continue;
    values.forEach((val) => sel.insertAdjacentHTML(
      "beforeend", `<option value="${esc(val)}">${esc(labelFn(val))}</option>`));
  }
}
fillSelect(["f-muni", "mf-muni"],
  [...new Set(PROPS.map((p) => p.municipality).filter(Boolean))].sort((a, b) => a.localeCompare(b, "es")),
  (m) => m);
fillSelect(["f-source", "mf-source"],
  [...new Set(PROPS.map((p) => p.source).filter(Boolean))]
    .sort((a, b) => sinfo({ source: a }).label.localeCompare(sinfo({ source: b }).label, "es")),
  (s) => SOURCE_META[s]?.label || s);

/* Las ubicaciones cambian al verificar: se rehace entonces, sin perder la elegida */
function fillPlaces() {
  const ids = ["f-place", "mf-place"];
  for (const id of ids) document.getElementById(id).length = 1; // «Cualquier ubicación»
  fillSelect(ids, Object.keys(PLACE).filter((k) => k === F.place || PROPS.some((p) => placeOf(p) === k)), (k) => PLACE[k].label);
  for (const id of ids) document.getElementById(id).value = F.place;
}
fillPlaces();
for (const id of ["f-place", "mf-place"])
  document.getElementById(id).onchange = (e) => { F.place = e.target.value; renderList(); };
for (const id of ["f-muni", "mf-muni"])
  document.getElementById(id).onchange = (e) => { F.muni = e.target.value; renderList(); };
for (const id of ["f-source", "mf-source"])
  document.getElementById(id).onchange = (e) => { F.source = e.target.value; renderList(); };
for (const id of ["f-score", "mf-score"])
  document.getElementById(id).addEventListener("input", (e) => { F.scoreMin = +e.target.value; renderList(); });

document.getElementById("f-search").addEventListener("input", (e) => { F.search = e.target.value; renderList(); });

/* campos numéricos: listado y mapa comparten estado (priceMax, €/m², ha, red) */
for (const { ids, key } of NUM_FIELDS)
  for (const id of ids) {
    const el = document.getElementById(id);
    if (el) el.addEventListener("input", (e) => {
      F[key] = e.target.value === "" ? null : +e.target.value;
      renderList();
    });
  }

/* dropdown de ordenación visible (comparte estado con SORT) */
document.getElementById("f-sort").addEventListener("change", (e) => {
  const [key, dir] = e.target.value.split(":");
  SORT = { key, dir: dir === "asc" ? 1 : -1 };
  renderList();
});

/* refleja F/SORT en TODOS los controles (mantiene listado y mapa sincronizados) */
function reflectFilters() {
  // El campo en el que se escribe no se toca: se comería los espacios y los decimales.
  const setVal = (id, val) => { const el = document.getElementById(id); if (el && el !== document.activeElement) el.value = val; };
  setVal("f-search", F.search);
  for (const id of ["f-muni", "mf-muni"]) setVal(id, F.muni);
  for (const id of ["f-source", "mf-source"]) setVal(id, F.source);
  for (const id of ["f-place", "mf-place"]) setVal(id, F.place);
  for (const id of ["f-score", "mf-score"]) setVal(id, F.scoreMin);
  document.getElementById("f-score-out").textContent = String(F.scoreMin);
  const mso = document.getElementById("mf-score-out"); if (mso) mso.textContent = String(F.scoreMin);
  for (const { ids, key } of NUM_FIELDS)
    for (const id of ids) setVal(id, F[key] ?? "");
  const sort = document.getElementById("f-sort");
  sort.value = `${SORT.key}:${SORT.dir === 1 ? "asc" : "desc"}`;
  if (sort.selectedIndex < 0) sort.value = ""; // ordenado por una columna que no está en la lista
  document.querySelectorAll(".v-chip").forEach((b) => b.classList.toggle("on", F.verdicts.has(b.dataset.v)));
}

function resetFilters() {
  F.search = ""; F.muni = ""; F.source = ""; F.place = ""; F.scoreMin = 0;
  F.priceMax = F.pricem2Max = F.haMin = F.gridMax = null;
  F.verdicts = new Set(Object.keys(VERDICT));
  renderList();
}
for (const id of ["f-reset", "empty-reset", "mf-reset"])
  document.getElementById(id).onclick = resetFilters;

/* panel de filtros del mapa: plegar/desplegar */
{
  const body = document.getElementById("mf-body");
  document.getElementById("mf-toggle").onclick = () => {
    body.hidden = !body.hidden;
    document.getElementById("mf-toggle").setAttribute("aria-expanded", !body.hidden);
    document.getElementById("mf-caret").textContent = body.hidden ? "▾" : "▴";
  };
}

/* en el móvil, los filtros del listado y las fuentes empiezan plegados */
document.getElementById("btn-toolbar").onclick = (e) =>
  e.currentTarget.setAttribute("aria-expanded", document.getElementById("toolbar").classList.toggle("open"));
if (matchMedia("(max-width: 600px)").matches) document.getElementById("sources").open = false;

/* cabeceras ordenables, también con el teclado */
document.querySelectorAll("#table-head th.sortable").forEach((th) => {
  th.innerHTML = `<button type="button">${th.innerHTML}</button>`;
});
document.getElementById("table-head").addEventListener("click", (e) => {
  const th = e.target.closest("th.sortable");
  if (!th) return;
  const key = th.dataset.sort;
  if (SORT.key === key) SORT.dir = -SORT.dir;
  else SORT = { key, dir: ["title", "municipality", "verdict", "place", "source"].includes(key) ? 1 : -1 };
  renderList();
});

/* mostrar/ocultar marcadores según el filtro activo */
function syncMarkers(visibleIds) {
  for (const [id, m] of markers) {
    const on = visibleIds.has(id);
    if (on && !map.hasLayer(m)) m.addTo(map);
    else if (!on && map.hasLayer(m)) map.removeLayer(m);
  }
  spreadMarkers();
}

function filtered() {
  const text = F.search.trim().toLowerCase();
  return PROPS.filter((p) =>
    F.verdicts.has(p.verdict) &&
    (!text || [p.title, p.municipality, p.id].join(" ").toLowerCase().includes(text)) &&
    (!F.place || placeOf(p) === F.place) &&
    (!F.muni || p.municipality === F.muni) &&
    (!F.source || p.source === F.source) &&
    (p.score || 0) >= F.scoreMin &&
    (F.priceMax == null || (p.price_eur != null && p.price_eur <= F.priceMax)) &&
    (F.pricem2Max == null || (p.price_m2 != null && p.price_m2 <= F.pricem2Max)) &&
    (F.haMin == null || (p.size_ha != null && p.size_ha >= F.haMin)) &&
    (F.gridMax == null || (p.grid_km != null && p.grid_km <= F.gridMax))
  );
}

function renderList() {
  const fset = filtered();
  const by = (p) => SORT.key === "place" ? PLACE[placeOf(p)].label : p[SORT.key];
  const rows = fset.slice().sort((a, b) => {
    const x = by(a), y = by(b);
    if (x == null && y == null) return 0;
    if (x == null) return 1;
    if (y == null) return -1;
    const c = typeof x === "string" ? x.localeCompare(y, "es") : x - y;
    return c * SORT.dir;
  });

  document.querySelectorAll("#table-head th").forEach((th) => {
    th.classList.toggle("sorted", th.dataset.sort === SORT.key);
    th.classList.toggle("desc", th.dataset.sort === SORT.key && SORT.dir === -1);
    if (th.dataset.sort === SORT.key) th.setAttribute("aria-sort", SORT.dir === 1 ? "ascending" : "descending");
    else th.removeAttribute("aria-sort");
  });

  document.getElementById("result-count").textContent = `Mostrando ${rows.length} de ${PROPS.length} terrenos`;
  document.getElementById("empty-state").hidden = rows.length > 0;

  // sincroniza el mapa: marcadores visibles, contador y controles
  syncMarkers(new Set(fset.map((p) => p.id)));
  const mc = document.getElementById("mf-count");
  if (mc) mc.textContent = rows.length === PROPS.length ? "" : `(${rows.length})`;
  reflectFilters();
  syncURL();

  document.getElementById("table-body").innerHTML = rows.map((p) => {
    const v = vinfo(p);
    const s = sinfo(p);
    const w = p.worst;
    const pl = PLACE[placeOf(p)];
    return `<tr data-id="${esc(p.id)}">
      <td class="num"><span class="score-pill" style="--c:${v.color};--p:${p.score || 0}"><i>${fmtScore(p.score)}</i></span></td>
      <td><span class="verdict-pill" style="--c:${v.color}">${esc(v.label)}</span>${p.provisional ? '<small class="prov">provisional</small>' : ""}</td>
      <td class="cell-title"><button type="button" class="row-open" title="${esc(p.title)}">${esc(p.title)}</button><small>id ${esc(p.id)}${candLabel(p) ? " · " + esc(candLabel(p)) : ""}</small></td>
      <td>${esc(p.municipality || "—")}</td>
      <td><span class="place" style="--c:${pl.color}" title="${esc(pl.title)}">${pl.icon} ${pl.label}</span></td>
      <td class="num">${fmtEur(p.price_eur)}</td>
      <td class="num">${fmtNum(p.price_m2, 2)}</td>
      <td class="num">${fmtUnit(p.size_ha, " ha")}</td>
      <td class="num">${fmtNum(p.mw)}</td>
      <td class="num">${fmtUnit(p.grid_km, " km")}</td>
      <td class="num">${fmtUnit(p.slope_pct, " %")}</td>
      <td>${w ? `<span class="worst${w.hard_fail ? " hf" : ""}" title="${esc(w.detail)}">${w.hard_fail ? "⛔" : "⚠"} ${esc(w.name)} <i>${fmtNum(w.score, 0)}</i></span>` : "—"}</td>
      <td><span class="src-chip" style="--c:${s.color}"><i></i>${esc(s.label)}</span></td>
      <td><div class="row-actions">
        <button class="icon-btn act-map" title="Ver en mapa" aria-label="Ver en mapa">
          <svg viewBox="0 0 24 24"><path d="M12 2a7 7 0 0 1 7 7c0 5.2-7 13-7 13S5 14.2 5 9a7 7 0 0 1 7-7Zm0 9.5A2.5 2.5 0 1 0 12 6.5a2.5 2.5 0 0 0 0 5Z"/></svg>
        </button>
        ${p.url ? `<a class="icon-btn" href="${esc(p.url)}" target="_blank" rel="noopener" title="Ver anuncio" aria-label="Ver anuncio">
          <svg viewBox="0 0 24 24"><path d="M14 3h7v7h-2V6.4l-9.3 9.3-1.4-1.4L17.6 5H14V3ZM5 5h6v2H7v10h10v-4h2v6H5V5Z"/></svg></a>` : ""}
      </div></td>
    </tr>`;
  }).join("");
}

document.getElementById("table-body").addEventListener("click", (e) => {
  const tr = e.target.closest("tr[data-id]");
  if (!tr) return;
  const p = PROPS.find((x) => x.id === tr.dataset.id);
  if (!p) return;
  if (e.target.closest("a")) return;            // enlace externo: no abrir panel
  if (e.target.closest(".act-map")) {           // botón "ver en mapa"
    showView("map");
    openDetail(p);
    map.flyTo([p.lat, p.lon], 13, { duration: 0.9 });
    return;
  }
  openDetail(p, { fromList: true });
});

/* ───────── Export CSV del listado filtrado ───────── */
document.getElementById("btn-export").onclick = () => {
  const cols = ["id", "title", "municipality", "source", "verdict", "score",
                "price_eur", "price_m2", "size_ha", "mw", "grid_km", "grid_sub",
                "slope_pct", "irr_kwh", "lat", "lon", "precision_label", "provisional", "ref_catastral", "url"];
  // Un título que empiece por «=» no debe ejecutarse como fórmula en Excel.
  const cell = (v) => {
    if (v == null) return "";
    if (typeof v === "boolean") return v ? "sí" : "no";
    if (typeof v === "number") return String(v).replace(".", ",");
    const t = /^[=+\-@\t\r]/.test(v) ? "'" + v : String(v);
    return /[";\r\n]/.test(t) ? '"' + t.replace(/"/g, '""') + '"' : t;
  };
  const lines = [cols.join(";")];
  for (const p of filtered().sort((a, b) => (b.score || 0) - (a.score || 0))) {
    lines.push(cols.map((c) => cell(p[c])).join(";"));
  }
  const blob = new Blob(["﻿" + lines.join("\r\n")], { type: "text/csv;charset=utf-8" });
  const a = Object.assign(document.createElement("a"), {
    href: URL.createObjectURL(blob),
    download: `terrenos_solar_${new Date().toISOString().slice(0, 10)}.csv`,
  });
  a.click();
  URL.revokeObjectURL(a.href);
};

/* ───────── Restaurar filtros + deep-links de la URL ───────── */
{
  const q = new URLSearchParams(location.search);
  F.search = q.get("q") || "";
  F.muni = q.get("muni") || "";
  F.source = q.get("src") || "";
  F.place = PLACE[q.get("ubi")] ? q.get("ubi") : "";
  F.scoreMin = Math.min(100, Math.max(0, +q.get("smin") || 0));
  for (const { key, q: qk } of NUM_FIELDS) {
    const n = q.get(qk) ? Number(q.get(qk)) : NaN;
    F[key] = Number.isFinite(n) ? n : null;
  }
  if (q.get("verd")) {
    const vs = q.get("verd").split(",").filter((v) => VERDICT[v]);
    if (vs.length || q.get("verd") === "ninguno") F.verdicts = new Set(vs);
  }
  if (q.get("sort")) {
    const [k, d] = q.get("sort").split(":");
    if (document.querySelector(`#table-head [data-sort="${CSS.escape(k)}"]`)) SORT = { key: k, dir: d === "asc" ? 1 : -1 };
  }
  // renderList() llama a reflectFilters(), que vuelca F en TODOS los controles
  renderList();

  renderStats();
  renderLegend();
  if (VIEWS.includes(q.get("view"))) showView(q.get("view"));
  const p = VIEW !== "locator" && PROPS.find((x) => x.id === q.get("sel"));
  if (p) {
    if (VIEW === "map") map.setView([p.lat, p.lon], 13);
    openDetail(p, { fromList: inList() });
  }
}
