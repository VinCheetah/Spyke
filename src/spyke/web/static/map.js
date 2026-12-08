// Interactive WebGL Map Engine (MapLibre GL JS + French GeoJSON Boundaries + SVG Fallback)
import { esc, fmtDate, fmtNum, fmtPct, navigate } from "/static/api.js";
import { hideTooltip, showTooltip } from "/static/charts.js";

const _mapControllers = new WeakMap();
let _baseStyleCache = null;
const _geoCache = {};

export const TERRITORY_PRESETS = {
  metropole: {
    key: "metropole",
    label: "France métropolitaine",
    bounds: [[-5.3, 41.2], [9.7, 51.2]],
    center: [2.35, 46.6],
    zoom: 5.4,
  },
  "971": { key: "971", label: "Guadeloupe", center: [-61.55, 16.25], zoom: 9.3 },
  "972": { key: "972", label: "Martinique", center: [-61.02, 14.64], zoom: 9.8 },
  "973": { key: "973", label: "Guyane", center: [-53.15, 4.1], zoom: 6.7 },
  "974": { key: "974", label: "La Réunion", center: [55.53, -21.12], zoom: 9.4 },
  "976": { key: "976", label: "Mayotte", center: [45.16, -12.82], zoom: 10.3 },
  "978": { key: "978", label: "Saint-Martin", center: [-63.05, 18.07], zoom: 11.4 },
  "977": { key: "977", label: "Saint-Barthélemy", center: [-62.83, 17.9], zoom: 11.8 },
  "975": { key: "975", label: "Saint-Pierre-et-Miquelon", center: [-56.25, 46.88], zoom: 10.0 },
  "986": { key: "986", label: "Wallis-et-Futuna", center: [-176.18, -13.28], zoom: 10.2 },
  "987": { key: "987", label: "Polynésie française", center: [-149.45, -17.65], zoom: 8.4 },
  "988": { key: "988", label: "Nouvelle-Calédonie", center: [165.6, -21.3], zoom: 6.8 },
};

export const BASE_MAP_VIEWS = [
  { id: "satellite", label: "Satellite", title: "Vue satellite hybride avec noms français" },
  { id: "ign_ortho", label: "Sat. IGN", title: "Orthophoto IGN 20cm (France & DOM)" },
  { id: "plan_fr", label: "Plan FR", title: "Carte vectorielle en français" },
  { id: "osm_fr", label: "OSM FR", title: "OpenStreetMap France" },
];

export function destroyMap(container) {
  const ctrl = _mapControllers.get(container);
  if (ctrl) {
    ctrl.destroy();
    _mapControllers.delete(container);
  }
}

export function flyToTerritory(container, presetKey) {
  const ctrl = _mapControllers.get(container);
  if (!ctrl) return;
  ctrl.flyToTerritory(presetKey);
}

export function focusMapPoint(container, lng, lat, zoom = 12, popupHtml = null) {
  const ctrl = _mapControllers.get(container);
  if (!ctrl) return;
  ctrl.focusPoint(lng, lat, zoom, popupHtml);
}

async function fetchJsonCached(url) {
  if (!_geoCache[url]) {
    _geoCache[url] = fetch(url).then((r) => {
      if (!r.ok) throw new Error(`GeoJSON ${url}: ${r.status}`);
      return r.json();
    });
  }
  return _geoCache[url];
}

async function getBaseStyle() {
  if (!_baseStyleCache) {
    const res = await fetch("/static/geo/style-spyke.json");
    if (!res.ok) throw new Error("Impossible de charger le style cartographique");
    _baseStyleCache = await res.json();
  }
  return structuredClone(_baseStyleCache);
}

/* ── Color & Geometry Builders ────────────────────────────────────────────── */

function clubColorHex(c, colorMode) {
  if (colorMode === "club_color" && c.colors?.length) {
    const hex = c.colors[0].hex;
    return hex === "#F8FAFC" && c.colors[1] ? c.colors[1].hex : hex;
  }
  if (colorMode === "win_pct") {
    const wp = Number(c.win_pct);
    if (c.win_pct === null || c.win_pct === undefined || Number.isNaN(wp)) return "#64748B";
    if (wp >= 65) return "#10B981";
    if (wp >= 50) return "#38BDF8";
    if (wp >= 35) return "#F59E0B";
    return "#EF4444";
  }
  const t = Number(c.teams_count || 0);
  if (t >= 10) return "#EA580C";
  if (t >= 5) return "#F59E0B";
  if (t >= 2) return "#0EA5E9";
  return "#64748B";
}

function venueColorHex(v, colorMode) {
  if (colorMode === "home_win") {
    const wp = Number(v.home_win_pct);
    if (v.home_win_pct === null || v.home_win_pct === undefined || Number.isNaN(wp)) return "#64748B";
    if (wp >= 65) return "#10B981";
    if (wp >= 50) return "#38BDF8";
    if (wp >= 35) return "#F59E0B";
    return "#EF4444";
  }
  const mc = Number(v.matches_count || 0);
  if (mc >= 100) return "#EA580C";
  if (mc >= 40) return "#F59E0B";
  if (mc >= 10) return "#10B981";
  return "#38BDF8";
}

const MATCH_KIND_COLORS = {
  comeback: "#EA580C",
  tiebreak: "#F59E0B",
  home_win: "#10B981",
  away_win: "#38BDF8",
  scheduled: "#A855F7",
  other: "#EF4444",
};

const MATCH_KIND_LABELS = {
  comeback: "Comeback / Remontada",
  tiebreak: "Tie-break (5 sets)",
  home_win: "Victoire Domicile",
  away_win: "Victoire Extérieur",
  scheduled: "Match à venir",
  other: "Forfait / Reporté / Autre",
};

function swatchesHtml(colors) {
  if (!colors?.length) return "";
  return colors
    .map(
      (col) =>
        `<span style="display:inline-block;width:9px;height:9px;border-radius:50%;background:${esc(col.hex)};border:1px solid rgba(14,28,54,0.28);vertical-align:middle"></span>`
    )
    .join(" ");
}

