// Main SPA Router, Global Search Bar, and Vertical Sidebar Navigation Controller for Spyke
import { apiGet, clubAvatarHtml, esc, levelBadgeHtml, navigate, volleyLoaderHtml } from "/static/api.js";
import { ensureAuthLoaded, initAuthUI } from "/static/auth_ui.js";
import { initErrorReportUI, resetReportContext } from "/static/error_report_ui.js";
import {
  renderAnomaliesView,
  renderDatabaseView,
  renderFranceView,
  renderHomeView,
  renderMapView,
  renderRecordsView,
} from "/static/views_analytics.js";
import {
  renderClubsListView,
  renderCoachesListView,
  renderCompetitionsListView,
  renderEntitiesListView,
  renderMatchesListView,
  renderPlayersListView,
  renderPoolsListView,
  renderRefereesListView,
  renderSearchView,
  renderTeamsListView,
  renderVenuesListView,
} from "/static/views_directory.js";
import { renderFollowingView } from "/static/views_following.js";
import { renderMatchDetailView, renderPlayerMatchDetailView } from "/static/views_match.js";
import {
  renderClubDetailView,
  renderCoachDetailView,
  renderCompetitionDetailView,
  renderEntityDetailView,
  renderPlayerDetailView,
  renderPoolDetailView,
  renderRefereeDetailView,
  renderTeamDetailView,
  renderVenueDetailView,
} from "/static/views_profiles.js";

const root = document.getElementById("app-root");
const appShell = document.getElementById("app-shell");
let activeCleanup = null;

function updateActiveNav(path) {
  document.querySelectorAll(".sidebar-nav .nav-link[data-nav]").forEach((el) => {
    const key = el.getAttribute("data-nav");
    const isMatch =
      (key === "home" && (path === "/" || path === "")) ||
      (key === "following" && (path.startsWith("/following") || path.startsWith("/account"))) ||
      (key !== "home" && key !== "following" && path.startsWith(`/${key}`));
    el.classList.toggle("active", isMatch);
  });
}

let _routeGen = 0;

async function route() {
  const gen = ++_routeGen;
  if (typeof activeCleanup === "function") {
    try {
      activeCleanup();
    } catch {
      // ignore cleanup errors
    }
    activeCleanup = null;
  }

  const path = window.location.pathname || "/";
  const query = new URLSearchParams(window.location.search);
  updateActiveNav(path);
  resetReportContext();

  // Close mobile drawer & search popovers on navigation
  appShell?.classList.remove("mobile-nav-open");
  document.getElementById("global-search-results")?.classList.add("hidden");

  root.innerHTML = volleyLoaderHtml("Chargement des données FFVB…");
  window.scrollTo({ top: 0, behavior: "instant" });

  try {
    await ensureAuthLoaded();
    if (gen !== _routeGen) return;
    let cleanup = null;
    let m = null;

    if (path === "/" || path === "") {
      cleanup = await renderHomeView(root);
    } else if (path === "/following" || path === "/account") {
      cleanup = await renderFollowingView(root, query);
    } else if (path === "/search") {
      cleanup = await renderSearchView(root, query);
    } else if (path === "/records") {
      cleanup = await renderRecordsView(root, query);
    } else if (path === "/map") {
      cleanup = await renderMapView(root, query);
    } else if (path === "/france") {
      cleanup = await renderFranceView(root, query);
    } else if (path === "/anomalies") {
      cleanup = await renderAnomaliesView(root, query);
    } else if (path === "/database") {
      cleanup = await renderDatabaseView(root);
    } else if (path === "/players") {
      cleanup = await renderPlayersListView(root, query);
    } else if ((m = path.match(/^\/players\/(\d+)$/))) {
      cleanup = await renderPlayerDetailView(root, Number(m[1]), query);
    } else if (path === "/clubs") {
      cleanup = await renderClubsListView(root, query);
    } else if ((m = path.match(/^\/clubs\/(\d+)$/))) {
      cleanup = await renderClubDetailView(root, Number(m[1]), query);
    } else if (path === "/teams") {
      cleanup = await renderTeamsListView(root, query);
    } else if ((m = path.match(/^\/teams\/(\d+)$/))) {
      cleanup = await renderTeamDetailView(root, Number(m[1]), query);
    } else if (path === "/matches") {
      cleanup = await renderMatchesListView(root, query);
    } else if ((m = path.match(/^\/matches\/(\d+)\/players\/(\d+)$/))) {
      cleanup = await renderPlayerMatchDetailView(root, Number(m[1]), Number(m[2]));
    } else if ((m = path.match(/^\/players\/(\d+)\/matches\/(\d+)$/))) {
      cleanup = await renderPlayerMatchDetailView(root, Number(m[2]), Number(m[1]));
    } else if ((m = path.match(/^\/matches\/(\d+)$/))) {
      cleanup = await renderMatchDetailView(root, Number(m[1]), query);
    } else if (path === "/pools") {
      cleanup = await renderPoolsListView(root, query);
    } else if ((m = path.match(/^\/pools\/(\d+)$/))) {
      cleanup = await renderPoolDetailView(root, Number(m[1]), query);
    } else if (path === "/competitions") {
      cleanup = await renderCompetitionsListView(root, query);
    } else if ((m = path.match(/^\/competitions\/(\d+)$/))) {
      cleanup = await renderCompetitionDetailView(root, Number(m[1]), query);
    } else if (path === "/coaches") {
      cleanup = await renderCoachesListView(root, query);
    } else if ((m = path.match(/^\/coaches\/(\d+)$/))) {
      cleanup = await renderCoachDetailView(root, Number(m[1]), query);
    } else if (path === "/referees") {
      cleanup = await renderRefereesListView(root, query);
    } else if ((m = path.match(/^\/referees\/(\d+)$/))) {
      cleanup = await renderRefereeDetailView(root, Number(m[1]), query);
    } else if (path === "/venues") {
      cleanup = await renderVenuesListView(root, query);
    } else if ((m = path.match(/^\/venues\/(\d+)$/))) {
      cleanup = await renderVenueDetailView(root, Number(m[1]), query);
    } else if (path === "/entities") {
      cleanup = await renderEntitiesListView(root);
    } else if ((m = path.match(/^\/entities\/(\d+)$/))) {
      cleanup = await renderEntityDetailView(root, Number(m[1]), query);
    } else {
      root.innerHTML = `<div class="card empty-state"><h2>Page introuvable</h2><p>La route <code>${esc(path)}</code> n'existe pas.</p><a href="/" class="btn btn-primary" data-link>Retour à l'accueil</a></div>`;
    }

    if (gen !== _routeGen) {
      if (typeof cleanup === "function") {
        try {
          cleanup();
        } catch {
          // ignore stale cleanup
        }
      }
      return;
    }
    if (typeof cleanup === "function") activeCleanup = cleanup;
  } catch (err) {
    if (gen !== _routeGen) return;
    root.innerHTML = `<div class="card empty-state"><h2>Impossible de charger la page</h2><p>${esc(err.message || err)}</p><a href="/" class="btn" data-link>Retour à l'accueil</a></div>`;
  }
}

