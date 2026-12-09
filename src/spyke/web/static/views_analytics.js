// Home Showcase, Notable Records, Interactive Map, and France Macro Analytics views
import {
  apiDelete,
  apiGet,
  apiPatch,
  bindEntityTabs,
  breadcrumbs,
  clubAvatarHtml,
  colorSwatches,
  esc,
  fmtDate,
  fmtNum,
  fmtPct,
  genderBadge,
  getFilterOptions,
  levelBadgeHtml,
  navigate,
  renderEntityTabs,
  roleBadgeHtml,
  roleLabel,
  selectOptions,
  volleyLoaderHtml,
} from "/static/api.js";
import {
  renderBarChart,
  renderDonutChart,
  renderGroupedBarChart,
  renderHomeMonthlyPulseChart,
  renderHomeSegmentedRing,
  renderLineChart,
} from "/static/charts.js";
import { destroyMap, flyToTerritory, focusMapPoint, renderGeoMap, TERRITORY_PRESETS } from "/static/map.js";
import { getAuthState, openAuthModal, showToast } from "/static/auth_ui.js";
import { flagIconSvg, openErrorReportModal } from "/static/error_report_ui.js";

const NEWS_CAT_META = {
  upset: { label: "Surprise", accent: "#DC4A23", cls: "badge-clay" },
  streak: { label: "Série", accent: "#137A3D", cls: "badge-mint" },
  player: { label: "Joueur", accent: "#1E5EB8", cls: "badge-blue" },
  match: { label: "Match", accent: "#D48806", cls: "badge-amber" },
  club: { label: "Club", accent: "#6D28D9", cls: "badge-violet" },
  set: { label: "Set", accent: "#0F766E", cls: "badge-teal" },
};

function fmtCompactHero(val) {
  const n = Number(val) || 0;
  if (n >= 1_000_000) {
    return `${(n / 1_000_000).toFixed(1).replace(".", ",")} M`;
  }
  return fmtNum(n);
}