function buildClubPopup(c) {
  const precNote = c.precision === "exact" ? "Position exacte" : "Centroïde ville/dép.";
  const venueLink = c.primary_venue_id
    ? `<a href="/venues/${c.primary_venue_id}" data-link class="map-pop-sublink">🏟️ ${esc(c.primary_venue_name || "Salle principale")}</a>`
    : "";
  const leagueLink = c.league_id
    ? `<a href="/entities/${c.league_id}" data-link class="map-pop-sublink">🏛️ ${esc(c.league || "Ligue")}</a>`
    : c.league
      ? `<span class="map-pop-muted">🏛️ ${esc(c.league)}</span>`
      : "";

  return `
    <div class="map-pop-card">
      <div class="map-pop-kicker">${esc(c.department || "")}${c.department_name ? ` · ${esc(c.department_name)}` : ""} · ${esc(c.city || "")}</div>
      <div class="map-pop-title">${esc(c.name)} ${swatchesHtml(c.colors)}</div>
      <div class="map-pop-stats">
        <div><strong>${fmtNum(c.teams_count || 0)}</strong><span>équipes</span></div>
        <div><strong>${fmtNum(c.matches_played || 0)}</strong><span>matchs</span></div>
        <div><strong>${fmtPct(c.win_pct)}</strong><span>victoires</span></div>
      </div>
      ${c.divisions?.length ? `<div class="map-pop-tags">${c.divisions.slice(0, 4).map((d) => `<span class="badge">${esc(d)}</span>`).join("")}</div>` : ""}
      ${leagueLink || venueLink ? `<div class="map-pop-links-col">${leagueLink}${venueLink}</div>` : ""}
      <div class="map-pop-foot">
        <span>${precNote}</span>
        <div style="display:flex;gap:10px">
          <a href="/matches?club_id=${c.id}" data-link class="map-pop-cta-alt">Matchs</a>
          <a href="/clubs/${c.id}" data-link class="map-pop-cta">Fiche club →</a>
        </div>
      </div>
    </div>
  `;
}

function buildVenuePopup(v) {
  const precNote = v.precision === "exact" ? "Adresse exacte" : "Centroïde ville/dép.";
  const clubsHtml = (v.resident_clubs || [])
    .slice(0, 3)
    .map(
      (cl) =>
        `<a href="/clubs/${cl.id}" data-link class="map-pop-sublink">🏐 ${esc(cl.name)} ${swatchesHtml(cl.colors)}</a>`
    )
    .join("");
  const metaParts = [v.surface, v.capacity ? `${v.capacity} places` : null].filter(Boolean).join(" · ");

  return `
    <div class="map-pop-card">
      <div class="map-pop-kicker" style="color:#D97706">GYMNASE / SALLE · ${esc(v.department || "")} ${esc(v.city || "")}</div>
      <div class="map-pop-title">${esc(v.name)}</div>
      <div class="map-pop-stats">
        <div><strong>${fmtNum(v.matches_count || 0)}</strong><span>matchs</span></div>
        <div><strong>${fmtPct(v.home_win_pct)}</strong><span>vict. dom.</span></div>
        <div><strong>${v.avg_duration_minutes ? `${v.avg_duration_minutes}m` : "—"}</strong><span>durée moy.</span></div>
      </div>
      ${metaParts ? `<div class="map-pop-muted" style="margin-bottom:6px">${esc(metaParts)}</div>` : ""}
      ${clubsHtml ? `<div class="map-pop-links-col">${clubsHtml}</div>` : ""}
      <div class="map-pop-foot">
        <span>${precNote}</span>
        <a href="/venues/${v.id}" data-link class="map-pop-cta">Voir la salle →</a>
      </div>
    </div>
  `;
}

function buildMatchPopup(m) {
  const kindColor = MATCH_KIND_COLORS[m.match_kind] || "#64748B";
  const kindLabel = MATCH_KIND_LABELS[m.match_kind] || m.status;
  const scoreLine =
    m.home_sets !== null && m.home_sets !== undefined
      ? `<span class="map-pop-score">${m.home_sets} – ${m.away_sets}</span>`
      : `<span class="badge">${esc(m.status)}</span>`;
  const setsLine = m.set_scores?.length
    ? `<div class="map-pop-tags">${m.set_scores.map((s) => `<span class="set-chip">${esc(s)}</span>`).join("")}</div>`
    : "";

  return `
    <div class="map-pop-card">
      <div class="map-pop-kicker" style="color:${kindColor}">${esc(kindLabel)} · ${esc(m.division || "")} · ${fmtDate(m.date)}</div>
      <div class="map-pop-match-row">
        <div class="map-pop-teams">
          <div>${swatchesHtml(m.home_colors)} <a href="/teams/${m.home_team_id}" data-link class="link-strong">${esc(m.home_name)}</a></div>
          <div>${swatchesHtml(m.away_colors)} <a href="/teams/${m.away_team_id}" data-link class="link-strong">${esc(m.away_name)}</a></div>
        </div>
        ${scoreLine}
      </div>
      ${setsLine}
      <div class="map-pop-links-col">
        ${m.pool_id ? `<a href="/pools/${m.pool_id}" data-link class="map-pop-sublink">🏆 Poule ${esc(m.pool_code || "")} (${esc(m.season || "")})</a>` : ""}
        ${m.venue_id ? `<a href="/venues/${m.venue_id}" data-link class="map-pop-sublink">🏟️ ${esc(m.venue_name || "Salle")} · ${esc(m.city || "")}</a>` : m.city ? `<span class="map-pop-muted">📍 ${esc(m.city)}</span>` : ""}
        ${m.travel_km ? `<span class="map-pop-muted">🚗 Déplacement visiteur : ~${fmtNum(m.travel_km)} km</span>` : ""}
      </div>
      <div class="map-pop-foot">
        <span class="mono">${esc(m.code || "")}</span>
        <a href="/matches/${m.id}" data-link class="map-pop-cta">Analyser le match →</a>
      </div>
    </div>
  `;
}