/* ── Global Link Interception ─────────────────────────────────────────────── */
document.addEventListener("click", (ev) => {
  const link = ev.target.closest("a[data-link]");
  if (link && !ev.metaKey && !ev.ctrlKey && !ev.shiftKey && !ev.altKey) {
    const href = link.getAttribute("href");
    if (href && href.startsWith("/") && !href.startsWith("//")) {
      ev.preventDefault();
      navigate(href);
    }
  }
});

window.addEventListener("popstate", route);
window.addEventListener("spyke:navigate", route);

/* ── Sidebar Collapse & Mobile Drawer ─────────────────────────────────────── */
try {
  if (window.localStorage.getItem("spyke_sidebar_collapsed") === "1") {
    appShell?.classList.add("sidebar-collapsed");
  }
} catch {
  // ignore storage error
}

document.getElementById("sidebar-collapse-btn")?.addEventListener("click", () => {
  const collapsed = appShell?.classList.toggle("sidebar-collapsed");
  try {
    window.localStorage.setItem("spyke_sidebar_collapsed", collapsed ? "1" : "0");
  } catch {
    // ignore storage error
  }
});

document.getElementById("mobile-menu-btn")?.addEventListener("click", () => {
  appShell?.classList.toggle("mobile-nav-open");
});

document.getElementById("sidebar-backdrop")?.addEventListener("click", () => {
  appShell?.classList.remove("mobile-nav-open");
});

document.addEventListener("click", (ev) => {
  const gsWrap = document.getElementById("global-search-wrap");
  if (gsWrap && !gsWrap.contains(ev.target)) {
    document.getElementById("global-search-results")?.classList.add("hidden");
  }
});

/* ── Global Live Search Bar ───────────────────────────────────────────────── */
const searchForm = document.getElementById("global-search-form");
const searchInput = document.getElementById("global-search-input");
const searchResults = document.getElementById("global-search-results");
let searchTimer = null;

