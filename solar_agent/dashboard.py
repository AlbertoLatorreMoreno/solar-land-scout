"""Genera un dashboard HTML autocontenido con mapa interactivo (Leaflet)
y ranking visual de las parcelas analizadas."""

from __future__ import annotations

import html
import json
from datetime import datetime

from .models import NOT_ANALYZED, ViabilityResult, rank_key


def _esc(s):
    """Escapa texto para inserción segura en HTML (evita inyección desde los
    títulos/direcciones de los anuncios)."""
    return html.escape(str(s)) if s is not None else ""


def _result_to_dict(r: ViabilityResult) -> dict:
    p = r.parcel
    return {
        "verdict": r.verdict,
        "score": r.overall_score,
        "provisional": bool(r.provisional),
        "title": _esc(p.title),
        "municipality": _esc(p.municipality),
        "lat": p.lat,
        "lon": p.lon,
        "size_ha": round(p.size_ha, 1) if p.size_ha else None,
        "potential_mw": r.potential_mw,
        "price_eur": p.price_eur,
        "price_per_m2": round(p.price_per_m2, 1) if p.price_per_m2 else None,
        "url": _esc(p.url),
        "source": _esc(p.source),
        "criteria": [
            {
                "name": _esc(c.name),
                "score": c.score,
                "detail": _esc(c.detail),
                "source": _esc(c.source),
            }
            for c in r.criteria
        ],
        "notes": [_esc(n) for n in r.notes],
    }


def write_dashboard(
    results: list[ViabilityResult], cfg: dict, path: str = "dashboard.html"
) -> None:
    ranked = sorted(results, key=rank_key)
    data = [_result_to_dict(r) for r in ranked]
    for i, d in enumerate(data, 1):
        d["rank"] = i

    sources = sorted({c["source"] for d in data for c in d["criteria"] if c["source"]})
    # Centro inicial del mapa: el centroide de las parcelas (Málaga si no hay).
    center = (
        [sum(d["lat"] for d in data) / len(data), sum(d["lon"] for d in data) / len(data)]
        if data
        else [36.72, -4.42]
    )
    meta = {
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "center": center,
        "plant": f"{cfg['plant']['min_mw']}–{cfg['plant']['max_mw']} MW "
        f"({cfg['plant']['ha_per_mw']} ha/MW)",
        "sources": sources,
        "counts": {
            "total": len(data),
            "VIABLE": sum(1 for d in data if d["verdict"] == "VIABLE"),
            "REVISAR": sum(1 for d in data if d["verdict"] == "REVISAR"),
            "DESCARTAR": sum(1 for d in data if d["verdict"] == "DESCARTAR"),
            NOT_ANALYZED: sum(1 for d in data if d["verdict"] == NOT_ANALYZED),
        },
    }

    html = _TEMPLATE
    html = html.replace("/*__DATA__*/null", json.dumps(data, ensure_ascii=False))
    html = html.replace("/*__META__*/null", json.dumps(meta, ensure_ascii=False))
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)