function buildFeatures({ entityType, clubs, venues, matches, mixedPoints, colorMode }) {
  const features = [];

  if (entityType === "mixed" && mixedPoints?.length) {
    const groups = new Map();
    mixedPoints.forEach((pt) => {
      if (pt.latitude === null || pt.latitude === undefined || pt.longitude === null || pt.longitude === undefined) return;
      const key = `${Number(pt.latitude).toFixed(4)},${Number(pt.longitude).toFixed(4)}`;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(pt);
    });
    let fIdx = 1;
    groups.forEach((pts) => {
      if (pts.length === 1) {
        const pt = pts[0];
        features.push({
          type: "Feature",
          id: fIdx++,
          properties: {
            kind: pt.kind || "club",
            color: pt.color || "#D94E28",
            strokeColor: pt.strokeColor || "#FFFFFF",
            radius: pt.radius || 8,
            stackCount: 1,
            title: pt.title || "",
            subtitle: pt.subtitle || "",
            popupHtml: pt.popupHtml || "",
          },
          geometry: { type: "Point", coordinates: [Number(pt.longitude), Number(pt.latitude)] },
        });
      } else {
        const first = pts[0];
        const wins = pts.filter((p) => p.won === true).length;
        const losses = pts.filter((p) => p.won === false).length;
        const col = wins > losses ? "#137A3D" : losses > wins ? "#C81E1E" : (first.color || "#1E5EB8");
        const placeName = first.venue_name || first.city || first.title || "Lieu";
        const listHtml = pts
          .map((p) => p.itemHtml || `<div style="padding:5px 0;border-bottom:1px solid var(--border)"><strong>${esc(p.title)}</strong><div class="map-pop-muted">${esc(p.subtitle || "")}</div></div>`)
          .join("");
        const groupPopup = `
          <div class="map-pop-card">
            <div class="map-pop-kicker">${pts.length} matchs · ${wins}V – ${losses}D</div>
            <div class="map-pop-title">${esc(placeName)}</div>
            <div style="max-height:210px;overflow-y:auto;padding-right:4px;margin-top:6px">${listHtml}</div>
          </div>
        `;
        features.push({
          type: "Feature",
          id: fIdx++,
          properties: {
            kind: "stack",
            color: col,
            strokeColor: "#FFFFFF",
            radius: Math.min(18, 9 + Math.sqrt(pts.length) * 2.2),
            stackCount: pts.length,
            title: `${placeName} (${pts.length} matchs)`,
            subtitle: `${wins}V – ${losses}D · Cliquer pour la liste`,
            popupHtml: groupPopup,
          },
          geometry: { type: "Point", coordinates: [Number(first.longitude), Number(first.latitude)] },
        });
      }
    });
    return features;
  }

  if (entityType === "clubs" || entityType === "mixed") {
    clubs.forEach((c) => {
      if (c.latitude === null || c.latitude === undefined || c.longitude === null || c.longitude === undefined) return;
      const radius = Math.min(16, Math.max(6, 5.5 + Math.sqrt(Number(c.teams_count || 1)) * 2.0));
      features.push({
        type: "Feature",
        properties: {
          kind: "club",
          entityId: c.id,
          color: clubColorHex(c, colorMode),
          strokeColor: "#FFFFFF",
          radius,
          title: c.name,
          subtitle: `${c.city || ""} (${c.department || ""}) · ${c.teams_count || 0} éq. · ${fmtPct(c.win_pct)} V`,
          popupHtml: buildClubPopup(c),
        },
        geometry: { type: "Point", coordinates: [Number(c.longitude), Number(c.latitude)] },
      });
    });
  }

  if (entityType === "venues" || entityType === "mixed" || (entityType === "clubs" && venues?.length)) {
    venues.forEach((v) => {
      if (v.latitude === null || v.latitude === undefined || v.longitude === null || v.longitude === undefined) return;
      const radius = entityType === "clubs"
        ? 5.2
        : Math.min(15, Math.max(5.5, 5 + Math.sqrt(Number(v.matches_count || 1)) * 0.85));
      features.push({
        type: "Feature",
        properties: {
          kind: "venue",
          entityId: v.id,
          color: entityType === "clubs" ? "#F59E0B" : venueColorHex(v, colorMode),
          strokeColor: "#0E1C36",
          radius,
          title: v.name,
          subtitle: `Salle · ${v.city || ""} (${v.department || ""}) · ${v.matches_count || 0} M`,
          popupHtml: buildVenuePopup(v),
        },
        geometry: { type: "Point", coordinates: [Number(v.longitude), Number(v.latitude)] },
      });
    });
  }

  if (entityType === "matches") {
    matches.forEach((m) => {
      if (m.latitude === null || m.latitude === undefined || m.longitude === null || m.longitude === undefined) return;
      const color = MATCH_KIND_COLORS[m.match_kind] || "#64748B";
      const radius = m.match_kind === "comeback" || m.match_kind === "tiebreak" ? 8.5 : 7.0;
      const scoreTxt = m.home_sets !== null && m.home_sets !== undefined ? `${m.home_sets}-${m.away_sets}` : m.status;
      features.push({
        type: "Feature",
        properties: {
          kind: "match",
          entityId: m.id,
          color,
          strokeColor: "#FFFFFF",
          radius,
          title: `${m.home_name} vs ${m.away_name} (${scoreTxt})`,
          subtitle: `${fmtDate(m.date)} · ${m.city || m.venue_name || ""}`,
          popupHtml: buildMatchPopup(m),
        },
        geometry: { type: "Point", coordinates: [Number(m.longitude), Number(m.latitude)] },
      });
    });
  }

  return features;
}

function buildLegendHtml(entityType, colorMode, hasVenuesOverlay) {
  if (entityType === "matches") {
    return Object.entries(MATCH_KIND_COLORS)
      .map(([k, col]) => `<span class="map-leg-item"><i style="background:${col}"></i>${esc(MATCH_KIND_LABELS[k])}</span>`)
      .join("");
  }
  if (entityType === "venues") {
    if (colorMode === "home_win") {
      return `
        <span class="map-leg-item"><i style="background:#10B981"></i>≥ 65% dom.</span>
        <span class="map-leg-item"><i style="background:#38BDF8"></i>50–64%</span>
        <span class="map-leg-item"><i style="background:#F59E0B"></i>35–49%</span>
        <span class="map-leg-item"><i style="background:#EF4444"></i>&lt; 35%</span>
      `;
    }
    return `
      <span class="map-leg-item"><i style="background:#EA580C"></i>100+ matchs</span>
      <span class="map-leg-item"><i style="background:#F59E0B"></i>40–99 M</span>
      <span class="map-leg-item"><i style="background:#10B981"></i>10–39 M</span>
      <span class="map-leg-item"><i style="background:#38BDF8"></i>&lt; 10 M</span>
    `;
  }
  if (entityType === "clubs") {
    let base = "";
    if (colorMode === "win_pct") {
      base = `
        <span class="map-leg-item"><i style="background:#10B981"></i>≥ 65% V</span>
        <span class="map-leg-item"><i style="background:#38BDF8"></i>50–64%</span>
        <span class="map-leg-item"><i style="background:#F59E0B"></i>35–49%</span>
        <span class="map-leg-item"><i style="background:#EF4444"></i>&lt; 35%</span>
      `;
    } else if (colorMode === "club_color") {
      base = `<span class="map-leg-item"><i style="background:linear-gradient(135deg,#1D4ED8,#D94E28)"></i>Couleur officielle du club</span>`;
    } else {
      base = `
        <span class="map-leg-item"><i style="background:#EA580C"></i>10+ éq.</span>
        <span class="map-leg-item"><i style="background:#F59E0B"></i>5–9 éq.</span>
        <span class="map-leg-item"><i style="background:#0EA5E9"></i>2–4 éq.</span>
        <span class="map-leg-item"><i style="background:#64748B"></i>1 éq.</span>
      `;
    }
    if (hasVenuesOverlay) {
      base += `<span class="map-leg-item"><i style="background:#F59E0B;border-color:#0E1C36"></i>Gymnase</span>`;
    }
    return base;
  }
  return "";
}

/* ── Main Map Renderer ────────────────────────────────────────────────────── */

function hasWebGL() {
  try {
    const canvas = document.createElement("canvas");
    return Boolean(
      window.WebGLRenderingContext &&
        (canvas.getContext("webgl2") || canvas.getContext("webgl") || canvas.getContext("experimental-webgl"))
    );
  } catch {
    return false;
  }
}

