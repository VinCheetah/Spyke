// Search & Multi-filter Directory views for all Spyke entities
import {
  apiGet,
  breadcrumbs,
  clubAvatarHtml,
  clubLogoThumb,
  colorSwatches,
  esc,
  fmtDate,
  fmtNum,
  fmtPct,
  genderBadge,
  getFilterOptions,
  levelBadgeHtml,
  navigate,
  paginationHtml,
  roleBadgeHtml,
  selectOptions,
  statusBadge,
  volleyLoaderHtml,
} from "/static/api.js";
import { renderFranceLeagueMiniMap } from "/static/charts.js";

function bindDirectoryLifecycle(root, basePath, state, formEl) {
  formEl.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const fd = new FormData(formEl);
    for (const [k, v] of fd.entries()) {
      state[k] = String(v);
    }
    formEl.querySelectorAll('input[type="checkbox"]').forEach((cb) => {
      if (cb.hasAttribute("data-bool-false")) {
        state[cb.name] = cb.checked ? "true" : "false";
      } else {
        state[cb.name] = cb.checked ? "true" : "";
      }
    });
    state.page = 1;
    const p = new URLSearchParams(
      Object.entries(state).filter(([, v]) => v !== "" && v !== null && v !== undefined && v !== false)
    );
    navigate(`${basePath}?${p.toString()}`);
  });

  root.querySelectorAll("[data-page]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.page = Number(btn.getAttribute("data-page")) || 1;
      const p = new URLSearchParams(
        Object.entries(state).filter(([, v]) => v !== "" && v !== null && v !== undefined && v !== false)
      );
      navigate(`${basePath}?${p.toString()}`);
    });
  });

  root.querySelectorAll("th[data-sort]").forEach((th) => {
    th.addEventListener("click", () => {
      const col = th.getAttribute("data-sort");
      if (state.sort_by === col) {
        state.sort_dir = state.sort_dir === "desc" ? "asc" : "desc";
      } else {
        state.sort_by = col;
        state.sort_dir = col === "name" || col === "code" || col === "city" ? "asc" : "desc";
      }
      state.page = 1;
      const p = new URLSearchParams(
        Object.entries(state).filter(([, v]) => v !== "" && v !== null && v !== undefined && v !== false)
      );
      navigate(`${basePath}?${p.toString()}`);
    });
  });
}

function sortArrow(state, col) {
  if (state.sort_by !== col) return "";
  return state.sort_dir === "asc" ? " ▲" : " ▼";
}

/* ── GLOBAL SEARCH PAGE ───────────────────────────────────────────────────── */
export async function renderSearchView(root, query) {
  const q = query.get("q") || "";
  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Recherche globale" }])}
    <div class="page-header">
      <div>
        <span class="eyebrow">Recherche Universelle</span>
        <h1 class="page-title">${q ? `Résultats pour « ${esc(q)} »` : "Rechercher dans toute la base FFVB"}</h1>
      </div>
    </div>
    <form class="filter-bar" id="full-search-form">
      <div class="filter-field wide">
        <label>Mot-clé (nom, licence, code club, code match, ville, gymnase…)</label>
        <input type="search" name="q" value="${esc(q)}" placeholder="Ex: Dupont, Nantes, SMAA010, LIPL..." autofocus />
      </div>
      <button type="submit" class="btn btn-primary">Rechercher</button>
    </form>
    <div id="full-search-body"></div>
  `;

  document.getElementById("full-search-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const val = String(new FormData(ev.currentTarget).get("q") || "").trim();
    navigate(`/search?q=${encodeURIComponent(val)}`);
  });

  if (!q.trim()) {
    document.getElementById("full-search-body").innerHTML = `<div class="card empty-state">Saisissez un terme ci-dessus pour interroger joueurs, coachs, arbitres, clubs, équipes, matchs, poules et salles.</div>`;
    return;
  }

  const data = await apiGet("/api/search", { q, limit: 20 });
  const g = data.groups || {};

  if (!data.total) {
    document.getElementById("full-search-body").innerHTML = `<div class="card empty-state">Aucun résultat trouvé pour « ${esc(q)} ».</div>`;
    return;
  }

  const sections = [];
  if (g.persons?.length) {
    sections.push(`
      <div class="card">
        <div class="card-header"><h2 class="card-title">Personnes — Joueurs, Coachs &amp; Arbitres (${g.persons.length})</h2></div>
        <div class="grid-3">
          ${g.persons
            .map(
              (p) => `
            <div style="border:1px solid var(--border);border-radius:8px;padding:10px 12px;background:var(--surface-alt)">
              <a href="/${esc(p.primary_route)}/${p.id}" class="link-strong" data-link>${esc(p.full_name)}</a>
              <div class="mono" style="font-size:11.5px;color:var(--ink-muted)">Licence : ${esc(p.licence || "—")}</div>
              <div style="display:flex;flex-wrap:wrap;gap:4px;margin-top:6px">
                ${p.is_player ? `<a href="/players/${p.id}" data-link class="badge badge-clay">Joueur</a>` : ""}
                ${p.is_coach ? `<a href="/coaches/${p.id}" data-link class="badge badge-blue">Coach</a>` : ""}
                ${p.is_referee ? `<a href="/referees/${p.id}" data-link class="badge badge-mint">Arbitre</a>` : ""}
              </div>
            </div>`
            )
            .join("")}
        </div>
      </div>
    `);
  }
  if (g.clubs?.length) {
    sections.push(`
      <div class="card">
        <div class="card-header"><h2 class="card-title">Clubs (${g.clubs.length})</h2></div>
        <div class="grid-3">
          ${g.clubs
            .map(
              (c) => `
            <a href="/clubs/${c.id}" data-link style="border:1px solid var(--border);border-radius:10px;padding:10px 12px;display:flex;align-items:center;gap:10px;background:var(--surface-alt)">
              ${clubAvatarHtml(c.name, c.logo_url, c.colors, "sm")}
              <div style="min-width:0;flex:1">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
                  <strong style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(c.name)}</strong> ${colorSwatches(c.colors)}
                </div>
                <div style="font-size:12px;color:var(--ink-muted)">${esc(c.code_ffvb)} · ${esc(c.city || "")} (${esc(c.department || "")})</div>
              </div>
            </a>`
            )
            .join("")}
        </div>
      </div>
    `);
  }
  if (g.teams?.length) {
    sections.push(`
      <div class="card">
        <div class="card-header"><h2 class="card-title">Équipes (${g.teams.length})</h2></div>
        <div class="grid-3">
          ${g.teams
            .map(
              (t) => `
            <a href="/teams/${t.id}" data-link style="border:1px solid var(--border);border-radius:8px;padding:10px 12px;display:block">
              <strong>${esc(t.name)}</strong>
              <div style="font-size:12px;color:var(--ink-muted)">${esc(t.season)} · ${esc(t.pool_code)} · ${esc(t.division)}</div>
            </a>`
            )
            .join("")}
        </div>
      </div>
    `);
  }
  if (g.matches?.length) {
    sections.push(`
      <div class="card">
        <div class="card-header"><h2 class="card-title">Matchs (${g.matches.length})</h2></div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Code</th><th>Date</th><th>Poule</th><th>Domicile</th><th>Extérieur</th><th>Score</th></tr></thead>
            <tbody>
              ${g.matches
                .map(
                  (m) => `
                <tr>
                  <td class="mono">
                    <a href="/matches/${m.id}" class="link-strong" data-link>${esc(m.code)}</a>
                  </td>
                  <td class="mono">${fmtDate(m.date)}</td>
                  <td>${esc(m.pool_code)}</td>
                  <td>${esc(m.home_name)}</td>
                  <td>${esc(m.away_name)}</td>
                  <td class="mono"><strong>${m.home_sets ?? "—"} - ${m.away_sets ?? "—"}</strong></td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    `);
  }
  if (g.pools?.length || g.competitions?.length || g.venues?.length || g.entities?.length) {
    sections.push(`
      <div class="grid-2">
        ${
          g.pools?.length
            ? `<div class="card"><div class="card-header"><h2 class="card-title">Poules (${g.pools.length})</h2></div>${g.pools
                .map((p) => `<div style="padding:5px 0;border-bottom:1px solid var(--border)"><a href="/pools/${p.id}" class="link-strong" data-link>${esc(p.code)} — ${esc(p.name)}</a> <span class="badge">${esc(p.season)}</span></div>`)
                .join("")}</div>`
            : ""
        }
        ${
          g.competitions?.length
            ? `<div class="card"><div class="card-header"><h2 class="card-title">Compétitions (${g.competitions.length})</h2></div>${g.competitions
                .map((c) => `<div style="padding:5px 0;border-bottom:1px solid var(--border)"><a href="/competitions/${c.id}" class="link-strong" data-link>${esc(c.name)}</a> <span class="badge">${esc(c.season)}</span></div>`)
                .join("")}</div>`
            : ""
        }
        ${
          g.venues?.length
            ? `<div class="card"><div class="card-header"><h2 class="card-title">Salles &amp; Gymnases (${g.venues.length})</h2></div>${g.venues
                .map((v) => `<div style="padding:5px 0;border-bottom:1px solid var(--border)"><a href="/venues/${v.id}" class="link-strong" data-link>${esc(v.name)}</a> <span style="font-size:12px;color:var(--ink-muted)">${esc(v.postal_code || "")} ${esc(v.city || "")}</span></div>`)
                .join("")}</div>`
            : ""
        }
        ${
          g.entities?.length
            ? `<div class="card"><div class="card-header"><h2 class="card-title">Ligues &amp; Entités (${g.entities.length})</h2></div>${g.entities
                .map((e) => `<div style="padding:5px 0;border-bottom:1px solid var(--border)"><a href="/entities/${e.id}" class="link-strong" data-link>${esc(e.code_ffvb)} — ${esc(e.name)}</a></div>`)
                .join("")}</div>`
            : ""
        }
      </div>
    `);
  }

  document.getElementById("full-search-body").innerHTML = `<div class="stack">${sections.join("")}</div>`;
}

