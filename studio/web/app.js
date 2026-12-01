"use strict";
/* Cultură Ovală – AI Video Studio · interfața pentru telefon */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const CHUNK = 8 * 1024 * 1024;
const DURS = [15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 75, 90, 105, 120, 135, 150, 165, 180,
  210, 240, 270, 300, 330, 360, 390, 420, 450, 480, 510, 540, 570, 600];

const state = { project: null, settings: null, step: 1, poll: null, saveT: null, uploading: 0, lastJobState: {} };

// ---------------------------------------------------------------- utilitare
function toast(msg, ms = 2600) {
  const t = $("#toast"); t.textContent = msg; t.classList.add("show");
  clearTimeout(t._t); t._t = setTimeout(() => t.classList.remove("show"), ms);
}
function esc(s) { return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
function fmtDur(s) { s = Math.round(s); const m = Math.floor(s / 60), r = s % 60; return m ? `${m}:${String(r).padStart(2, "0")} min` : `${r} s`; }
function fmtSize(b) { return b > 1e9 ? (b / 1e9).toFixed(2) + " GB" : (b / 1e6).toFixed(1) + " MB"; }
async function api(path, opts = {}) {
  const o = { ...opts, headers: { ...(opts.body && !(opts.body instanceof Blob) ? { "Content-Type": "application/json" } : {}), ...(opts.headers || {}) } };
  if (o.body && typeof o.body === "object" && !(o.body instanceof Blob)) o.body = JSON.stringify(o.body);
  const r = await fetch(path, o);
  if (r.status === 401 && path !== "/api/login") { show("vPin"); throw new Error("PIN necesar"); }
  const data = r.headers.get("content-type")?.includes("json") ? await r.json() : null;
  if (!r.ok) { const e = new Error((data && data.detail) || `Eroare ${r.status}`); e.status = r.status; e.data = data; throw e; }
  return data;
}
let wakeLock = null;
async function keepAwake(on) {
  try {
    if (on && !wakeLock && "wakeLock" in navigator) wakeLock = await navigator.wakeLock.request("screen");
    if (!on && wakeLock) { await wakeLock.release(); wakeLock = null; }
  } catch (_) { /* nu e disponibil */ }
}

// ---------------------------------------------------------------- navigare
function show(id) {
  $$(".view").forEach(v => v.classList.toggle("hidden", v.id !== id));
  $("#backBtn").classList.toggle("hidden", id !== "vProject");
  window.scrollTo(0, 0);
}
function setStep(n) {
  state.step = n;
  $$("#steps button").forEach(b => b.classList.toggle("on", +b.dataset.step === n));
  $$(".step").forEach(s => s.classList.toggle("hidden", +s.dataset.step !== n));
  if (n === 3) renderResult();
  window.scrollTo({ top: 0, behavior: "smooth" });
  history.replaceState(null, "", `#p/${state.project.id}/${n}`);
}
$$("#steps button").forEach(b => b.onclick = () => setStep(+b.dataset.step));
$$("[data-goto]").forEach(b => b.onclick = () => setStep(+b.dataset.goto));
$("#backBtn").onclick = () => { stopPoll(); state.project = null; history.replaceState(null, "", "#"); loadHome(); };

// ---------------------------------------------------------------- PIN
$("#pinBtn").onclick = async () => {
  try { await api("/api/login", { method: "POST", body: { pin: $("#pinInput").value } }); boot(); }
  catch (e) { $("#pinErr").textContent = e.message; }
};

// ---------------------------------------------------------------- acasă
async function loadHome() {
  show("vHome");
  const list = await api("/api/projects");
  $("#projectList").innerHTML = list.length ? list.map(p => `
    <div class="pitem" data-id="${p.id}">
      ${p.thumb ? `<img src="${p.thumb}" alt="">` : `<div class="ph"></div>`}
      <div><b>${esc(p.name)}</b><small>${p.clips} filmări · ${p.renders} videoclipuri · ${new Date(p.updated * 1000).toLocaleString("ro-RO", { dateStyle: "medium", timeStyle: "short" })}</small></div>
    </div>`).join("") : `<p class="muted small">Niciun proiect încă. Creează primul proiect.</p>`;
  $$(".pitem").forEach(el => el.onclick = () => openProject(el.dataset.id));
}
$("#newProject").onclick = async () => {
  const name = prompt("Numele proiectului (ex: CSM – Steaua, 12 aprilie):", "");
  if (name === null) return;
  const p = await api("/api/projects", { method: "POST", body: { name } });
  openProject(p.id);
};

// ---------------------------------------------------------------- proiect
async function openProject(id, step = 1) {
  state.project = await api(`/api/projects/${id}`);
  state.settings = state.project.settings;
  show("vProject");
  $("#pName").value = state.project.name;
  fillSettings();
  renderAssets();
  setStep(step);
  startPoll();
}
$("#pName").onchange = async e => { await api(`/api/projects/${state.project.id}`, { method: "PATCH", body: { name: e.target.value } }); toast("Nume salvat"); };
$("#delProject").onclick = async () => {
  if (!confirm("Ștergi proiectul cu toate filmările și videoclipurile lui de pe server?")) return;
  await api(`/api/projects/${state.project.id}`, { method: "DELETE" });
  stopPoll(); state.project = null; loadHome(); toast("Proiect șters");
};

function startPoll() {
  stopPoll();
  state.poll = setInterval(refresh, 1500);
}
function stopPoll() { clearInterval(state.poll); state.poll = null; }
async function refresh() {
  if (!state.project || document.hidden) return;
  try {
    const p = await api(`/api/projects/${state.project.id}`);
    const prevRenders = state.project.renders.length;
    state.project = p;
    renderAssets();
    renderJob();
    if (state.step === 3 && p.renders.length !== prevRenders) renderResult();
  } catch (_) { /* rețea instabilă: reîncercăm */ }
}

// ---------------------------------------------------------------- materiale
function renderAssets() {
  const p = state.project;
  const jobs = Object.fromEntries(p.jobs.filter(j => j.kind === "analysis").map(j => [j.id, j]));
  const anaRunning = p.jobs.filter(j => j.kind === "analysis" && j.state === "running")[0];
  $("#clips").innerHTML = p.clips.map(c => {
    const i = c.info, ready = c.status === "gata";
    const spark = (c.timeline || []).map(v => `<i style="height:${Math.max(4, v * 100)}%"></i>`).join("");
    return `<div class="clip">
      <img src="/files/${p.id}/thumbs/${c.id}.jpg" alt="" loading="lazy">
      <span class="badge ${ready ? "ok" : "wait"}">${ready ? "✓ analizat" : (anaRunning ? "analiză " + Math.round(anaRunning.progress * 100) + "%" : "în așteptare")}</span>
      <button class="x" data-del="${c.id}" aria-label="Șterge">✕</button>
      <div class="meta"><b>${esc(c.name)}</b>
        <span>${fmtDur(i.duration)} · ${i.width}×${i.height} · ${Math.round(i.fps)} fps${i.hdr ? " · HDR" : ""}</span>
        ${spark ? `<div class="spark" title="Intensitatea acțiunii">${spark}</div>` : ""}
      </div></div>`;
  }).join("");
  $$("[data-del]").forEach(b => b.onclick = async () => {
    if (!confirm("Elimini această filmare din proiect?")) return;
    await api(`/api/projects/${p.id}/clips/${b.dataset.del}`, { method: "DELETE" }); refresh();
  });
  const m = p.music;
  $("#musicBody").innerHTML = m ? `<b class="small">${esc(m.name)}</b><br><small class="muted">${fmtDur(m.duration)} · ${m.bpm ? m.bpm + " BPM" : "analizez ritmul…"}</small>
     <br><button class="btn ghost sm" id="rmMusic">Elimină</button>` : `<p class="muted small">Opțional. Melodia ta (MP3, M4A, WAV). Tăieturile se vor potrivi pe ritm.</p>`;
  const l = p.logo;
  $("#logoBody").innerHTML = l ? `<img src="/files/${p.id}/thumbs/logo.png?${l.id}" alt="" onerror="this.remove()"><b class="small">${esc(l.name)}</b><br><button class="btn ghost sm" id="rmLogo">Elimină</button>`
    : `<p class="muted small">Opțional. PNG cu fundal transparent.</p>`;
  if ($("#rmMusic")) $("#rmMusic").onclick = () => api(`/api/projects/${p.id}/asset/music`, { method: "DELETE" }).then(refresh);
  if ($("#rmLogo")) $("#rmLogo").onclick = () => api(`/api/projects/${p.id}/asset/logo`, { method: "DELETE" }).then(refresh);
  updateGenInfo();
}

async function uploadFile(file, kind) {
  const pid = state.project.id;
  const key = `up_${pid}_${file.name}_${file.size}_${file.lastModified}`;
  let uid = localStorage.getItem(key);
  if (!uid) { uid = crypto.randomUUID ? crypto.randomUUID().replace(/-/g, "").slice(0, 20) : String(Date.now()) + Math.floor(Math.random() * 1e6); localStorage.setItem(key, uid); }
  const box = document.createElement("div");
  box.className = "up";
  box.innerHTML = `<div class="row"><span>${esc(file.name)}</span><small class="muted">${fmtSize(file.size)}</small></div><div class="bar"><i></i></div><small class="muted st">Pregătesc…</small>`;
  $("#uploads").appendChild(box);
  const bar = $(".bar i", box), st = $(".st", box);
  state.uploading++; keepAwake(true);
  try {
    let offset = (await api(`/api/projects/${pid}/upload?uid=${uid}`)).received || 0;
    let fails = 0, t0 = Date.now(), start = offset;
    while (true) {
      const end = Math.min(file.size, offset + CHUNK);
      const q = `uid=${uid}&kind=${kind}&name=${encodeURIComponent(file.name)}&size=${file.size}&offset=${offset}`;
      try {
        const r = await fetch(`/api/projects/${pid}/upload?${q}`, { method: "PUT", body: file.slice(offset, end) });
        const d = await r.json().catch(() => ({}));
        if (r.status === 409) { offset = d.received; continue; }
        if (!r.ok) throw Object.assign(new Error(d.detail || `Eroare ${r.status}`), { fatal: r.status >= 400 && r.status < 500 });
        fails = 0;
        if (d.done) break;
        offset = d.received;
        const pct = offset / file.size, sp = (offset - start) / Math.max(1, (Date.now() - t0) / 1000);
        bar.style.width = (pct * 100).toFixed(1) + "%";
        st.textContent = `${Math.round(pct * 100)}% · ${fmtSize(sp)}/s · mai durează ~${fmtDur((file.size - offset) / Math.max(sp, 1))}`;
      } catch (e) {
        if (e.fatal) throw e;
        if (++fails > 8) throw new Error("Conexiunea s-a întrerupt. Reîncearcă – încărcarea continuă de unde a rămas.");
        st.textContent = `Conexiune instabilă, reîncerc (${fails})…`;
        await new Promise(r => setTimeout(r, 1500 * fails));
        try { offset = (await api(`/api/projects/${pid}/upload?uid=${uid}`)).received; } catch (_) { }
      }
    }
    localStorage.removeItem(key);
    bar.style.width = "100%"; st.textContent = "Încărcat ✓";
    setTimeout(() => box.remove(), 1500);
  } catch (e) {
    st.innerHTML = `<span class="err">${esc(e.message)}</span>`;
    if (e.fatal) localStorage.removeItem(key);
  } finally {
    state.uploading--; if (!state.uploading) keepAwake(false);
    refresh();
  }
}
async function uploadMany(files, kind) { for (const f of files) await uploadFile(f, kind); }
$("#fileClips").onchange = e => { uploadMany([...e.target.files], "clip"); e.target.value = ""; };
$("#fileMusic").onchange = e => { uploadMany([...e.target.files].slice(0, 1), "music"); e.target.value = ""; };
$("#fileLogo").onchange = e => { uploadMany([...e.target.files].slice(0, 1), "logo"); e.target.value = ""; };
window.addEventListener("beforeunload", e => { if (state.uploading) { e.preventDefault(); e.returnValue = ""; } });

// ---------------------------------------------------------------- setări
function getK(o, k) { return k.split(".").reduce((a, b) => a?.[b], o); }
function setK(o, k, v) { const ks = k.split("."); const last = ks.pop(); ks.reduce((a, b) => a[b], o)[last] = v; }
function fillSettings() {
  const s = state.settings;
  $("#prompt").value = s.prompt || "";
  const di = DURS.reduce((bi, v, i) => Math.abs(v - s.duration) < Math.abs(DURS[bi] - s.duration) ? i : bi, 0);
  $("#duration").max = DURS.length - 1; $("#duration").value = di;
  $("#durVal").textContent = fmtDur(s.duration);
  $$(".chips[data-key]").forEach(c => $$("button", c).forEach(b => b.classList.toggle("on", String(getK(s, c.dataset.key)) === b.dataset.v)));
  $$("input[type=checkbox][data-key]").forEach(i => i.checked = !!getK(s, i.dataset.key));
  $$("input[type=range][data-key]").forEach(i => i.value = getK(s, i.dataset.key));
  $$("input:not([type])[data-key]").forEach(i => i.value = getK(s, i.dataset.key) || "");
  outputs();
}
function outputs() {
  const s = state.settings;
  $("#mvOut").textContent = Math.round(s.music_volume * 100) + "%";
  $("#avOut").textContent = Math.round(s.ambient_volume * 100) + "%";
  $("#loOut").textContent = Math.round(s.logo.opacity * 100) + "%";
  $("#lsOut").textContent = Math.round(s.logo.size * 100) + "%";
  updateGenInfo();
}
function scheduleSave() {
  $("#saveState").textContent = "Se salvează…";
  clearTimeout(state.saveT);
  state.saveT = setTimeout(async () => {
    try { state.settings = await api(`/api/projects/${state.project.id}/settings`, { method: "PUT", body: state.settings }); $("#saveState").textContent = "Setări salvate ✓"; }
    catch (e) { $("#saveState").textContent = "Eroare la salvare: " + e.message; }
  }, 500);
}
$$(".chips[data-key]").forEach(c => c.onclick = e => {
  const b = e.target.closest("button"); if (!b) return;
  setK(state.settings, c.dataset.key, b.dataset.v);
  $$("button", c).forEach(x => x.classList.toggle("on", x === b)); scheduleSave(); updateGenInfo();
});
$$("input[type=checkbox][data-key]").forEach(i => i.onchange = () => { setK(state.settings, i.dataset.key, i.checked); scheduleSave(); });
$$("input[type=range][data-key]").forEach(i => i.oninput = () => { setK(state.settings, i.dataset.key, parseFloat(i.value)); outputs(); scheduleSave(); });
$$("input:not([type])[data-key]").forEach(i => i.oninput = () => { setK(state.settings, i.dataset.key, i.value); scheduleSave(); });
$("#duration").oninput = e => { state.settings.duration = DURS[+e.target.value]; $("#durVal").textContent = fmtDur(state.settings.duration); scheduleSave(); updateGenInfo(); };
$("#durPresets").innerHTML = [15, 30, 60, 90, 180, 300, 600].map(v => `<button data-d="${v}">${fmtDur(v)}</button>`).join("");
$("#durPresets").onclick = e => {
  const b = e.target.closest("button"); if (!b) return;
  state.settings.duration = +b.dataset.d; fillSettings(); scheduleSave();
};
$("#prompt").oninput = e => { state.settings.prompt = e.target.value; };
$("#applyPrompt").onclick = async () => {
  clearTimeout(state.saveT);
  const r = await api(`/api/projects/${state.project.id}/interpret`, { method: "POST", body: { prompt: $("#prompt").value } });
  state.settings = r.settings; fillSettings();
  $("#notes").innerHTML = r.notes.map(n => `<div>${esc(n)}</div>`).join("");
  toast("Am aplicat descrierea – poți ajusta mai jos orice setare");
};
const EXAMPLES = [
  "Reels de 30 de secunde, energic, pe ritmul muzicii, mult slow motion. Titlu: \"CSM – STEAUA\"",
  "Rezumat YouTube de 3 minute, în ordine cronologică, culori naturale, să se audă publicul, 4K",
  "Video dramatic de un minut, alb-negru, cele mai bune faze la final, fără muzică doar atmosfera",
  "Clip pătrat de 45 de secunde pentru feed, cinematic, tranziții fade, subtitlu \"Superliga 2026\"",
];
$("#examples").onclick = () => { const p = $("#prompt"); const i = (EXAMPLES.indexOf(p.value) + 1) % EXAMPLES.length; p.value = EXAMPLES[i]; };

// ---------------------------------------------------------------- rezultat
function updateGenInfo() {
  const s = state.settings, p = state.project; if (!s || !p) return;
  const ready = p.clips.length && p.clips.every(c => c.status === "gata");
  const res = s.resolution === "2160" ? "4K" : "Full HD";
  $("#genInfo").innerHTML = !p.clips.length ? "Încarcă mai întâi filmările (pasul 1)."
    : !ready ? "Aștept să se termine analiza filmărilor…"
    : `${fmtDur(s.duration)} · ${s.aspect} · export ${res}. Previzualizarea e la rezoluție mică, dar identică ca montaj – verifică-o înainte de export.`;
  const busy = p.jobs.some(j => ["preview", "export"].includes(j.kind) && ["queued", "running"].includes(j.state));
  $("#btnPreview").disabled = $("#btnExport").disabled = !ready || busy;
}
function activeJob() { return state.project.jobs.filter(j => ["preview", "export"].includes(j.kind)).slice(-1)[0]; }
function renderJob() {
  const j = activeJob(); const box = $("#jobBox");
  if (!j) { box.classList.add("hidden"); return; }
  const running = ["queued", "running"].includes(j.state);
  box.classList.toggle("hidden", !running);
  if (running) {
    keepAwake(true);
    $("#jobStage").textContent = (j.kind === "preview" ? "Previzualizare · " : "Export · ") + (j.state === "queued" ? "în așteptare" : j.stage);
    $("#jobPct").textContent = Math.round(j.progress * 100) + "%";
    $("#jobBar").style.width = (j.progress * 100).toFixed(1) + "%";
    if (j.started && j.progress > 0.03) {
      const el = Date.now() / 1000 - j.started, rem = el / j.progress * (1 - j.progress);
      $("#jobEta").textContent = `mai durează ~${fmtDur(rem)}`;
    } else $("#jobEta").textContent = "";
    $("#jobCancel").onclick = () => api(`/api/jobs/${j.id}/cancel`, { method: "POST" });
  }
  const prev = state.lastJobState[j.id];
  if (prev && prev !== j.state) {
    keepAwake(false);
    if (j.state === "done") { toast(j.kind === "preview" ? "Previzualizarea e gata ▶" : "Videoclipul final e gata! ⬇", 4000); if (navigator.vibrate) navigator.vibrate(200); renderResult(); }
    if (j.state === "error") $("#genErr").textContent = "Eroare: " + j.error;
    if (j.state === "cancelled") toast("Randare anulată");
  }
  state.lastJobState[j.id] = j.state;
  updateGenInfo();
}
async function startRender(mode) {
  $("#genErr").textContent = "";
  try {
    clearTimeout(state.saveT);
    await api(`/api/projects/${state.project.id}/settings`, { method: "PUT", body: state.settings });
    const r = await api(`/api/projects/${state.project.id}/render`, { method: "POST", body: { mode } });
    state.project.jobs.push(r.job); state.lastJobState[r.job.id] = r.job.state;
    renderPlan(r.plan); renderJob();
  } catch (e) { $("#genErr").textContent = e.message; }
}
$("#btnPreview").onclick = () => startRender("preview");
$("#btnExport").onclick = () => {
  const s = state.settings;
  if (s.resolution === "2160" && s.duration > 180 && !confirm("Exportul 4K al unui video lung poate dura mult (zeci de minute pe un server gratuit). Continui?")) return;
  startRender("export");
};
function renderPlan(plan) {
  if (!plan) { $("#planBox").innerHTML = ""; return; }
  const tr = { cut: "tăietură", fade: "fade", fadeblack: "fade negru", fadewhite: "flash", smoothleft: "glisare", smoothright: "glisare", smoothup: "glisare", zoomin: "zoom", hblur: "blur" };
  $("#planBox").innerHTML = `<div class="card"><h3>Planul de montaj <small class="muted">${plan.segments.length} faze · ${fmtDur(plan.total_duration)}${plan.bpm ? ` · ${plan.bpm} BPM` : ""}</small></h3>
    ${plan.warnings.map(w => `<div class="warn">⚠ ${esc(w)}</div>`).join("")}
    <div class="edl">${plan.segments.map(s => `<div class="seg"><span class="t">${s.cut_at.toFixed(1)}s</span>
      <span class="n">${esc(s.clip)} <small class="muted">${s.from.toFixed(1)}–${s.to.toFixed(1)}s</small></span>
      ${s.slow ? `<span class="pill slow">slow-mo</span>` : ""}${s.stabilize ? `<span class="pill">stabilizat</span>` : ""}
      ${s.exposure !== 1 ? `<span class="pill">expunere</span>` : ""}<span class="pill">${tr[s.transition] || s.transition}</span></div>`).join("")}</div></div>`;
}
function renderResult() {
  const p = state.project; if (!p) return;
  const rs = [...p.renders].reverse();
  if (!$("#planBox").innerHTML && rs[0]) renderPlan(rs[0].summary);
  $("#renders").innerHTML = rs.map(r => {
    const url = `/files/${p.id}/out/${encodeURIComponent(r.file)}`;
    const pv = r.mode === "preview";
    return `<div class="card render">
      <video src="${url}#t=0.1" controls playsinline preload="metadata" poster="${url.replace(/\.mp4$/, ".jpg")}"></video>
      <div class="rb">
        <div class="row between" style="margin:0"><span class="tag ${pv ? "pv" : ""}">${pv ? "Previzualizare" : "Final"}</span>
          <small class="muted">${r.width}×${r.height} · ${fmtDur(r.duration)} · ${fmtSize(r.size)}</small></div>
        <div class="row">
          ${pv ? "" : `<a class="btn primary" href="${url}?download=1" download="${esc(r.file)}">⬇ Descarcă pe telefon</a>`}
          ${!pv && navigator.canShare ? `<button class="btn ghost" data-share="${esc(r.file)}">↗ Distribuie</button>` : ""}
          <button class="btn ghost sm" data-delr="${esc(r.file)}">Șterge</button>
        </div></div></div>`;
  }).join("") || `<p class="muted small center">Nicio randare încă. Începe cu o previzualizare rapidă.</p>`;
  $$("[data-delr]").forEach(b => b.onclick = async () => {
    if (!confirm("Ștergi acest videoclip de pe server?")) return;
    await api(`/api/projects/${p.id}/renders/${encodeURIComponent(b.dataset.delr)}`, { method: "DELETE" }); refresh().then(renderResult);
  });
  $$("[data-share]").forEach(b => b.onclick = async () => {
    try {
      toast("Pregătesc fișierul…");
      const blob = await (await fetch(`/files/${p.id}/out/${encodeURIComponent(b.dataset.share)}`)).blob();
      const f = new File([blob], b.dataset.share, { type: "video/mp4" });
      if (navigator.canShare({ files: [f] })) await navigator.share({ files: [f], title: "Cultură Ovală" });
      else toast("Telefonul nu permite distribuirea directă – folosește Descarcă.");
    } catch (e) { if (e.name !== "AbortError") toast("Nu s-a putut distribui: " + e.message); }
  });
  renderJob();
}

// ---------------------------------------------------------------- pornire
async function boot() {
  const cfg = await api("/api/config");
  if (cfg.pin_required && !cfg.authed) { show("vPin"); return; }
  $("#retention").textContent = `Fișierele se șterg automat de pe server după ${cfg.retention_days} zile de inactivitate. Descarcă videoclipurile finale pe telefon.`;
  const m = location.hash.match(/^#p\/(\w+)\/?(\d)?/);
  if (m) { try { await openProject(m[1], +(m[2] || 1)); return; } catch (_) { } }
  loadHome();
}
if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").catch(() => { });
boot();