export function renderGeoMap(
  container,
  {
    entityType = "clubs", // "clubs" | "venues" | "matches" | "mixed"
    clubs = [],
    venues = [],
    matches = [],
    mixedPoints = [],
    routes = [], // [{ from: [lng, lat], to: [lng, lat], color, dashed }]
    mode = "auto", // "auto" | "maplibre" | "svg"
    baseStyle = "satellite", // "satellite" | "ign_ortho" | "plan_fr" | "osm_fr"
    colorMode = "teams",
    boundaryMode = "auto", // "auto" | "regions" | "departments" | "none"
    enableClustering = null,
    showControls = true,
    compact = false,
    height = 600,
    center = [46.6, 2.3], // [lat, lng] for compatibility
    zoom = 5.4,
    initialTerritory = null,
    autoFit = true,
    legendItems = null,
    onRegionClick = null,
    onDepartmentClick = null,
    onBaseStyleChange = null,
  } = {}
) {
  if (!container) return;
  destroyMap(container);

  const canWebGL = mode !== "svg" && typeof window.maplibregl !== "undefined" && hasWebGL();

  if (canWebGL) {
    renderMapLibreMap(container, {
      entityType,
      clubs,
      venues,
      matches,
      mixedPoints,
      routes,
      baseStyle,
      colorMode,
      boundaryMode,
      enableClustering,
      showControls,
      compact,
      height,
      center,
      zoom,
      initialTerritory,
      autoFit,
      legendItems,
      onRegionClick,
      onDepartmentClick,
      onBaseStyleChange,
    });
  } else {
    renderSvgFranceMap(container, { clubs, venues, matches, height });
  }
}