/* ── 1. PLAYERS DIRECTORY ─────────────────────────────────────────────────── */
export async function renderPlayersListView(root, query) {
  const filters = await getFilterOptions();
  const state = {
    q: query.get("q") || "",
    season: query.get("season") || "",
    entity_id: query.get("entity_id") || "",
    gender: query.get("gender") || "",
    category: query.get("category") || "",
    division: query.get("division") || "",
    role: query.get("role") || "",
    min_matches: query.get("min_matches") || "",
    min_serves: query.get("min_serves") || "",
    is_captain: query.get("is_captain") || "",
    is_libero: query.get("is_libero") || "",
    sort_by: query.get("sort_by") || "points_won_serving",
    sort_dir: query.get("sort_dir") || "desc",
    page: Number(query.get("page")) || 1,
    per_page: 30,
  };

  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Joueurs" }])}
    <div class="page-header">
      <div>
        <span class="eyebrow">Répertoire Joueurs</span>
        <h1 class="page-title">Recherche &amp; statistiques des joueurs</h1>
        <p class="page-subtitle">Filtrez par saison, genre, catégorie, division, rôle estimé, statut (capitaine, libéro) et volume.</p>
      </div>
    </div>

    <form class="filter-bar" id="players-filter-form">
      <div class="filter-field wide"><label>Nom ou licence</label><input type="search" name="q" value="${esc(state.q)}" placeholder="Nom, prénom, n° licence..." /></div>
      <div class="filter-field"><label>Saison</label><select name="season">${selectOptions(filters.seasons.map((s) => s.code), state.season, "Toutes")}</select></div>
      <div class="filter-field"><label>Genre</label><select name="gender">${selectOptions(filters.genders, state.gender, "Tous")}</select></div>
      <div class="filter-field"><label>Catégorie</label><select name="category">${selectOptions(filters.categories, state.category, "Toutes")}</select></div>
      <div class="filter-field"><label>Division</label><select name="division">${selectOptions(filters.divisions, state.division, "Toutes")}</select></div>
      <div class="filter-field"><label>Ligue</label><select name="entity_id">${selectOptions(filters.entities.map((e) => ({ value: e.id, label: e.name })), state.entity_id, "Toutes")}</select></div>
      <div class="filter-field"><label>Rôle estimé</label><select name="role">${selectOptions([
        { value: "PASSEUR", label: "Passeur" },
        { value: "POINTU", label: "Pointu" },
        { value: "RECEPTIONNEUR_ATTAQUANT", label: "Récep-Attaquant (R4)" },
        { value: "CENTRAL", label: "Central" },
        { value: "LIBERO", label: "Libéro" },
        { value: "POLYVALENT", label: "Polyvalent" },
        { value: "INDETERMINE", label: "Indéterminé" },
      ], state.role, "Tous")}</select></div>
      <div class="filter-field"><label>Min. matchs</label><input type="number" name="min_matches" min="0" value="${esc(state.min_matches)}" placeholder="0" /></div>
      <div class="filter-field"><label>Min. services</label><input type="number" name="min_serves" min="0" value="${esc(state.min_serves)}" placeholder="0" /></div>
      <label class="filter-check"><input type="checkbox" name="is_captain" ${state.is_captain === "true" ? "checked" : ""} /> Capitaine</label>
      <label class="filter-check"><input type="checkbox" name="is_libero" ${state.is_libero === "true" ? "checked" : ""} /> Libéro</label>
      <button type="submit" class="btn btn-primary">Filtrer</button>
    </form>

    <div id="players-table-zone">${volleyLoaderHtml("Chargement des joueurs…")}</div>
  `;

  const data = await apiGet("/api/players", state);
  const zone = document.getElementById("players-table-zone");
  zone.innerHTML = `
    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th class="sortable" data-sort="name">Joueur${sortArrow(state, "name")}</th>
            <th>Club(s) &amp; Niveau</th>
            <th class="num sortable" data-sort="matches_played">M. joués${sortArrow(state, "matches_played")}</th>
            <th class="num sortable" data-sort="sets_played">Sets${sortArrow(state, "sets_played")}</th>
            <th class="num sortable" data-sort="win_pct">Victoires${sortArrow(state, "win_pct")}</th>
            <th class="num sortable" data-sort="points_won_serving">BP (Srv)${sortArrow(state, "points_won_serving")}</th>
            <th class="num sortable" data-sort="break_point_pct">BP%${sortArrow(state, "break_point_pct")}</th>
            <th class="num sortable" data-sort="max_service_run">Série max${sortArrow(state, "max_service_run")}</th>
            <th class="num sortable" data-sort="team_point_diff">+/- tit.${sortArrow(state, "team_point_diff")}</th>
            <th>Rôle</th>
          </tr>
        </thead>
        <tbody>
          ${
            data.items.length
              ? data.items
                  .map(
                    (p) => `
            <tr>
              <td>
                <a href="/players/${p.id}" class="link-strong" data-link>${esc(p.full_name)}</a>
                <div class="mono" style="font-size:11px;color:var(--ink-muted)">
                  ${esc(p.licence || "Sans licence")}
                  ${p.is_captain ? `<span class="badge badge-amber" style="margin-left:4px">C</span>` : ""}
                  ${p.is_libero ? `<span class="badge badge-blue" style="margin-left:4px">L</span>` : ""}
                  ${p.estimated_max_age ? `<span class="badge badge-mint" style="margin-left:4px" title="Âge max estimé (né ≥ ${p.min_birth_year || ""})">≤ ${p.estimated_max_age} ans</span>` : ""}
                </div>
              </td>
              <td>
                <div style="display:flex;align-items:center;gap:8px">
                  ${p.club_id || p.club_logo_url ? clubAvatarHtml((p.clubs || [])[0] || "", p.club_logo_url, p.club_colors || [], "sm") : ""}
                  <div>
                    <div style="font-size:12.5px;color:var(--ink-soft)">${esc((p.clubs || []).join(" · ") || "—")}</div>
                    ${p.level_meta || p.max_division ? `<div style="margin-top:2px">${levelBadgeHtml(p.level_meta || p.max_division, { short: true })}</div>` : ""}
                  </div>
                </div>
              </td>
              <td class="num mono">${p.matches_played} <span style="color:var(--ink-muted)">/${p.matches_listed}</span></td>
              <td class="num mono">${p.sets_played}</td>
              <td class="num mono">${p.win_pct !== null ? `${fmtPct(p.win_pct)} <span style="color:var(--ink-muted)">(${p.wins}-${p.losses})</span>` : "—"}</td>
              <td class="num mono"><strong>${p.points_won_serving}</strong> <span style="color:var(--ink-muted)">/${p.serves_attempted}</span></td>
              <td class="num mono">${fmtPct(p.break_point_pct)}</td>
              <td class="num mono">${p.max_service_run ? `${p.max_service_run} srv` : "—"}</td>
              <td class="num mono" style="color:${p.team_point_diff > 0 ? "var(--mint)" : p.team_point_diff < 0 ? "var(--red)" : "inherit"}">${p.team_point_diff > 0 ? `+${p.team_point_diff}` : p.team_point_diff}</td>
              <td class="mono">${p.estimated_role ? roleBadgeHtml(p.estimated_role, p.role_confidence, p.secondary_role) : "—"}</td>
            </tr>`
                  )
                  .join("")
              : `<tr><td colspan="10" class="empty-state">Aucun joueur ne correspond à ces filtres.</td></tr>`
          }
        </tbody>
      </table>
    </div>
    ${paginationHtml(data.pagination)}
  `;
  bindDirectoryLifecycle(root, "/players", state, document.getElementById("players-filter-form"));
}

/* ── 2. CLUBS DIRECTORY ───────────────────────────────────────────────────── */
export async function renderClubsListView(root, query) {
  const filters = await getFilterOptions();
  const state = {
    q: query.get("q") || "",
    entity_id: query.get("entity_id") || "",
    region: query.get("region") || "",
    department: query.get("department") || "",
    season: query.get("season") || "",
    division: query.get("division") || "",
    category: query.get("category") || "",
    gender: query.get("gender") || "",
    active_only: query.get("active_only") || "",
    sort_by: query.get("sort_by") || "teams_count",
    sort_dir: query.get("sort_dir") || "desc",
    page: Number(query.get("page")) || 1,
    per_page: 30,
  };

  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Clubs" }])}
    <div class="page-header">
      <div>
        <span class="eyebrow">Répertoire Clubs</span>
        <h1 class="page-title">Clubs affiliés FFVB</h1>
        <p class="page-subtitle">Explorez tous les clubs par ligue, région, département, divisions engagées et performances collectives.</p>
      </div>
      <a href="/map" class="btn btn-primary" data-link>Voir sur la carte →</a>
    </div>

    <form class="filter-bar" id="clubs-filter-form">
      <div class="filter-field wide"><label>Nom, code FFVB ou ville</label><input type="search" name="q" value="${esc(state.q)}" placeholder="Ex: Nantes, 044..., ASVEL..." /></div>
      <div class="filter-field"><label>Région</label><select name="region">${selectOptions(filters.regions, state.region, "Toutes")}</select></div>
      <div class="filter-field"><label>Département</label><select name="department">${selectOptions(filters.departments.map((d) => ({ value: d.code, label: `${d.code} — ${d.name}` })), state.department, "Tous")}</select></div>
      <div class="filter-field"><label>Ligue</label><select name="entity_id">${selectOptions(filters.entities.map((e) => ({ value: e.id, label: e.name })), state.entity_id, "Toutes")}</select></div>
      <div class="filter-field"><label>Saison</label><select name="season">${selectOptions(filters.seasons.map((s) => s.code), state.season, "Toutes")}</select></div>
      <div class="filter-field"><label>Division</label><select name="division">${selectOptions(filters.divisions, state.division, "Toutes")}</select></div>
      <div class="filter-field"><label>Genre</label><select name="gender">${selectOptions(filters.genders, state.gender, "Tous")}</select></div>
      <label class="filter-check"><input type="checkbox" name="active_only" ${state.active_only === "true" ? "checked" : ""} /> Actifs uniquement</label>
      <button type="submit" class="btn btn-primary">Filtrer</button>
    </form>

    <div id="clubs-table-zone">${volleyLoaderHtml("Chargement des clubs…")}</div>
  `;

  const data = await apiGet("/api/clubs", state);
  document.getElementById("clubs-table-zone").innerHTML = `
    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th class="sortable" data-sort="name">Club${sortArrow(state, "name")}</th>
            <th>Ville / Dép.</th>
            <th>Ligue</th>
            <th class="num sortable" data-sort="teams_count">Équipes${sortArrow(state, "teams_count")}</th>
            <th class="num sortable" data-sort="matches_played">Matchs${sortArrow(state, "matches_played")}</th>
            <th class="num sortable" data-sort="win_pct">Victoires %${sortArrow(state, "win_pct")}</th>
            <th class="num sortable" data-sort="break_point_pct">BP%${sortArrow(state, "break_point_pct")}</th>
            <th>Divisions</th>
          </tr>
        </thead>
        <tbody>
          ${
            data.items.length
              ? data.items
                  .map(
                    (c) => `
            <tr>
              <td>
                <div style="display:flex;align-items:center;gap:10px">
                  ${clubAvatarHtml(c.name, c.logo_url, c.colors, "sm")}
                  <div>
                    <div style="display:flex;align-items:center;gap:8px">
                      <a href="/clubs/${c.id}" class="link-strong" data-link>${esc(c.name)}</a>
                      ${colorSwatches(c.colors)}
                    </div>
                    <div class="mono" style="font-size:11px;color:var(--ink-muted)">
                      ${esc(c.code_ffvb)}
                    </div>
                  </div>
                </div>
              </td>
              <td>${esc(c.city || "—")} <span class="badge">${esc(c.department || "?")}</span></td>
              <td style="font-size:12.5px;color:var(--ink-soft)">${esc(c.league_code || c.league || "—")}</td>
              <td class="num mono"><strong>${c.teams_count}</strong></td>
              <td class="num mono">${c.matches_played} <span style="color:var(--ink-muted)">(${c.wins}V-${c.losses}D)</span></td>
              <td class="num mono">${fmtPct(c.win_pct)}</td>
              <td class="num mono">${fmtPct(c.break_point_pct)}</td>
              <td><div style="display:flex;flex-wrap:wrap;gap:4px">${(c.divisions || []).slice(0, 3).map((d) => levelBadgeHtml(d, { short: true })).join("") || "—"}</div></td>
            </tr>`
                  )
                  .join("")
              : `<tr><td colspan="8" class="empty-state">Aucun club trouvé.</td></tr>`
          }
        </tbody>
      </table>
    </div>
    ${paginationHtml(data.pagination)}
  `;
  bindDirectoryLifecycle(root, "/clubs", state, document.getElementById("clubs-filter-form"));
}