function renderQuickSearchPopover(data) {
  const g = data.groups || {};
  if (!data.total) {
    searchResults.innerHTML = `<div style="padding:14px;text-align:center;color:var(--ink-muted);font-size:13px">Aucun résultat pour « ${esc(data.query)} ».</div>`;
    searchResults.classList.remove("hidden");
    return;
  }

  const parts = [];
  const addGroup = (title, items, renderItem) => {
    if (!items?.length) return;
    parts.push(`<div class="gs-group"><div class="gs-group-title">${title}</div>${items.map(renderItem).join("")}</div>`);
  };

  addGroup("Personnes (Joueurs · Coachs · Arbitres)", g.persons, (p) => `
    <a href="/${esc(p.primary_route)}/${p.id}" class="gs-item" data-link>
      <span><strong>${esc(p.full_name)}</strong> <span class="gs-item-sub">${esc(p.licence || "")}</span></span>
      <span class="badge">${esc((p.roles || []).join(" · "))}</span>
    </a>`);

  addGroup("Clubs", g.clubs, (c) => `
    <a href="/clubs/${c.id}" class="gs-item" data-link>
      <span style="display:flex;align-items:center;gap:8px;min-width:0">
        ${clubAvatarHtml(c.name, c.logo_url, c.colors, "sm")}
        <span><strong>${esc(c.name)}</strong> <span class="gs-item-sub">${esc(c.city || "")}</span></span>
      </span>
      <span class="badge">${esc(c.department || c.code_ffvb)}</span>
    </a>`);

  addGroup("Équipes", g.teams, (t) => `
    <a href="/teams/${t.id}" class="gs-item" data-link>
      <span style="display:flex;align-items:center;gap:8px;min-width:0">
        ${clubAvatarHtml(t.club_name || t.name, t.club_logo_url, [], "sm")}
        <span><strong>${esc(t.name)}</strong> ${levelBadgeHtml(t.division, { short: true })}</span>
      </span>
      <span class="badge">${esc(t.season)} · ${esc(t.pool_code)}</span>
    </a>`);

  addGroup("Matchs", g.matches, (m) => `
    <a href="/matches/${m.id}" class="gs-item" data-link>
      <span><strong class="mono">${esc(m.code)}</strong> · ${esc(m.home_name)} vs ${esc(m.away_name)}</span>
      <span class="badge">${m.home_sets ?? "—"}-${m.away_sets ?? "—"}</span>
    </a>`);

  addGroup("Poules & Compétitions", [...(g.pools || []).map((x) => ({ ...x, _kind: "pool" })), ...(g.competitions || []).map((x) => ({ ...x, _kind: "comp" }))], (x) =>
    x._kind === "pool"
      ? `<a href="/pools/${x.id}" class="gs-item" data-link><span><strong>${esc(x.code)}</strong> — ${esc(x.name)} ${levelBadgeHtml(x.division, { short: true })}</span><span class="badge">${esc(x.season)}</span></a>`
      : `<a href="/competitions/${x.id}" class="gs-item" data-link><span><strong>${esc(x.name)}</strong></span><span class="badge">${esc(x.season)}</span></a>`
  );

  addGroup("Salles & Ligues", [...(g.venues || []).map((x) => ({ ...x, _kind: "venue" })), ...(g.entities || []).map((x) => ({ ...x, _kind: "ent" }))], (x) =>
    x._kind === "venue"
      ? `<a href="/venues/${x.id}" class="gs-item" data-link><span><strong>${esc(x.name)}</strong> <span class="gs-item-sub">${esc(x.city || "")}</span></span><span class="badge">Salle</span></a>`
      : `<a href="/entities/${x.id}" class="gs-item" data-link><span><strong>${esc(x.name)}</strong></span><span class="badge">${esc(x.code_ffvb)}</span></a>`
  );

  parts.push(`<div class="gs-footer"><a href="/search?q=${encodeURIComponent(data.query)}" class="btn btn-sm" data-link>Voir tous les résultats (${data.total}) →</a></div>`);
  searchResults.innerHTML = parts.join("");
  searchResults.classList.remove("hidden");
}

searchInput?.addEventListener("input", () => {
  clearTimeout(searchTimer);
  const q = searchInput.value.trim();
  if (q.length < 2) {
    searchResults.classList.add("hidden");
    return;
  }
  searchTimer = setTimeout(async () => {
    try {
      const data = await apiGet("/api/search", { q, limit: 4 });
      if (searchInput.value.trim() === q) {
        renderQuickSearchPopover(data);
      }
    } catch {
      // ignore transient abort
    }
  }, 180);
});

searchForm?.addEventListener("submit", (ev) => {
  ev.preventDefault();
  const q = searchInput.value.trim();
  searchResults.classList.add("hidden");
  navigate(`/search?q=${encodeURIComponent(q)}`);
});

document.addEventListener("keydown", (ev) => {
  if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "k") {
    ev.preventDefault();
    searchInput?.focus();
    searchInput?.select();
  } else if (ev.key === "/" && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName || "")) {
    ev.preventDefault();
    searchInput?.focus();
  } else if (ev.key === "Escape") {
    searchResults?.classList.add("hidden");
    appShell?.classList.remove("mobile-nav-open");
  }
});

// Boot application
initErrorReportUI();
initAuthUI().finally(() => {
  route();
});