function fmtDateRange(dMin, dMax) {
  if (!dMin && !dMax) return "";
  const parse = (iso) => {
    if (!iso) return null;
    const parts = String(iso).slice(0, 10).split("-");
    return parts.length === 3 ? { y: parts[0], m: Number(parts[1]), d: Number(parts[2]) } : null;
  };
  const months = ["", "jan.", "fév.", "mar.", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."];
  const a = parse(dMin);
  const b = parse(dMax);
  if (!a) return "";
  if (!b || (a.y === b.y && a.m === b.m && a.d === b.d)) {
    return `${a.d} ${months[a.m]} ${a.y}`;
  }
  if (a.y === b.y && a.m === b.m) {
    return `${a.d}–${b.d} ${months[a.m]} ${a.y}`;
  }
  return `${a.d} ${months[a.m]} – ${b.d} ${months[b.m]}`;
}

function formatProTeamName(name) {
  return String(name || "")
    .replace(/^SAEMS\s+/i, "")
    .replace(/^Racing Club de\s+/i, "RC ")
    .replace(/\bVolley-Ball\b/gi, "VB")
    .trim();
}

function renderHomeProAColumn(leagueData, { title, tag }) {
  if (!leagueData || !(leagueData.matches || []).length) return "";
  const dateRange = fmtDateRange(leagueData.date_min, leagueData.date_max);
  const jLabel = leagueData.journee ? `J${leagueData.journee}` : "Dernière journée";
  return `
    <div class="pro-board-card">
      <div class="pro-board-head">
        <div>
          <div class="pro-board-badges">
            <span class="pro-league-tag">${esc(tag)}</span>
            <span class="pro-journee-pill">${esc(jLabel)}</span>
            ${dateRange ? `<span class="pro-date-muted">${esc(dateRange)}</span>` : ""}
          </div>
          <h3 class="pro-board-title">${esc(title)}</h3>
        </div>
        <a href="/pools/${leagueData.pool_id}" class="btn btn-sm" data-link>Classement →</a>
      </div>
      <div class="pro-match-list">
        ${leagueData.matches
          .map((m) => {
            const played = m.home_sets !== null && m.away_sets !== null;
            const setText = (m.set_scores || []).join(" · ");
            const homeDisplay = formatProTeamName(m.home_name);
            const awayDisplay = formatProTeamName(m.away_name);
            return `
              <a href="/matches/${m.id}" class="pro-match-row" data-link>
                <div class="pro-team home ${m.winner_side === "HOME" ? "is-winner" : m.winner_side === "AWAY" ? "is-loser" : ""}">
                  ${clubAvatarHtml(m.home_name, m.home_logo_url, m.home_colors || [], "sm")}
                  <span class="pro-team-name" title="${esc(m.home_name)}">${esc(homeDisplay)}</span>
                </div>
                <div class="pro-score-col">
                  <div class="pro-score-pill ${m.is_tiebreak ? "is-tb" : ""}">
                    <span class="${m.winner_side === "HOME" ? "is-win-num" : ""}">${played ? m.home_sets : "—"}</span>
                    <span class="pro-score-sep">–</span>
                    <span class="${m.winner_side === "AWAY" ? "is-win-num" : ""}">${played ? m.away_sets : "—"}</span>
                  </div>
                  ${setText ? `<div class="pro-sets-mini">${esc(setText)}</div>` : ""}
                </div>
                <div class="pro-team away ${m.winner_side === "AWAY" ? "is-winner" : m.winner_side === "HOME" ? "is-loser" : ""}">
                  <span class="pro-team-name" title="${esc(m.away_name)}">${esc(awayDisplay)}</span>
                  ${clubAvatarHtml(m.away_name, m.away_logo_url, m.away_colors || [], "sm")}
                </div>
              </a>
            `;
          })
          .join("")}
      </div>
    </div>
  `;
}

function renderHomeProASection(proA) {
  const mascHtml = renderHomeProAColumn(proA?.masculin, { title: "Ligue A Masculine", tag: "PRO A · M" });
  const femHtml = renderHomeProAColumn(proA?.feminin, { title: "Ligue A Féminine", tag: "PRO A · F" });
  if (!mascHtml && !femHtml) return "";
  return `
    <section class="home-section home-section-pro">
      <div class="home-section-head">
        <div>
          <span class="home-section-kicker">01 · Élite Nationale</span>
          <h2 class="home-section-title">Dernière journée de Ligue A</h2>
        </div>
        <a href="/competitions?division=PRO%20A" class="btn btn-sm" data-link>Compétitions Pro →</a>
      </div>
      <div class="home-pro-grid ${mascHtml && femHtml ? "" : "is-single"}">
        ${mascHtml}
        ${femHtml}
      </div>
    </section>
  `;
}

function renderNewsCardHtml(n, idx, { isClone = false } = {}) {
  const cat = NEWS_CAT_META[n.category] || { label: n.category || "Info", accent: "#DC4A23", cls: "badge-clay" };
  const waveCls = idx % 2 === 1 ? "is-wave-alt" : "";
  const clubName = n.metadata?.club_name || "";
  const clubColors = Array.isArray(n.metadata?.club_colors) ? n.metadata.club_colors : [];
  return `
    <a href="${esc(n.route || "/")}" class="kinetic-news-card ${waveCls}" style="--card-accent:${esc(cat.accent)}" data-link ${isClone ? 'aria-hidden="true" tabindex="-1"' : ""}>
      <div class="kinetic-card-accent"></div>
      <div class="kinetic-card-top">
        <span class="badge ${cat.cls}">${esc(n.title)}</span>
        <span class="kinetic-highlight-pill mono">${esc(n.highlight_value)}</span>
      </div>
      <div class="kinetic-card-body">
        ${n.club_logo_url || clubName ? `<div class="kinetic-card-crest">${clubAvatarHtml(clubName, n.club_logo_url, clubColors, "sm")}</div>` : ""}
        <div class="kinetic-card-headline">${esc(n.headline)}</div>
      </div>
      <div class="kinetic-card-foot">
        <span class="kinetic-card-meta">${n.event_date ? fmtDate(n.event_date) : ""}${n.metadata?.echelon ? ` · ${esc(n.metadata.echelon)}` : ""}</span>
        <span class="kinetic-card-cta">Voir →</span>
      </div>
    </a>
  `;
}

function renderHomeNewsSection(newsItems, newsMeta) {
  const items = newsItems || [];
  const winTxt = newsMeta?.window_start ? `${fmtDate(newsMeta.window_start)} → ${fmtDate(newsMeta.window_end)}` : "";
  return `
    <section class="home-section home-news-stage">
      <div class="home-news-head">
        <div>
          <span class="home-section-kicker is-amber">02 · Radar des terrains ${winTxt ? `· ${esc(winTxt)}` : ""}</span>
          <h2 class="home-section-title is-light">Actualités des derniers matchs</h2>
        </div>
        <div class="home-news-controls">
          <span class="kinetic-status" id="news-kinetic-status">
            <span class="kinetic-dot"></span>
            <span class="kinetic-status-label">Flux continu</span>
          </span>
          ${
            items.length
              ? `
            <button type="button" class="kinetic-ctrl-btn" id="news-prev-btn" aria-label="Précédent" title="Précédent">‹</button>
            <button type="button" class="kinetic-ctrl-btn is-text" id="news-toggle-btn">Pause</button>
            <button type="button" class="kinetic-ctrl-btn" id="news-next-btn" aria-label="Suivant" title="Suivant">›</button>
          `
              : ""
          }
        </div>
      </div>
      ${
        items.length
          ? `<div class="kinetic-viewport" id="home-news-viewport">
               <div class="kinetic-track" id="home-news-track">
                 ${items.map((n, i) => renderNewsCardHtml(n, i, { isClone: false })).join("")}
                 ${items.length >= 2 ? items.map((n, i) => renderNewsCardHtml(n, i + items.length, { isClone: true })).join("") : ""}
               </div>
             </div>`
          : `<p class="empty-state" style="padding:18px;color:rgba(255,255,255,0.72)">Aucune actualité récente calculée.</p>`
      }
    </section>
  `;
}

function renderHomePersonalizedSection(p) {
  if (!p || !p.authenticated) return "";
  if (!p.followed_count) {
    return `
      <section class="home-section home-personalized-band">
        <div class="home-personalized-empty">
          <div>
            <span class="home-section-kicker">05 · Votre espace personnel</span>
            <h2 class="home-section-title">Aucune entité suivie pour l'instant</h2>
            <p class="card-subtitle">Ajoutez vos clubs, joueurs, équipes ou poules favoris pour retrouver leurs actualités ici.</p>
          </div>
          <a href="/following?tab=follows" class="btn btn-primary" data-link>Choisir des entités →</a>
        </div>
      </section>
    `;
  }
  const items = p.items || [];
  return `
    <section class="home-section home-personalized-band">
      <div class="home-section-head">
        <div>
          <span class="home-section-kicker">05 · Pour vous · ${p.followed_count} suivi(s)</span>
          <h2 class="home-section-title">Actualités de vos favoris</h2>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <a href="/following?tab=follows" class="btn btn-sm" data-link>Gérer mes suivis</a>
          <a href="/following" class="btn btn-sm btn-primary" data-link>Mon fil complet →</a>
        </div>
      </div>
      ${
        items.length
          ? `<div class="feed-grid">
               ${items
                 .slice(0, 6)
                 .map((item) => {
                   const badgeCls =
                     item.kind === "highlight"
                       ? "badge-clay"
                       : item.kind === "upcoming"
                         ? "badge-blue"
                         : item.metadata?.outcome === "Victoire"
                           ? "badge-mint"
                           : item.metadata?.outcome === "Défaite"
                             ? "badge-red"
                             : "";
                   const pills = (item.matched_entities || [])
                     .slice(0, 2)
                     .map((me) => `<span class="matched-entity-pill">${me.is_pinned ? "★ " : ""}${esc(me.label)}</span>`)
                     .join("");
                   return `
                     <a href="${esc(item.route || "/following")}" class="feed-card" data-link>
                       <div class="feed-card-top">
                         <span class="badge ${badgeCls}">${esc(item.title)}</span>
                         <span class="mono badge">${esc(item.highlight_value)}</span>
                       </div>
                       <div style="display:flex;align-items:flex-start;gap:10px">
                         ${item.club_logo_url ? clubAvatarHtml(item.metadata?.club_name || "", item.club_logo_url, [], "sm") : ""}
                         <div class="feed-card-headline">${esc(item.headline)}</div>
                       </div>
                       <div class="feed-card-summary">${esc(item.summary)}</div>
                       <div class="feed-card-foot">
                         <div class="feed-matched-row">${pills}</div>
                         <span class="mono" style="font-size:11px;color:var(--ink-muted)">${item.event_date ? fmtDate(item.event_date) : ""}</span>
                       </div>
                     </a>
                   `;
                 })
                 .join("")}
             </div>`
          : `<p class="empty-state" style="padding:16px">Aucune actualité récente sur les ${p.window_days || 14} derniers jours pour vos suivis. <a href="/following" data-link style="text-decoration:underline">Élargir la fenêtre →</a></p>`
      }
    </section>
  `;
}

function animateHeroCounters(root) {
  const els = root.querySelectorAll("[data-count-to]");
  if (!els.length) return;
  const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
  if (reduced) return;

  const duration = 700;
  const start = performance.now();
  const targets = Array.from(els).map((el) => ({
    el,
    target: Number(el.getAttribute("data-count-to")) || 0,
    compact: el.getAttribute("data-count-compact") === "1",
  }));

  let rafId = 0;
  const step = (now) => {
    const t = Math.min(1, (now - start) / duration);
    const eased = 1 - Math.pow(1 - t, 3);
    for (const item of targets) {
      const val = Math.round(item.target * eased);
      item.el.textContent = item.compact ? fmtCompactHero(val) : fmtNum(val);
    }
    if (t < 1) {
      rafId = window.requestAnimationFrame(step);
    }
  };
  rafId = window.requestAnimationFrame(step);
  return () => window.cancelAnimationFrame(rafId);
}

function initKineticNewsStream(viewport, track, statusEl, toggleBtn, prevBtn, nextBtn) {
  if (!viewport || !track) return () => {};
  const cards = Array.from(track.querySelectorAll(".kinetic-news-card"));
  if (cards.length < 2) return () => {};

  const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
  let manualPaused = Boolean(reduced);
  let hoveredCard = false;
  let offset = 0;
  let currentSpeed = manualPaused ? 0 : 0.62;
  let nudgeRemaining = 0;
  let rafId = 0;
  let lastTime = performance.now();

  const updateStatusUi = () => {
    if (toggleBtn) {
      toggleBtn.textContent = manualPaused ? "Lecture" : "Pause";
    }
    if (!statusEl) return;
    const label = statusEl.querySelector(".kinetic-status-label");
    statusEl.classList.toggle("is-paused", manualPaused || hoveredCard);
    if (label) {
      label.textContent = manualPaused ? "En pause" : hoveredCard ? "Pause · survol" : "Flux continu";
    }
  };

  const getLoopWidth = () => {
    // Cards are duplicated once; half of scrollWidth equals one full cycle
    return track.scrollWidth > viewport.clientWidth ? track.scrollWidth / 2 : 0;
  };

  const step = (now) => {
    const dt = Math.min(48, Math.max(8, now - lastTime)) / 16.667;
    lastTime = now;

    const loopW = getLoopWidth();
    if (loopW > 0) {
      const targetSpeed = manualPaused || hoveredCard ? 0 : 0.62;
      currentSpeed += (targetSpeed - currentSpeed) * Math.min(1, 0.14 * dt);

      let delta = currentSpeed * dt;
      if (Math.abs(nudgeRemaining) > 0.4) {
        const stepNudge = nudgeRemaining * Math.min(1, 0.18 * dt);
        delta += stepNudge;
        nudgeRemaining -= stepNudge;
      } else {
        nudgeRemaining = 0;
      }

      offset = (offset + delta) % loopW;
      if (offset < 0) offset += loopW;
      track.style.transform = `translate3d(${-offset.toFixed(2)}px, 0, 0)`;
    }
    rafId = window.requestAnimationFrame(step);
  };

  cards.forEach((card) => {
    card.addEventListener("mouseenter", () => {
      hoveredCard = true;
      track.classList.add("is-card-hovered");
      updateStatusUi();
    });
    card.addEventListener("mouseleave", () => {
      hoveredCard = false;
      track.classList.remove("is-card-hovered");
      updateStatusUi();
    });
  });

  toggleBtn?.addEventListener("click", () => {
    manualPaused = !manualPaused;
    updateStatusUi();
  });
  prevBtn?.addEventListener("click", () => {
    nudgeRemaining -= 330;
  });
  nextBtn?.addEventListener("click", () => {
    nudgeRemaining += 330;
  });

  updateStatusUi();
  rafId = window.requestAnimationFrame(step);
  return () => window.cancelAnimationFrame(rafId);
}

/* ── 1. HOME EDITORIAL SHOWCASE ───────────────────────────────────────────── */
export async function renderHomeView(root) {
  const data = await apiGet("/api/home");
  const c = data.counts || {};
  const initialAuth = Boolean(data.personalized?.authenticated);
  const monthlyData = data.monthly_distribution || { months: [], seasons: [], aggregate: [] };
  const seasonsList = monthlyData.seasons || [];
  const defaultMonthlyMode = "all";

  const echelonDist = data.echelon_distribution || [];
  const genderDist = data.gender_distribution || [];
  const genderTotal = Math.max(1, genderDist.reduce((acc, g) => acc + (Number(g.count) || 0), 0));
  const genderColors = { FEMININ: "#DC4A23", MASCULIN: "#1E5EB8", MIXTE: "#0F766E" };
  const genderLabels = { FEMININ: "Féminin", MASCULIN: "Masculin", MIXTE: "Mixte" };

  const setDist = data.set_distribution || [];
  const tbSlice = setDist.find((s) => s.key === "tiebreak");

  root.innerHTML = `
    <div class="home-canvas">
      <section class="home-hero">
        <svg class="home-hero-court" viewBox="0 0 960 420" preserveAspectRatio="none" aria-hidden="true">
          <defs>
            <linearGradient id="home-net-glow" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#F59E0B" stop-opacity="0.1"/>
              <stop offset="50%" stop-color="#DC4A23" stop-opacity="0.9"/>
              <stop offset="100%" stop-color="#F59E0B" stop-opacity="0.1"/>
            </linearGradient>
          </defs>
          <path d="M90 360 L230 60 L730 60 L870 360 Z" fill="none" stroke="rgba(255,255,255,0.22)" stroke-width="2"/>
          <line x1="340" y1="60" x2="290" y2="360" stroke="rgba(255,255,255,0.16)" stroke-width="1.5" stroke-dasharray="6 6"/>
          <line x1="620" y1="60" x2="670" y2="360" stroke="rgba(255,255,255,0.16)" stroke-width="1.5" stroke-dasharray="6 6"/>
          <line x1="480" y1="45" x2="480" y2="375" stroke="url(#home-net-glow)" stroke-width="3.5"/>
          <circle cx="480" cy="210" r="56" fill="none" stroke="rgba(255,255,255,0.14)" stroke-width="1.5"/>
        </svg>

        <div class="home-hero-copy">
          <span class="home-hero-pill">
            <span class="live-dot"></span>
            Observatoire FFVB · Saison ${esc(c.latest_season || "2026/2027")}
          </span>
          <h1>Le volleyball français, mesuré point par point.</h1>
          <p>Feuilles de match FDME, tendances nationales, Ligue A et territoires en un coup d'œil.</p>
          <div class="home-hero-actions">
            <a href="/matches" class="btn btn-primary" data-link>Explorer les matchs</a>
            <a href="/map" class="btn btn-ghost" data-link>Carte des clubs</a>
            <a href="/france" class="btn btn-ghost" data-link>Volley en France</a>
          </div>
        </div>

        <div class="home-hero-kpis">
          <div class="home-kpi-card">
            <span class="home-kpi-label">Matchs joués</span>
            <strong class="mono" data-count-to="${Number(c.matches_played) || 0}">${fmtNum(c.matches_played)}</strong>
            <span class="home-kpi-sub">${fmtNum(c.matches_fdme)} feuilles FDME</span>
          </div>
          <div class="home-kpi-card">
            <span class="home-kpi-label">Échanges analysés</span>
            <strong class="mono" data-count-to="${Number(c.total_rallies) || 0}" data-count-compact="1">${fmtCompactHero(c.total_rallies)}</strong>
            <span class="home-kpi-sub">${fmtNum(c.sets_played)} sets disputés</span>
          </div>
          <div class="home-kpi-card">
            <span class="home-kpi-label">Acteurs FFVB</span>
            <strong class="mono" data-count-to="${Number(c.players) || 0}">${fmtNum(c.players)}</strong>
            <span class="home-kpi-sub">joueurs · ${fmtNum(c.referees)} arbitres</span>
          </div>
          <div class="home-kpi-card">
            <span class="home-kpi-label">Clubs &amp; équipes</span>
            <strong class="mono" data-count-to="${Number(c.clubs) || 0}">${fmtNum(c.clubs)}</strong>
            <span class="home-kpi-sub">${fmtNum(c.teams)} équipes · ${fmtNum(c.seasons)} saisons</span>
          </div>
        </div>
      </section>

      ${renderHomeProASection(data.pro_a_latest)}

      ${renderHomeNewsSection(data.news, data.news_meta)}

      <section class="home-section home-analytics-band">
        <div class="home-section-head">
          <div>
            <span class="home-section-kicker">03 · Analytique nationale</span>
            <h2 class="home-section-title">Le pouls du volley français</h2>
          </div>
          <a href="/france" class="btn btn-sm" data-link>Étude France complète →</a>
        </div>

        <div class="home-bento-grid">
          <div class="card home-chart-card">
            <div class="home-chart-head">
              <div>
                <h3 class="card-title">Distribution mensuelle des matchs</h3>
                <p class="card-subtitle">Rythme du calendrier fédéral (septembre → juin)</p>
              </div>
              <div class="home-season-tabs" id="home-monthly-tabs" role="tablist">
                <button type="button" class="home-season-tab active" data-season-key="all">Toutes saisons</button>
                ${seasonsList
                  .map(
                    (s) =>
                      `<button type="button" class="home-season-tab" data-season-key="${esc(s.season)}">${esc(s.season)}</button>`
                  )
                  .join("")}
              </div>
            </div>
            <div id="home-monthly-chart"></div>
          </div>

          <div class="home-bento-side">
            <div class="card home-chart-card">
              <div class="card-header" style="margin-bottom:10px">
                <div>
                  <h3 class="card-title">Intensité des rencontres</h3>
                  <p class="card-subtitle">Issue en sets sur les matchs joués</p>
                </div>
              </div>
              <div id="home-intensity-ring"></div>
            </div>

            <div class="card home-chart-card">
              <div class="card-header" style="margin-bottom:10px">
                <div>
                  <h3 class="card-title">Pyramide &amp; mixité</h3>
                  <p class="card-subtitle">Poids des échelons et genres des poules</p>
                </div>
              </div>
              <div class="home-pyramid-list">
                ${echelonDist
                  .map(
                    (ec, idx) => `
                  <div class="pyramid-row" style="--bar-delay:${idx * 70}ms">
                    <div class="pyramid-row-top">
                      <span>${esc(ec.label)}</span>
                      <span class="mono"><strong>${ec.pct}%</strong> · ${fmtNum(ec.count)}</span>
                    </div>
                    <div class="pyramid-track">
                      <div class="pyramid-fill" style="--target-w:${ec.pct}%;background:${esc(ec.color)}"></div>
                    </div>
                  </div>
                `
                  )
                  .join("")}
              </div>
              <div class="home-gender-strip">
                <div class="gender-strip-bar">
                  ${genderDist
                    .map((g) => {
                      const pct = ((Number(g.count) || 0) / genderTotal) * 100;
                      const col = genderColors[g.label] || "#64748B";
                      return `<span class="gender-strip-seg" style="width:${pct.toFixed(1)}%;background:${col}" title="${esc(genderLabels[g.label] || g.label)} : ${pct.toFixed(1)}%"></span>`;
                    })
                    .join("")}
                </div>
                <div class="gender-strip-legend">
                  ${genderDist
                    .map((g) => {
                      const pct = (((Number(g.count) || 0) / genderTotal) * 100).toFixed(0);
                      const col = genderColors[g.label] || "#64748B";
                      return `<span><i style="background:${col}"></i>${esc(genderLabels[g.label] || g.label)} <strong class="mono">${pct}%</strong></span>`;
                    })
                    .join("")}
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      ${
        (data.featured_matches || []).length
          ? `
        <section class="home-section home-spotlight-band">
          <div class="home-section-head">
            <div>
              <span class="home-section-kicker">04 · Sélection FDME</span>
              <h2 class="home-section-title">Matchs d'exception</h2>
            </div>
            <a href="/matches?has_fdme=true" class="btn btn-sm" data-link>Tous les matchs →</a>
          </div>
          <div class="grid-3">
            ${(data.featured_matches || [])
              .slice(0, 3)
              .map(
                (m) => `
              <a href="/matches/${m.id}" class="match-feature-card" data-link>
                <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
                  <div style="display:flex;align-items:center;gap:6px">
                    <span class="badge badge-clay">${esc(m.tag)}</span>
                    ${m.level_meta || m.division ? levelBadgeHtml(m.level_meta || m.division, { short: true }) : ""}
                  </div>
                  <span class="mono" style="font-size:11.5px;color:var(--ink-muted)">${esc(m.pool_code || "")} · ${fmtDate(m.date)}</span>
                </div>
                <div class="match-teams-row">
                  <div style="min-width:0;flex:1;display:flex;flex-direction:column;gap:5px">
                    <div style="display:flex;align-items:center;gap:8px;min-width:0">
                      ${clubAvatarHtml(m.home_name, m.home_logo_url, m.home_colors || [], "sm")}
                      <span style="font-weight:700;font-size:14px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(m.home_name)}</span>
                    </div>
                    <div style="display:flex;align-items:center;gap:8px;min-width:0">
                      ${clubAvatarHtml(m.away_name, m.away_logo_url, m.away_colors || [], "sm")}
                      <span style="font-weight:600;font-size:13.5px;color:var(--ink-soft);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(m.away_name)}</span>
                    </div>
                  </div>
                  <div class="match-score-pill">${m.home_sets ?? "—"}–${m.away_sets ?? "—"}</div>
                </div>
                <div class="set-chips">
                  ${(m.set_scores || []).map((sc) => `<span class="set-chip">${esc(sc)}</span>`).join("")}
                </div>
                <div style="font-size:12px;color:var(--ink-soft);border-top:1px solid var(--border);padding-top:7px;display:flex;justify-content:space-between">
                  <span>${esc(m.highlight)}</span>
                  <span style="color:var(--clay);font-weight:600">Analyser →</span>
                </div>
              </a>`
              )
              .join("")}
          </div>
        </section>
      `
          : ""
      }

      ${renderHomePersonalizedSection(data.personalized)}
    </div>
  `;

  // Charts initialization
  const monthlyChartEl = document.getElementById("home-monthly-chart");
  const drawMonthly = (seasonKey) => {
    if (seasonKey === "all") {
      renderHomeMonthlyPulseChart(monthlyChartEl, monthlyData.aggregate || [], { seasonLabel: "Toutes saisons" });
      return;
    }
    const found = seasonsList.find((s) => s.season === seasonKey);
    renderHomeMonthlyPulseChart(monthlyChartEl, found?.monthly || [], { seasonLabel: seasonKey });
  };
  drawMonthly(defaultMonthlyMode);

  document.querySelectorAll("#home-monthly-tabs .home-season-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#home-monthly-tabs .home-season-tab").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      drawMonthly(btn.getAttribute("data-season-key") || "all");
    });
  });

  renderHomeSegmentedRing(document.getElementById("home-intensity-ring"), setDist, {
    centerValue: tbSlice ? `${tbSlice.pct}%` : fmtCompactHero(c.matches_played),
    centerLabel: tbSlice ? "Tie-breaks" : "Matchs",
  });

  const stopCounters = animateHeroCounters(root);
  const stopNews = initKineticNewsStream(
    document.getElementById("home-news-viewport"),
    document.getElementById("home-news-track"),
    document.getElementById("news-kinetic-status"),
    document.getElementById("news-toggle-btn"),
    document.getElementById("news-prev-btn"),
    document.getElementById("news-next-btn")
  );

  // Refresh home if user logs in or out while on /
  const onAuthChange = () => {
    if (window.location.pathname === "/" && Boolean(getAuthState().authenticated) !== initialAuth) {
      navigate("/");
    }
  };
  window.addEventListener("spyke:auth-changed", onAuthChange);

  return () => {
    if (typeof stopCounters === "function") stopCounters();
    if (typeof stopNews === "function") stopNews();
    window.removeEventListener("spyke:auth-changed", onAuthChange);
  };
}