function renderMapLibreMap(container, opts) {
  const {
    entityType,
    clubs,
    venues,
    matches,
    mixedPoints,
    routes,
    colorMode,
    showControls,
    compact,
    height,
    center,
    zoom,
    initialTerritory,
    autoFit,
    legendItems,
    onRegionClick,
    onDepartmentClick,
    onBaseStyleChange,
  } = opts;

  let currentBase = opts.baseStyle || "satellite";
  let currentBoundary = opts.boundaryMode || "auto";
  const features = buildFeatures({ entityType, clubs, venues, matches, mixedPoints, colorMode });
  let useClusters =
    opts.enableClustering !== null
      ? Boolean(opts.enableClustering)
      : entityType !== "mixed" && features.length > 45;

  container.innerHTML = `
    <div class="spyke-map-root" style="height:${height}px">
      <div class="spyke-map-canvas"></div>
      <div class="spyke-map-loader"><div class="spinner" style="margin:0"></div></div>
      ${
        showControls
          ? `<div class="spyke-map-topbar">
              <div class="spyke-map-pill-group" role="group" aria-label="Fond de carte">
                ${BASE_MAP_VIEWS.filter((b) => !compact || b.id !== "ign_ortho")
                  .map(
                    (b) =>
                      `<button type="button" class="spyke-map-pill ${b.id === currentBase ? "active" : ""}" data-basemap="${b.id}" title="${esc(b.title)}">${esc(b.label)}</button>`
                  )
                  .join("")}
              </div>
              ${
                !compact
                  ? `<div class="spyke-map-pill-group" role="group" aria-label="Limites administratives">
                      <button type="button" class="spyke-map-pill ${currentBoundary === "auto" ? "active" : ""}" data-boundary="auto" title="Régions puis départements selon le zoom">Limites Auto</button>
                      <button type="button" class="spyke-map-pill ${currentBoundary === "regions" ? "active" : ""}" data-boundary="regions">Régions</button>
                      <button type="button" class="spyke-map-pill ${currentBoundary === "departments" ? "active" : ""}" data-boundary="departments">Dép.</button>
                      <button type="button" class="spyke-map-pill ${currentBoundary === "none" ? "active" : ""}" data-boundary="none">Masquer</button>
                    </div>`
                  : ""
              }
              ${
                entityType !== "mixed" && features.length > 25
                  ? `<button type="button" class="spyke-map-pill ${useClusters ? "active" : ""}" data-toggle-cluster title="Regrouper les points proches">Clusters</button>`
                  : ""
              }
            </div>`
          : ""
      }
      <div class="spyke-map-hud">
        <div class="spyke-map-zone-readout hidden"></div>
        ${
          !compact
            ? `<div class="spyke-map-legend">${
                legendItems
                  ? legendItems.map((it) => `<span class="map-leg-item"><i style="background:${esc(it.color)}"></i>${esc(it.label)}</span>`).join("")
                  : buildLegendHtml(entityType, colorMode, entityType === "clubs" && venues.length > 0)
              }</div>`
            : legendItems
              ? `<div class="spyke-map-legend">${legendItems.map((it) => `<span class="map-leg-item"><i style="background:${esc(it.color)}"></i>${esc(it.label)}</span>`).join("")}</div>`
              : ""
        }
      </div>
      <div class="spyke-map-hover-tip hidden"></div>
    </div>
  `;

  const rootEl = container.firstElementChild;
  const canvasEl = rootEl.querySelector(".spyke-map-canvas");
  const loaderEl = rootEl.querySelector(".spyke-map-loader");
  const zoneReadoutEl = rootEl.querySelector(".spyke-map-zone-readout");
  const hoverTipEl = rootEl.querySelector(".spyke-map-hover-tip");

  let destroyed = false;
  let map = null;
  let activePopup = null;
  let hoveredRegionId = null;
  let hoveredDeptId = null;

  const initCenter = initialTerritory && TERRITORY_PRESETS[initialTerritory]
    ? TERRITORY_PRESETS[initialTerritory].center
    : [Number(center[1] ?? 2.3), Number(center[0] ?? 46.6)];
  const initZoom = initialTerritory && TERRITORY_PRESETS[initialTerritory]
    ? TERRITORY_PRESETS[initialTerritory].zoom
    : zoom;

  const ctrl = {
    destroy() {
      destroyed = true;
      if (activePopup) {
        activePopup.remove();
        activePopup = null;
      }
      if (map) {
        map.remove();
        map = null;
      }
    },
    flyToTerritory(key) {
      if (!map) return;
      const preset = TERRITORY_PRESETS[key];
      if (!preset) return;
      if (preset.bounds) {
        map.fitBounds(preset.bounds, { padding: 28, duration: 950, essential: true });
      } else {
        map.flyTo({ center: preset.center, zoom: preset.zoom, speed: 1.45, curve: 1.35, essential: true });
      }
    },
    focusPoint(lng, lat, targetZoom = 12, popupHtml = null) {
      if (!map) return;
      map.flyTo({ center: [lng, lat], zoom: Math.max(map.getZoom(), targetZoom), speed: 1.4, essential: true });
      if (popupHtml) {
        openPopupAt([lng, lat], popupHtml);
      }
    },
  };
  _mapControllers.set(container, ctrl);

  function openPopupAt(coords, html) {
    if (!map || !html) return;
    if (activePopup) activePopup.remove();
    const popup = new window.maplibregl.Popup({
      offset: 14,
      maxWidth: "330px",
      className: "spyke-map-popup",
      closeButton: true,
    })
      .setLngLat(coords)
      .setHTML(html)
      .addTo(map);
    const el = popup.getElement();
    el?.querySelectorAll("a[data-link]").forEach((a) => {
      a.addEventListener("click", (ev) => {
        ev.preventDefault();
        const href = a.getAttribute("href");
        popup.remove();
        if (href) navigate(href);
      });
    });
    activePopup = popup;
  }

  function styleHasBaseApplied(styleObj, styleId) {
    const meta = styleObj.metadata || {};
    const planIds = new Set(meta.plan_vector_ids || []);
    const satRoadIds = new Set(meta.sat_road_ids || []);
    const labelIds = new Set(meta.label_ids || []);
    const isSat = styleId === "satellite" || styleId === "ign_ortho";
    const isPlanVec = styleId === "plan_fr";
    const showVecLabels = isSat || isPlanVec;

    styleObj.layers.forEach((l) => {
      const id = l.id;
      l.layout = l.layout || {};
      l.paint = l.paint || {};
      if (id === "base-esri-sat") l.layout.visibility = styleId === "satellite" ? "visible" : "none";
      else if (id === "base-ign-ortho") l.layout.visibility = styleId === "ign_ortho" ? "visible" : "none";
      else if (id === "base-osm-fr") l.layout.visibility = styleId === "osm_fr" ? "visible" : "none";
      else if (id === "base-ign-plan") l.layout.visibility = styleId === "ign_plan" ? "visible" : "none";
      else if (planIds.has(id)) l.layout.visibility = isPlanVec ? "visible" : "none";
      else if (satRoadIds.has(id)) l.layout.visibility = isSat ? "visible" : "none";
      else if (labelIds.has(id)) {
        l.layout.visibility = showVecLabels ? "visible" : "none";
        if (showVecLabels) {
          if (isSat) {
            if (id.startsWith("water")) {
              l.paint["text-color"] = "#93C5FD";
              l.paint["text-halo-color"] = "rgba(10, 18, 34, 0.88)";
              l.paint["text-halo-width"] = 1.6;
            } else if (!id.includes("shield")) {
              l.paint["text-color"] = "#F8FAFC";
              l.paint["text-halo-color"] = "rgba(10, 18, 34, 0.92)";
              l.paint["text-halo-width"] = 1.7;
            }
          } else if (l.metadata?.plan_paint) {
            Object.assign(l.paint, l.metadata.plan_paint);
          }
        }
      } else if (id === "background") {
        l.paint["background-color"] = isSat ? "#0A1628" : "#F5F2EB";
      }
    });
  }

  function applyBasemapVisibility(styleId) {
    if (!map || !map.getStyle()) return;
    currentBase = styleId;
    const meta = map.getStyle().metadata || {};
    const planIds = meta.plan_vector_ids || [];
    const satRoadIds = meta.sat_road_ids || [];
    const labelIds = meta.label_ids || [];

    const isSat = styleId === "satellite" || styleId === "ign_ortho";
    const isPlanVec = styleId === "plan_fr";

    const vis = (id, show) => {
      if (map.getLayer(id)) map.setLayoutProperty(id, "visibility", show ? "visible" : "none");
    };

    vis("base-esri-sat", styleId === "satellite");
    vis("base-ign-ortho", styleId === "ign_ortho");
    vis("base-osm-fr", styleId === "osm_fr");
    vis("base-ign-plan", styleId === "ign_plan");

    planIds.forEach((id) => vis(id, isPlanVec));
    satRoadIds.forEach((id) => vis(id, isSat));

    // Vector labels shown on Satellite, Sat IGN, and Plan FR; hidden on OSM FR (already baked in)
    const showVecLabels = isSat || isPlanVec;
    labelIds.forEach((id) => {
      vis(id, showVecLabels);
      if (!showVecLabels || !map.getLayer(id)) return;
      if (isSat) {
        if (id.startsWith("water")) {
          map.setPaintProperty(id, "text-color", "#93C5FD");
          map.setPaintProperty(id, "text-halo-color", "rgba(10, 18, 34, 0.88)");
          map.setPaintProperty(id, "text-halo-width", 1.6);
        } else if (!id.includes("shield")) {
          map.setPaintProperty(id, "text-color", "#F8FAFC");
          map.setPaintProperty(id, "text-halo-color", "rgba(10, 18, 34, 0.92)");
          map.setPaintProperty(id, "text-halo-width", 1.7);
        }
      } else {
        const layerDef = map.getStyle().layers.find((l) => l.id === id);
        const orig = layerDef?.metadata?.plan_paint || {};
        if (orig["text-color"]) map.setPaintProperty(id, "text-color", orig["text-color"]);
        if (orig["text-halo-color"]) map.setPaintProperty(id, "text-halo-color", orig["text-halo-color"]);
        if (orig["text-halo-width"] !== undefined) map.setPaintProperty(id, "text-halo-width", orig["text-halo-width"]);
      }
    });

    if (map.getLayer("background")) {
      map.setPaintProperty("background", "background-color", isSat ? "#0A1628" : "#F5F2EB");
    }

    // Adapt region/department border colors to light vs dark basemaps
    if (map.getLayer("spyke-regions-line")) {
      map.setPaintProperty("spyke-regions-line", "line-color", isSat ? "#FBBF24" : "#0E1C36");
      map.setPaintProperty("spyke-depts-line", "line-color", isSat ? "rgba(255, 255, 255, 0.78)" : "rgba(14, 28, 54, 0.55)");
      map.setPaintProperty("spyke-regions-label", "text-color", isSat ? "#FDE68A" : "#0E1C36");
      map.setPaintProperty("spyke-regions-label", "text-halo-color", isSat ? "rgba(10, 18, 34, 0.9)" : "rgba(255, 255, 255, 0.92)");
      map.setPaintProperty("spyke-depts-label", "text-color", isSat ? "#E2E8F0" : "#1E293B");
      map.setPaintProperty("spyke-depts-label", "text-halo-color", isSat ? "rgba(10, 18, 34, 0.88)" : "rgba(255, 255, 255, 0.9)");
    }

    rootEl.querySelectorAll("[data-basemap]").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-basemap") === styleId);
    });
    if (onBaseStyleChange) onBaseStyleChange(styleId);
  }

  function applyBoundaryMode(bMode) {
    currentBoundary = bMode;
    if (!map || !map.getLayer("spyke-regions-line")) return;

    const showReg = bMode === "auto" || bMode === "regions";
    const showDept = bMode === "auto" || bMode === "departments";

    ["spyke-regions-fill", "spyke-regions-line", "spyke-regions-label"].forEach((id) => {
      if (map.getLayer(id)) map.setLayoutProperty(id, "visibility", showReg ? "visible" : "none");
    });
    ["spyke-depts-fill", "spyke-depts-line", "spyke-depts-label"].forEach((id) => {
      if (map.getLayer(id)) map.setLayoutProperty(id, "visibility", showDept ? "visible" : "none");
    });

    if (bMode === "auto") {
      map.setPaintProperty("spyke-regions-line", "line-opacity", ["interpolate", ["linear"], ["zoom"], 3, 0.9, 6.8, 0.85, 8.5, 0.35]);
      map.setPaintProperty("spyke-regions-label", "text-opacity", ["interpolate", ["linear"], ["zoom"], 3, 0.95, 6.4, 0.9, 7.4, 0]);
      map.setPaintProperty("spyke-depts-line", "line-opacity", ["interpolate", ["linear"], ["zoom"], 5.4, 0, 6.6, 0.82, 11.5, 0.72, 14, 0.25]);
      map.setPaintProperty("spyke-depts-label", "text-opacity", ["interpolate", ["linear"], ["zoom"], 6.3, 0, 7.0, 0.92, 11.2, 0.8, 12.5, 0]);
    } else if (bMode === "regions") {
      map.setPaintProperty("spyke-regions-line", "line-opacity", 0.9);
      map.setPaintProperty("spyke-regions-label", "text-opacity", 0.95);
    } else if (bMode === "departments") {
      map.setPaintProperty("spyke-depts-line", "line-opacity", 0.85);
      map.setPaintProperty("spyke-depts-label", "text-opacity", 0.95);
    }

    rootEl.querySelectorAll("[data-boundary]").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-boundary") === bMode);
    });
  }

  function buildPointLayers() {
    const out = [];
    if (useClusters) {
      out.push(
        {
          id: "spyke-clusters",
          type: "circle",
          source: "spyke-points-src",
          filter: ["has", "point_count"],
          paint: {
            "circle-color": [
              "step",
              ["get", "point_count"],
              "#0EA5E9",
              15,
              "#2563EB",
              50,
              "#D94E28",
              150,
              "#991B1B",
            ],
            "circle-radius": ["step", ["get", "point_count"], 16, 15, 21, 50, 26, 150, 32],
            "circle-stroke-width": 2.5,
            "circle-stroke-color": "#FFFFFF",
            "circle-opacity": 0.92,
          },
        },
        {
          id: "spyke-cluster-count",
          type: "symbol",
          source: "spyke-points-src",
          filter: ["has", "point_count"],
          layout: {
            "text-field": ["get", "point_count_abbreviated"],
            "text-font": ["Noto Sans Bold"],
            "text-size": 12.5,
          },
          paint: { "text-color": "#FFFFFF" },
        }
      );
    }
    out.push(
      {
        id: "spyke-points-halo",
        type: "circle",
        source: "spyke-points-src",
        filter: ["!", ["has", "point_count"]],
        paint: {
          "circle-radius": ["+", ["get", "radius"], 4],
          "circle-color": ["get", "color"],
          "circle-opacity": 0.25,
        },
      },
      {
        id: "spyke-points",
        type: "circle",
        source: "spyke-points-src",
        filter: ["!", ["has", "point_count"]],
        paint: {
          "circle-radius": ["get", "radius"],
          "circle-color": ["get", "color"],
          "circle-stroke-width": 2,
          "circle-stroke-color": ["get", "strokeColor"],
          "circle-opacity": 0.94,
        },
      },
      {
        id: "spyke-points-stack-count",
        type: "symbol",
        source: "spyke-points-src",
        filter: ["all", ["!", ["has", "point_count"]], [">", ["get", "stackCount"], 1]],
        layout: {
          "text-field": ["to-string", ["get", "stackCount"]],
          "text-font": ["Noto Sans Bold"],
          "text-size": 11.5,
          "text-allow-overlap": true,
        },
        paint: { "text-color": "#FFFFFF" },
      }
    );
    return out;
  }

  function rebuildPointsSource() {
    if (!map) return;
    const fc = { type: "FeatureCollection", features };
    ["spyke-clusters", "spyke-cluster-count", "spyke-points-halo", "spyke-points"].forEach((id) => {
      if (map.getLayer(id)) map.removeLayer(id);
    });
    if (map.getSource("spyke-points-src")) map.removeSource("spyke-points-src");

    map.addSource("spyke-points-src", {
      type: "geojson",
      data: fc,
      cluster: useClusters,
      clusterMaxZoom: 12,
      clusterRadius: 46,
    });
    buildPointLayers().forEach((layerDef) => map.addLayer(layerDef));
  }

  (async () => {
    try {
      const [style, regPoly, regLbl, deptPoly, deptLbl] = await Promise.all([
        getBaseStyle(),
        fetchJsonCached("/static/geo/regions.geojson").catch(() => null),
        fetchJsonCached("/static/geo/regions-labels.geojson").catch(() => null),
        fetchJsonCached("/static/geo/departements.geojson").catch(() => null),
        fetchJsonCached("/static/geo/departements-labels.geojson").catch(() => null),
      ]);
      if (destroyed) return;

      // Apply initial basemap directly to style before Map initialization
      styleHasBaseApplied(style, currentBase);
      const isSatInit = currentBase === "satellite" || currentBase === "ign_ortho";
      const anchorId = style.metadata?.anchor_before_labels || "boundary_3";
      const anchorIdx = style.layers.findIndex((l) => l.id === anchorId);

      // Inject French region & department boundaries directly into initial style
      const boundaryFillLayers = [];
      const boundaryLabelLayers = [];
      if (regPoly && deptPoly) {
        style.sources["spyke-regions"] = { type: "geojson", data: regPoly, promoteId: "code" };
        style.sources["spyke-depts"] = { type: "geojson", data: deptPoly, promoteId: "code" };
        boundaryFillLayers.push(
          {
            id: "spyke-regions-fill",
            type: "fill",
            source: "spyke-regions",
            paint: {
              "fill-color": "#F59E0B",
              "fill-opacity": ["case", ["boolean", ["feature-state", "hover"], false], 0.16, 0.02],
            },
          },
          {
            id: "spyke-regions-line",
            type: "line",
            source: "spyke-regions",
            paint: {
              "line-color": isSatInit ? "#FBBF24" : "#0E1C36",
              "line-width": ["interpolate", ["linear"], ["zoom"], 4, 1.8, 8, 2.5, 11, 1.4],
              "line-opacity": ["interpolate", ["linear"], ["zoom"], 3, 0.9, 6.8, 0.85, 8.5, 0.35],
            },
          },
          {
            id: "spyke-depts-fill",
            type: "fill",
            source: "spyke-depts",
            paint: {
              "fill-color": "#38BDF8",
              "fill-opacity": ["case", ["boolean", ["feature-state", "hover"], false], 0.18, 0.01],
            },
          },
          {
            id: "spyke-depts-line",
            type: "line",
            source: "spyke-depts",
            paint: {
              "line-color": isSatInit ? "rgba(255, 255, 255, 0.78)" : "rgba(14, 28, 54, 0.55)",
              "line-width": ["interpolate", ["linear"], ["zoom"], 6, 0.9, 9, 1.5, 13, 1.0],
              "line-dasharray": [3, 2],
              "line-opacity": ["interpolate", ["linear"], ["zoom"], 5.4, 0, 6.6, 0.82, 11.5, 0.72, 14, 0.25],
            },
          }
        );
      }
      if (regLbl) {
        style.sources["spyke-regions-lbl"] = { type: "geojson", data: regLbl };
        boundaryLabelLayers.push({
          id: "spyke-regions-label",
          type: "symbol",
          source: "spyke-regions-lbl",
          layout: {
            "text-field": ["get", "nom"],
            "text-font": ["Noto Sans Bold"],
            "text-size": ["interpolate", ["linear"], ["zoom"], 4, 10.5, 6.5, 13],
            "text-allow-overlap": false,
          },
          paint: {
            "text-color": isSatInit ? "#FDE68A" : "#0E1C36",
            "text-halo-color": isSatInit ? "rgba(10, 18, 34, 0.9)" : "rgba(255, 255, 255, 0.92)",
            "text-halo-width": 1.6,
            "text-opacity": ["interpolate", ["linear"], ["zoom"], 3, 0.95, 6.4, 0.9, 7.4, 0],
          },
        });
      }
      if (deptLbl) {
        style.sources["spyke-depts-lbl"] = { type: "geojson", data: deptLbl };
        boundaryLabelLayers.push({
          id: "spyke-depts-label",
          type: "symbol",
          source: "spyke-depts-lbl",
          layout: {
            "text-field": ["get", "label"],
            "text-font": ["Noto Sans Regular"],
            "text-size": ["interpolate", ["linear"], ["zoom"], 6.5, 10, 9.5, 12],
            "text-allow-overlap": false,
          },
          paint: {
            "text-color": isSatInit ? "#E2E8F0" : "#1E293B",
            "text-halo-color": isSatInit ? "rgba(10, 18, 34, 0.88)" : "rgba(255, 255, 255, 0.9)",
            "text-halo-width": 1.4,
            "text-opacity": ["interpolate", ["linear"], ["zoom"], 6.3, 0, 7.0, 0.92, 11.2, 0.8, 12.5, 0],
          },
        });
      }

      if (anchorIdx >= 0 && boundaryFillLayers.length) {
        style.layers.splice(anchorIdx, 0, ...boundaryFillLayers);
      } else {
        style.layers.push(...boundaryFillLayers);
      }
      style.layers.push(...boundaryLabelLayers);

      // Inject routes
      if (routes?.length) {
        const routeFeatures = routes
          .filter((r) => r.from && r.to)
          .map((r, i) => ({
            type: "Feature",
            id: i + 1,
            properties: { color: r.color || "#F59E0B" },
            geometry: { type: "LineString", coordinates: [r.from, r.to] },
          }));
        style.sources["spyke-routes"] = {
          type: "geojson",
          data: { type: "FeatureCollection", features: routeFeatures },
        };
        style.layers.push({
          id: "spyke-routes-line",
          type: "line",
          source: "spyke-routes",
          layout: { "line-cap": "round", "line-join": "round" },
          paint: {
            "line-color": ["get", "color"],
            "line-width": 2.6,
            "line-dasharray": [2.2, 2.2],
            "line-opacity": 0.88,
          },
        });
      }

      // Inject points & clusters directly into initial style
      style.sources["spyke-points-src"] = {
        type: "geojson",
        data: { type: "FeatureCollection", features },
        cluster: useClusters,
        clusterMaxZoom: 12,
        clusterRadius: 46,
      };
      style.layers.push(...buildPointLayers());

      // Compute initial camera directly before Map initialization
      const mapOpts = {
        container: canvasEl,
        style,
        center: initCenter,
        zoom: initZoom,
        attributionControl: !compact,
        pitchWithRotate: false,
        dragRotate: false,
      };
      if (initialTerritory && TERRITORY_PRESETS[initialTerritory]) {
        const p = TERRITORY_PRESETS[initialTerritory];
        if (p.bounds) {
          mapOpts.bounds = p.bounds;
          mapOpts.fitBoundsOptions = { padding: 26 };
        } else {
          mapOpts.center = p.center;
          mapOpts.zoom = p.zoom;
        }
      } else if (autoFit && features.length > 0) {
        if (features.length === 1) {
          mapOpts.center = features[0].geometry.coordinates;
          mapOpts.zoom = Math.max(zoom, 11.5);
        } else {
          const b = new window.maplibregl.LngLatBounds();
          features.forEach((f) => b.extend(f.geometry.coordinates));
          mapOpts.bounds = b;
          mapOpts.fitBoundsOptions = { padding: compact ? 36 : 42, maxZoom: 12.5 };
        }
      }

      map = new window.maplibregl.Map(mapOpts);
      loaderEl?.classList.add("hidden");
      map.on("error", (ev) => {
        const msg = ev?.error?.message || ev?.message;
        if (msg) console.warn("MapLibre:", msg);
      });

      map.addControl(new window.maplibregl.NavigationControl({ showCompass: false }), "top-right");
      if (!compact) {
        map.addControl(new window.maplibregl.FullscreenControl(), "top-right");
      }

      const wireInteractions = () => {
        if (destroyed) return;
        applyBoundaryMode(currentBoundary);

        // 5. Interactions: Points, Clusters & Boundaries
        map.on("click", "spyke-clusters", async (e) => {
          const feat = e.features?.[0];
          if (!feat) return;
          const clusterId = feat.properties.cluster_id;
          const src = map.getSource("spyke-points-src");
          try {
            const expZoom = await src.getClusterExpansionZoom(clusterId);
            map.easeTo({ center: feat.geometry.coordinates, zoom: Math.min(expZoom + 0.4, 15), duration: 480 });
          } catch {
            // ignore
          }
        });

        map.on("click", "spyke-points", (e) => {
          const feat = e.features?.[0];
          if (!feat) return;
          hoverTipEl.classList.add("hidden");
          openPopupAt(feat.geometry.coordinates, feat.properties.popupHtml);
        });

        map.on("mousemove", "spyke-points", (e) => {
          map.getCanvas().style.cursor = "pointer";
          const feat = e.features?.[0];
          if (!feat) return;
          hoverTipEl.innerHTML = `<strong>${esc(feat.properties.title)}</strong>${feat.properties.subtitle ? `<br><span>${esc(feat.properties.subtitle)}</span>` : ""}`;
          hoverTipEl.style.left = `${Math.min(e.point.x + 14, rootEl.clientWidth - 240)}px`;
          hoverTipEl.style.top = `${Math.max(e.point.y - 12, 46)}px`;
          hoverTipEl.classList.remove("hidden");
        });

        map.on("mouseleave", "spyke-points", () => {
          map.getCanvas().style.cursor = "";
          hoverTipEl.classList.add("hidden");
        });

        map.on("mouseenter", "spyke-clusters", () => {
          map.getCanvas().style.cursor = "pointer";
        });
        map.on("mouseleave", "spyke-clusters", () => {
          map.getCanvas().style.cursor = "";
        });

        // Boundary hover & click (only when not hovering a point/cluster)
        map.on("mousemove", (e) => {
          const pointHits = map.queryRenderedFeatures(e.point, {
            layers: ["spyke-points", ...(useClusters ? ["spyke-clusters"] : [])].filter((id) => map.getLayer(id)),
          });
          if (pointHits.length > 0) return;

          const z = map.getZoom();
          const wantDept =
            currentBoundary === "departments" || (currentBoundary === "auto" && z >= 6.4);
          const wantReg =
            currentBoundary === "regions" || (currentBoundary === "auto" && z < 6.4);

          let regHit = null;
          let deptHit = null;
          if (wantDept && map.getLayer("spyke-depts-fill")) {
            deptHit = map.queryRenderedFeatures(e.point, { layers: ["spyke-depts-fill"] })[0] || null;
          } else if (wantReg && map.getLayer("spyke-regions-fill")) {
            regHit = map.queryRenderedFeatures(e.point, { layers: ["spyke-regions-fill"] })[0] || null;
          }

          if (hoveredRegionId && (!regHit || regHit.properties.code !== hoveredRegionId)) {
            map.setFeatureState({ source: "spyke-regions", id: hoveredRegionId }, { hover: false });
            hoveredRegionId = null;
          }
          if (hoveredDeptId && (!deptHit || deptHit.properties.code !== hoveredDeptId)) {
            map.setFeatureState({ source: "spyke-depts", id: hoveredDeptId }, { hover: false });
            hoveredDeptId = null;
          }

          if (deptHit) {
            hoveredDeptId = deptHit.properties.code;
            map.setFeatureState({ source: "spyke-depts", id: hoveredDeptId }, { hover: true });
            zoneReadoutEl.textContent = `Dép. ${deptHit.properties.code} · ${deptHit.properties.nom}`;
            zoneReadoutEl.classList.remove("hidden");
          } else if (regHit) {
            hoveredRegionId = regHit.properties.code;
            map.setFeatureState({ source: "spyke-regions", id: hoveredRegionId }, { hover: true });
            zoneReadoutEl.textContent = `Région · ${regHit.properties.nom}`;
            zoneReadoutEl.classList.remove("hidden");
          } else {
            zoneReadoutEl.classList.add("hidden");
          }
        });

        map.on("click", (e) => {
          const pointHits = map.queryRenderedFeatures(e.point, {
            layers: ["spyke-points", ...(useClusters ? ["spyke-clusters"] : [])].filter((id) => map.getLayer(id)),
          });
          if (pointHits.length > 0) return;

          const z = map.getZoom();
          if ((currentBoundary === "departments" || (currentBoundary === "auto" && z >= 6.4)) && onDepartmentClick && map.getLayer("spyke-depts-fill")) {
            const hit = map.queryRenderedFeatures(e.point, { layers: ["spyke-depts-fill"] })[0];
            if (hit) onDepartmentClick(hit.properties.code, hit.properties.nom);
          } else if ((currentBoundary === "regions" || (currentBoundary === "auto" && z < 6.4)) && onRegionClick && map.getLayer("spyke-regions-fill")) {
            const hit = map.queryRenderedFeatures(e.point, { layers: ["spyke-regions-fill"] })[0];
            if (hit) onRegionClick(hit.properties.nom, hit.properties.code);
          }
        });
      };

      map.once("style.load", wireInteractions);

      // Wire floating UI buttons
      rootEl.querySelectorAll("[data-basemap]").forEach((btn) => {
        btn.addEventListener("click", () => applyBasemapVisibility(btn.getAttribute("data-basemap")));
      });
      rootEl.querySelectorAll("[data-boundary]").forEach((btn) => {
        btn.addEventListener("click", () => applyBoundaryMode(btn.getAttribute("data-boundary")));
      });
      const clusterBtn = rootEl.querySelector("[data-toggle-cluster]");
      if (clusterBtn) {
        clusterBtn.addEventListener("click", () => {
          useClusters = !useClusters;
          clusterBtn.classList.toggle("active", useClusters);
          rebuildPointsSource();
        });
      }
    } catch {
      loaderEl?.classList.add("hidden");
      renderSvgFranceMap(container, { clubs, venues, matches, height });
    }
  })();
}