/* ── 3. TEAMS DIRECTORY ───────────────────────────────────────────────────── */
export async function renderTeamsListView(root, query) {
  const filters = await getFilterOptions();
  const state = {
    q: query.get("q") || "",
    season: query.get("season") || "",
    entity_id: query.get("entity_id") || "",
    division: query.get("division") || "",
    category: query.get("category") || "",
    gender: query.get("gender") || "",
    min_matches: query.get("min_matches") || "",
    sort_by: query.get("sort_by") || "ranking_points",
    sort_dir: query.get("sort_dir") || "desc",
    page: Number(query.get("page")) || 1,
    per_page: 30,
  };

  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Équipes" }])}
    <div class="page-header">
      <div>
        <span class="eyebrow">Répertoire Équipes</span>
        <h1 class="page-title">Équipes engagées par saison &amp; poule</h1>
      </div>
    </div>
    <form class="filter-bar" id="teams-filter-form">
      <div class="filter-field wide"><label>Équipe, club ou code poule</label><input type="search" name="q" value="${esc(state.q)}" placeholder="Nom d'équipe..." /></div>
      <div class="filter-field"><label>Saison</label><select name="season">${selectOptions(filters.seasons.map((s) => s.code), state.season, "Toutes")}</select></div>
      <div class="filter-field"><label>Ligue</label><select name="entity_id">${selectOptions(filters.entities.map((e) => ({ value: e.id, label: e.name })), state.entity_id, "Toutes")}</select></div>
      <div class="filter-field"><label>Division</label><select name="division">${selectOptions(filters.divisions, state.division, "Toutes")}</select></div>
      <div class="filter-field"><label>Catégorie</label><select name="category">${selectOptions(filters.categories, state.category, "Toutes")}</select></div>
      <div class="filter-field"><label>Genre</label><select name="gender">${selectOptions(filters.genders, state.gender, "Tous")}</select></div>
      <div class="filter-field"><label>Min. matchs</label><input type="number" name="min_matches" min="0" value="${esc(state.min_matches)}" /></div>
      <button type="submit" class="btn btn-primary">Filtrer</button>
    </form>
    <div id="teams-table-zone">${volleyLoaderHtml("Chargement des équipes…")}</div>
  `;

  const data = await apiGet("/api/teams", state);
  document.getElementById("teams-table-zone").innerHTML = `
    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th class="sortable" data-sort="name">Équipe${sortArrow(state, "name")}</th>
            <th>Saison · Poule</th>
            <th>Niveau</th>
            <th class="num sortable" data-sort="matches_played">MJ${sortArrow(state, "matches_played")}</th>
            <th class="num sortable" data-sort="wins">V - D${sortArrow(state, "wins")}</th>
            <th class="num sortable" data-sort="ranking_points">Pts FFVB${sortArrow(state, "ranking_points")}</th>
            <th class="num sortable" data-sort="win_pct">% Vic.${sortArrow(state, "win_pct")}</th>
            <th class="num sortable" data-sort="break_point_pct">BP%${sortArrow(state, "break_point_pct")}</th>
            <th class="num sortable" data-sort="immediate_sideout_pct">FBSO%${sortArrow(state, "immediate_sideout_pct")}</th>
            <th class="num sortable" data-sort="set_diff">Diff sets${sortArrow(state, "set_diff")}</th>
          </tr>
        </thead>
        <tbody>
          ${
            data.items.length
              ? data.items
                  .map(
                    (t) => `
            <tr>
              <td>
                <div style="display:flex;align-items:center;gap:9px">
                  ${clubAvatarHtml(t.club_name || t.name, t.club_logo_url, t.club_colors, "sm")}
                  <div>
                    <a href="/teams/${t.id}" class="link-strong" data-link>${esc(t.name)}</a> ${colorSwatches(t.club_colors)}
                    ${t.club_id ? `<div style="font-size:11.5px;color:var(--ink-muted)"><a href="/clubs/${t.club_id}" data-link>${esc(t.club_name)}</a></div>` : ""}
                  </div>
                </div>
              </td>
              <td><span class="mono">${esc(t.season)}</span> · <a href="/pools/${t.pool_id}" data-link class="badge">${esc(t.pool_code)}</a></td>
              <td>${levelBadgeHtml(t.level_meta || t.division, { short: true })} ${genderBadge(t.gender)}</td>
              <td class="num mono">${t.matches_played}</td>
              <td class="num mono">${t.wins}-${t.losses}</td>
              <td class="num mono"><strong>${t.ranking_points}</strong></td>
              <td class="num mono">${fmtPct(t.win_pct)}</td>
              <td class="num mono">${fmtPct(t.break_point_pct)}</td>
              <td class="num mono">${fmtPct(t.immediate_sideout_pct)}</td>
              <td class="num mono">${t.set_diff > 0 ? `+${t.set_diff}` : t.set_diff}</td>
            </tr>`
                  )
                  .join("")
              : `<tr><td colspan="10" class="empty-state">Aucune équipe trouvée.</td></tr>`
          }
        </tbody>
      </table>
    </div>
    ${paginationHtml(data.pagination)}
  `;
  bindDirectoryLifecycle(root, "/teams", state, document.getElementById("teams-filter-form"));
}

/* ── 4. MATCHES DIRECTORY ─────────────────────────────────────────────────── */
export async function renderMatchesListView(root, query) {
  const filters = await getFilterOptions();
  const state = {
    q: query.get("q") || "",
    season: query.get("season") || "",
    entity_id: query.get("entity_id") || "",
    division: query.get("division") || "",
    category: query.get("category") || "",
    gender: query.get("gender") || "",
    status: query.get("status") || "",
    has_fdme: query.get("has_fdme") || "",
    tiebreak_only: query.get("tiebreak_only") || "",
    comeback_only: query.get("comeback_only") || "",
    date_from: query.get("date_from") || "",
    date_to: query.get("date_to") || "",
    sort_by: query.get("sort_by") || "scheduled_date",
    sort_dir: query.get("sort_dir") || "desc",
    page: Number(query.get("page")) || 1,
    per_page: 30,
  };

  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Matchs" }])}
    <div class="page-header">
      <div>
        <span class="eyebrow">Matchs &amp; Feuilles de Match (FDME)</span>
        <h1 class="page-title">Explorateur complet des rencontres</h1>
      </div>
      <a href="/map?entity_type=matches" class="btn btn-primary" data-link>Carte des matchs →</a>
    </div>
    <form class="filter-bar" id="matches-filter-form">
      <div class="filter-field wide"><label>Code, équipe ou salle</label><input type="search" name="q" value="${esc(state.q)}" placeholder="SMAA010, équipe, ville..." /></div>
      <div class="filter-field"><label>Saison</label><select name="season">${selectOptions(filters.seasons.map((s) => s.code), state.season, "Toutes")}</select></div>
      <div class="filter-field"><label>Ligue</label><select name="entity_id">${selectOptions(filters.entities.map((e) => ({ value: e.id, label: e.name })), state.entity_id, "Toutes")}</select></div>
      <div class="filter-field"><label>Division</label><select name="division">${selectOptions(filters.divisions, state.division, "Toutes")}</select></div>
      <div class="filter-field"><label>Catégorie</label><select name="category">${selectOptions(filters.categories, state.category, "Toutes")}</select></div>
      <div class="filter-field"><label>Genre</label><select name="gender">${selectOptions(filters.genders, state.gender, "Tous")}</select></div>
      <div class="filter-field"><label>Statut</label><select name="status">${selectOptions(filters.match_statuses, state.status, "Tous")}</select></div>
      <div class="filter-field"><label>Du</label><input type="date" name="date_from" value="${esc(state.date_from)}" /></div>
      <div class="filter-field"><label>Au</label><input type="date" name="date_to" value="${esc(state.date_to)}" /></div>
      <label class="filter-check"><input type="checkbox" name="has_fdme" ${state.has_fdme === "true" ? "checked" : ""} /> FDME dispo</label>
      <label class="filter-check"><input type="checkbox" name="tiebreak_only" ${state.tiebreak_only === "true" ? "checked" : ""} /> 5 sets</label>
      <label class="filter-check"><input type="checkbox" name="comeback_only" ${state.comeback_only === "true" ? "checked" : ""} /> Comebacks</label>
      <button type="submit" class="btn btn-primary">Filtrer</button>
    </form>
    <div id="matches-table-zone">${volleyLoaderHtml("Chargement des matchs…")}</div>
  `;

  const data = await apiGet("/api/matches", state);
  document.getElementById("matches-table-zone").innerHTML = `
    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th class="sortable" data-sort="scheduled_date">Date${sortArrow(state, "scheduled_date")}</th>
            <th class="sortable" data-sort="code">Code${sortArrow(state, "code")}</th>
            <th>Poule · Niveau</th>
            <th>Domicile</th>
            <th>Extérieur</th>
            <th>Score</th>
            <th>Sets</th>
            <th class="num sortable" data-sort="duration_minutes">Durée${sortArrow(state, "duration_minutes")}</th>
            <th class="num sortable" data-sort="max_service_run">Max Srv${sortArrow(state, "max_service_run")}</th>
            <th>Statut</th>
          </tr>
        </thead>
        <tbody>
          ${
            data.items.length
              ? data.items
                  .map(
                    (m) => `
            <tr>
              <td class="mono">${fmtDate(m.date)}</td>
              <td class="mono">
                <a href="/matches/${m.id}" class="link-strong" data-link>${esc(m.code)}</a>
              </td>
              <td>
                <a href="/pools/${m.pool_id}" data-link class="badge">${esc(m.pool_code)}</a>
                <div style="margin-top:3px">${levelBadgeHtml(m.level_meta || m.division, { short: true })}</div>
              </td>
              <td>
                <div style="display:flex;align-items:center;gap:7px">
                  ${clubAvatarHtml(m.home_name, m.home_logo_url, m.home_colors || [], "sm")}
                  ${m.home_team_id ? `<a href="/teams/${m.home_team_id}" data-link style="${m.winner_team_id === m.home_team_id ? "font-weight:700" : ""}">${esc(m.home_name)}</a>` : esc(m.home_name)}
                </div>
              </td>
              <td>
                <div style="display:flex;align-items:center;gap:7px">
                  ${clubAvatarHtml(m.away_name, m.away_logo_url, m.away_colors || [], "sm")}
                  ${m.away_team_id ? `<a href="/teams/${m.away_team_id}" data-link style="${m.winner_team_id === m.away_team_id ? "font-weight:700" : ""}">${esc(m.away_name)}</a>` : esc(m.away_name)}
                </div>
              </td>
              <td class="mono"><strong>${m.home_sets ?? "—"} - ${m.away_sets ?? "—"}</strong></td>
              <td><div class="set-chips">${(m.set_scores || []).map((s) => `<span class="set-chip">${esc(s)}</span>`).join("")}</div></td>
              <td class="num mono">${m.duration_minutes ? `${m.duration_minutes}m` : "—"}</td>
              <td class="num mono">${m.max_service_run ? `${m.max_service_run} srv` : "—"}</td>
              <td>${statusBadge(m.status)} ${m.comeback_match ? `<span class="badge badge-clay">Comeback</span>` : ""}</td>
            </tr>`
                  )
                  .join("")
              : `<tr><td colspan="10" class="empty-state">Aucun match trouvé.</td></tr>`
          }
        </tbody>
      </table>
    </div>
    ${paginationHtml(data.pagination)}
  `;
  bindDirectoryLifecycle(root, "/matches", state, document.getElementById("matches-filter-form"));
}