/* ── 2. NOTABLE RECORDS & LEADERBOARDS ────────────────────────────────────── */
export async function renderRecordsView(root, query) {
  const filters = await getFilterOptions();
  const state = {
    entity_type: query.get("entity_type") || "players",
    season: query.get("season") || "",
    gender: query.get("gender") || "",
    category: query.get("category") || "",
    division: query.get("division") || "",
    entity_id: query.get("entity_id") || "",
    min_sample: query.get("min_sample") || "",
  };

  const tabs = [
    ["players", "Joueurs"],
    ["matches", "Matchs & Sets"],
    ["teams", "Équipes"],
    ["clubs", "Clubs"],
    ["coaches", "Coachs"],
    ["referees", "Arbitres"],
  ];

  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Records & Statistiques notables" }])}
    <div class="page-header">
      <div>
        <span class="eyebrow">Palmarès &amp; Faits Marquants</span>
        <h1 class="page-title">Statistiques les plus notables</h1>
        <p class="page-subtitle">Classements records et performances marquantes filtrables par entité, saison, genre et niveau.</p>
      </div>
    </div>

    <div class="tabs" id="rec-tabs">
      ${tabs
        .map(
          ([k, lbl]) =>
            `<button type="button" class="tab-btn ${state.entity_type === k ? "active" : ""}" data-etype="${k}">${lbl}</button>`
        )
        .join("")}
    </div>

    <form class="filter-bar" id="rec-filters">
      <div class="filter-field">
        <label>Saison</label>
        <select name="season">${selectOptions(filters.seasons.map((s) => s.code), state.season, "Toutes saisons")}</select>
      </div>
      <div class="filter-field">
        <label>Ligue / Entité</label>
        <select name="entity_id">${selectOptions(
          filters.entities.map((e) => ({ value: e.id, label: e.name })),
          state.entity_id,
          "Toutes ligues"
        )}</select>
      </div>
      <div class="filter-field">
        <label>Genre</label>
        <select name="gender">${selectOptions(filters.genders, state.gender, "Tous genres")}</select>
      </div>
      <div class="filter-field">
        <label>Catégorie</label>
        <select name="category">${selectOptions(filters.categories, state.category, "Toutes catégories")}</select>
      </div>
      <div class="filter-field">
        <label>Division</label>
        <select name="division">${selectOptions(filters.divisions, state.division, "Toutes divisions")}</select>
      </div>
      <div class="filter-field">
        <label>Seuil min. (srv/matchs)</label>
        <input type="number" name="min_sample" min="0" placeholder="Auto" value="${esc(state.min_sample)}" />
      </div>
      <button type="submit" class="btn btn-primary">Appliquer</button>
    </form>

    <div id="rec-content">${volleyLoaderHtml("Chargement des records…")}</div>
  `;

  async function loadRecords() {
    const target = document.getElementById("rec-content");
    target.innerHTML = volleyLoaderHtml("Calcul des classements et records…");
    const data = await apiGet("/api/records", state);
    if (!data.sections?.length) {
      target.innerHTML = `<div class="card empty-state">Aucun record trouvé pour ces critères.</div>`;
      return;
    }
    target.innerHTML = `
      <div class="grid-2">
        ${data.sections
          .map(
            (sec) => `
          <div class="card">
            <div class="card-header">
              <div>
                <h2 class="card-title">${esc(sec.title)}</h2>
                <p class="card-subtitle">${esc(sec.subtitle || "")}</p>
              </div>
              <span class="badge">${esc(sec.metric_label)}</span>
            </div>
            ${
              sec.rows?.length
                ? `<div class="table-wrap" style="border:none">
                    <table class="data-table">
                      <tbody>
                        ${sec.rows
                          .map(
                            (r, idx) => `
                          <tr>
                            <td class="mono" style="width:32px;font-weight:700;color:${idx < 3 ? "var(--clay)" : "var(--ink-muted)"}">#${idx + 1}</td>
                            <td>
                              <a href="${esc(r.route)}" class="link-strong" data-link>${esc(r.name)}</a>
                              ${r.sub ? `<div style="font-size:11.5px;color:var(--ink-muted)">${esc(r.sub)}</div>` : ""}
                            </td>
                            <td class="num">
                              <span class="mono" style="font-weight:700;font-size:15px;color:var(--navy)">${esc(r.value)}</span>
                              ${r.extra ? `<div style="font-size:11.5px;color:var(--ink-muted)">${esc(r.extra)}</div>` : ""}
                            </td>
                          </tr>`
                          )
                          .join("")}
                      </tbody>
                    </table>
                  </div>`
                : `<p class="empty-state" style="padding:20px">Aucune entrée répondant au seuil.</p>`
            }
          </div>`
          )
          .join("")}
      </div>
    `;
  }

  root.querySelectorAll("#rec-tabs .tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.entity_type = btn.getAttribute("data-etype");
      const p = new URLSearchParams(Object.entries(state).filter(([, v]) => v));
      navigate(`/records?${p.toString()}`);
    });
  });

  document.getElementById("rec-filters").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const fd = new FormData(ev.currentTarget);
    ["season", "entity_id", "gender", "category", "division", "min_sample"].forEach((k) => {
      state[k] = String(fd.get(k) || "");
    });
    const p = new URLSearchParams(Object.entries(state).filter(([, v]) => v));
    navigate(`/records?${p.toString()}`);
  });

  await loadRecords();
}

/* ── 3. INTERACTIVE MULTI-ENTITY MAP ──────────────────────────────────────── */
const OVERSEAS_CODES = new Set(["971", "972", "973", "974", "975", "976", "977", "978", "986", "987", "988"]);

export async function renderMapView(root, query) {
  const filters = await getFilterOptions();
  const qDept = query.get("department") || "";
  const qRegion = query.get("region") || "";
  const inferredOM = OVERSEAS_CODES.has(qDept) || qRegion === "Outre-Mer";

  const state = {
    entity_type: query.get("entity_type") || "clubs", // "clubs" | "venues" | "matches"
    territory: query.get("territory") || (inferredOM ? "outre_mer" : "metropole"),
    om_target: query.get("om_target") || (OVERSEAS_CODES.has(qDept) ? qDept : ""),
    base_style: query.get("base_style") || "satellite",
    season: query.get("season") || "",
    entity_id: query.get("entity_id") || "",
    region: qRegion,
    department: qDept,
    division: query.get("division") || "",
    category: query.get("category") || "",
    gender: query.get("gender") || "",
    status: query.get("status") || "",
    min_matches: query.get("min_matches") || "",
    tiebreak_only: query.get("tiebreak_only") === "true",
    comeback_only: query.get("comeback_only") === "true",
    q: query.get("q") || "",
    include_venues: query.get("include_venues") === "true",
    color_mode: query.get("color_mode") || (query.get("entity_type") === "venues" ? "activity" : "teams"),
  };

  function syncUrl(replace = false) {
    const p = new URLSearchParams();
    Object.entries(state).forEach(([k, v]) => {
      if (v === "" || v === false || v === null || v === undefined) return;
      if (k === "entity_type" && v === "clubs") return;
      if (k === "territory" && v === "metropole") return;
      if (k === "base_style" && v === "satellite") return;
      p.set(k, String(v));
    });
    const nextUrl = `/map${p.toString() ? `?${p.toString()}` : ""}`;
    if (replace) {
      window.history.replaceState({}, "", nextUrl);
    } else {
      navigate(nextUrl);
    }
  }

  const entityTabs = [
    ["clubs", "🏐 Clubs FFVB"],
    ["venues", "🏟️ Salles & Gymnases"],
    ["matches", "⚡ Matchs & Rencontres"],
  ];

  const renderFilterFields = () => {
    const commonGeo = `
      <div class="filter-field">
        <label>Recherche</label>
        <input type="search" name="q" placeholder="${
          state.entity_type === "venues"
            ? "Salle, ville, CP..."
            : state.entity_type === "matches"
              ? "Code match, équipe..."
              : "Club, ville, code..."
        }" value="${esc(state.q)}" />
      </div>
      <div class="filter-field">
        <label>Région</label>
        <select name="region">${selectOptions(filters.regions, state.region, "Toutes régions")}</select>
      </div>
      <div class="filter-field">
        <label>Département</label>
        <select name="department">${selectOptions(
          filters.departments.map((d) => ({ value: d.code, label: `${d.code} — ${d.name}` })),
          state.department,
          "Tous départements"
        )}</select>
      </div>
      <div class="filter-field">
        <label>Ligue / Entité</label>
        <select name="entity_id">${selectOptions(
          filters.entities.map((e) => ({ value: e.id, label: e.name })),
          state.entity_id,
          "Toutes ligues"
        )}</select>
      </div>
      <div class="filter-field">
        <label>Saison</label>
        <select name="season">${selectOptions(filters.seasons.map((s) => s.code), state.season, "Toutes saisons")}</select>
      </div>
      <div class="filter-field">
        <label>Division</label>
        <select name="division">${selectOptions(filters.divisions, state.division, "Toutes")}</select>
      </div>
      <div class="filter-field">
        <label>Genre</label>
        <select name="gender">${selectOptions(filters.genders, state.gender, "Tous genres")}</select>
      </div>
    `;

    if (state.entity_type === "clubs") {
      return `
        ${commonGeo}
        <div class="filter-field">
          <label>Couleur marqueurs</label>
          <select name="color_mode">
            <option value="teams" ${state.color_mode === "teams" ? "selected" : ""}>Nb d'équipes</option>
            <option value="win_pct" ${state.color_mode === "win_pct" ? "selected" : ""}>Taux de victoire</option>
            <option value="club_color" ${state.color_mode === "club_color" ? "selected" : ""}>Couleur du club</option>
          </select>
        </div>
        <label class="filter-check">
          <input type="checkbox" name="include_venues" ${state.include_venues ? "checked" : ""} />
          Superposer gymnases
        </label>
      `;
    }

    if (state.entity_type === "venues") {
      return `
        ${commonGeo}
        <div class="filter-field">
          <label>Couleur marqueurs</label>
          <select name="color_mode">
            <option value="activity" ${state.color_mode === "activity" ? "selected" : ""}>Activité (matchs)</option>
            <option value="home_win" ${state.color_mode === "home_win" ? "selected" : ""}>Avantage domicile %</option>
          </select>
        </div>
        <div class="filter-field" style="max-width:130px">
          <label>Min. matchs</label>
          <input type="number" name="min_matches" min="0" placeholder="0" value="${esc(state.min_matches)}" />
        </div>
      `;
    }

    return `
      ${commonGeo}
      <div class="filter-field">
        <label>Statut</label>
        <select name="status">${selectOptions(filters.match_statuses, state.status, "Tous statuts")}</select>
      </div>
      <label class="filter-check">
        <input type="checkbox" name="tiebreak_only" ${state.tiebreak_only ? "checked" : ""} />
        5 sets
      </label>
      <label class="filter-check">
        <input type="checkbox" name="comeback_only" ${state.comeback_only ? "checked" : ""} />
        Comebacks
      </label>
    `;
  };

  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Carte Interactive" }])}
    <div class="page-header">
      <div>
        <span class="eyebrow">Observatoire Géographique FFVB</span>
        <h1 class="page-title">Carte interactive du volleyball français</h1>
        <p class="page-subtitle">Explorez les clubs, salles et matchs en vue satellite avec délimitation dynamique des régions et départements.</p>
      </div>
      <div class="tabs" id="map-entity-tabs" style="border:none;padding:0;margin:0">
        ${entityTabs
          .map(
            ([k, lbl]) =>
              `<button type="button" class="tab-btn ${state.entity_type === k ? "active" : ""}" data-map-etype="${k}">${lbl}</button>`
          )
          .join("")}
      </div>
    </div>

    <form class="filter-bar" id="map-filters">
      ${renderFilterFields()}
      <button type="submit" class="btn btn-primary">Appliquer</button>
    </form>

    <div id="map-summary-strip" class="kpi-strip"></div>

    <div class="map-layout">
      <div class="card" style="padding:10px">
        <div class="territory-bar">
          <div class="territory-switch" role="group" aria-label="Choix territoire">
            <button type="button" class="territory-btn ${state.territory === "metropole" ? "active" : ""}" data-territory="metropole">🇫🇷 Métropole</button>
            <button type="button" class="territory-btn ${state.territory === "outre_mer" ? "active" : ""}" data-territory="outre_mer">🌴 Outre-Mer</button>
          </div>
          <div id="map-overseas-pills" class="overseas-pills ${state.territory === "outre_mer" ? "" : "hidden"}"></div>
        </div>
        <div id="clubs-map-box" class="leaflet-box"></div>
        <div id="map-precision-note" style="font-size:12px;color:var(--ink-muted);margin-top:8px"></div>
      </div>

      <div class="stack" style="gap:16px">
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Répartition par département</h2>
              <p class="card-subtitle">Cliquez pour filtrer et centrer la carte</p>
            </div>
            ${state.department || state.region ? `<button type="button" class="btn btn-sm" id="map-clear-geo">Tout voir</button>` : ""}
          </div>
          <div id="map-dept-list" style="max-height:270px;overflow-y:auto"></div>
        </div>

        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title" id="map-list-title">Sélection</h2>
              <p class="card-subtitle">Cliquez un élément pour zoomer dessus</p>
            </div>
          </div>
          <div id="map-items-list" style="max-height:285px;overflow-y:auto"></div>
        </div>
      </div>
    </div>
  `;

  const mapContainer = document.getElementById("clubs-map-box");

  async function loadMap() {
    let data;
    if (state.entity_type === "venues") {
      data = await apiGet("/api/map/venues", {
        season: state.season,
        entity_id: state.entity_id,
        region: state.region,
        department: state.department,
        division: state.division,
        gender: state.gender,
        q: state.q,
        min_matches: state.min_matches,
        territory: state.territory,
      });
    } else if (state.entity_type === "matches") {
      data = await apiGet("/api/map/matches", {
        season: state.season,
        entity_id: state.entity_id,
        region: state.region,
        department: state.department,
        division: state.division,
        category: state.category,
        gender: state.gender,
        status: state.status,
        tiebreak_only: state.tiebreak_only ? "true" : "",
        comeback_only: state.comeback_only ? "true" : "",
        q: state.q,
        territory: state.territory,
        limit: 2000,
      });
    } else {
      data = await apiGet("/api/map/clubs", {
        season: state.season,
        entity_id: state.entity_id,
        region: state.region,
        department: state.department,
        division: state.division,
        category: state.category,
        gender: state.gender,
        q: state.q,
        include_venues: state.include_venues,
        territory: state.territory,
      });
    }

    const sum = data.summary || {};
    const summaryEl = document.getElementById("map-summary-strip");
    const precNote = document.getElementById("map-precision-note");
    const listTitleEl = document.getElementById("map-list-title");

    if (state.entity_type === "venues") {
      summaryEl.innerHTML = `
        <div class="kpi-box"><div class="kpi-label">Salles affichées</div><div class="kpi-val">${fmtNum(sum.total_venues)}</div></div>
        <div class="kpi-box"><div class="kpi-label">Matchs hébergés</div><div class="kpi-val">${fmtNum(sum.total_matches)}</div></div>
        <div class="kpi-box"><div class="kpi-label">Départements</div><div class="kpi-val">${fmtNum(sum.total_departments)}</div></div>
        <div class="kpi-box"><div class="kpi-label">Territoire actif</div><div class="kpi-val" style="font-size:18px">${state.territory === "outre_mer" ? "Outre-Mer" : "Métropole"}</div></div>
      `;
      precNote.innerHTML =
        sum.exact_geocoded > 0
          ? `${fmtNum(sum.exact_geocoded)} salle(s) géocodée(s) exactement · ${fmtNum(sum.centroid_fallback)} sur centroïde ville/département.`
          : `Positionnement sur centroïde ville/département (${fmtNum(sum.centroid_fallback)} salles). Exécutez <code>spyke geocode run</code> pour activer le géocodage exact.`;
      listTitleEl.textContent = `Gymnases & Salles (${fmtNum((data.venues || []).length)})`;
    } else if (state.entity_type === "matches") {
      summaryEl.innerHTML = `
        <div class="kpi-box"><div class="kpi-label">Matchs sur carte</div><div class="kpi-val">${fmtNum(sum.displayed_count)}</div><div class="kpi-sub">sur ${fmtNum(sum.total_matching)} correspondants</div></div>
        <div class="kpi-box"><div class="kpi-label">Matchs joués</div><div class="kpi-val">${fmtNum(sum.played_count)}</div><div class="kpi-sub">${fmtNum(sum.scheduled_count)} à venir</div></div>
        <div class="kpi-box"><div class="kpi-label">Tie-breaks (5 sets)</div><div class="kpi-val" style="color:var(--amber)">${fmtNum(sum.tiebreak_count)}</div></div>
        <div class="kpi-box"><div class="kpi-label">Comebacks</div><div class="kpi-val" style="color:var(--clay)">${fmtNum(sum.comeback_count)}</div></div>
      `;
      precNote.innerHTML =
        sum.total_matching > sum.displayed_count
          ? `Affichage optimisé des <strong>${fmtNum(sum.displayed_count)}</strong> matchs les plus récents sur ${fmtNum(sum.total_matching)}. Affinez par saison, division ou département pour cibler.`
          : `${fmtNum(sum.displayed_count)} match(s) géolocalisé(s) via leur gymnase ou club hôte.`;
      listTitleEl.textContent = `Matchs récents (${fmtNum((data.matches || []).length)})`;
    } else {
      summaryEl.innerHTML = `
        <div class="kpi-box"><div class="kpi-label">Clubs affichés</div><div class="kpi-val">${fmtNum(sum.total_clubs)}</div></div>
        <div class="kpi-box"><div class="kpi-label">Équipes engagées</div><div class="kpi-val">${fmtNum(sum.total_teams)}</div></div>
        <div class="kpi-box"><div class="kpi-label">Matchs joués</div><div class="kpi-val">${fmtNum(sum.total_matches)}</div></div>
        <div class="kpi-box"><div class="kpi-label">Départements</div><div class="kpi-val">${fmtNum(sum.total_departments)}</div></div>
      `;
      precNote.innerHTML =
        sum.exact_geocoded > 0
          ? `${fmtNum(sum.exact_geocoded)} club(s) géocodé(s) précisément · ${fmtNum(sum.centroid_fallback)} positionné(s) sur centroïde ville/département.`
          : `Positionnement sur centroïde ville/département (${fmtNum(sum.centroid_fallback)} clubs). Exécutez <code>spyke geocode run</code> pour les adresses exactes.`;
      listTitleEl.textContent = `Clubs de la sélection (${fmtNum((data.clubs || []).length)})`;
    }

    // Populate Outre-Mer quick-jump territory pills
    const omPillsEl = document.getElementById("map-overseas-pills");
    const omList = (data.overseas_territories || []).filter((t) => t.count > 0 || TERRITORY_PRESETS[t.code]);
    const activeOmCode =
      state.om_target ||
      (OVERSEAS_CODES.has(state.department) ? state.department : "") ||
      omList.find((t) => t.count > 0)?.code ||
      "974";

    if (state.territory === "outre_mer") {
      omPillsEl.classList.remove("hidden");
      omPillsEl.innerHTML = omList
        .map(
          (t) =>
            `<button type="button" class="overseas-pill ${activeOmCode === t.code ? "active" : ""}" data-om-code="${esc(t.code)}">${esc(t.name)}${t.count > 0 ? ` (${t.count})` : ""}</button>`
        )
        .join("");
      omPillsEl.querySelectorAll("[data-om-code]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const code = btn.getAttribute("data-om-code");
          state.om_target = code;
          omPillsEl.querySelectorAll("[data-om-code]").forEach((b) => b.classList.toggle("active", b === btn));
          flyToTerritory(mapContainer, code);
          syncUrl(true);
        });
      });
    } else {
      omPillsEl.classList.add("hidden");
    }

    const initialTerr =
      state.department || state.region || state.q
        ? null
        : state.territory === "outre_mer"
          ? activeOmCode
          : "metropole";

    renderGeoMap(mapContainer, {
      entityType: state.entity_type,
      clubs: data.clubs || [],
      venues: data.venues || [],
      matches: data.matches || [],
      baseStyle: state.base_style,
      colorMode: state.color_mode,
      boundaryMode: "auto",
      height: 620,
      initialTerritory: initialTerr,
      autoFit: Boolean(state.department || state.region || state.q || state.entity_id),
      onBaseStyleChange: (newStyle) => {
        state.base_style = newStyle;
        syncUrl(true);
      },
      onRegionClick: (regionName) => {
        state.region = state.region === regionName ? "" : regionName;
        state.department = "";
        syncUrl(false);
      },
      onDepartmentClick: (deptCode) => {
        state.department = state.department === deptCode ? "" : deptCode;
        if (OVERSEAS_CODES.has(deptCode)) {
          state.territory = "outre_mer";
          state.om_target = deptCode;
        }
        syncUrl(false);
      },
    });

    // Department breakdown table
    const deptColLabel = state.entity_type === "venues" ? "Salles" : state.entity_type === "matches" ? "Matchs" : "Clubs";
    document.getElementById("map-dept-list").innerHTML = `
      <table class="data-table">
        <thead><tr><th>Dép.</th><th class="num">${deptColLabel}</th>${state.entity_type === "clubs" ? `<th class="num">Éq.</th>` : ""}${state.entity_type !== "matches" ? `<th class="num">Matchs</th>` : ""}</tr></thead>
        <tbody>
          ${(data.departments || [])
            .map((d) => {
              const mainCnt =
                state.entity_type === "venues"
                  ? d.venues_count
                  : state.entity_type === "matches"
                    ? d.matches_count
                    : d.clubs_count;
              const isSelected = state.department === d.code;
              return `
                <tr style="cursor:pointer;${isSelected ? "background:var(--clay-soft)" : ""}" data-dept-filter="${esc(d.code)}">
                  <td><strong>${esc(d.code)}</strong> · ${esc(d.name)}</td>
                  <td class="num mono">${fmtNum(mainCnt)}</td>
                  ${state.entity_type === "clubs" ? `<td class="num mono">${fmtNum(d.teams_count)}</td>` : ""}
                  ${state.entity_type !== "matches" ? `<td class="num mono">${fmtNum(state.entity_type === "clubs" ? d.matches_played : d.matches_count)}</td>` : ""}
                </tr>`;
            })
            .join("") || `<tr><td colspan="4" class="empty-state" style="padding:16px">Aucun département</td></tr>`}
        </tbody>
      </table>
    `;

    document.querySelectorAll("[data-dept-filter]").forEach((row) => {
      row.addEventListener("click", () => {
        const dc = row.getAttribute("data-dept-filter");
        state.department = state.department === dc ? "" : dc;
        if (OVERSEAS_CODES.has(state.department)) {
          state.territory = "outre_mer";
          state.om_target = state.department;
        }
        syncUrl(false);
      });
    });

    // Sidebar interactive items list
    const itemsEl = document.getElementById("map-items-list");
    if (state.entity_type === "venues") {
      const list = (data.venues || []).slice(0, 75);
      itemsEl.innerHTML =
        list
          .map(
            (v, idx) => `
          <div class="map-sidebar-item" data-focus-idx="${idx}">
            <div style="min-width:0">
              <div style="font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(v.name)}</div>
              <div style="font-size:11.5px;color:var(--ink-muted)">${esc(v.city || "")} (${esc(v.department || "")}) · ${fmtPct(v.home_win_pct)} dom.</div>
            </div>
            <div style="display:flex;align-items:center;gap:6px;flex-shrink:0">
              <span class="mono badge">${v.matches_count} M</span>
              <a href="/venues/${v.id}" data-link class="btn btn-sm" style="padding:3px 7px">→</a>
            </div>
          </div>`
          )
          .join("") || `<p class="empty-state" style="padding:16px">Aucune salle trouvée.</p>`;

      itemsEl.querySelectorAll("[data-focus-idx]").forEach((el) => {
        el.addEventListener("click", (ev) => {
          if (ev.target.closest("a[data-link]")) return;
          const v = list[Number(el.getAttribute("data-focus-idx"))];
          if (v) focusMapPoint(mapContainer, v.longitude, v.latitude, 13);
        });
      });
    } else if (state.entity_type === "matches") {
      const list = (data.matches || []).slice(0, 75);
      itemsEl.innerHTML =
        list
          .map(
            (m, idx) => `
          <div class="map-sidebar-item" data-focus-idx="${idx}">
            <div style="min-width:0">
              <div style="font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(m.home_name)} vs ${esc(m.away_name)}</div>
              <div style="font-size:11.5px;color:var(--ink-muted)">${fmtDate(m.date)} · ${esc(m.city || m.venue_name || "")} (${esc(m.department || "")})</div>
            </div>
            <div style="display:flex;align-items:center;gap:6px;flex-shrink:0">
              <span class="mono badge">${m.home_sets ?? "—"}-${m.away_sets ?? "—"}</span>
              <a href="/matches/${m.id}" data-link class="btn btn-sm" style="padding:3px 7px">→</a>
            </div>
          </div>`
          )
          .join("") || `<p class="empty-state" style="padding:16px">Aucun match trouvé.</p>`;

      itemsEl.querySelectorAll("[data-focus-idx]").forEach((el) => {
        el.addEventListener("click", (ev) => {
          if (ev.target.closest("a[data-link]")) return;
          const m = list[Number(el.getAttribute("data-focus-idx"))];
          if (m) focusMapPoint(mapContainer, m.longitude, m.latitude, 12.5);
        });
      });
    } else {
      const list = (data.clubs || []).slice(0, 75);
      itemsEl.innerHTML =
        list
          .map(
            (cl, idx) => `
          <div class="map-sidebar-item" data-focus-idx="${idx}">
            <div style="min-width:0">
              <div style="font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(cl.name)}</div>
              <div style="font-size:11.5px;color:var(--ink-muted)">${esc(cl.city || "")} (${esc(cl.department || "")}) ${colorSwatches(cl.colors)}</div>
            </div>
            <div style="display:flex;align-items:center;gap:6px;flex-shrink:0">
              <span class="mono badge">${cl.teams_count} éq.</span>
              <a href="/clubs/${cl.id}" data-link class="btn btn-sm" style="padding:3px 7px">→</a>
            </div>
          </div>`
          )
          .join("") || `<p class="empty-state" style="padding:16px">Aucun club trouvé.</p>`;

      itemsEl.querySelectorAll("[data-focus-idx]").forEach((el) => {
        el.addEventListener("click", (ev) => {
          if (ev.target.closest("a[data-link]")) return;
          const cl = list[Number(el.getAttribute("data-focus-idx"))];
          if (cl) focusMapPoint(mapContainer, cl.longitude, cl.latitude, 12.5);
        });
      });
    }
  }

  // Entity tab switch
  root.querySelectorAll("[data-map-etype]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const nextType = btn.getAttribute("data-map-etype");
      if (nextType === state.entity_type) return;
      state.entity_type = nextType;
      state.color_mode = nextType === "venues" ? "activity" : "teams";
      syncUrl(false);
    });
  });

  // Territory switch (Métropole vs Outre-Mer)
  root.querySelectorAll("[data-territory]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const nextTerr = btn.getAttribute("data-territory");
      if (nextTerr === state.territory) {
        flyToTerritory(mapContainer, nextTerr === "outre_mer" ? state.om_target || "974" : "metropole");
        return;
      }
      state.territory = nextTerr;
      if (nextTerr === "metropole" && (OVERSEAS_CODES.has(state.department) || state.region === "Outre-Mer")) {
        state.department = "";
        state.region = "";
        state.om_target = "";
      } else if (nextTerr === "outre_mer" && state.department && !OVERSEAS_CODES.has(state.department)) {
        state.department = "";
        state.region = "";
      }
      syncUrl(false);
    });
  });

  document.getElementById("map-clear-geo")?.addEventListener("click", () => {
    state.department = "";
    state.region = "";
    syncUrl(false);
  });

  document.getElementById("map-filters").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const fd = new FormData(ev.currentTarget);
    ["q", "region", "department", "entity_id", "season", "division", "gender", "color_mode", "status", "min_matches"].forEach((k) => {
      if (fd.has(k)) state[k] = String(fd.get(k) || "");
    });
    state.include_venues = fd.get("include_venues") === "on";
    state.tiebreak_only = fd.get("tiebreak_only") === "on";
    state.comeback_only = fd.get("comeback_only") === "on";
    if (OVERSEAS_CODES.has(state.department) || state.region === "Outre-Mer") {
      state.territory = "outre_mer";
      if (OVERSEAS_CODES.has(state.department)) state.om_target = state.department;
    }
    syncUrl(false);
  });

  await loadMap();
  return () => destroyMap(mapContainer);
}

