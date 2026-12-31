/* ════════════════════════════════════════════════════════════════
   Pestaña «Localizador»: el mismo terreno anunciado de cuatro formas.
   Datos: window.LOCATOR_DEMO (webapp/build_locator_demo.py). Municipio,
   parcelas y anuncios inventados; las decisiones son del motor real.
   ════════════════════════════════════════════════════════════════ */
"use strict";
{
  const D = window.LOCATOR_DEMO;
  const $ = (id) => document.getElementById(id);
  const [W, H] = D.size;

  // Encuadre: el polígono donde está la finca y algo de sus vecinos.
  const box = { x: -18, y: 318, w: 330, h: 184 };
  const fits = ([, x, y]) => x > box.x + 20 && x < box.x + box.w - 20 && y > box.y + 10 && y < box.y + box.h - 10;

  $("loc-cases").innerHTML = D.cases.map((c, i) => `
    <button type="button" class="loc-case" role="tab" data-i="${i}" id="loc-case-${i}" aria-controls="loc-stage">
      <span class="loc-n">${i + 1}</span><span><b>${esc(c.title)}</b>
      <small class="${c.accepted ? "ok" : "no"}">${c.accepted ? "✔ Parcela localizada" : "✋ No se decide"}</small></span></button>`).join("");

  const base = `
    ${Object.entries(D.parcels).map(([ref, d]) => `<path class="lp" data-ref="${ref}" d="${d}"/>`).join("")}
    ${D.ways.map((d) => `<path class="lway" d="${d}"/>`).join("")}
    ${D.places.filter(fits).map(([n, x, y]) => `<text class="lplace" x="${x}" y="${y - 8}">${esc(n)}</text>`).join("")}`;

  function center(ref) {
    const nums = D.parcels[ref].match(/-?\d+/g).map(Number);
    const xs = nums.filter((_, i) => i % 2 === 0), ys = nums.filter((_, i) => i % 2);
    const mid = (v) => (Math.min(...v) + Math.max(...v)) / 2;
    return [mid(xs), mid(ys)];
  }

  function show(i) {
    const c = D.cases[i];
    document.querySelectorAll(".loc-case").forEach((b, j) => {
      b.classList.toggle("on", i === j);
      b.setAttribute("aria-selected", i === j);
      b.tabIndex = i === j ? 0 : -1;
    });
    $("loc-text").textContent = c.text;
    $("loc-read").innerHTML = c.read.map((r) => `<li>${esc(r)}</li>`).join("");
    const pins = c.candidates.map((k, j) => {
      const [x, y] = center(k.ref), win = c.accepted && j === 0;
      return `<path class="lpick${win ? " win" : ""}" data-j="${j}" d="${D.parcels[k.ref]}"/>
        <g class="lpin${win ? " win" : ""}" data-j="${j}"><circle cx="${x}" cy="${y}" r="6.5"/><text x="${x}" y="${y + 2.6}">${win ? "✔" : j + 1}</text></g>`;
    }).join("");
    const point = c.point
      ? `<g class="lpoint"><circle cx="${c.point[0]}" cy="${c.point[1]}" r="100"/><circle class="dot" cx="${c.point[0]}" cy="${c.point[1]}" r="2.5"/></g>` : "";
    $("loc-map").innerHTML = `<svg viewBox="${box.x} ${box.y} ${box.w} ${box.h}" role="img"
      aria-label="Plano inventado con las tres parcelas más probables">${base}${point}
      ${!c.accepted && !c.candidates.some((k) => k.ref === D.gold) ? `<path class="lgold" d="${D.parcels[D.gold]}"/>` : ""}${pins}</svg>`;
    $("loc-key").innerHTML = `
      <span><i class="k-pick"></i>Las tres más probables de ${D.count}</span>
      ${c.point ? '<span><i class="k-point"></i>A menos de 1 km del punto del portal</span>' : ""}
      ${$("loc-map").querySelector(".lgold") ? '<span><i class="k-gold"></i>La que se vende (el motor no lo sabe)</span>' : ""}`;
    $("loc-verdict").className = `loc-verdict ${c.accepted ? "ok" : "no"}`;
    $("loc-verdict").innerHTML = `<b>${c.accepted ? `✔ Es la ${esc(c.candidates[0].label.toLowerCase().split(" · ").reverse().join(" del "))}` : "✋ No se decide: propone tres y eliges tú"}</b><p>${esc(c.why)}</p>`;
    $("loc-cands").innerHTML = c.candidates.map((k, j) => `
      <li data-j="${j}" class="${c.accepted && j === 0 ? "win" : ""}"><div class="loc-cand-head"><span class="n">${c.accepted && j === 0 ? "✔" : j + 1}</span><b>${esc(k.label)}</b><small>${esc(k.area)}</small></div>
      <ul>${k.pros.map((e) => `<li class="pro">${esc(e)}</li>`).join("")}${k.cons.map((e) => `<li class="con">${esc(e)}</li>`).join("")}</ul></li>`).join("");
  }

  const mark = (j) => document.querySelectorAll("#loc-stage [data-j]").forEach((el) => el.classList.toggle("hot", el.dataset.j === j));
  $("loc-stage").addEventListener("mouseover", (e) => mark(e.target.closest("[data-j]")?.dataset.j));
  $("loc-cases").addEventListener("click", (e) => {
    const b = e.target.closest(".loc-case");
    if (b) show(+b.dataset.i);
  });
  $("loc-cases").addEventListener("keydown", (e) => {
    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
    if (!step) return;
    e.preventDefault();
    const i = (+document.activeElement.dataset.i + step + D.cases.length) % D.cases.length;
    show(i);
    $("loc-case-" + i).focus();
  });
  show(0);
}