/* ── 5. POOLS & COMPETITIONS ──────────────────────────────────────────────── */
export async function renderPoolsListView(root, query) {
  const filters = await getFilterOptions();
  const state = {
    q: query.get("q") || "",
    season: query.get("season") || "",
    entity_id: query.get("entity_id") || "",
    division: query.get("division") || "",
    category: query.get("category") || "",
    gender: query.get("gender") || "",
    sort_by: query.get("sort_by") || "matches_played",
    sort_dir: query.get("sort_dir") || "desc",
    page: Number(query.get("page")) || 1,
    per_page: 30,
  };

  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Poules" }])}
    <div class="page-header">
      <div>
        <span class="eyebrow">Compétitions &amp; Poules</span>
        <h1 class="page-title">Poules et championnats</h1>
      </div>
      <a href="/competitions" class="btn" data-link>Voir par compétition →</a>
    </div>
    <form class="filter-bar" id="pools-filter-form">
      <div class="filter-field wide"><label>Code ou nom de poule</label><input type="search" name="q" value="${esc(state.q)}" placeholder="SMA, M18, Régionale..." /></div>
      <div class="filter-field"><label>Saison</label><select name="season">${selectOptions(filters.seasons.map((s) => s.code), state.season, "Toutes")}</select></div>
      <div class="filter-field"><label>Ligue</label><select name="entity_id">${selectOptions(filters.entities.map((e) => ({ value: e.id, label: e.name })), state.entity_id, "Toutes")}</select></div>
      <div class="filter-field"><label>Division</label><select name="division">${selectOptions(filters.divisions, state.division, "Toutes")}</select></div>
      <div class="filter-field"><label>Catégorie</label><select name="category">${selectOptions(filters.categories, state.category, "Toutes")}</select></div>
      <div class="filter-field"><label>Genre</label><select name="gender">${selectOptions(filters.genders, state.gender, "Tous")}</select></div>
      <button type="submit" class="btn btn-primary">Filtrer</button>
    </form>
    <div id="pools-table-zone">${volleyLoaderHtml("Chargement des poules…")}</div>
  `;

  const data = await apiGet("/api/pools", state);
  document.getElementById("pools-table-zone").innerHTML = `
    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th class="sortable" data-sort="code">Code${sortArrow(state, "code")}</th>
            <th>Poule / Compétition</th>
            <th>Saison</th>
            <th>Niveau</th>
            <th class="num sortable" data-sort="teams_count">Éq.${sortArrow(state, "teams_count")}</th>
            <th class="num sortable" data-sort="matches_played">Matchs${sortArrow(state, "matches_played")}</th>
            <th class="num sortable" data-sort="avg_break_point_pct">BP% moy${sortArrow(state, "avg_break_point_pct")}</th>
            <th class="num sortable" data-sort="tiebreak_pct">5 sets %${sortArrow(state, "tiebreak_pct")}</th>
            <th class="num sortable" data-sort="unique_players">Joueurs${sortArrow(state, "unique_players")}</th>
          </tr>
        </thead>
        <tbody>
          ${
            data.items.length
              ? data.items
                  .map(
                    (p) => `
            <tr>
              <td class="mono">
                <a href="/pools/${p.id}" class="link-strong" data-link>${esc(p.code)}</a>
              </td>
              <td>
                <a href="/pools/${p.id}" class="link-strong" data-link>${esc(p.name)}</a>
                <div style="font-size:11.5px;color:var(--ink-muted)"><a href="/competitions/${p.competition_id}" data-link>${esc(p.competition)}</a> (${esc(p.organizer_code)})${p.match_format_label ? ` · <span class="mono">${esc(p.match_format_label)}</span>` : ""}</div>
              </td>
              <td class="mono">${esc(p.season)}</td>
              <td>${levelBadgeHtml(p.level_meta || p.division, { short: true })} ${genderBadge(p.gender)}</td>
              <td class="num mono">${p.teams_count}</td>
              <td class="num mono">${p.matches_played}/${p.matches_total}</td>
              <td class="num mono">${fmtPct(p.avg_break_point_pct)}</td>
              <td class="num mono">${fmtPct(p.tiebreak_pct)}</td>
              <td class="num mono">${p.unique_players}</td>
            </tr>`
                  )
                  .join("")
              : `<tr><td colspan="9" class="empty-state">Aucune poule trouvée.</td></tr>`
          }
        </tbody>
      </table>
    </div>
    ${paginationHtml(data.pagination)}
  `;
  bindDirectoryLifecycle(root, "/pools", state, document.getElementById("pools-filter-form"));
}

function prestigeTierLabel(rank) {
  if (rank === undefined || rank === null) return "Autres compétitions";
  if (rank <= 13) return "Élite & Ligue Nationale (Pro A / Pro B)";
  if (rank <= 20) return "Coupes de France Seniors";
  if (rank <= 37) return "Championnats Nationaux (Élite · N1 · N2 · N3)";
  if (rank <= 44) return "Coupes de France Jeunes (M21 → M11)";
  if (rank <= 64) return "Championnats Régionaux";
  if (rank <= 83) return "Championnats Départementaux";
  return "Autres compétitions, Beach, Masters & Loisirs";
}

export async function renderCompetitionsListView(root, query) {
  const filters = await getFilterOptions();
  const state = {
    q: query.get("q") || "",
    season: query.get("season") || "",
    entity_id: query.get("entity_id") || "",
    echelon: query.get("echelon") || "",
    division: query.get("division") || "",
    category: query.get("category") || "",
    gender: query.get("gender") || "",
    region: query.get("region") || "",
    grouped: query.get("grouped") === "false" ? "false" : "true",
    page: Number(query.get("page")) || 1,
    per_page: 36,
  };

  const quickEnt = (code) => filters.entities.find((e) => e.code_ffvb === code)?.id || "";
  const idAalnv = quickEnt("AALNV");
  const idAbccs = quickEnt("ABCCS");
  const idAcjeunes = quickEnt("ACJEUNES");

  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Compétitions" }])}
    <div class="page-header">
      <div>
        <span class="eyebrow">Hiérarchie &amp; Prestige FFVB</span>
        <h1 class="page-title">Compétitions organisées</h1>
        <p class="page-subtitle">Classées par prestige sportif : Élite Pro, Coupes de France Seniors &amp; Jeunes, Nationaux, puis ligues régionales et comités.</p>
      </div>
      <a href="/pools" class="btn" data-link>Explorer toutes les poules →</a>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="france-league-map-wrap">
        <div id="comp-france-minimap"></div>
        <div>
          <div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:12px">
            <button type="button" class="btn btn-sm ${!state.entity_id && !state.region && !state.division ? "btn-primary" : ""}" data-comp-preset="all">Toutes</button>
            ${idAalnv ? `<button type="button" class="btn btn-sm ${String(state.entity_id) === String(idAalnv) ? "btn-primary" : ""}" data-comp-ent="${idAalnv}">Pro A / Pro B (LNV)</button>` : ""}
            ${idAbccs ? `<button type="button" class="btn btn-sm ${String(state.entity_id) === String(idAbccs) ? "btn-primary" : ""}" data-comp-ent="${idAbccs}">Championnats Nationaux (ABCCS)</button>` : ""}
            ${idAcjeunes ? `<button type="button" class="btn btn-sm ${String(state.entity_id) === String(idAcjeunes) ? "btn-primary" : ""}" data-comp-ent="${idAcjeunes}">Coupes de France Jeunes (ACJEUNES)</button>` : ""}
            ${state.region ? `<span class="badge badge-clay">Région active : ${esc(state.region)} <button type="button" id="clear-comp-region" style="border:none;background:none;color:inherit;cursor:pointer;font-weight:700;margin-left:4px">×</button></span>` : ""}
          </div>
          <form class="filter-bar" id="comp-filter-form" style="margin-bottom:0;border:none;padding:0;box-shadow:none;background:transparent">
            <div class="filter-field wide"><label>Nom de compétition</label><input type="search" name="q" value="${esc(state.q)}" placeholder="Coupe de France, Elite, Nationale, M18..." /></div>
            <div class="filter-field"><label>Saison</label><select name="season">${selectOptions(filters.seasons.map((s) => s.code), state.season, "Toutes")}</select></div>
            <div class="filter-field"><label>Ligue / Instance</label><select name="entity_id">${selectOptions(filters.entities.map((e) => ({ value: e.id, label: `${e.code_ffvb} — ${e.name}` })), state.entity_id, "Toutes")}</select></div>
            <div class="filter-field"><label>Région</label><select name="region">${selectOptions(filters.regions, state.region, "Toutes")}</select></div>
            <div class="filter-field"><label>Échelon</label><select name="echelon">${selectOptions(filters.echelons, state.echelon, "Tous")}</select></div>
            <div class="filter-field"><label>Division</label><select name="division">${selectOptions(filters.divisions, state.division, "Toutes")}</select></div>
            <div class="filter-field"><label>Catégorie</label><select name="category">${selectOptions(filters.categories, state.category, "Toutes")}</select></div>
            <div class="filter-field"><label>Genre</label><select name="gender">${selectOptions(filters.genders, state.gender, "Tous")}</select></div>
            <label class="filter-check"><input type="checkbox" name="grouped" data-bool-false ${state.grouped === "true" ? "checked" : ""} /> Grouper séries (ex: CDF Jeunes)</label>
            <button type="submit" class="btn btn-primary">Filtrer</button>
          </form>
        </div>
      </div>
    </div>

    <div id="comp-table-zone">${volleyLoaderHtml("Chargement des compétitions…")}</div>
  `;

  renderFranceLeagueMiniMap(document.getElementById("comp-france-minimap"), {
    activeRegion: state.region,
    onSelectRegion: (regName) => {
      state.region = regName || "";
      state.entity_id = "";
      state.page = 1;
      const p = new URLSearchParams(
        Object.entries(state).filter(([, v]) => v !== "" && v !== null && v !== undefined)
      );
      navigate(`/competitions?${p.toString()}`);
    },
  });

  root.querySelectorAll("[data-comp-preset='all']").forEach((btn) =>
    btn.addEventListener("click", () => navigate("/competitions"))
  );
  root.querySelectorAll("[data-comp-ent]").forEach((btn) =>
    btn.addEventListener("click", () => {
      const eid = btn.getAttribute("data-comp-ent");
      navigate(`/competitions?entity_id=${encodeURIComponent(eid)}&grouped=${state.grouped}`);
    })
  );
  const clrReg = document.getElementById("clear-comp-region");
  if (clrReg) {
    clrReg.addEventListener("click", () => {
      state.region = "";
      state.page = 1;
      const p = new URLSearchParams(
        Object.entries(state).filter(([, v]) => v !== "" && v !== null && v !== undefined)
      );
      navigate(`/competitions?${p.toString()}`);
    });
  }

  const data = await apiGet("/api/competitions", state);
  const items = data.items || [];

  // Group visually by season + prestige tier
  const sections = [];
  let curKey = null;
  let curBucket = null;
  for (const c of items) {
    const tLabel = prestigeTierLabel(c.prestige_rank);
    const key = `${c.season} · ${tLabel}`;
    if (key !== curKey) {
      curKey = key;
      curBucket = { title: tLabel, season: c.season, items: [] };
      sections.push(curBucket);
    }
    curBucket.items.push(c);
  }

  document.getElementById("comp-table-zone").innerHTML = items.length
    ? `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px">
        <span style="font-size:13px;color:var(--ink-muted)">${fmtNum(data.pagination?.total ?? items.length)} compétition(s) trouvée(s) · Tri par saison puis prestige</span>
      </div>
      ${sections
        .map(
          (sec) => `
        <div style="margin-bottom:22px">
          <div style="display:flex;align-items:center;gap:10px;margin-bottom:10px">
            <span class="badge badge-navy">${esc(sec.season)}</span>
            <h2 style="margin:0;font-family:var(--font-display);font-size:18px;color:var(--navy)">${esc(sec.title)}</h2>
            <span class="badge">${sec.items.length}</span>
          </div>
          <div class="grid-3">
            ${sec.items
              .map(
                (c) => `
              <a href="/competitions/${c.id}" class="comp-prestige-card" data-link>
                <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap">
                  ${levelBadgeHtml(c.level_meta || (c.divisions || [])[0], { short: false })}
                  <div style="display:flex;gap:4px;flex-wrap:wrap">
                    <span class="badge badge-navy">${esc(c.organizer_code)}</span>
                    ${c.sub_competitions_count > 1 ? `<span class="badge badge-amber">${c.sub_competitions_count} tours/séries</span>` : ""}
                  </div>
                </div>
                <div>
                  <div style="font-weight:700;font-size:14.5px;color:var(--navy);line-height:1.3">${esc(c.name)}</div>
                  <div style="font-size:12px;color:var(--ink-muted);margin-top:2px">${esc(c.organizer)}${c.organizer_region ? ` · ${esc(c.organizer_region)}` : ""}</div>
                </div>
                <div style="display:grid;grid-template-columns:repeat(4,1fr);gap:6px;padding-top:8px;border-top:1px solid var(--border);font-size:11.5px;color:var(--ink-muted)">
                  <div><strong class="mono" style="display:block;font-size:14px;color:var(--navy)">${c.pools_count}</strong>Poules</div>
                  <div><strong class="mono" style="display:block;font-size:14px;color:var(--navy)">${c.teams_count}</strong>Équipes</div>
                  <div><strong class="mono" style="display:block;font-size:14px;color:var(--navy)">${c.matches_played}</strong>Matchs</div>
                  <div><strong class="mono" style="display:block;font-size:14px;color:var(--navy)">${fmtNum(c.unique_players)}</strong>Joueurs</div>
                </div>
              </a>`
              )
              .join("")}
          </div>
        </div>`
        )
        .join("")}
      ${paginationHtml(data.pagination)}
    `
    : `<div class="card empty-state">Aucune compétition ne correspond à ces filtres.</div>`;

  bindDirectoryLifecycle(root, "/competitions", state, document.getElementById("comp-filter-form"));
}