/* ── 4. VOLLEY EN FRANCE (MACRO OBSERVATORY) ──────────────────────────────── */
export async function renderFranceView(root, query) {
  const filters = await getFilterOptions();
  const state = {
    season: query.get("season") || "",
    entity_id: query.get("entity_id") || "",
    gender: query.get("gender") || "",
    category: query.get("category") || "",
  };

  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Volleyball en France" }])}
    <div class="page-header">
      <div>
        <span class="eyebrow">Études Macroscopiques</span>
        <h1 class="page-title">Statistiques générales du volleyball en France</h1>
        <p class="page-subtitle">Évolution par saison, comparaison par genre, catégories d'âge, niveaux de compétition, géographie et mécanique du jeu.</p>
      </div>
    </div>

    <form class="filter-bar" id="fr-filters">
      <div class="filter-field">
        <label>Saison</label>
        <select name="season">${selectOptions(filters.seasons.map((s) => s.code), state.season, "Toutes saisons")}</select>
      </div>
      <div class="filter-field">
        <label>Ligue / Entité</label>
        <select name="entity_id">${selectOptions(
          filters.entities.map((e) => ({ value: e.id, label: e.name })),
          state.entity_id,
          "Toutes ligues"
        )}</select>
      </div>
      <div class="filter-field">
        <label>Genre</label>
        <select name="gender">${selectOptions(filters.genders, state.gender, "Tous genres")}</select>
      </div>
      <div class="filter-field">
        <label>Catégorie</label>
        <select name="category">${selectOptions(filters.categories, state.category, "Toutes catégories")}</select>
      </div>
      <button type="submit" class="btn btn-primary">Actualiser l'étude</button>
    </form>

    <div id="fr-body">${volleyLoaderHtml("Calcul de l'observatoire national…")}</div>
  `;

  document.getElementById("fr-filters").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const fd = new FormData(ev.currentTarget);
    ["season", "entity_id", "gender", "category"].forEach((k) => {
      state[k] = String(fd.get(k) || "");
    });
    const p = new URLSearchParams(Object.entries(state).filter(([, v]) => v));
    navigate(`/france?${p.toString()}`);
  });

  const data = await apiGet("/api/analytics/france", state);
  const ov = data.overview;
  const mech = data.mechanics;

  document.getElementById("fr-body").innerHTML = `
    <div class="kpi-strip">
      <div class="kpi-box"><div class="kpi-label">Clubs / Équipes</div><div class="kpi-val">${fmtNum(ov.clubs_count)} / ${fmtNum(ov.teams_count)}</div><div class="kpi-sub">${fmtNum(ov.unique_players)} joueurs uniques</div></div>
      <div class="kpi-box"><div class="kpi-label">Matchs joués</div><div class="kpi-val">${fmtNum(ov.matches_played)}</div><div class="kpi-sub">Couverture FDME : ${fmtPct(ov.fdme_coverage_pct)}</div></div>
      <div class="kpi-box"><div class="kpi-label">Efficacité Service</div><div class="kpi-val">${fmtPct(ov.break_point_pct)}</div><div class="kpi-sub">FBSO immédiat : ${fmtPct(ov.immediate_sideout_pct)}</div></div>
      <div class="kpi-box"><div class="kpi-label">Avantage Domicile</div><div class="kpi-val">${fmtPct(mech.home_win_pct)}</div><div class="kpi-sub">Tie-breaks (5 sets) : ${fmtPct(ov.tiebreak_pct)}</div></div>
      <div class="kpi-box"><div class="kpi-label">Impact 1er Set</div><div class="kpi-val">${fmtPct(mech.first_set_win_match_pct)}</div><div class="kpi-sub">Vainqueur Set 1 gagne le match</div></div>
      <div class="kpi-box"><div class="kpi-label">Efficacité Temps-Morts</div><div class="kpi-val">${fmtPct(mech.timeout_efficiency_pct)}</div><div class="kpi-sub">Durée moy : ${ov.avg_duration_minutes ?? "—"} min</div></div>
    </div>

    <div class="stack">
      <div class="grid-2">
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Évolution au fil des saisons</h2>
              <p class="card-subtitle">Comparaison BP%, FBSO% et taux de tie-breaks</p>
            </div>
          </div>
          <div id="fr-season-chart"></div>
        </div>
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Distribution des scores &amp; intensité des sets</h2>
              <p class="card-subtitle">Part des 3-0, 3-1, 3-2 et sets serrés / prolongations</p>
            </div>
          </div>
          <div id="fr-scores-donut"></div>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Comparatif par Genre (Masculin · Féminin · Mixte)</h2>
            <p class="card-subtitle">Volume d'équipes, efficacité au service, side-out immédiat et physiologie des matchs</p>
          </div>
        </div>
        <div class="grid-2">
          <div id="fr-gender-chart"></div>
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>Genre</th><th class="num">Éq.</th><th class="num">Matchs</th><th class="num">BP%</th><th class="num">FBSO%</th><th class="num">Dom %</th><th class="num">5 sets %</th><th class="num">Durée</th></tr></thead>
              <tbody>
                ${(data.by_gender || [])
                  .map(
                    (g) => `
                  <tr>
                    <td>${genderBadge(g.label)}</td>
                    <td class="num mono">${fmtNum(g.teams_count)}</td>
                    <td class="num mono">${fmtNum(g.matches_played)}</td>
                    <td class="num mono">${fmtPct(g.break_point_pct)}</td>
                    <td class="num mono">${fmtPct(g.immediate_sideout_pct)}</td>
                    <td class="num mono">${fmtPct(g.home_win_pct)}</td>
                    <td class="num mono">${fmtPct(g.tiebreak_pct)}</td>
                    <td class="num mono">${g.avg_duration_minutes ?? "—"} m</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <div class="grid-2">
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Catégories d'âge — Volume &amp; Profil tactique</h2>
              <p class="card-subtitle">Comparaison Senior vs Jeunes (M21 à M11)</p>
            </div>
          </div>
          <div id="fr-cat-chart"></div>
          <div class="table-wrap" style="margin-top:12px">
            <table class="data-table">
              <thead><tr><th>Catégorie</th><th class="num">Éq.</th><th class="num">Matchs</th><th class="num">BP%</th><th class="num">FBSO%</th><th class="num">Sets serrés</th></tr></thead>
              <tbody>
                ${(data.by_category || [])
                  .map(
                    (cat) => `
                  <tr>
                    <td><strong>${esc(cat.label)}</strong></td>
                    <td class="num mono">${fmtNum(cat.teams_count)}</td>
                    <td class="num mono">${fmtNum(cat.matches_played)}</td>
                    <td class="num mono">${fmtPct(cat.break_point_pct)}</td>
                    <td class="num mono">${fmtPct(cat.immediate_sideout_pct)}</td>
                    <td class="num mono">${fmtPct(cat.close_sets_pct)}</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Pyramide des Divisions &amp; Niveaux</h2>
              <p class="card-subtitle">Comment évoluent service, side-out et coaching selon le niveau</p>
            </div>
          </div>
          <div id="fr-div-chart"></div>
          <div class="table-wrap" style="margin-top:12px">
            <table class="data-table">
              <thead><tr><th>Division</th><th class="num">Éq.</th><th class="num">Matchs</th><th class="num">BP%</th><th class="num">FBSO%</th><th class="num">TM/set</th></tr></thead>
              <tbody>
                ${(data.by_division || [])
                  .map(
                    (d) => `
                  <tr>
                    <td><strong>${esc(d.label)}</strong></td>
                    <td class="num mono">${fmtNum(d.teams_count)}</td>
                    <td class="num mono">${fmtNum(d.matches_played)}</td>
                    <td class="num mono">${fmtPct(d.break_point_pct)}</td>
                    <td class="num mono">${fmtPct(d.immediate_sideout_pct)}</td>
                    <td class="num mono">${d.timeouts_per_set ?? "—"}</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <div class="grid-2">
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Localisation — Clubs par département</h2>
              <p class="card-subtitle">Top départements représentés (cliquer pour ouvrir la carte)</p>
            </div>
            <a href="/map" class="btn btn-sm" data-link>Carte complète →</a>
          </div>
          <div id="fr-dept-chart"></div>
        </div>

        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Mécanique &amp; Rythme du jeu</h2>
              <p class="card-subtitle">Répartition des écarts de sets et calendrier hebdomadaire</p>
            </div>
          </div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:14px">
            <div style="background:var(--surface-alt);border:1px solid var(--border);border-radius:8px;padding:12px">
              <div class="kpi-label">1er serveur gagne le set</div>
              <div class="kpi-val" style="font-size:20px">${fmtPct(mech.first_server_set_win_pct)}</div>
              <div class="kpi-sub">Sur ${fmtNum(mech.first_server_sample)} sets analysés</div>
            </div>
            <div style="background:var(--surface-alt);border:1px solid var(--border);border-radius:8px;padding:12px">
              <div class="kpi-label">Prolongations (&gt;25 pts)</div>
              <div class="kpi-val" style="font-size:20px">${fmtPct(ov.overtime_sets_pct)}</div>
              <div class="kpi-sub">${fmtPct(ov.close_sets_pct)} de sets à ≤ 2 pts</div>
            </div>
          </div>
          <div id="fr-weekday-chart"></div>
        </div>
      </div>
    </div>
  `;

  renderLineChart(
    document.getElementById("fr-season-chart"),
    (data.seasons || []).map((s) => s.label),
    [
      { name: "BP%", color: "#D94E28", values: (data.seasons || []).map((s) => s.break_point_pct) },
      { name: "FBSO%", color: "#15803D", values: (data.seasons || []).map((s) => s.immediate_sideout_pct) },
      { name: "Tie-breaks %", color: "#1E64B7", values: (data.seasons || []).map((s) => s.tiebreak_pct) },
    ],
    { ySuffix: "%" }
  );

  renderDonutChart(document.getElementById("fr-scores-donut"), mech.score_distribution || [], "Matchs");

  renderGroupedBarChart(
    document.getElementById("fr-gender-chart"),
    (data.by_gender || []).map((g) => g.label),
    { name: "BP%", color: "#D94E28", values: (data.by_gender || []).map((g) => g.break_point_pct || 0) },
    { name: "FBSO%", color: "#1E64B7", values: (data.by_gender || []).map((g) => g.immediate_sideout_pct || 0) }
  );

  renderGroupedBarChart(
    document.getElementById("fr-cat-chart"),
    (data.by_category || []).map((c) => c.label),
    { name: "BP%", color: "#D94E28", values: (data.by_category || []).map((c) => c.break_point_pct || 0) },
    { name: "FBSO%", color: "#15803D", values: (data.by_category || []).map((c) => c.immediate_sideout_pct || 0) }
  );

  renderGroupedBarChart(
    document.getElementById("fr-div-chart"),
    (data.by_division || []).map((d) => d.label),
    { name: "BP%", color: "#0E1C36", values: (data.by_division || []).map((d) => d.break_point_pct || 0) },
    { name: "FBSO%", color: "#C98611", values: (data.by_division || []).map((d) => d.immediate_sideout_pct || 0) }
  );

  renderBarChart(
    document.getElementById("fr-dept-chart"),
    (data.by_department || []).map((d) => ({
      code: d.code,
      label: `${d.code} · ${d.name}`,
      value: d.clubs_count,
    })),
    {
      color: "#0E1C36",
      suffix: " clubs",
      maxBars: 14,
      onBarClick: (row) => navigate(`/map?department=${encodeURIComponent(row.code)}`),
    }
  );

  renderBarChart(
    document.getElementById("fr-weekday-chart"),
    (mech.by_weekday || []).map((w) => ({ label: w.label, value: w.count })),
    { color: "#D94E28", suffix: " matchs" }
  );
}

/* ── 5. DATA QUALITY & ANOMALIES LOG ──────────────────────────────────────── */
const CATEGORY_LABELS = {
  SUMMARY_ONLY_FLOW: "Feuille résumé uniquement (sans déroulé)",
  MISSING_FLOW: "Déroulé de service absent / incomplet",
  TIMELINE_INCONSISTENT: "Incohérence chronologique de saisie",
  INVALID_DURATION: "Durée de set ou match incohérente",
  DATE_OUTSIDE_SEASON: "Date factice ou hors saison",
  DATE_FDME_CALENDAR_MISMATCH: "Écart date calendrier / FDME",
  CALENDAR_FDME_SCORE_MISMATCH: "Écart score calendrier / FDME",
  ZERO_SCORE_MARKED_PLAYED: "Score 0-0 marqué joué par erreur",
  LIBERO_IN_FORMATION_OR_SUB: "Libéro présent dans formation / remplacement",
  SCORE_SETS_MISMATCH: "Score global du match vs sets incohérent",
};

const STATUS_BADGES = {
  DETECTED: `<span class="badge badge-amber">Détectée</span>`,
  CORRECTED: `<span class="badge badge-mint">Corrigée auto</span>`,
  EXCLUDED: `<span class="badge badge-blue">Exclue des calculs</span>`,
};

const REPORT_STATUS_LABELS = {
  OPEN: "Ouvert",
  IN_REVIEW: "En cours",
  RESOLVED: "Résolu",
  DISMISSED: "Ignoré",
};

const REPORT_STATUS_BADGES = {
  OPEN: `<span class="badge badge-amber">Ouvert</span>`,
  IN_REVIEW: `<span class="badge badge-blue">En cours</span>`,
  RESOLVED: `<span class="badge badge-mint">Résolu</span>`,
  DISMISSED: `<span class="badge">Ignoré</span>`,
};

export async function renderAnomaliesView(root, query) {
  const activeTab = query.get("tab") === "reports" ? "reports" : "audit";
  const filters = await getFilterOptions();
  const state = {
    q: query.get("q") || "",
    category: query.get("category") || "",
    status: query.get("status") || "",
    severity: query.get("severity") || "",
    season: query.get("season") || "",
    page: Math.max(1, Number(query.get("page") || 1)),
    per_page: 50,
  };
  const reportState = {
    q: query.get("rq") || "",
    category_id: query.get("rcat") || "",
    status: query.get("rstatus") || "",
    page: Math.max(1, Number(query.get("rpage") || 1)),
    per_page: 40,
  };

  const [data, reportsData, catsData] = await Promise.all([
    apiGet("/api/anomalies", state),
    apiGet("/api/error-reports", reportState),
    apiGet("/api/error-reports/categories"),
  ]);

  const sum = data.summary || {};
  const byCat = sum.by_category || [];
  const byStatus = sum.by_status || {};
  const seasonOpts = (sum.seasons_available && sum.seasons_available.length)
    ? sum.seasons_available
    : filters.seasons;

  const catOptions = byCat.map((c) => ({
    value: c.category,
    label: `${CATEGORY_LABELS[c.category] || c.category} (${fmtNum(c.count)})`,
  }));

  const rSum = reportsData.summary || {};
  const rByStatus = rSum.by_status || {};
  const reportCatOptions = (catsData.categories || []).map((c) => ({
    value: String(c.id),
    label: c.reports_count ? `${c.label} (${c.reports_count})` : c.label,
  }));

  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Qualité & Signalements" }])}
    <div class="page-header">
      <div>
        <span class="eyebrow">Audit &amp; Retours Qualité</span>
        <h1 class="page-title">Qualité des données &amp; signalements</h1>
        <p class="page-subtitle">
          Suivi de l'audit automatique FFVB et des erreurs relevées manuellement sur l'ensemble de Spyke.
        </p>
      </div>
      <button type="button" class="btn btn-primary" id="anomalies-new-report-btn">
        ${flagIconSvg(14)}
        <span>Signaler une erreur</span>
      </button>
    </div>

    ${renderEntityTabs(
      [
        { key: "audit", label: "Audit automatique", count: sum.total_all || 0 },
        { key: "reports", label: "Signalements utilisateurs", count: rSum.open_count ?? rSum.total_all ?? 0 },
      ],
      activeTab
    )}

    <div class="tab-panel" data-tab-panel="audit">
      <div class="kpi-strip">
        <div class="kpi-box"><div class="kpi-label">Anomalies tracées</div><div class="kpi-val">${fmtNum(sum.total_all)}</div><div class="kpi-sub">Total journalisé en base</div></div>
        <div class="kpi-box"><div class="kpi-label">Corrigées auto</div><div class="kpi-val" style="color:var(--mint)">${fmtNum(byStatus.CORRECTED || 0)}</div><div class="kpi-sub">Dates, scores &amp; statuts assainis</div></div>
        <div class="kpi-box"><div class="kpi-label">Exclues des stats</div><div class="kpi-val" style="color:var(--blue)">${fmtNum(byStatus.EXCLUDED || 0)}</div><div class="kpi-sub">Aucune fausse stat générée</div></div>
        <div class="kpi-box"><div class="kpi-label">Détectées / Alertes</div><div class="kpi-val" style="color:var(--clay)">${fmtNum(byStatus.DETECTED || 0)}</div><div class="kpi-sub">Anomalies signalées</div></div>
      </div>

      <div class="stack">
        ${
          byCat.length
            ? `<div class="card">
                <div class="card-header"><h2 class="card-title">Répartition par type d'anomalie</h2></div>
                <div id="anomalies-cat-chart"></div>
              </div>`
            : ""
        }

        <form class="filter-bar" id="anomalies-filter-form">
          <div class="filter-field wide">
            <label>Recherche</label>
            <input type="text" name="q" value="${esc(state.q)}" placeholder="Code match, description, champ..." />
          </div>
          <div class="filter-field">
            <label>Catégorie</label>
            <select name="category">${selectOptions(catOptions, state.category, "Toutes")}</select>
          </div>
          <div class="filter-field">
            <label>Statut</label>
            <select name="status">${selectOptions(
              [
                { value: "CORRECTED", label: "Corrigée auto" },
                { value: "EXCLUDED", label: "Exclue des stats" },
                { value: "DETECTED", label: "Détectée" },
              ],
              state.status,
              "Tous"
            )}</select>
          </div>
          <div class="filter-field">
            <label>Sévérité</label>
            <select name="severity">${selectOptions(
              [
                { value: "ERROR", label: "Erreur" },
                { value: "WARNING", label: "Avertissement" },
                { value: "INFO", label: "Info" },
              ],
              state.severity,
              "Toutes"
            )}</select>
          </div>
          <div class="filter-field">
            <label>Saison</label>
            <select name="season">${selectOptions(seasonOpts, state.season, "Toutes")}</select>
          </div>
          <button type="submit" class="btn btn-primary">Filtrer</button>
        </form>

        <div class="card">
          <div class="card-header">
            <h2 class="card-title">Journal des anomalies (${fmtNum(data.total)} résultats)</h2>
          </div>
          <div class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th>Match / Entité</th>
                  <th>Saison</th>
                  <th>Catégorie</th>
                  <th>Statut</th>
                  <th>Champ</th>
                  <th>Avant → Après</th>
                  <th>Description</th>
                </tr>
              </thead>
              <tbody>
                ${
                  (data.items || []).length
                    ? data.items
                        .map(
                          (it) => `
                    <tr>
                      <td class="mono">
                        ${
                          it.entity_type === "match"
                            ? `<a href="/matches/${it.entity_id}" class="link-strong" data-link>${esc(it.match_code || `#${it.entity_id}`)}</a>`
                            : `${esc(it.entity_type)} #${it.entity_id}`
                        }
                      </td>
                      <td class="mono">${esc(it.season_code || "—")}</td>
                      <td><span class="badge">${esc(CATEGORY_LABELS[it.category] || it.category)}</span></td>
                      <td>${STATUS_BADGES[it.status] || esc(it.status)}</td>
                      <td class="mono" style="font-size:12px">${esc(it.field_name || "—")}</td>
                      <td class="mono" style="font-size:12px">
                        ${it.original_value ? `<span style="color:var(--red)">${esc(it.original_value)}</span>` : "—"}
                        ${it.corrected_value ? ` → <strong style="color:var(--mint)">${esc(it.corrected_value)}</strong>` : ""}
                      </td>
                      <td style="font-size:12.5px">${esc(it.description)}</td>
                    </tr>`
                        )
                        .join("")
                    : `<tr><td colspan="7" class="empty-state">Aucune anomalie enregistrée pour ces filtres.</td></tr>`
                }
              </tbody>
            </table>
          </div>
          ${
            data.pages > 1
              ? `<div class="pagination" style="display:flex;gap:8px;justify-content:flex-end;margin-top:14px">
                  ${data.page > 1 ? `<button type="button" class="btn btn-sm" data-anom-page="${data.page - 1}">← Préc.</button>` : ""}
                  <span class="mono" style="align-self:center;font-size:12.5px">Page ${data.page} / ${data.pages}</span>
                  ${data.page < data.pages ? `<button type="button" class="btn btn-sm" data-anom-page="${data.page + 1}">Suiv. →</button>` : ""}
                </div>`
              : ""
          }
        </div>
      </div>
    </div>

    <div class="tab-panel" data-tab-panel="reports">
      <div class="kpi-strip">
        <div class="kpi-box"><div class="kpi-label">Total signalements</div><div class="kpi-val">${fmtNum(rSum.total_all || 0)}</div><div class="kpi-sub">Remontés depuis l'interface</div></div>
        <div class="kpi-box"><div class="kpi-label">Ouverts</div><div class="kpi-val" style="color:var(--clay)">${fmtNum(rByStatus.OPEN || 0)}</div><div class="kpi-sub">À traiter</div></div>
        <div class="kpi-box"><div class="kpi-label">En cours</div><div class="kpi-val" style="color:var(--blue)">${fmtNum(rByStatus.IN_REVIEW || 0)}</div><div class="kpi-sub">Vérification en cours</div></div>
        <div class="kpi-box"><div class="kpi-label">Résolus</div><div class="kpi-val" style="color:var(--mint)">${fmtNum(rByStatus.RESOLVED || 0)}</div><div class="kpi-sub">${fmtNum(rByStatus.DISMISSED || 0)} ignoré(s)</div></div>
      </div>

      <div class="stack">
        <form class="filter-bar" id="reports-filter-form">
          <div class="filter-field wide">
            <label>Recherche</label>
            <input type="text" name="rq" value="${esc(reportState.q)}" placeholder="Message, entité, URL, auteur..." />
          </div>
          <div class="filter-field">
            <label>Catégorie</label>
            <select name="rcat">${selectOptions(reportCatOptions, reportState.category_id, "Toutes")}</select>
          </div>
          <div class="filter-field">
            <label>Statut</label>
            <select name="rstatus">${selectOptions(
              Object.entries(REPORT_STATUS_LABELS).map(([value, label]) => ({ value, label })),
              reportState.status,
              "Tous"
            )}</select>
          </div>
          <button type="submit" class="btn btn-primary">Filtrer</button>
        </form>

        <div class="card">
          <div class="card-header">
            <h2 class="card-title">Signalements utilisateurs (${fmtNum(reportsData.total)} résultat(s))</h2>
          </div>
          <div class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th>Date</th>
                  <th>Cible / Page</th>
                  <th>Catégorie</th>
                  <th>Message &amp; suggestion</th>
                  <th>Statut</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                ${
                  (reportsData.items || []).length
                    ? reportsData.items
                        .map((r) => {
                          const createdStr = r.created_at ? fmtDate(r.created_at.slice(0, 10)) : "—";
                          const linkHref = r.page_url && r.page_url.startsWith("/") && !r.page_url.startsWith("//") ? r.page_url : "/";
                          return `
                          <tr data-report-row="${r.id}">
                            <td class="mono" style="white-space:nowrap;font-size:12px">
                              ${esc(createdStr)}
                              ${r.reporter_name ? `<div style="color:var(--ink-muted);font-size:11px">${esc(r.reporter_name)}</div>` : ""}
                            </td>
                            <td>
                              <a href="${esc(linkHref)}" class="link-strong" data-link>${esc(r.entity_label || r.page_url)}</a>
                              <div class="mono" style="font-size:11px;color:var(--ink-muted)">${esc(r.page_url)}</div>
                            </td>
                            <td>
                              <span class="badge ${r.category_is_predefined ? "" : "badge-clay"}">${esc(r.category_label || "—")}</span>
                            </td>
                            <td style="font-size:12.5px;max-width:360px">
                              <div>${esc(r.message)}</div>
                              ${r.expected_value ? `<div style="margin-top:4px;font-size:11.5px;color:var(--ink-muted)"><strong>Attendu :</strong> ${esc(r.expected_value)}</div>` : ""}
                            </td>
                            <td>
                              <select class="report-status-select" data-report-status-id="${r.id}" aria-label="Changer le statut">
                                ${Object.entries(REPORT_STATUS_LABELS)
                                  .map(
                                    ([val, lbl]) =>
                                      `<option value="${val}" ${r.status === val ? "selected" : ""}>${esc(lbl)}</option>`
                                  )
                                  .join("")}
                              </select>
                            </td>
                            <td style="text-align:right;white-space:nowrap">
                              <button type="button" class="btn btn-sm" data-delete-report="${r.id}" title="Supprimer ce signalement">✕</button>
                            </td>
                          </tr>`;
                        })
                        .join("")
                    : `<tr><td colspan="6" class="empty-state">Aucun signalement enregistré pour le moment.</td></tr>`
                }
              </tbody>
            </table>
          </div>
          ${
            reportsData.pages > 1
              ? `<div class="pagination" style="display:flex;gap:8px;justify-content:flex-end;margin-top:14px">
                  ${reportsData.page > 1 ? `<button type="button" class="btn btn-sm" data-rep-page="${reportsData.page - 1}">← Préc.</button>` : ""}
                  <span class="mono" style="align-self:center;font-size:12.5px">Page ${reportsData.page} / ${reportsData.pages}</span>
                  ${reportsData.page < reportsData.pages ? `<button type="button" class="btn btn-sm" data-rep-page="${reportsData.page + 1}">Suiv. →</button>` : ""}
                </div>`
              : ""
          }
        </div>
      </div>
    </div>
  `;

  if (byCat.length) {
    renderBarChart(
      document.getElementById("anomalies-cat-chart"),
      byCat.map((c) => ({
        label: CATEGORY_LABELS[c.category] || c.category,
        value: c.count,
      })),
      { color: "#C98611", suffix: " cas" }
    );
  }

  bindEntityTabs(root, activeTab, (tabKey) => {
    const p = new URLSearchParams(window.location.search);
    if (tabKey === "reports") p.set("tab", "reports");
    else p.delete("tab");
    const nextUrl = `/anomalies${p.toString() ? `?${p.toString()}` : ""}`;
    if (window.location.pathname + window.location.search !== nextUrl) {
      window.history.replaceState({}, "", nextUrl);
    }
  });

  document.getElementById("anomalies-new-report-btn")?.addEventListener("click", () => {
    openErrorReportModal();
  });

  document.getElementById("anomalies-filter-form")?.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const fd = new FormData(ev.currentTarget);
    const p = new URLSearchParams();
    for (const [k, v] of fd.entries()) {
      if (String(v).trim()) p.set(k, String(v).trim());
    }
    navigate(`/anomalies${p.toString() ? `?${p.toString()}` : ""}`);
  });

  document.getElementById("reports-filter-form")?.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const fd = new FormData(ev.currentTarget);
    const p = new URLSearchParams();
    p.set("tab", "reports");
    for (const [k, v] of fd.entries()) {
      if (String(v).trim()) p.set(k, String(v).trim());
    }
    navigate(`/anomalies?${p.toString()}`);
  });

  root.querySelectorAll("[data-anom-page]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = new URLSearchParams(window.location.search);
      p.set("page", btn.getAttribute("data-anom-page"));
      navigate(`/anomalies?${p.toString()}`);
    });
  });

  root.querySelectorAll("[data-rep-page]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = new URLSearchParams(window.location.search);
      p.set("tab", "reports");
      p.set("rpage", btn.getAttribute("data-rep-page"));
      navigate(`/anomalies?${p.toString()}`);
    });
  });

  root.querySelectorAll("[data-report-status-id]").forEach((sel) => {
    sel.addEventListener("change", async () => {
      const rid = Number(sel.getAttribute("data-report-status-id"));
      const nextStatus = sel.value;
      try {
        await apiPatch(`/api/error-reports/${rid}`, { status: nextStatus });
        showToast("Statut du signalement mis à jour.", "success");
      } catch (err) {
        showToast(err.message || "Impossible de mettre à jour le statut.", "error");
      }
    });
  });

  root.querySelectorAll("[data-delete-report]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const rid = Number(btn.getAttribute("data-delete-report"));
      try {
        await apiDelete(`/api/error-reports/${rid}`);
        showToast("Signalement supprimé.", "info");
        navigate(`/anomalies?tab=reports`);
      } catch (err) {
        showToast(err.message || "Suppression impossible.", "error");
      }
    });
  });

  const onReported = () => {
    if (window.location.pathname === "/anomalies") {
      navigate("/anomalies?tab=reports");
    }
  };
  window.addEventListener("spyke:error-reported", onReported);
  return () => window.removeEventListener("spyke:error-reported", onReported);
}

