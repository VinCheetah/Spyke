// Dedicated Club Logo Verification & Curation Studio

const state = {
  status: "ALL",
  confidence: "",
  league_id: "",
  department: "",
  source: "",
  echelon: "",
  quality: "",
  sort_by: "priority",
  sort_dir: "asc",
  q: "",
  page: 1,
  per_page: 40,
  bgMode: localStorage.getItem("spyke_logo_bg") || "checker",
  summary: null,
  facets: { leagues: [], departments: [] },
  items: [],
  pagination: { total: 0, page: 1, per_page: 40, total_pages: 1 },
  focusedIdx: 0,
  fullscreen: false,
  sessionCount: 0,
  undoStack: [],
  busy: false,
};

function esc(val) {
  return String(val ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function fmtNum(n) {
  return Number(n || 0).toLocaleString("fr-FR");
}

function fmtBytes(bytes) {
  const b = Number(bytes || 0);
  if (!b) return "—";
  if (b < 1024) return `${b} o`;
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} Ko`;
  return `${(b / (1024 * 1024)).toFixed(2)} Mo`;
}

function toast(msg, isError = false) {
  const stack = document.getElementById("toast-stack");
  if (!stack) return;
  const el = document.createElement("div");
  el.className = `toast ${isError ? "is-error" : ""}`;
  el.textContent = msg;
  stack.appendChild(el);
  setTimeout(() => el.remove(), 2600);
}

async function apiGet(path, params = {}) {
  const url = new URL(path, window.location.origin);
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== "") {
      url.searchParams.set(k, String(v));
    }
  });
  const res = await fetch(url.toString());
  if (!res.ok) {
    let msg = `Erreur ${res.status}`;
    try {
      const data = await res.json();
      if (data?.detail) msg = data.detail;
    } catch {
      // ignore
    }
    throw new Error(msg);
  }
  return res.json();
}

async function apiPost(path, body = null) {
  const res = await fetch(new URL(path, window.location.origin).toString(), {
    method: "POST",
    headers: body !== null ? { "Content-Type": "application/json" } : {},
    body: body !== null ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    let msg = `Erreur ${res.status}`;
    try {
      const data = await res.json();
      if (data?.detail) msg = data.detail;
    } catch {
      // ignore
    }
    throw new Error(msg);
  }
  return res.json();
}

function statusBadge(status) {
  const map = {
    VERIFIED: ["Validé", "badge-mint"],
    IMPROVABLE: ["Accepté · Améliorable", "badge-teal"],
    AUTO: ["Pré-validé (Auto)", "badge-blue"],
    REVIEW: ["À vérifier", "badge-amber"],
    REJECTED: ["Rejeté", "badge-red"],
    MISSING: ["Manquant", ""],
  };
  const [lbl, cls] = map[status] || [status || "—", ""];
  return `<span class="badge ${cls}">${esc(lbl)}</span>`;
}

function confidenceBadge(tier, conf) {
  const pct = conf !== null && conf !== undefined ? `${Math.round(Number(conf) * 100)}%` : null;
  const map = {
    HIGH: ["Confiance haute", "badge-mint"],
    MEDIUM: ["Confiance moyenne", "badge-blue"],
    LOW: ["Confiance faible", "badge-amber"],
    NONE: ["Sans score", ""],
  };
  const [lbl, cls] = map[tier] || ["—", ""];
  return `<span class="badge ${cls}">${esc(lbl)}${pct ? ` · ${pct}` : ""}</span>`;
}

function sourceBadge(source) {
  if (!source) return "";
  const map = {
    volleybox: ["Volleybox", "badge-blue"],
    website: ["Site officiel", "badge-clay"],
    manual: ["Manuel", "badge-mint"],
  };
  const [lbl, cls] = map[source] || [source, ""];
  return `<span class="badge ${cls}">${esc(lbl)}</span>`;
}

function colorDotsHtml(colors) {
  if (!colors?.length) return "";
  return `<span class="color-dots">${colors
    .map((c) => `<span class="color-dot" title="${esc(c.label)}" style="background:${esc(c.hex)}"></span>`)
    .join("")}</span>`;
}

function normalizeHttp(url) {
  if (!url) return null;
  return url.startsWith("http://") || url.startsWith("https://") ? url : `https://${url}`;
}

function googleImagesUrl(item) {
  const q = `${item.name} ${item.city || ""} logo volley`.trim();
  return `https://www.google.com/search?tbm=isch&q=${encodeURIComponent(q)}`;
}

function renderKpis() {
  const s = state.summary;
  if (!s) return;
  document.getElementById("kpi-strip").innerHTML = `
    <div class="kpi-box">
      <div class="kpi-label">Couverture active</div>
      <div class="kpi-val" style="color:var(--mint)">${s.coverage_pct}%</div>
      <div class="kpi-sub">${fmtNum(s.with_logo)} / ${fmtNum(s.total_clubs)} clubs affichés</div>
    </div>
    <div class="kpi-box">
      <div class="kpi-label">À vérifier (REVIEW)</div>
      <div class="kpi-val" style="color:var(--amber)">${fmtNum(s.review)}</div>
      <div class="kpi-sub">Associations incertaines</div>
    </div>
    <div class="kpi-box">
      <div class="kpi-label">Pré-validés (AUTO)</div>
      <div class="kpi-val" style="color:var(--blue)">${fmtNum(s.auto)}</div>
      <div class="kpi-sub">Haute: ${fmtNum(s.by_confidence?.HIGH || 0)} · Moy: ${fmtNum(s.by_confidence?.MEDIUM || 0)}</div>
    </div>
    <div class="kpi-box">
      <div class="kpi-label">Acceptés · Améliorables</div>
      <div class="kpi-val" style="color:var(--teal)">${fmtNum(s.improvable)}</div>
      <div class="kpi-sub">Affichés, à affiner plus tard</div>
    </div>
    <div class="kpi-box">
      <div class="kpi-label">Validés certains</div>
      <div class="kpi-val" style="color:var(--mint)">${fmtNum(s.verified)}</div>
      <div class="kpi-sub">Verrouillés définitifs</div>
    </div>
    <div class="kpi-box">
      <div class="kpi-label">Manquants / Rejetés</div>
      <div class="kpi-val">${fmtNum((s.missing || 0) + (s.rejected || 0))}</div>
      <div class="kpi-sub">${fmtNum(s.missing)} manquants · ${fmtNum(s.rejected)} rejetés</div>
    </div>
  `;
}

function renderStatusTabs() {
  const s = state.summary || {};
  const unverified = (s.review || 0) + (s.auto || 0) + (s.missing || 0);
  const tabs = [
    { id: "ALL", label: "Tous les clubs", count: s.total_clubs || 0 },
    { id: "REVIEW", label: "À vérifier", count: s.review || 0 },
    { id: "AUTO", label: "Pré-validés (AUTO)", count: s.auto || 0 },
    { id: "UNVERIFIED", label: "Non vérifiés humainement", count: unverified },
    { id: "IMPROVABLE", label: "Acceptés · Améliorables", count: s.improvable || 0 },
    { id: "VERIFIED", label: "Validés", count: s.verified || 0 },
    { id: "REJECTED", label: "Rejetés", count: s.rejected || 0 },
    { id: "MISSING", label: "Manquants", count: s.missing || 0 },
  ];
  const el = document.getElementById("status-tabs");
  el.innerHTML = tabs
    .map(
      (t) => `
      <button type="button" class="status-tab ${state.status === t.id ? "is-active" : ""}" data-status-tab="${t.id}">
        <span>${esc(t.label)}</span>
        <span class="tab-count">${fmtNum(t.count)}</span>
      </button>
    `
    )
    .join("");
}

function renderFacetDropdowns() {
  const leagueSel = document.getElementById("f-league");
  const deptSel = document.getElementById("f-dept");
  const leagues = state.facets?.leagues || [];
  const depts = state.facets?.departments || [];

  leagueSel.innerHTML =
    `<option value="">Toutes les ligues (${leagues.length})</option>` +
    leagues
      .map(
        (l) =>
          `<option value="${esc(l.id)}" ${String(state.league_id) === String(l.id) ? "selected" : ""}>${esc(
            l.name
          )} (${fmtNum(l.clubs_count)})</option>`
      )
      .join("");

  deptSel.innerHTML =
    `<option value="">Tous les départements (${depts.length})</option>` +
    depts
      .map(
        (d) =>
          `<option value="${esc(d.code)}" ${state.department === d.code ? "selected" : ""}>${esc(d.code)} — ${esc(
            d.name
          )} (${fmtNum(d.clubs_count)})</option>`
      )
      .join("");
}

function syncFilterControls() {
  document.getElementById("f-confidence").value = state.confidence;
  document.getElementById("f-source").value = state.source;
  document.getElementById("f-echelon").value = state.echelon;
  document.getElementById("f-quality").value = state.quality;
  document.getElementById("f-sort").value = state.sort_by;
  document.getElementById("f-dir").value = state.sort_dir;
  document.getElementById("f-q").value = state.q;
}

function updateBgButtons() {
  document.querySelectorAll("[data-bg]").forEach((btn) => {
    const active = btn.getAttribute("data-bg") === state.bgMode;
    btn.classList.toggle("btn-primary", active);
    btn.classList.toggle("is-selected-bg", active);
  });
}

function renderQueueCard(item, idx) {
  const isFocused = idx === state.focusedIdx;
  const webHref = normalizeHttp(item.website);
  const cands = item.logo_candidates || [];
  const dims =
    item.logo_width && item.logo_height ? `${item.logo_width}×${item.logo_height} px` : item.logo_mime || "—";

  return `
    <article class="queue-card ${isFocused ? "is-focused" : ""}" data-club-id="${item.id}" data-idx="${idx}">
      <div class="queue-card-grid">
        <div>
          <div class="club-title-row">
            <span class="mono muted-label">${esc(item.code_ffvb)}</span>
            ${statusBadge(item.logo_status)}
            ${confidenceBadge(item.confidence_tier, item.logo_confidence)}
            ${item.echelon ? `<span class="badge">${esc(item.echelon)}</span>` : ""}
          </div>
          <h3 class="club-name">
            <span>${esc(item.name)}</span>
            ${colorDotsHtml(item.colors)}
          </h3>
          <div class="club-meta-lines">
            <span>📍 ${esc(item.city || "Ville inconnue")} ${item.department ? `(${esc(item.department)}${item.department_name ? ` · ${esc(item.department_name)}` : ""})` : ""}</span>
            <span>🏛 ${esc(item.league_name || "Sans ligue")}</span>
            ${
              webHref
                ? `<a href="${esc(webHref)}" target="_blank" rel="noopener">🌐 ${esc(item.website.replace(/^https?:\/\//i, "").slice(0, 48))} ↗</a>`
                : `<span class="muted-label">Aucun site web FFVB</span>`
            }
            ${
              item.teams_sample?.length
                ? `<span class="muted-label">Équipes : ${item.teams_sample.map(esc).join(" · ")}</span>`
                : ""
            }
          </div>
          <div style="margin-top:10px;display:flex;gap:6px;flex-wrap:wrap">
            <button type="button" class="btn btn-sm btn-primary" data-action="open-fs">⛶ Plein écran</button>
            <a href="${esc(googleImagesUrl(item))}" target="_blank" rel="noopener" class="btn btn-sm">🔍 Google Images ↗</a>
          </div>
        </div>

        <div class="preview-col">
          <div class="preview-stage bg-${esc(state.bgMode)}" data-action="open-fs" title="Cliquer pour ouvrir en plein écran">
            ${
              item.active_logo_url
                ? `<img src="${esc(item.active_logo_url)}" alt="Logo ${esc(item.name)}" />`
                : `<span class="muted-label">Aucun logo actif</span>`
            }
          </div>
          <div style="text-align:center;font-size:12px">
            ${sourceBadge(item.logo_source)}
            <span class="mono muted-label">${esc(dims)} · ${fmtBytes(item.file_size_bytes)}</span>
            ${item.active_logo_url ? `<span class="badge ${item.has_alpha ? "badge-mint" : ""}">${item.has_alpha ? "Transparent" : "Opaque"}</span>` : ""}
            ${item.logo_match_reason ? `<div class="mono muted-label" style="font-size:11px;margin-top:3px">${esc(item.logo_match_reason)}</div>` : ""}
          </div>
          <div class="actions-wrap">
            <button type="button" class="btn btn-sm btn-verify" data-action="verify" ${!item.active_logo_url ? "disabled" : ""}>✓ Validé</button>
            <button type="button" class="btn btn-sm btn-improvable" data-action="improvable" ${!item.active_logo_url ? "disabled" : ""}>~ Améliorable</button>
            <button type="button" class="btn btn-sm btn-reject" data-action="reject">✕ Rejeter</button>
            <button type="button" class="btn btn-sm" data-action="reprobe">↻ Re-tester</button>
          </div>
        </div>

        <div>
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;font-size:12px;font-weight:700;color:var(--ink-soft)">
            <span>Candidats détectés (${cands.length})</span>
            <span class="muted-label">Cliquer pour choisir &amp; valider</span>
          </div>
          ${
            cands.length
              ? `<div class="cands-grid-mini">
                  ${cands
                    .map((cand, cIdx) => {
                      const isActive = item.logo_url && cand.url === item.logo_url;
                      return `
                        <button type="button" class="cand-tile ${isActive ? "is-active" : ""}" data-action="select" data-cand-idx="${cIdx}">
                          <span class="cand-tile-img bg-${esc(state.bgMode)}">
                            <img src="${esc(cand.url)}" alt="Candidat ${cIdx + 1}" referrerpolicy="no-referrer" loading="lazy" onerror="this.style.opacity='0.2'" />
                          </span>
                          <span class="cand-tile-meta">
                            <span style="display:flex;align-items:center;gap:4px;flex-wrap:wrap">
                              <strong class="mono">#${cIdx + 1}</strong>
                              ${sourceBadge(cand.source)}
                              <strong class="mono" style="font-size:11px">${Math.round(Number(cand.confidence || 0) * 100)}%</strong>
                            </span>
                            <span class="cand-tile-title">${esc(cand.external_name || cand.kind || "image")}</span>
                            <span class="cand-tile-sub">${esc(cand.reason || "")}</span>
                          </span>
                        </button>
                      `;
                    })
                    .join("")}
                </div>`
              : `<div class="empty-state" style="padding:18px;font-size:12.5px">Aucun candidat automatique. Ouvrez le mode plein écran pour coller une image ou saisir une URL.</div>`
          }
        </div>
      </div>
    </article>
  `;
}

function renderQueue() {
  renderKpis();
  renderStatusTabs();
  const listEl = document.getElementById("queue-list");
  if (!state.items.length) {
    listEl.innerHTML = `<div class="empty-state">Aucun club ne correspond aux filtres actifs. Essayez « Tous les clubs » ou réinitialisez les filtres.</div>`;
  } else {
    if (state.focusedIdx >= state.items.length) state.focusedIdx = Math.max(0, state.items.length - 1);
    listEl.innerHTML = state.items.map((item, idx) => renderQueueCard(item, idx)).join("");
  }

  const p = state.pagination;
  const bar = document.getElementById("pagination-bar");
  bar.innerHTML = `
    <div class="muted-label">
      ${fmtNum(p.total)} club(s) filtrés · Page <strong class="mono">${p.page}</strong> / <strong class="mono">${p.total_pages}</strong>
    </div>
    <div style="display:flex;gap:8px">
      <button type="button" class="btn btn-sm" data-page="${p.page - 1}" ${p.page <= 1 ? "disabled" : ""}>← Page précédente</button>
      <button type="button" class="btn btn-sm" data-page="${p.page + 1}" ${p.page >= p.total_pages ? "disabled" : ""}>Page suivante →</button>
    </div>
  `;
}

function renderFullscreen() {
  const overlay = document.getElementById("fullscreen-overlay");
  if (!state.fullscreen) {
    overlay.classList.add("hidden");
    overlay.innerHTML = "";
    return;
  }
  overlay.classList.remove("hidden");

  if (!state.items.length) {
    overlay.innerHTML = `
      <div class="fs-topbar">
        <strong>Vérification plein écran</strong>
        <button type="button" class="btn btn-sm" id="fs-close">✕ Quitter (Esc)</button>
      </div>
      <div class="empty-state" style="margin:40px">Aucun club dans la sélection actuelle.</div>
    `;
    return;
  }

  const item = state.items[state.focusedIdx] || state.items[0];
  const globalPos = (state.pagination.page - 1) * state.pagination.per_page + state.focusedIdx + 1;
  const total = state.pagination.total || state.items.length;
  const pct = total ? Math.min(100, Math.round((globalPos / total) * 100)) : 0;

  const webHref = normalizeHttp(item.website);
  const vbCand = (item.logo_candidates || []).find((c) => c.source === "volleybox" && c.page_url);
  const dims =
    item.logo_width && item.logo_height ? `${item.logo_width} × ${item.logo_height} px` : item.logo_mime || "—";
  const cands = item.logo_candidates || [];

  overlay.innerHTML = `
    <header class="fs-topbar">
      <div class="fs-progress-wrap">
        <strong class="mono">#${fmtNum(globalPos)} / ${fmtNum(total)}</strong>
        <div class="fs-progress-bar"><div class="fs-progress-fill" style="width:${pct}%"></div></div>
        <span class="mono" style="font-size:12px;opacity:.8">${state.sessionCount} traités</span>
      </div>
      <div class="fs-topbar-actions">
        <button type="button" class="btn btn-sm ${state.bgMode === "checker" ? "is-selected-bg" : ""}" data-bg="checker">Damier</button>
        <button type="button" class="btn btn-sm ${state.bgMode === "light" ? "is-selected-bg" : ""}" data-bg="light">Clair</button>
        <button type="button" class="btn btn-sm ${state.bgMode === "dark" ? "is-selected-bg" : ""}" data-bg="dark">Sombre</button>
        <button type="button" class="btn btn-sm" id="fs-native-btn" title="Plein écran navigateur">⛶ Écran complet</button>
        <button type="button" class="btn btn-sm" id="fs-undo" ${!state.undoStack.length ? "disabled" : ""} title="Raccourci : Z">↶ Annuler (Z)</button>
        <button type="button" class="btn btn-sm" id="fs-close" title="Quitter (Esc ou F)">✕ Quitter</button>
      </div>
    </header>

    <section class="fs-club-strip">
      <div class="fs-club-brief">
        <div class="fs-club-title">
          <span class="mono" style="font-size:13px;color:var(--ink-muted)">${esc(item.code_ffvb)}</span>
          <span>${esc(item.name)}</span>
          ${colorDotsHtml(item.colors)}
          ${statusBadge(item.logo_status)}
          ${confidenceBadge(item.confidence_tier, item.logo_confidence)}
          ${item.echelon ? `<span class="badge">${esc(item.echelon)}</span>` : ""}
        </div>
        <div class="fs-club-sub">
          <span>📍 <strong>${esc(item.city || "—")}</strong>${item.department ? ` (${esc(item.department)}${item.department_name ? ` · ${esc(item.department_name)}` : ""})` : ""}</span>
          <span>🏛 <strong>${esc(item.league_name || "Sans ligue")}</strong></span>
          ${item.teams_sample?.length ? `<span>🏐 ${item.teams_sample.map(esc).join(" · ")}</span>` : ""}
        </div>
      </div>

      <div class="fs-source-links">
        ${webHref ? `<a href="${esc(webHref)}" target="_blank" rel="noopener" class="btn btn-sm" title="Raccourci : W">🌐 Site officiel ↗</a>` : ""}
        ${vbCand ? `<a href="${esc(vbCand.page_url)}" target="_blank" rel="noopener" class="btn btn-sm">🏐 Fiche Volleybox ↗</a>` : ""}
        ${item.logo_url ? `<a href="${esc(item.logo_url)}" target="_blank" rel="noopener" class="btn btn-sm">🖼 Image source ↗</a>` : ""}
        <a href="${esc(googleImagesUrl(item))}" target="_blank" rel="noopener" class="btn btn-sm">🔍 Google Images ↗</a>
      </div>
    </section>

    <section class="fs-workspace">
      <div class="fs-active-pane">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
          <strong style="font-size:13px;text-transform:uppercase;letter-spacing:.03em;color:var(--ink-muted)">Logo actif stocké</strong>
          <div style="display:flex;gap:6px">
            <button type="button" class="btn btn-sm" id="fs-toggle-bg-on" ${!item.active_logo_url ? "disabled" : ""} title="Effacer l'arrière-plan (T)">🧹 Effacer fond (T)</button>
            <button type="button" class="btn btn-sm" id="fs-toggle-bg-off" ${!item.logo_url ? "disabled" : ""} title="Restaurer l'original sans effacement de fond">↺ Original</button>
          </div>
        </div>

        <div class="fs-active-stage bg-${esc(state.bgMode)}" id="fs-drop-zone" title="Glisser-déposer une image ou coller (Ctrl+V)">
          ${
            item.active_logo_url
              ? `<img src="${esc(item.active_logo_url)}" alt="Logo actif ${esc(item.name)}" />`
              : `<div style="text-align:center;color:var(--ink-muted)"><div>Aucun logo actif</div><small>Glissez une image ou collez (Ctrl+V)</small></div>`
          }
        </div>

        <div class="fs-crest-previews">
          <div class="fs-mini-avatars">
            <span class="muted-label">Aperçu UI :</span>
            <span class="mini-crest mini-crest-48 bg-${esc(state.bgMode)}">${item.active_logo_url ? `<img src="${esc(item.active_logo_url)}" alt="" />` : "—"}</span>
            <span class="mini-crest mini-crest-28 bg-${esc(state.bgMode)}">${item.active_logo_url ? `<img src="${esc(item.active_logo_url)}" alt="" />` : "—"}</span>
          </div>
          <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
            ${sourceBadge(item.logo_source)}
            <span class="mono" style="font-size:12px">${esc(dims)}</span>
            <span class="mono muted-label">${fmtBytes(item.file_size_bytes)}</span>
            ${item.active_logo_url ? `<span class="badge ${item.has_alpha ? "badge-mint" : "badge-amber"}">${item.has_alpha ? "Fond transparent" : "Fond opaque"}</span>` : ""}
          </div>
        </div>

        <div class="fs-source-details">
          <div><strong>Données sources :</strong> ${item.logo_external_name ? esc(item.logo_external_name) : "—"} ${item.logo_external_id ? `<span class="mono muted-label">(ID ${esc(item.logo_external_id)})</span>` : ""}</div>
          <div class="mono" style="font-size:11.5px;color:var(--ink-soft)">Raison : ${esc(item.logo_match_reason || "—")}</div>
          ${item.logo_url ? `<div class="mono" style="font-size:11px;color:var(--ink-muted);word-break:break-all">Source : ${esc(item.logo_url)}</div>` : ""}
        </div>

        <div class="fs-url-row">
          <input type="url" id="fs-custom-url" placeholder="Coller une URL directe d'image (touche U) ou Ctrl+V une image…" />
          <button type="button" class="btn btn-sm btn-primary" id="fs-apply-url">Appliquer</button>
          <label class="btn btn-sm" style="cursor:pointer">
            📁 Fichier
            <input type="file" id="fs-file-input" accept="image/*" class="hidden" />
          </label>
        </div>
      </div>

      <div class="fs-candidates-pane">
        <div class="fs-cands-header">
          <div>
            <strong style="font-size:14px">Tous les candidats détectés (${cands.length})</strong>
            <span class="muted-label" style="margin-left:8px">Clic ou touche <kbd>1</kbd>–<kbd>8</kbd> = Valider · Bouton « ~ Améliorable » = Accepter comme améliorable</span>
          </div>
          <button type="button" class="btn btn-sm" id="fs-reprobe" title="Relancer Volleybox + extraction site web (R)">↻ Re-tester en direct (R)</button>
        </div>

        ${
          cands.length
            ? `<div class="fs-cands-grid">
                ${cands
                  .map((cand, idx) => {
                    const isActive = item.logo_url && cand.url === item.logo_url;
                    return `
                      <div class="fs-cand-card ${isActive ? "is-active" : ""}">
                        <div class="fs-cand-img-box bg-${esc(state.bgMode)}" data-fs-select="${idx}" data-fs-status="VERIFIED" title="Cliquer pour choisir et valider (#${idx + 1})">
                          <img src="${esc(cand.url)}" alt="Candidat ${idx + 1}" referrerpolicy="no-referrer" onerror="this.style.opacity='0.2'" />
                        </div>
                        <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap">
                          <span style="display:flex;align-items:center;gap:5px">
                            <kbd>${idx + 1}</kbd>
                            ${sourceBadge(cand.source)}
                            <strong class="mono" style="font-size:12px">${Math.round(Number(cand.confidence || 0) * 100)}%</strong>
                          </span>
                          ${isActive ? `<span class="badge badge-mint">Actif</span>` : ""}
                        </div>
                        <div style="font-size:12.5px;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${esc(cand.external_name || cand.kind || "")}">
                          ${esc(cand.external_name ? `${cand.external_name}${cand.external_city ? ` (${cand.external_city})` : ""}` : cand.kind || "image")}
                        </div>
                        <div class="mono muted-label" style="font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${esc(cand.reason || "")}">
                          ${esc(cand.reason || "—")}
                        </div>
                        <div class="fs-cand-actions">
                          <button type="button" class="btn btn-sm btn-verify" style="flex:1" data-fs-select="${idx}" data-fs-status="VERIFIED">✓ Validé</button>
                          <button type="button" class="btn btn-sm btn-improvable" data-fs-select="${idx}" data-fs-status="IMPROVABLE" title="Accepter comme améliorable">~ Améliorable</button>
                          <a href="${esc(cand.url)}" target="_blank" rel="noopener" class="btn btn-sm" title="Ouvrir l'image source">↗</a>
                        </div>
                      </div>
                    `;
                  })
                  .join("")}
              </div>`
            : `<div class="empty-state">Aucun candidat détecté automatiquement. Essayez <strong>↻ Re-tester en direct (R)</strong>, ouvrez le site web (<kbd>W</kbd>) ou Google Images, puis collez l'image (<kbd>Ctrl+V</kbd>) ou son URL (<kbd>U</kbd>).</div>`
        }
      </div>
    </section>

    <footer class="fs-bottom-bar">
      <div class="fs-decision-group">
        <button type="button" class="btn btn-lg btn-verify" id="fs-btn-verify" ${!item.active_logo_url ? "disabled" : ""}><kbd>V</kbd> ✓ Validé (Certain)</button>
        <button type="button" class="btn btn-lg btn-improvable" id="fs-btn-improvable" ${!item.active_logo_url ? "disabled" : ""}><kbd>A</kbd> ~ Accepté · Améliorable</button>
        <input type="text" class="fs-note-input" id="fs-note-input" list="fs-note-presets" placeholder="Note optionnelle (ex: Basse résolution)…" />
        <datalist id="fs-note-presets">
          <option value="Basse résolution"></option>
          <option value="Fond blanc / opaque"></option>
          <option value="Ancien logo du club"></option>
          <option value="Logo texte / bannière"></option>
          <option value="Recadrage perfectible"></option>
        </datalist>
        <button type="button" class="btn btn-lg btn-review" id="fs-btn-review" ${!item.active_logo_url ? "disabled" : ""}><kbd>D</kbd> ? Incertain</button>
        <button type="button" class="btn btn-lg btn-reject" id="fs-btn-reject"><kbd>X</kbd> ✕ Rejeter</button>
      </div>

      <div style="display:flex;gap:8px;align-items:center">
        <button type="button" class="btn btn-lg" id="fs-prev"><kbd>←</kbd> Précédent</button>
        <button type="button" class="btn btn-lg btn-primary" id="fs-next">Suivant <kbd>→</kbd></button>
      </div>
    </footer>
  `;
}

async function fetchQueue(keepFocusId = null) {
  const data = await apiGet("/api/logos/review", {
    status: state.status,
    confidence: state.confidence,
    league_id: state.league_id,
    department: state.department,
    source: state.source,
    echelon: state.echelon,
    quality: state.quality,
    sort_by: state.sort_by,
    sort_dir: state.sort_dir,
    q: state.q,
    page: state.page,
    per_page: state.per_page,
  });
  state.summary = data.summary;
  state.facets = data.facets || { leagues: [], departments: [] };
  state.items = data.items || [];
  state.pagination = data.pagination || { total: 0, page: 1, per_page: state.per_page, total_pages: 1 };

  if (keepFocusId !== null) {
    const found = state.items.findIndex((it) => it.id === keepFocusId);
    state.focusedIdx = found >= 0 ? found : Math.min(state.focusedIdx, Math.max(0, state.items.length - 1));
  } else {
    state.focusedIdx = Math.min(state.focusedIdx, Math.max(0, state.items.length - 1));
  }

  renderFacetDropdowns();
  syncFilterControls();
  renderQueue();
  if (state.fullscreen) renderFullscreen();
}

async function refreshSummaryOnly() {
  const data = await apiGet("/api/logos/review", { status: state.status, page: 1, per_page: 1 });
  state.summary = data.summary;
  renderKpis();
  renderStatusTabs();
}

function updateItemInPlace(updated) {
  const idx = state.items.findIndex((it) => it.id === updated.id);
  if (idx >= 0) {
    state.items[idx] = updated;
  }
}

async function moveFocus(delta) {
  if (!state.items.length) return;
  const target = state.focusedIdx + delta;
  if (target >= 0 && target < state.items.length) {
    state.focusedIdx = target;
    if (state.fullscreen) {
      renderFullscreen();
    } else {
      document.querySelectorAll(".queue-card").forEach((el, i) => el.classList.toggle("is-focused", i === state.focusedIdx));
      document.querySelectorAll(".queue-card")[state.focusedIdx]?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
    return;
  }

  if (delta > 0 && state.pagination.page < state.pagination.total_pages) {
    state.page += 1;
    state.focusedIdx = 0;
    await fetchQueue();
  } else if (delta < 0 && state.pagination.page > 1) {
    state.page -= 1;
    await fetchQueue();
    state.focusedIdx = Math.max(0, state.items.length - 1);
    if (state.fullscreen) renderFullscreen();
    else renderQueue();
  }
}

function pushUndoSnapshot(item) {
  state.undoStack.push({
    id: item.id,
    logo_status: item.logo_status,
    logo_url: item.logo_url,
    logo_match_reason: item.logo_match_reason,
  });
  if (state.undoStack.length > 25) state.undoStack.shift();
}

async function runClubAction(clubId, action, opts = {}) {
  if (state.busy) return null;
  state.busy = true;
  const card = document.querySelector(`.queue-card[data-club-id="${clubId}"]`);
  card?.classList.add("is-busy");
  const prevItem = state.items.find((it) => it.id === clubId);

  try {
    let updated = null;
    if (action === "verify" || action === "improvable" || action === "review") {
      if (prevItem) pushUndoSnapshot(prevItem);
      const statusMap = { verify: "VERIFIED", improvable: "IMPROVABLE", review: "REVIEW" };
      updated = await apiPost(`/api/logos/${clubId}/verify`, {
        status: statusMap[action],
        note: opts.note || null,
      });
      state.sessionCount += 1;
    } else if (action === "reject") {
      if (prevItem) pushUndoSnapshot(prevItem);
      updated = await apiPost(`/api/logos/${clubId}/reject`, { note: opts.note || null });
      state.sessionCount += 1;
    } else if (action === "select") {
      if (prevItem) pushUndoSnapshot(prevItem);
      updated = await apiPost(`/api/logos/${clubId}/select`, {
        candidate_index: opts.candidate_index,
        status: opts.status || "VERIFIED",
        remove_bg: true,
      });
      state.sessionCount += 1;
    } else if (action === "custom-url") {
      if (prevItem) pushUndoSnapshot(prevItem);
      updated = await apiPost(`/api/logos/${clubId}/custom-url`, {
        url: opts.url,
        status: opts.status || "VERIFIED",
        remove_bg: true,
      });
      state.sessionCount += 1;
    } else if (action === "upload") {
      if (prevItem) pushUndoSnapshot(prevItem);
      updated = await apiPost(`/api/logos/${clubId}/upload`, {
        filename: opts.filename || "paste.png",
        data_base64: opts.data_base64,
        status: opts.status || "VERIFIED",
        remove_bg: true,
      });
      state.sessionCount += 1;
    } else if (action === "reprobe") {
      updated = await apiPost(`/api/logos/${clubId}/reprobe`);
      toast("Candidats ré-analysés en direct");
    } else if (action === "toggle-bg") {
      updated = await apiPost(`/api/logos/${clubId}/toggle-bg`, { remove_bg: Boolean(opts.remove_bg) });
      toast(opts.remove_bg ? "Arrière-plan nettoyé" : "Image originale restaurée");
    }

    if (updated) {
      updateItemInPlace(updated);
      renderQueue();
      if (state.fullscreen) renderFullscreen();
      refreshSummaryOnly().catch(() => {});
      if (opts.advance) {
        await moveFocus(1);
      }
    }
    return updated;
  } catch (err) {
    toast(err.message || "Erreur lors de l'action", true);
    return null;
  } finally {
    state.busy = false;
    card?.classList.remove("is-busy");
  }
}

async function undoLastAction() {
  const snap = state.undoStack.pop();
  if (!snap) return;
  try {
    let updated;
    if (snap.logo_status === "REJECTED") {
      updated = await apiPost(`/api/logos/${snap.id}/reject`, { note: snap.logo_match_reason });
    } else if (snap.logo_url) {
      updated = await apiPost(`/api/logos/${snap.id}/custom-url`, {
        url: snap.logo_url,
        status: ["VERIFIED", "IMPROVABLE", "REVIEW"].includes(snap.logo_status) ? snap.logo_status : "REVIEW",
        remove_bg: true,
      });
    } else {
      toast("Impossible d'annuler ce changement sans URL source", true);
      return;
    }
    if (updated) {
      updateItemInPlace(updated);
      const idx = state.items.findIndex((it) => it.id === updated.id);
      if (idx >= 0) state.focusedIdx = idx;
      renderQueue();
      if (state.fullscreen) renderFullscreen();
      refreshSummaryOnly().catch(() => {});
      toast(`Action annulée pour ${updated.name}`);
    }
  } catch (err) {
    toast(err.message || "Erreur lors de l'annulation", true);
  }
}

function handleImageFileUpload(file) {
  if (!file || !file.type.startsWith("image/")) {
    toast("Veuillez fournir un fichier image valide.", true);
    return;
  }
  const activeItem = state.items[state.focusedIdx];
  if (!activeItem) return;
  const reader = new FileReader();
  reader.onload = () => {
    runClubAction(activeItem.id, "upload", {
      filename: file.name || "image.png",
      data_base64: String(reader.result || ""),
      status: "VERIFIED",
    });
  };
  reader.readAsDataURL(file);
}

function setBgMode(mode) {
  state.bgMode = mode;
  localStorage.setItem("spyke_logo_bg", mode);
  updateBgButtons();
  renderQueue();
  if (state.fullscreen) renderFullscreen();
}

function cycleBgMode() {
  const order = ["checker", "light", "dark"];
  const next = order[(order.indexOf(state.bgMode) + 1) % order.length];
  setBgMode(next);
}

// ── Event Wiring ─────────────────────────────────────────────────────────────

document.getElementById("status-tabs")?.addEventListener("click", (ev) => {
  const btn = ev.target.closest("[data-status-tab]");
  if (!btn) return;
  state.status = btn.getAttribute("data-status-tab") || "ALL";
  state.page = 1;
  state.focusedIdx = 0;
  fetchQueue();
});

document.getElementById("filter-bar")?.addEventListener("submit", (ev) => {
  ev.preventDefault();
  const fd = new FormData(ev.currentTarget);
  state.league_id = String(fd.get("league_id") || "");
  state.department = String(fd.get("department") || "");
  state.confidence = String(fd.get("confidence") || "");
  state.source = String(fd.get("source") || "");
  state.echelon = String(fd.get("echelon") || "");
  state.quality = String(fd.get("quality") || "");
  state.sort_by = String(fd.get("sort_by") || "priority");
  state.sort_dir = String(fd.get("sort_dir") || "asc");
  state.q = String(fd.get("q") || "").trim();
  state.page = 1;
  state.focusedIdx = 0;
  fetchQueue();
});

document.getElementById("filter-bar")?.addEventListener("change", (ev) => {
  if (ev.target.tagName === "SELECT") {
    document.getElementById("filter-bar").requestSubmit();
  }
});

document.getElementById("btn-reset-filters")?.addEventListener("click", () => {
  state.status = "ALL";
  state.confidence = "";
  state.league_id = "";
  state.department = "";
  state.source = "";
  state.echelon = "";
  state.quality = "";
  state.sort_by = "priority";
  state.sort_dir = "asc";
  state.q = "";
  state.page = 1;
  state.focusedIdx = 0;
  fetchQueue();
});

document.getElementById("studio-root")?.addEventListener("click", (ev) => {
  const bgBtn = ev.target.closest("[data-bg]");
  if (bgBtn) {
    setBgMode(bgBtn.getAttribute("data-bg") || "checker");
    return;
  }

  const pageBtn = ev.target.closest("[data-page]");
  if (pageBtn && !pageBtn.disabled) {
    state.page = Number(pageBtn.getAttribute("data-page") || 1);
    state.focusedIdx = 0;
    fetchQueue();
    window.scrollTo({ top: 0, behavior: "smooth" });
    return;
  }

  const card = ev.target.closest(".queue-card");
  if (!card) return;
  const idx = Number(card.getAttribute("data-idx") || 0);
  state.focusedIdx = idx;
  document.querySelectorAll(".queue-card").forEach((el, i) => el.classList.toggle("is-focused", i === idx));

  const actionEl = ev.target.closest("[data-action]");
  if (!actionEl) return;
  const action = actionEl.getAttribute("data-action");
  const clubId = Number(card.getAttribute("data-club-id"));

  if (action === "open-fs") {
    state.fullscreen = true;
    renderFullscreen();
  } else if (action === "select") {
    const cIdx = Number(actionEl.getAttribute("data-cand-idx"));
    runClubAction(clubId, "select", { candidate_index: cIdx, status: "VERIFIED" });
  } else {
    runClubAction(clubId, action);
  }
});

document.getElementById("btn-enter-fullscreen")?.addEventListener("click", () => {
  state.fullscreen = true;
  renderFullscreen();
});

// Fullscreen delegated click handlers
const fsOverlay = document.getElementById("fullscreen-overlay");
fsOverlay?.addEventListener("click", (ev) => {
  const item = state.items[state.focusedIdx];
  if (ev.target.closest("#fs-close")) {
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    state.fullscreen = false;
    renderFullscreen();
    return;
  }
  const bgBtn = ev.target.closest("[data-bg]");
  if (bgBtn) {
    setBgMode(bgBtn.getAttribute("data-bg") || "checker");
    return;
  }
  if (ev.target.closest("#fs-native-btn")) {
    if (!document.fullscreenElement) {
      document.documentElement.requestFullscreen?.().catch(() => {});
    } else {
      document.exitFullscreen?.().catch(() => {});
    }
    return;
  }
  if (ev.target.closest("#fs-undo")) {
    undoLastAction();
    return;
  }
  if (!item) return;

  if (ev.target.closest("#fs-prev")) {
    moveFocus(-1);
  } else if (ev.target.closest("#fs-next")) {
    moveFocus(1);
  } else if (ev.target.closest("#fs-btn-verify")) {
    const note = document.getElementById("fs-note-input")?.value || "";
    runClubAction(item.id, "verify", { note, advance: true });
  } else if (ev.target.closest("#fs-btn-improvable")) {
    const note = document.getElementById("fs-note-input")?.value || "";
    runClubAction(item.id, "improvable", { note, advance: true });
  } else if (ev.target.closest("#fs-btn-review")) {
    const note = document.getElementById("fs-note-input")?.value || "";
    runClubAction(item.id, "review", { note, advance: true });
  } else if (ev.target.closest("#fs-btn-reject")) {
    const note = document.getElementById("fs-note-input")?.value || "";
    runClubAction(item.id, "reject", { note, advance: true });
  } else if (ev.target.closest("#fs-reprobe")) {
    runClubAction(item.id, "reprobe");
  } else if (ev.target.closest("#fs-toggle-bg-on")) {
    runClubAction(item.id, "toggle-bg", { remove_bg: true });
  } else if (ev.target.closest("#fs-toggle-bg-off")) {
    runClubAction(item.id, "toggle-bg", { remove_bg: false });
  } else if (ev.target.closest("#fs-apply-url")) {
    const urlVal = document.getElementById("fs-custom-url")?.value?.trim();
    if (urlVal) runClubAction(item.id, "custom-url", { url: urlVal, status: "VERIFIED" });
  } else {
    const selEl = ev.target.closest("[data-fs-select]");
    if (selEl) {
      const cIdx = Number(selEl.getAttribute("data-fs-select"));
      const st = selEl.getAttribute("data-fs-status") || (ev.shiftKey ? "IMPROVABLE" : "VERIFIED");
      runClubAction(item.id, "select", { candidate_index: cIdx, status: st, advance: true });
    }
  }
});

fsOverlay?.addEventListener("change", (ev) => {
  if (ev.target.id === "fs-file-input" && ev.target.files?.[0]) {
    handleImageFileUpload(ev.target.files[0]);
  }
});

// Drag & Drop in Fullscreen
fsOverlay?.addEventListener("dragover", (ev) => {
  const dropZone = ev.target.closest("#fs-drop-zone");
  if (!dropZone) return;
  ev.preventDefault();
  dropZone.classList.add("is-dragover");
});

fsOverlay?.addEventListener("dragleave", (ev) => {
  const dropZone = ev.target.closest("#fs-drop-zone");
  if (dropZone) dropZone.classList.remove("is-dragover");
});

fsOverlay?.addEventListener("drop", (ev) => {
  const dropZone = ev.target.closest("#fs-drop-zone");
  if (!dropZone) return;
  ev.preventDefault();
  dropZone.classList.remove("is-dragover");
  const file = ev.dataTransfer?.files?.[0];
  if (file) handleImageFileUpload(file);
});

// Paste image directly (Ctrl+V) when in Fullscreen
document.addEventListener("paste", (ev) => {
  if (!state.fullscreen) return;
  const activeTag = document.activeElement?.tagName;
  if (activeTag === "INPUT" || activeTag === "TEXTAREA") return;
  const items = ev.clipboardData?.items;
  if (!items) return;
  for (const clip of items) {
    if (clip.type.startsWith("image/")) {
      ev.preventDefault();
      const file = clip.getAsFile();
      if (file) handleImageFileUpload(file);
      return;
    }
  }
});

// Live Tester Modal
const testerModal = document.getElementById("tester-modal");
document.getElementById("btn-open-tester")?.addEventListener("click", () => {
  testerModal?.classList.remove("hidden");
  document.getElementById("tester-input")?.focus();
});
document.getElementById("btn-close-tester")?.addEventListener("click", () => {
  testerModal?.classList.add("hidden");
});
testerModal?.addEventListener("click", (ev) => {
  if (ev.target === testerModal) testerModal.classList.add("hidden");
});
document.getElementById("tester-form")?.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const qVal = document.getElementById("tester-input").value.trim();
  const live = document.getElementById("tester-live").checked;
  const resEl = document.getElementById("tester-results");
  if (!qVal) return;
  resEl.innerHTML = `<div class="muted-label">Analyse en cours…</div>`;
  try {
    const hits = await apiGet("/api/logos/test", { q: qVal, live });
    if (!hits.length) {
      resEl.innerHTML = `<div class="empty-state">Aucun club trouvé pour « ${esc(qVal)} ».</div>`;
      return;
    }
    resEl.innerHTML = hits
      .map(
        (r) => `
      <div class="tester-hit">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <div>
            <strong>${esc(r.name)}</strong> <span class="mono muted-label">(${esc(r.code_ffvb)})</span>
            · ${esc(r.city || "—")} (${esc(r.department || "—")})
          </div>
          <div style="display:flex;gap:6px;align-items:center">
            <span>Prédit : ${statusBadge(r.predicted_status)}</span>
            ${r.image_meta ? `<span class="mono muted-label">${r.image_meta.width || "?"}×${r.image_meta.height || "?"} ${esc(r.image_meta.mime)}</span>` : ""}
          </div>
        </div>
        <div class="tester-cands">
          ${
            r.candidates?.length
              ? r.candidates
                  .map(
                    (c, i) => `
                <div class="cand-tile">
                  <div class="cand-tile-img bg-${esc(state.bgMode)}"><img src="${esc(c.url)}" alt="" referrerpolicy="no-referrer" /></div>
                  <div class="cand-tile-meta">
                    <span><strong class="mono">#${i + 1}</strong> ${sourceBadge(c.source)} <strong class="mono">${Math.round((c.confidence || 0) * 100)}%</strong></span>
                    <span class="cand-tile-title">${esc(c.external_name || c.kind || "image")}</span>
                    <span class="cand-tile-sub">${esc(c.reason || "")}</span>
                  </div>
                </div>`
                  )
                  .join("")
              : `<span class="muted-label">Aucun candidat détecté.</span>`
          }
        </div>
      </div>`
      )
      .join("");
  } catch (err) {
    resEl.innerHTML = `<div class="empty-state">${esc(err.message)}</div>`;
  }
});

// Keyboard shortcuts
document.addEventListener("keydown", (ev) => {
  const tag = document.activeElement?.tagName;
  const inInput = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
  if (ev.key === "Escape") {
    if (!testerModal?.classList.contains("hidden")) {
      testerModal.classList.add("hidden");
      return;
    }
    if (state.fullscreen) {
      if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
      state.fullscreen = false;
      renderFullscreen();
      return;
    }
  }
  if (inInput) {
    if (ev.key === "Enter" && document.activeElement?.id === "fs-custom-url") {
      ev.preventDefault();
      document.getElementById("fs-apply-url")?.click();
    }
    return;
  }

  const k = ev.key.toLowerCase();
  if (k === "f") {
    ev.preventDefault();
    state.fullscreen = !state.fullscreen;
    renderFullscreen();
    return;
  }
  if (k === "b") {
    ev.preventDefault();
    cycleBgMode();
    return;
  }
  if (k === "z") {
    ev.preventDefault();
    undoLastAction();
    return;
  }

  const item = state.items[state.focusedIdx];
  if (!item) return;

  if (k === "arrowdown" || k === "arrowright" || k === "j" || (state.fullscreen && ev.key === " ")) {
    ev.preventDefault();
    moveFocus(1);
  } else if (k === "arrowup" || k === "arrowleft" || k === "k") {
    ev.preventDefault();
    moveFocus(-1);
  } else if (k === "v" && item.active_logo_url) {
    ev.preventDefault();
    const note = document.getElementById("fs-note-input")?.value || "";
    runClubAction(item.id, "verify", { note, advance: true });
  } else if (k === "a" && item.active_logo_url) {
    ev.preventDefault();
    const note = document.getElementById("fs-note-input")?.value || "";
    runClubAction(item.id, "improvable", { note, advance: true });
  } else if (k === "d" && item.active_logo_url) {
    ev.preventDefault();
    const note = document.getElementById("fs-note-input")?.value || "";
    runClubAction(item.id, "review", { note, advance: true });
  } else if (k === "x") {
    ev.preventDefault();
    const note = document.getElementById("fs-note-input")?.value || "";
    runClubAction(item.id, "reject", { note, advance: true });
  } else if (k === "r") {
    ev.preventDefault();
    runClubAction(item.id, "reprobe");
  } else if (k === "t" && item.active_logo_url) {
    ev.preventDefault();
    runClubAction(item.id, "toggle-bg", { remove_bg: !item.has_alpha });
  } else if (k === "w" && item.website) {
    ev.preventDefault();
    window.open(normalizeHttp(item.website), "_blank", "noopener");
  } else if (k === "u" && state.fullscreen) {
    ev.preventDefault();
    document.getElementById("fs-custom-url")?.focus();
  } else if (/^[1-8]$/.test(k)) {
    const cIdx = Number(k) - 1;
    if (item.logo_candidates?.[cIdx]) {
      ev.preventDefault();
      runClubAction(item.id, "select", {
        candidate_index: cIdx,
        status: ev.shiftKey ? "IMPROVABLE" : "VERIFIED",
        advance: true,
      });
    }
  }
});

// Boot
updateBgButtons();
fetchQueue().catch((err) => {
  document.getElementById("queue-list").innerHTML = `<div class="empty-state">${esc(err.message)}</div>`;
});