/* ── 6. COACHES, REFEREES, VENUES & ENTITIES ──────────────────────────────── */
export async function renderCoachesListView(root, query) {
  const filters = await getFilterOptions();
  const state = {
    q: query.get("q") || "",
    season: query.get("season") || "",
    role: query.get("role") || "",
    gender: query.get("gender") || "",
    division: query.get("division") || "",
    min_matches: query.get("min_matches") || "",
    sort_by: query.get("sort_by") || "matches_coached",
    sort_dir: query.get("sort_dir") || "desc",
    page: Number(query.get("page")) || 1,
    per_page: 30,
  };
  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Coachs & Staff" }])}
    <div class="page-header">
      <div><span class="eyebrow">Encadrement Technique</span><h1 class="page-title">Coachs &amp; officiels d'équipe</h1></div>
    </div>
    <form class="filter-bar" id="coaches-filter-form">
      <div class="filter-field wide"><label>Nom ou licence</label><input type="search" name="q" value="${esc(state.q)}" placeholder="Nom du coach..." /></div>
      <div class="filter-field"><label>Saison</label><select name="season">${selectOptions(filters.seasons.map((s) => s.code), state.season, "Toutes")}</select></div>
      <div class="filter-field"><label>Rôle</label><select name="role">${selectOptions(filters.coach_roles, state.role, "Tous")}</select></div>
      <div class="filter-field"><label>Genre</label><select name="gender">${selectOptions(filters.genders, state.gender, "Tous")}</select></div>
      <div class="filter-field"><label>Division</label><select name="division">${selectOptions(filters.divisions, state.division, "Toutes")}</select></div>
      <div class="filter-field"><label>Min. matchs</label><input type="number" name="min_matches" min="0" value="${esc(state.min_matches)}" /></div>
      <button type="submit" class="btn btn-primary">Filtrer</button>
    </form>
    <div id="coaches-table-zone"></div>
  `;
  const data = await apiGet("/api/coaches", state);
  document.getElementById("coaches-table-zone").innerHTML = `
    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th class="sortable" data-sort="name">Coach${sortArrow(state, "name")}</th>
            <th>Club(s)</th>
            <th class="num sortable" data-sort="matches_coached">Matchs${sortArrow(state, "matches_coached")}</th>
            <th class="num sortable" data-sort="wins">V - D${sortArrow(state, "wins")}</th>
            <th class="num sortable" data-sort="win_pct">% Vic.${sortArrow(state, "win_pct")}</th>
            <th class="num sortable" data-sort="avg_timeout_rating">Note TM${sortArrow(state, "avg_timeout_rating")}</th>
            <th class="num sortable" data-sort="timeout_efficiency_pct">Eff. TM${sortArrow(state, "timeout_efficiency_pct")}</th>
            <th class="num sortable" data-sort="tiebreaks_won">5 sets V/J${sortArrow(state, "tiebreaks_won")}</th>
          </tr>
        </thead>
        <tbody>
          ${data.items
            .map(
              (c) => `
            <tr>
              <td><a href="/coaches/${c.id}" class="link-strong" data-link>${esc(c.full_name)}</a><div class="mono" style="font-size:11px;color:var(--ink-muted)">${esc(c.licence || "")}</div></td>
              <td style="font-size:12.5px;color:var(--ink-soft)">${esc((c.clubs || []).join(" · ") || "—")}</td>
              <td class="num mono"><strong>${c.matches_coached}</strong></td>
              <td class="num mono">${c.wins}-${c.losses}</td>
              <td class="num mono">${fmtPct(c.win_pct)}</td>
              <td class="num mono">${c.avg_timeout_rating !== null && c.avg_timeout_rating !== undefined ? `<strong>${Number(c.avg_timeout_rating).toFixed(1)}</strong>/10` : "—"}</td>
              <td class="num mono">${fmtPct(c.timeout_efficiency_pct)} <span style="color:var(--ink-muted)">(${c.timeouts_effective}/${c.timeouts_called})</span></td>
              <td class="num mono">${c.tiebreaks_won}/${c.tiebreaks_played}</td>
            </tr>`
            )
            .join("")}
        </tbody>
      </table>
    </div>
    ${paginationHtml(data.pagination)}
  `;
  bindDirectoryLifecycle(root, "/coaches", state, document.getElementById("coaches-filter-form"));
}

export async function renderRefereesListView(root, query) {
  const filters = await getFilterOptions();
  const state = {
    q: query.get("q") || "",
    season: query.get("season") || "",
    role: query.get("role") || "",
    min_matches: query.get("min_matches") || "",
    sort_by: query.get("sort_by") || "matches_officiated",
    sort_dir: query.get("sort_dir") || "desc",
    page: Number(query.get("page")) || 1,
    per_page: 30,
  };
  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Arbitres" }])}
    <div class="page-header">
      <div><span class="eyebrow">Corps Arbitral</span><h1 class="page-title">Arbitres et officiels de table</h1></div>
    </div>
    <form class="filter-bar" id="referees-filter-form">
      <div class="filter-field wide"><label>Nom ou licence</label><input type="search" name="q" value="${esc(state.q)}" placeholder="Nom de l'arbitre..." /></div>
      <div class="filter-field"><label>Saison</label><select name="season">${selectOptions(filters.seasons.map((s) => s.code), state.season, "Toutes")}</select></div>
      <div class="filter-field"><label>Fonction</label><select name="role">${selectOptions(filters.referee_roles, state.role, "Toutes")}</select></div>
      <div class="filter-field"><label>Min. matchs</label><input type="number" name="min_matches" min="0" value="${esc(state.min_matches)}" /></div>
      <button type="submit" class="btn btn-primary">Filtrer</button>
    </form>
    <div id="referees-table-zone"></div>
  `;
  const data = await apiGet("/api/referees", state);
  document.getElementById("referees-table-zone").innerHTML = `
    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th class="sortable" data-sort="name">Arbitre${sortArrow(state, "name")}</th>
            <th class="num sortable" data-sort="matches_officiated">Total M.${sortArrow(state, "matches_officiated")}</th>
            <th class="num sortable" data-sort="matches_first_ref">1er Arb.${sortArrow(state, "matches_first_ref")}</th>
            <th class="num">2e Arb.</th>
            <th class="num">Marqueur</th>
            <th class="num sortable" data-sort="five_set_matches">5 sets${sortArrow(state, "five_set_matches")}</th>
            <th class="num sortable" data-sort="avg_duration_minutes">Durée moy${sortArrow(state, "avg_duration_minutes")}</th>
            <th class="num sortable" data-sort="sanctions_issued">Sanctions${sortArrow(state, "sanctions_issued")}</th>
          </tr>
        </thead>
        <tbody>
          ${data.items
            .map(
              (r) => `
            <tr>
              <td><a href="/referees/${r.id}" class="link-strong" data-link>${esc(r.full_name)}</a><div class="mono" style="font-size:11px;color:var(--ink-muted)">${esc(r.licence || "")}</div></td>
              <td class="num mono"><strong>${r.matches_officiated}</strong></td>
              <td class="num mono">${r.matches_first_ref}</td>
              <td class="num mono">${r.matches_second_ref}</td>
              <td class="num mono">${r.matches_scorer}</td>
              <td class="num mono">${r.five_set_matches} <span style="color:var(--ink-muted)">(${fmtPct(r.tiebreak_pct)})</span></td>
              <td class="num mono">${r.avg_duration_minutes ? `${r.avg_duration_minutes}m` : "—"}</td>
              <td class="num mono">${r.sanctions_issued}</td>
            </tr>`
            )
            .join("")}
        </tbody>
      </table>
    </div>
    ${paginationHtml(data.pagination)}
  `;
  bindDirectoryLifecycle(root, "/referees", state, document.getElementById("referees-filter-form"));
}