/* ── 6. DATABASE LAYERS MANAGEMENT & NEWS CRITERIA REGISTRY ─────────────────── */
export async function renderDatabaseView(root) {
  const [layersPayload, criteriaPayload] = await Promise.all([
    apiGet("/api/db/layers"),
    apiGet("/api/news/criteria"),
  ]);
  const layers = layersPayload.layers || [];
  const byKey = layersPayload.by_key || {};
  const dataLayer = byKey.data || {};
  const statsLayer = byKey.global_stats || {};
  const rolesLayer = byKey.player_roles || {};

  const statusCls = (st) =>
    st === "READY" ? "badge-mint" : st === "PARTIAL" || st === "STALE" || st === "PENDING" ? "badge-amber" : "badge-red";

  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Couches & Base" }])}
    <div class="page-header">
      <div>
        <span class="eyebrow">Administration Analytique</span>
        <h1 class="page-title">Couches de la base de données</h1>
        <p class="page-subtitle">État des données, précalcul des statistiques globales, géocodage, logos, actualités et estimation des rôles joueurs.</p>
      </div>
    </div>

    <div class="layer-grid">
      ${layers
        .map(
          (l) => `
        <div class="layer-card">
          <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px">
            <strong style="font-size:15px;color:var(--navy)">${esc(l.label)}</strong>
            <span class="badge ${statusCls(l.status)}">${esc(l.status)}</span>
          </div>
          <div class="mono" style="font-size:18px;font-weight:700;color:var(--clay)">${esc(l.primary_metric || "—")}</div>
          <div style="display:flex;align-items:center;gap:8px">
            <div class="layer-bar-track"><div class="layer-bar-fill" style="width:${Math.min(100, Math.round(l.coverage_pct || 0))}%"></div></div>
            <span class="mono" style="font-size:12px">${fmtPct(l.coverage_pct)}</span>
          </div>
          <div style="font-size:12px;color:var(--ink-soft)">
            ${l.stale_reason ? `<div style="color:var(--clay)">↻ ${esc(l.stale_reason)}</div>` : ""}
            <div>Dernier calcul : <span class="mono">${l.last_run_at ? esc(l.last_run_at.slice(0, 19).replace("T", " ")) : "—"}</span></div>
            <div>Commande : <code>${esc(l.recommended_action || "—")}</code></div>
          </div>
        </div>`
        )
        .join("")}
    </div>

    <div class="stack" style="margin-top:20px">
      ${
        (dataLayer.seasons_breakdown || []).length
          ? `<div class="card">
              <div class="card-header">
                <div>
                  <h2 class="card-title">Couverture des données par saison</h2>
                  <p class="card-subtitle">${fmtNum(dataLayer.metrics?.matches_total)} matchs totaux · ${fmtNum(dataLayer.metrics?.matches_played)} joués · ${fmtNum(dataLayer.metrics?.played_with_fdme)} avec FDME</p>
                </div>
              </div>
              <div class="table-wrap">
                <table class="data-table">
                  <thead><tr><th>Saison</th><th class="num">Matchs</th><th class="num">Joués</th><th class="num">% Joués</th><th class="num">FDME</th><th class="num">% FDME</th><th>Plage dates</th></tr></thead>
                  <tbody>
                    ${dataLayer.seasons_breakdown
                      .map(
                        (s) => `
                      <tr>
                        <td class="mono"><strong>${esc(s.season)}</strong></td>
                        <td class="num mono">${fmtNum(s.matches_total)}</td>
                        <td class="num mono">${fmtNum(s.matches_played)}</td>
                        <td class="num mono">${fmtPct(s.played_pct)}</td>
                        <td class="num mono">${fmtNum(s.played_with_fdme)}</td>
                        <td class="num mono">${fmtPct(s.fdme_pct)}</td>
                        <td class="mono" style="font-size:12px">${s.min_date ? fmtDate(s.min_date) : "—"} → ${s.max_date ? fmtDate(s.max_date) : "—"}</td>
                      </tr>`
                      )
                      .join("")}
                  </tbody>
                </table>
              </div>
            </div>`
          : ""
      }

      <div class="grid-2">
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Snapshots UI précalculés</h2>
              <p class="card-subtitle">Version stats ${esc(statsLayer.metrics?.statistics_version || "—")} · ${fmtNum(statsLayer.metrics?.precomputed_snapshots_valid)}/${fmtNum(statsLayer.metrics?.precomputed_snapshots_expected)} actifs</p>
            </div>
          </div>
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>Clé</th><th>Catégorie</th><th class="num">Calcul (ms)</th><th>État</th></tr></thead>
              <tbody>
                ${
                  (statsLayer.snapshots || []).length
                    ? statsLayer.snapshots
                        .map(
                          (sn) => `
                        <tr>
                          <td class="mono">${esc(sn.cache_key)}</td>
                          <td><span class="badge">${esc(sn.category)}</span></td>
                          <td class="num mono">${Number(sn.duration_ms || 0).toFixed(1)}</td>
                          <td><span class="badge ${sn.fresh ? "badge-mint" : "badge-amber"}">${sn.fresh ? "Frais" : "Obsolète"}</span></td>
                        </tr>`
                        )
                        .join("")
                    : `<tr><td colspan="4" class="empty-state">Aucun snapshot précalculé (<code>spyke db precompute</code>).</td></tr>`
                }
              </tbody>
            </table>
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Répartition des rôles joueurs</h2>
              <p class="card-subtitle">${fmtNum(rolesLayer.metrics?.players_resolved)} joueurs identifiés sur ${fmtNum(rolesLayer.metrics?.players_with_matches)} (${fmtNum(rolesLayer.metrics?.match_roles_rows)} feuilles)</p>
            </div>
          </div>
          <div style="display:flex;flex-direction:column;gap:8px">
            ${
              Object.entries(rolesLayer.metrics?.by_role || {}).length
                ? Object.entries(rolesLayer.metrics.by_role)
                    .sort((a, b) => Number(b[1]) - Number(a[1]))
                    .map(
                      ([rKey, cnt]) => `
                    <div class="layer-prob-row">
                      <span style="min-width:170px">${roleBadgeHtml(rKey, null, null, { short: false })}</span>
                      <div class="layer-bar-track"><div class="layer-bar-fill" style="width:${rolesLayer.metrics?.players_estimated ? Math.min(100, Math.round((Number(cnt) / rolesLayer.metrics.players_estimated) * 100)) : 0}%"></div></div>
                      <span class="mono" style="width:72px;text-align:right;font-size:12.5px">${fmtNum(cnt)}</span>
                    </div>`
                    )
                    .join("")
                : `<p class="empty-state">Aucune estimation de rôle en base (<code>spyke db roles</code>).</p>`
            }
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Registre des critères d'actualités (${criteriaPayload.count || 0})</h2>
            <p class="card-subtitle">Règles extensibles avec contrôle de diversité (plafonds par critère, catégorie, club, équipe et joueur)</p>
          </div>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Code</th><th>Catégorie</th><th>Portée</th><th>Critère</th><th>Description</th><th class="num">Priorité</th></tr></thead>
            <tbody>
              ${(criteriaPayload.criteria || [])
                .map(
                  (c) => `
                <tr>
                  <td class="mono" style="font-size:12px"><strong>${esc(c.code)}</strong></td>
                  <td><span class="badge badge-clay">${esc(c.category)}</span></td>
                  <td><span class="badge">${esc(c.entity_scope)}</span></td>
                  <td style="font-weight:600">${esc(c.label)}</td>
                  <td style="font-size:12.5px;color:var(--ink-soft)">${esc(c.description)}</td>
                  <td class="num mono">${Number(c.base_priority).toFixed(2)}</td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  `;
}