_TEMPLATE = r"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Viabilidad solar — Terrenos en Andalucía</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"/>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
  :root{
    --green:#16a34a; --amber:#f59e0b; --red:#dc2626;
    --bg:#0f172a; --panel:#ffffff; --muted:#64748b; --line:#e2e8f0;
  }
  *{box-sizing:border-box}
  html,body{margin:0;height:100%;font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#0f172a}
  #app{display:flex;flex-direction:column;height:100vh}
  header{background:linear-gradient(120deg,#0f172a,#1e3a5f);color:#fff;padding:14px 20px}
  header h1{margin:0;font-size:18px;font-weight:700}
  header .sub{font-size:12px;opacity:.8;margin-top:2px}
  .stats{display:flex;gap:8px;margin-top:10px;flex-wrap:wrap}
  .chip{background:rgba(255,255,255,.12);border:1px solid rgba(255,255,255,.18);
    padding:5px 10px;border-radius:999px;font-size:12px;cursor:pointer;user-select:none;transition:.15s}
  .chip:hover{background:rgba(255,255,255,.22)}
  .chip.off{opacity:.4}
  .chip .dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px;vertical-align:middle}
  .main{flex:1;display:flex;min-height:0}
  #list{width:420px;max-width:42vw;overflow-y:auto;background:#f8fafc;border-right:1px solid var(--line);padding:12px}
  #map{flex:1;min-width:0}
  .card{background:var(--panel);border:1px solid var(--line);border-radius:12px;
    padding:14px;margin-bottom:12px;box-shadow:0 1px 3px rgba(0,0,0,.05);cursor:pointer;transition:.15s}
  .card:hover{box-shadow:0 4px 16px rgba(0,0,0,.10);transform:translateY(-1px)}
  .card.sel{outline:2px solid #2563eb}
  .card .top{display:flex;justify-content:space-between;align-items:flex-start;gap:8px}
  .rank{font-size:12px;color:var(--muted);font-weight:700}
  .title{font-weight:700;font-size:15px;margin:2px 0}
  .muni{font-size:12px;color:var(--muted)}
  .pill{font-size:11px;font-weight:700;color:#fff;padding:3px 9px;border-radius:999px;white-space:nowrap}
  .score{font-size:26px;font-weight:800;line-height:1}
  .score small{font-size:12px;color:var(--muted);font-weight:600}
  .facts{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0}
  .fact{background:#f1f5f9;border-radius:8px;padding:4px 8px;font-size:12px}
  .fact b{font-weight:700}
  .crit{margin-top:8px}
  .crit-row{margin:5px 0}
  .crit-head{display:flex;justify-content:space-between;font-size:11.5px;margin-bottom:2px}
  .crit-name{color:#334155;font-weight:600}
  .crit-val{color:var(--muted)}
  .bar{height:7px;background:#eef2f7;border-radius:5px;overflow:hidden}
  .bar > i{display:block;height:100%;border-radius:5px}
  .detail{font-size:11px;color:var(--muted);margin-top:2px}
  .note{font-size:11.5px;color:#b91c1c;background:#fef2f2;border-radius:8px;padding:6px 8px;margin-top:6px}
  .alink{font-size:12px;color:#2563eb;text-decoration:none;margin-top:6px;display:inline-block}
  footer{background:#f1f5f9;border-top:1px solid var(--line);padding:8px 16px;font-size:11px;color:var(--muted)}
  .leaflet-popup-content{font-size:12.5px;line-height:1.4}
  .pop-title{font-weight:700;font-size:13px}
  .pop-score{font-weight:800}
  @media (max-width:700px){ /* en el móvil, el mapa arriba y las fichas a todo el ancho */
    #app{height:auto}
    .main{flex-direction:column}
    #map{order:-1;flex:none;height:40vh;position:sticky;top:0;z-index:1}
    #list{width:auto;max-width:none;border-right:0}
    .card{scroll-margin-top:calc(40vh + 12px)}
  }
</style>
</head>
<body>
<div id="app">
  <header>
    <h1>☀️ Viabilidad de terrenos para planta solar — Andalucía</h1>
    <div class="sub" id="subtitle"></div>
    <div class="stats" id="stats"></div>
  </header>
  <div class="main">
    <div id="list"></div>
    <div id="map"></div>
  </div>
  <footer id="footer"></footer>
</div>
<script>
const DATA = /*__DATA__*/null;
const META = /*__META__*/null;

const COLORS = {VIABLE:'#16a34a', REVISAR:'#f59e0b', DESCARTAR:'#dc2626', 'SIN ANALIZAR':'#64748b'};
const ICONS = {VIABLE:'✅', REVISAR:'🟡', DESCARTAR:'❌', 'SIN ANALIZAR':'❔'};
const label = d => d.verdict + (d.provisional ? ' (provisional)' : '');
const score = d => d.score==null ? '—' : d.score;
function barColor(s){ return s==null?'#94a3b8': s>=70?'#16a34a': s>=45?'#f59e0b':'#dc2626'; }
function eur(n){ return n? n.toLocaleString('es-ES')+' €':'s/precio'; }

// ── Mapa ──
const map = L.map('map').setView(META.center, 9);
L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',
  {maxZoom:19, attribution:'© OpenStreetMap'}).addTo(map);

const markers = {};
const bounds = [];
DATA.forEach(d => {
  const m = L.circleMarker([d.lat, d.lon], {
    radius: 9, color:'#fff', weight:2, fillColor: COLORS[d.verdict], fillOpacity:.95
  }).addTo(map);
  const crit = d.criteria.map(c =>
     `<div style="display:flex;justify-content:space-between;gap:10px">
        <span>${c.name}</span><b style="color:${barColor(c.score)}">${c.score??'—'}</b></div>`).join('');
  m.bindPopup(
    `<div class="pop-title">#${d.rank} ${ICONS[d.verdict]} ${d.title}</div>
     <div>${d.municipality||''}</div>
     <div class="pop-score" style="color:${COLORS[d.verdict]}">${label(d)} · ${score(d)}/100</div>
     <div style="margin:4px 0">${d.size_ha?d.size_ha+' ha':''} ${d.potential_mw?'· ~'+d.potential_mw+' MW':''}<br>${eur(d.price_eur)}</div>
     <div style="margin-top:4px">${crit}</div>
     ${d.url?`<a href="${d.url}" target="_blank">Ver anuncio ↗</a>`:''}`);
  m.on('click', () => selectCard(d.rank));
  markers[d.rank] = m;
  bounds.push([d.lat, d.lon]);
});
if (bounds.length) map.fitBounds(bounds, {padding:[40,40], maxZoom:12});

// ── Ranking lateral ──
const stacked = matchMedia('(max-width:700px)').matches; // en el móvil, debajo del mapa
const listEl = document.getElementById('list');
function render(filter){
  listEl.innerHTML = '';
  DATA.filter(d => !filter || filter.has(d.verdict)).forEach(d => {
    const card = document.createElement('div');
    card.className = 'card'; card.id = 'card-'+d.rank;
    const facts = [
      d.size_ha?`<span class="fact"><b>${d.size_ha}</b> ha</span>`:'',
      d.potential_mw?`<span class="fact">~<b>${d.potential_mw}</b> MW</span>`:'',
      d.price_eur?`<span class="fact">${eur(d.price_eur)}</span>`:'',
      d.price_per_m2?`<span class="fact"><b>${d.price_per_m2}</b> €/m²</span>`:''
    ].join('');
    const crit = d.criteria.map(c => `
      <div class="crit-row">
        <div class="crit-head"><span class="crit-name">${c.name}</span>
          <span class="crit-val">${c.score==null?'no puntúa':c.score+'/100'}</span></div>
        <div class="bar"><i style="width:${c.score??0}%;background:${barColor(c.score)}"></i></div>
        <div class="detail">${c.detail}${c.source?' · <i>'+c.source+'</i>':''}</div>
      </div>`).join('');
    const notes = d.notes.map(n => `<div class="note">⚠ ${n}</div>`).join('');
    card.innerHTML = `
      <div class="top">
        <div>
          <div class="rank">#${d.rank}</div>
          <div class="title">${d.title}</div>
          <div class="muni">${d.municipality||''} · ${d.lat.toFixed(4)}, ${d.lon.toFixed(4)}</div>
        </div>
        <div style="text-align:right">
          <span class="pill" style="background:${COLORS[d.verdict]}">${ICONS[d.verdict]} ${label(d)}</span>
          <div class="score" style="color:${COLORS[d.verdict]};margin-top:6px">${score(d)}<small>/100</small></div>
        </div>
      </div>
      <div class="facts">${facts}</div>
      <div class="crit">${crit}</div>
      ${notes}
      ${d.url?`<a class="alink" href="${d.url}" target="_blank">Ver anuncio ↗</a>`:''}`;
    card.onclick = () => { selectCard(d.rank); if(!stacked) markers[d.rank].openPopup(); map.flyTo([d.lat,d.lon],13); };
    listEl.appendChild(card);
  });
}
function selectCard(rank){
  document.querySelectorAll('.card').forEach(c=>c.classList.remove('sel'));
  const el = document.getElementById('card-'+rank);
  if(el){ el.classList.add('sel'); el.scrollIntoView({behavior:'smooth',block:stacked?'start':'center'}); }
}

// ── Cabecera y filtros ──
document.getElementById('subtitle').textContent =
  `Planta objetivo: ${META.plant} · ${META.counts.total - META.counts['SIN ANALIZAR']} terrenos analizados · generado ${META.generated}`;
const active = new Set(Object.keys(COLORS));
const statsEl = document.getElementById('stats');
[['VIABLE','Viables'],['REVISAR','Revisar'],['DESCARTAR','Descartar'],['SIN ANALIZAR','Sin analizar']]
  .filter(([k])=>k!=='SIN ANALIZAR'||META.counts[k]).forEach(([k,label])=>{
  const chip = document.createElement('span');
  chip.className='chip';
  chip.innerHTML = `<span class="dot" style="background:${COLORS[k]}"></span>${label}: <b>${META.counts[k]}</b>`;
  chip.onclick = ()=>{ chip.classList.toggle('off'); active.has(k)?active.delete(k):active.add(k);
     render(active); refreshMarkers(); };
  statsEl.appendChild(chip);
});
function refreshMarkers(){
  DATA.forEach(d=>{ const m=markers[d.rank];
    if(active.has(d.verdict)){ if(!map.hasLayer(m)) m.addTo(map); }
    else { if(map.hasLayer(m)) map.removeLayer(m); } });
}

document.getElementById('footer').innerHTML =
  'Fuentes de datos: ' + (META.sources.join(' · ') || 'n/d') +
  '. &nbsp;Herramienta de <b>pre-cribado</b>: no sustituye estudio geotécnico, evaluación ambiental, ' +
  'informe urbanístico ni solicitud de punto de conexión. Verificar Red Natura con cartografía oficial de la Junta de Andalucía.';

render(active);
</script>
</body>
</html>
"""