function renderSvgFranceMap(container, { clubs = [], venues = [], matches = [], height = 560 }) {
  const all = [...clubs, ...venues, ...matches];
  const metro = all.filter(
    (p) => p.latitude >= 41 && p.latitude <= 52 && p.longitude >= -6 && p.longitude <= 10.5
  );
  const W = 720;
  const H = Math.min(560, height);
  const minLon = -5.4;
  const maxLon = 9.8;
  const minLat = 41.2;
  const maxLat = 51.3;

  const xOf = (lon) => 30 + ((lon - minLon) / (maxLon - minLon)) * (W - 60);
  const yOf = (lat) => 20 + ((maxLat - lat) / (maxLat - minLat)) * (H - 40);

  const outline = [
    [-4.7, 48.4], [2.1, 51.0], [8.2, 48.9], [7.5, 47.5],
    [6.8, 45.8], [7.5, 43.8], [3.2, 42.4], [-1.7, 43.3], [-2.2, 47.2],
  ]
    .map(([lo, la]) => `${xOf(lo).toFixed(1)},${yOf(la).toFixed(1)}`)
    .join(" ");

  const dots = metro
    .slice(0, 600)
    .map((c) => {
      const cx = xOf(c.longitude);
      const cy = yOf(c.latitude);
      const r = Math.min(11, Math.max(4, 4 + Math.sqrt(Number(c.teams_count || c.matches_count || 1)) * 1.4));
      const tip = `<strong>${esc(c.name || c.code || "")}</strong><br>${esc(c.city || "")}`;
      return `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${r}" fill="#D94E28" fill-opacity="0.82" stroke="#FFFFFF" stroke-width="1.2" data-club-id="${c.id || ""}" data-tip="${esc(tip)}" style="cursor:pointer"/>`;
    })
    .join("");

  container.innerHTML = `
    <div style="background:#FAF8F4;border:1px solid var(--border);border-radius:var(--radius);padding:12px">
      <div style="font-size:12px;color:var(--ink-muted);margin-bottom:6px">Carte vectorielle France (${metro.length} points affichés)</div>
      <svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}">
        <polygon points="${outline}" fill="#EFECE4" stroke="#C8C0B0" stroke-width="2" stroke-linejoin="round"/>
        ${dots}
      </svg>
    </div>
  `;

  container.querySelectorAll("[data-tip]").forEach((el) => {
    el.addEventListener("mousemove", (ev) => showTooltip(ev, el.getAttribute("data-tip") || ""));
    el.addEventListener("mouseleave", hideTooltip);
    el.addEventListener("click", () => {
      hideTooltip();
      const id = el.getAttribute("data-club-id");
      if (id) navigate(`/clubs/${id}`);
    });
  });
}