export async function renderVenuesListView(root, query) {
  const filters = await getFilterOptions();
  const state = {
    q: query.get("q") || "",
    department: query.get("department") || "",
    min_matches: query.get("min_matches") || "",
    sort_by: query.get("sort_by") || "matches_count",
    sort_dir: query.get("sort_dir") || "desc",
    page: Number(query.get("page")) || 1,
    per_page: 30,
  };
  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Salles & Gymnases" }])}
    <div class="page-header">
      <div><span class="eyebrow">Équipements Sportifs</span><h1 class="page-title">Salles et gymnases</h1></div>
      <a href="/map?entity_type=venues" class="btn btn-primary" data-link>Carte des gymnases →</a>
    </div>
    <form class="filter-bar" id="venues-filter-form">
      <div class="filter-field wide"><label>Nom, ville ou code postal</label><input type="search" name="q" value="${esc(state.q)}" placeholder="Gymnase, complexe, ville..." /></div>
      <div class="filter-field"><label>Département</label><select name="department">${selectOptions(filters.departments.map((d) => ({ value: d.code, label: `${d.code} — ${d.name}` })), state.department, "Tous")}</select></div>
      <div class="filter-field"><label>Min. matchs</label><input type="number" name="min_matches" min="0" value="${esc(state.min_matches)}" /></div>
      <button type="submit" class="btn btn-primary">Filtrer</button>
    </form>
    <div id="venues-table-zone"></div>
  `;
  const data = await apiGet("/api/venues", state);
  document.getElementById("venues-table-zone").innerHTML = `
    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th class="sortable" data-sort="name">Gymnase${sortArrow(state, "name")}</th>
            <th class="sortable" data-sort="city">Ville${sortArrow(state, "city")}</th>
            <th>Code postal</th>
            <th class="num sortable" data-sort="matches_count">Matchs accueillis${sortArrow(state, "matches_count")}</th>
            <th class="num sortable" data-sort="capacity">Capacité${sortArrow(state, "capacity")}</th>
            <th>Surface</th>
          </tr>
        </thead>
        <tbody>
          ${data.items
            .map(
              (v) => `
            <tr>
              <td><a href="/venues/${v.id}" class="link-strong" data-link>${esc(v.name)}</a></td>
              <td>${esc(v.city || "—")} ${v.department ? `<span class="badge">${esc(v.department)}</span>` : ""}</td>
              <td class="mono">${esc(v.postal_code || "—")}</td>
              <td class="num mono"><strong>${v.matches_count}</strong></td>
              <td class="num mono">${v.capacity || "—"}</td>
              <td style="font-size:12.5px;color:var(--ink-muted)">${esc(v.surface || "—")}</td>
            </tr>`
            )
            .join("")}
        </tbody>
      </table>
    </div>
    ${paginationHtml(data.pagination)}
  `;
  bindDirectoryLifecycle(root, "/venues", state, document.getElementById("venues-filter-form"));
}

export async function renderEntitiesListView(root) {
  const data = await apiGet("/api/entities");
  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Ligues & Comités" }])}
    <div class="page-header">
      <div><span class="eyebrow">Instances FFVB</span><h1 class="page-title">Ligues régionales &amp; comités</h1></div>
    </div>
    <div class="grid-auto">
      ${(data.items || [])
        .map(
          (e) => `
        <div class="card" style="display:flex;flex-direction:column;gap:4px">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px">
            <span class="badge badge-navy">${esc(e.code_ffvb)}</span>
            <span class="badge">${esc(e.echelon)}</span>
          </div>
          <a href="/entities/${e.id}" data-link style="display:block">
            <h2 class="card-title">${esc(e.name)}</h2>
            <p class="card-subtitle">${esc(e.region || "")}</p>
            <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-top:12px;padding-top:10px;border-top:1px solid var(--border);font-size:12px">
              <div><strong class="mono" style="font-size:15px;display:block">${fmtNum(e.clubs_count)}</strong>Clubs</div>
              <div><strong class="mono" style="font-size:15px;display:block">${fmtNum(e.teams_count)}</strong>Équipes</div>
              <div><strong class="mono" style="font-size:15px;display:block">${fmtNum(e.matches_played)}</strong>Matchs</div>
            </div>
          </a>
        </div>`
        )
        .join("")}
    </div>
  `;
}
