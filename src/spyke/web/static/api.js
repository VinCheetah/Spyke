// Shared API client, navigation, and formatting helpers for Spyke

let _filtersCache = null;

export async function apiGet(path, params = {}) {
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
      const err = await res.json();
      if (err?.detail) msg = err.detail;
    } catch {
      // ignore json parse error
    }
    throw new Error(msg);
  }
  return res.json();
}

export async function apiPost(path, body = null) {
  return _apiMutate("POST", path, body);
}

export async function apiPatch(path, body = null) {
  return _apiMutate("PATCH", path, body);
}

export async function apiDelete(path) {
  return _apiMutate("DELETE", path, null);
}

async function _apiMutate(method, path, body) {
  const url = new URL(path, window.location.origin);
  const res = await fetch(url.toString(), {
    method,
    credentials: "same-origin",
    headers: body !== null ? { "Content-Type": "application/json" } : {},
    body: body !== null ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    let msg = `Erreur ${res.status}`;
    try {
      const err = await res.json();
      if (err?.detail) msg = err.detail;
    } catch {
      // ignore json parse error
    }
    const error = new Error(msg);
    error.status = res.status;
    throw error;
  }
  return res.json();
}

export function clubLogoThumb(logoUrl, clubName = "", sizeClass = "club-logo-sm") {
  if (!logoUrl) return "";
  return `<img src="${esc(logoUrl)}" alt="${esc(clubName ? `Logo ${clubName}` : "Logo club")}" class="${esc(sizeClass)}" loading="lazy" />`;
}

export function clubAvatarHtml(name = "", logoUrl = null, colors = [], size = "sm") {
  const sizeCls = size === "lg" ? "club-crest-lg" : size === "md" ? "club-crest-md" : "club-crest-sm";
  if (logoUrl) {
    return `<span class="club-crest ${sizeCls}" title="${esc(name)}"><img src="${esc(logoUrl)}" alt="${esc(name ? `Logo ${name}` : "Logo club")}" loading="lazy" /></span>`;
  }
  const initials = (name || "VB")
    .replace(/[^A-Za-zÀ-ÿ0-9 ]/g, " ")
    .trim()
    .split(/\s+/)
    .slice(0, 2)
    .map((w) => w[0] || "")
    .join("")
    .toUpperCase() || "VB";
  const c1 = colors?.[0]?.hex && colors[0].hex !== "#F8FAFC" ? colors[0].hex : (colors?.[1]?.hex || "#0B192C");
  const c2 = colors?.[1]?.hex && colors[1].hex !== c1 && colors[1].hex !== "#F8FAFC" ? colors[1].hex : "#1E5EB8";
  return `<span class="club-crest ${sizeCls}" title="${esc(name)}"><span class="club-crest-monogram" style="background:linear-gradient(135deg, ${esc(c1)} 0%, ${esc(c2)} 100%)">${esc(initials)}</span></span>`;
}

export function volleyLoaderHtml(label = "Chargement des données FFVB…") {
  const uid = `vb-${Math.random().toString(36).slice(2, 7)}`;
  return `
    <div class="volley-loader">
      <div class="volley-loader-stage" aria-hidden="true">
        <div class="volley-loader-floor">
          <span class="volley-court-half left"></span>
          <span class="volley-court-half right"></span>
          <span class="volley-court-line"></span>
        </div>
        <div class="volley-loader-net">
          <span class="volley-net-antenna left"></span>
          <span class="volley-net-antenna right"></span>
          <span class="volley-net-tape"></span>
          <span class="volley-net-mesh"></span>
        </div>
        <div class="volley-loader-shadow"></div>
        <div class="volley-loader-ball-x">
          <div class="volley-loader-ball-y">
            <svg class="volley-loader-ball" viewBox="0 0 64 64" width="44" height="44" fill="none">
              <defs>
                <radialGradient id="${uid}-shade" cx="35%" cy="30%" r="68%">
                  <stop offset="0%" stop-color="#FFFFFF"/>
                  <stop offset="55%" stop-color="#FFF7E6"/>
                  <stop offset="100%" stop-color="#E5DAC3"/>
                </radialGradient>
                <clipPath id="${uid}-clip">
                  <circle cx="32" cy="32" r="27"/>
                </clipPath>
              </defs>
              <circle cx="32" cy="32" r="27" fill="url(#${uid}-shade)"/>
              <g clip-path="url(#${uid}-clip)">
                <path d="M5 24 C18 14, 46 14, 59 24 L59 35 C46 25, 18 25, 5 35 Z" fill="#1E5EB8" opacity="0.92"/>
                <path d="M26 4 C34 18, 34 46, 26 60 L37 60 C44 46, 44 18, 37 4 Z" fill="#F59E0B" opacity="0.9"/>
                <path d="M7 42 C20 33, 44 33, 57 42 L57 53 C44 44, 20 44, 7 53 Z" fill="#DC4A23" opacity="0.9"/>
                <path d="M5 24 C18 14, 46 14, 59 24 M5 35 C18 25, 46 25, 59 35 M26 4 C34 18, 34 46, 26 60 M37 4 C44 18, 44 46, 37 60 M7 42 C20 33, 44 33, 57 42" stroke="#0B192C" stroke-width="1.7" stroke-linecap="round" fill="none"/>
              </g>
              <circle cx="32" cy="32" r="27" stroke="#0B192C" stroke-width="2.4"/>
              <ellipse cx="23" cy="19" rx="7" ry="4" transform="rotate(-25 23 19)" fill="rgba(255,255,255,0.42)"/>
            </svg>
          </div>
        </div>
      </div>
      <p class="volley-loader-label">${esc(label)}</p>
    </div>
  `;
}

const DIVISION_FALLBACK_TIER = {
  "PRO A": ["Pro A", "pro"],
  "PRO B": ["Pro B", "pro"],
  "SUPERCOUPE": ["Supercoupe", "pro"],
  "COUPE DE FRANCE": ["Coupe de France", "cdf"],
  "COUPE DE FRANCE JEUNES": ["CDF Jeunes", "cdf"],
  "COUPE DE FRANCE BEACH": ["CDF Beach", "cdf"],
  "COUPE DE FRANCE ASSIS": ["CDF Assis", "cdf"],
  "COUPE DE FRANCE SOURD": ["CDF Sourd", "cdf"],
  "ELITE": ["Élite", "national"],
  "ELITE AVENIR": ["Élite Avenir", "national"],
  "NATIONALE 1": ["Nationale 1", "national"],
  "NATIONALE 2": ["Nationale 2", "national"],
  "NATIONALE 3": ["Nationale 3", "national"],
  "NATIONALE": ["Nationale", "national"],
  "PRE NATIONALE": ["Prénationale", "regional"],
  "REGIONALE 1": ["Régionale 1", "regional"],
  "REGIONALE 2": ["Régionale 2", "regional"],
  "REGIONALE 3": ["Régionale 3", "regional"],
  "REGIONALE 4": ["Régionale 4", "regional"],
  "REGIONALE": ["Régionale", "regional"],
  "JEUNES ELITE": ["Jeunes Élite", "jeunes"],
  "JEUNES REGIONALE": ["Jeunes Rég.", "jeunes"],
  "JEUNES DEPARTEMENTALE": ["Jeunes Dép.", "jeunes"],
  "PRE REGIONALE": ["Pré-Régionale", "departemental"],
  "DEPARTEMENTALE 1": ["Départementale 1", "departemental"],
  "DEPARTEMENTALE 2": ["Départementale 2", "departemental"],
  "DEPARTEMENTALE 3": ["Départementale 3", "departemental"],
  "DEPARTEMENTALE 4": ["Départementale 4", "departemental"],
  "DEPARTEMENTALE": ["Départementale", "departemental"],
  "LOISIR": ["Loisir", "loisir"],
};

export function levelBadgeHtml(levelMetaOrDiv, { short = false, large = false } = {}) {
  if (!levelMetaOrDiv) return "";
  let label = "";
  let tier = "other";
  if (typeof levelMetaOrDiv === "object") {
    label = short ? (levelMetaOrDiv.short || levelMetaOrDiv.label || levelMetaOrDiv.division) : (levelMetaOrDiv.label || levelMetaOrDiv.division);
    tier = levelMetaOrDiv.tier || "other";
  } else {
    const key = String(levelMetaOrDiv).toUpperCase();
    const hit = DIVISION_FALLBACK_TIER[key];
    label = hit ? hit[0] : String(levelMetaOrDiv);
    tier = hit ? hit[1] : "other";
  }
  return `<span class="level-pill level-tier-${esc(tier)} ${large ? "level-pill-lg" : ""}">${esc(label)}</span>`;
}

export function renderEntityTabs(tabs, activeKey) {
  return `
    <div class="entity-tabs" role="tablist">
      ${tabs
        .map(
          (t) => `
        <button type="button" role="tab" class="entity-tab-btn ${t.key === activeKey ? "active" : ""}" data-tab-key="${esc(t.key)}" aria-selected="${t.key === activeKey ? "true" : "false"}">
          <span>${esc(t.label)}</span>
          ${t.count !== undefined && t.count !== null ? `<span class="entity-tab-count">${esc(t.count)}</span>` : ""}
        </button>`
        )
        .join("")}
    </div>
  `;
}

export function bindEntityTabs(root, activeKey, onSwitch = null) {
  const buttons = root.querySelectorAll(".entity-tab-btn[data-tab-key]");
  const panels = root.querySelectorAll(".tab-panel[data-tab-panel]");
  const activate = (key) => {
    buttons.forEach((b) => {
      const on = b.getAttribute("data-tab-key") === key;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    panels.forEach((p) => {
      p.classList.toggle("active", p.getAttribute("data-tab-panel") === key);
    });
    if (onSwitch) onSwitch(key);
  };
  buttons.forEach((btn) => {
    btn.addEventListener("click", () => activate(btn.getAttribute("data-tab-key")));
  });
  activate(activeKey);
  return activate;
}

function _hexRgb(hex) {
  const clean = String(hex || "").replace("#", "").trim();
  if (!/^[0-9a-fA-F]{6}$/.test(clean)) return { r: 11, g: 25, b: 44 };
  return {
    r: parseInt(clean.slice(0, 2), 16),
    g: parseInt(clean.slice(2, 4), 16),
    b: parseInt(clean.slice(4, 6), 16),
  };
}

function _isLightHex(hex) {
  const { r, g, b } = _hexRgb(hex);
  const lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
  return lum > 0.68;
}

function _mixHex(hexA, hexB, t = 0.5) {
  const a = _hexRgb(hexA);
  const b = _hexRgb(hexB);
  const mix = (x, y) => Math.round(x + (y - x) * t).toString(16).padStart(2, "0");
  return `#${mix(a.r, b.r)}${mix(a.g, b.g)}${mix(a.b, b.b)}`;
}

function _resolveJerseyPalette(colors = [], isLibero = false) {
  const validHex = (colors || []).map((c) => (typeof c === "string" ? c : c?.hex)).filter(Boolean);
  let primary = validHex[0] || "#0B192C";
  let secondary = validHex[1] || (primary.toUpperCase() === "#F8FAFC" ? "#DC4A23" : "#1E5EB8");
  let tertiary = validHex[2] || _mixHex(primary, secondary, 0.5);
  if (isLibero) {
    // Contrasting jersey kit for libero while keeping club harmony
    primary = validHex[1] && !_isLightHex(validHex[1]) ? validHex[1] : "#D48806";
    secondary = validHex[0] && validHex[0] !== primary ? validHex[0] : "#0B192C";
    tertiary = _mixHex(primary, "#F59E0B", 0.35);
  }
  const midColor = _mixHex(primary, secondary, 0.42);
  const isLightBody = _isLightHex(midColor);
  const textCol = isLightBody ? "#0B192C" : "#FFFFFF";
  const textOutline = isLightBody ? "rgba(255,255,255,0.65)" : "rgba(11,25,44,0.45)";
  const strokeCol = isLightBody ? "rgba(11,25,44,0.35)" : "rgba(255,255,255,0.32)";
  return { primary, secondary, tertiary, midColor, textCol, textOutline, strokeCol };
}

export function jerseySvgHtml({
  number,
  playerName = "",
  clubName = "",
  colors = [],
  isLibero = false,
  isCaptain = false,
} = {}) {
  const { primary, secondary, tertiary, textCol, textOutline, strokeCol } = _resolveJerseyPalette(colors, isLibero);
  const lastName = String(playerName || "").trim().split(/\s+/)[0] || "";
  const shortName = lastName.length > 11 ? `${lastName.slice(0, 10)}.` : lastName;
  const uid = `j-${Math.random().toString(36).slice(2, 8)}`;
  const bodyPath = "M38 14 L52 9 Q70 22 88 9 L102 14 L130 37 L118 60 L103 51 L103 137 Q70 144 37 137 L37 51 L22 60 L10 37 Z";

  return `
    <svg viewBox="0 0 140 152" width="128" height="138" aria-label="Maillot #${esc(number)} ${esc(clubName)}">
      <defs>
        <clipPath id="${uid}-clip">
          <path d="${bodyPath}"/>
        </clipPath>
        <linearGradient id="${uid}-body" x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" stop-color="${esc(primary)}"/>
          <stop offset="52%" stop-color="${esc(_mixHex(primary, secondary, 0.38))}"/>
          <stop offset="100%" stop-color="${esc(secondary)}"/>
        </linearGradient>
        <linearGradient id="${uid}-sweep" x1="0%" y1="100%" x2="100%" y2="0%">
          <stop offset="0%" stop-color="${esc(secondary)}" stop-opacity="0.78"/>
          <stop offset="50%" stop-color="${esc(tertiary)}" stop-opacity="0.35"/>
          <stop offset="100%" stop-color="${esc(primary)}" stop-opacity="0"/>
        </linearGradient>
        <linearGradient id="${uid}-shade" x1="0%" y1="0%" x2="100%" y2="0%">
          <stop offset="0%" stop-color="#000" stop-opacity="0.18"/>
          <stop offset="22%" stop-color="#FFF" stop-opacity="0.12"/>
          <stop offset="50%" stop-color="#FFF" stop-opacity="0.06"/>
          <stop offset="78%" stop-color="#000" stop-opacity="0.04"/>
          <stop offset="100%" stop-color="#000" stop-opacity="0.22"/>
        </linearGradient>
        <pattern id="${uid}-mesh" width="6" height="6" patternUnits="userSpaceOnUse">
          <circle cx="2" cy="2" r="0.65" fill="rgba(255,255,255,0.12)"/>
          <circle cx="5" cy="5" r="0.55" fill="rgba(0,0,0,0.08)"/>
        </pattern>
        <filter id="${uid}-shadow" x="-12%" y="-10%" width="124%" height="128%">
          <feDropShadow dx="0" dy="4" stdDeviation="3" flood-color="#0B192C" flood-opacity="0.18"/>
        </filter>
      </defs>
      <g filter="url(#${uid}-shadow)">
        <g clip-path="url(#${uid}-clip)">
          <rect x="6" y="4" width="128" height="144" fill="url(#${uid}-body)"/>
          <!-- Blended diagonal athletic sweep -->
          <path d="M26 142 L116 32 L134 78 L72 146 Z" fill="url(#${uid}-sweep)"/>
          <path d="M10 92 Q70 58 130 112 L130 146 L10 146 Z" fill="${esc(secondary)}" opacity="0.28"/>
          <!-- Soft side contour fades -->
          <rect x="34" y="8" width="13" height="136" fill="url(#${uid}-sweep)" opacity="0.55"/>
          <rect x="93" y="8" width="13" height="136" fill="url(#${uid}-sweep)" opacity="0.55"/>
          <!-- Subtle athletic fabric mesh -->
          <rect x="6" y="4" width="128" height="144" fill="url(#${uid}-mesh)"/>
          <!-- Collar & sleeve cuffs -->
          <path d="M51 9 Q70 25 89 9 L89 19 Q70 34 51 19 Z" fill="${esc(secondary)}" opacity="0.92"/>
          <path d="M54 11 Q70 24 86 11" fill="none" stroke="rgba(255,255,255,0.45)" stroke-width="1.3"/>
          <path d="M12 35 L24 58" stroke="${esc(secondary)}" stroke-width="5" opacity="0.85"/>
          <path d="M128 35 L116 58" stroke="${esc(secondary)}" stroke-width="5" opacity="0.85"/>
          <!-- 3D fabric shading overlay -->
          <rect x="6" y="4" width="128" height="144" fill="url(#${uid}-shade)"/>
        </g>
        <path d="${bodyPath}" fill="none" stroke="${esc(strokeCol)}" stroke-width="2" stroke-linejoin="round"/>
      </g>
      <!-- Tiny volleyball chest emblem -->
      <circle cx="88" cy="34" r="4.8" fill="rgba(255,255,255,0.22)" stroke="${esc(textCol)}" stroke-width="0.9" opacity="0.8"/>
      <path d="M84.4 32.5c2.2 1 4.8 1 7.2 0M88 29.2c1 2.2 1 5.4 0 9.6" stroke="${esc(textCol)}" stroke-width="0.7" fill="none" opacity="0.8"/>
      ${isLibero ? `<rect x="52" y="25" width="36" height="11" rx="5.5" fill="rgba(11,25,44,0.72)"/><text x="70" y="33" text-anchor="middle" font-family="JetBrains Mono, monospace" font-size="7.5" font-weight="700" fill="#FDE047" letter-spacing="0.08em">LIBÉRO</text>` : ""}
      <text x="70" y="${isLibero ? 52 : 48}" text-anchor="middle" font-family="Space Grotesk, sans-serif" font-size="10.5" font-weight="700" letter-spacing="0.07em" fill="${esc(textCol)}" style="paint-order:stroke;stroke:${esc(textOutline)};stroke-width:2.2px">${esc(shortName)}</text>
      <text x="70" y="99" text-anchor="middle" font-family="Space Grotesk, sans-serif" font-size="40" font-weight="800" fill="${esc(textCol)}" style="paint-order:stroke;stroke:${esc(textOutline)};stroke-width:3px">${esc(number)}</text>
      ${isCaptain ? `<rect x="55" y="106" width="30" height="4" rx="2" fill="#F59E0B" stroke="rgba(11,25,44,0.4)" stroke-width="0.8"/>` : ""}
    </svg>
  `;
}

export function jerseyMiniSvgHtml({
  number = "?",
  colors = [],
  isLibero = false,
  isCaptain = false,
  width = 38,
  height = 40,
} = {}) {
  const { primary, secondary, textCol, textOutline, strokeCol } = _resolveJerseyPalette(colors, isLibero);
  const uid = `jm-${Math.random().toString(36).slice(2, 8)}`;
  return `
    <svg viewBox="0 0 64 66" width="${width}" height="${height}" aria-hidden="true">
      <defs>
        <linearGradient id="${uid}-g" x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" stop-color="${esc(primary)}"/>
          <stop offset="55%" stop-color="${esc(_mixHex(primary, secondary, 0.35))}"/>
          <stop offset="100%" stop-color="${esc(secondary)}"/>
        </linearGradient>
      </defs>
      <path d="M17 7 L24 4 Q32 10 40 4 L47 7 L60 17 L54 27 L48 23 L48 61 Q32 64 16 61 L16 23 L10 27 L4 17 Z" fill="url(#${uid}-g)" stroke="${esc(strokeCol)}" stroke-width="1.8" stroke-linejoin="round"/>
      <path d="M24 4 Q32 11 40 4 L40 9 Q32 15 24 9 Z" fill="${esc(secondary)}" opacity="0.88"/>
      <text x="32" y="42" text-anchor="middle" font-family="Space Grotesk, sans-serif" font-size="21" font-weight="800" fill="${esc(textCol)}" style="paint-order:stroke;stroke:${esc(textOutline)};stroke-width:2px">${esc(number ?? "?")}</text>
      ${isCaptain ? `<rect x="23" y="46" width="18" height="3" rx="1.5" fill="#F59E0B"/>` : ""}
      ${isLibero ? `<circle cx="48" cy="14" r="5" fill="#F59E0B" stroke="#0B192C" stroke-width="1"/><text x="48" y="16.5" text-anchor="middle" font-family="JetBrains Mono, monospace" font-size="6.5" font-weight="800" fill="#0B192C">L</text>` : ""}
    </svg>
  `;
}

export function ffvbLinksHtml(links, { compact = false, title = "Vérifier sur la FFVB" } = {}) {
  const items = (links || []).filter((l) => l && l.url);
  if (!items.length) return "";
  const icon = `<svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6.5 3.5H3.5a1 1 0 00-1 1v8a1 1 0 001 1h8a1 1 0 001-1v-3M9.5 2.5h4v4M13.5 2.5L7.5 8.5"/></svg>`;
  return `
    <div class="ffvb-verify-bar ${compact ? "is-compact" : ""}">
      ${compact ? "" : `<span class="ffvb-verify-label">${icon} ${esc(title)} :</span>`}
      ${items
        .map(
          (l) => `<a href="${esc(l.url)}" target="_blank" rel="noopener noreferrer" class="ffvb-pill" title="Ouvrir source officielle FFVB dans un nouvel onglet">${icon}<span>${esc(l.label)}</span></a>`
        )
        .join("")}
    </div>
  `;
}

export async function getFilterOptions() {
  if (!_filtersCache) {
    _filtersCache = await apiGet("/api/filters");
  }
  return _filtersCache;
}

export function esc(str) {
  if (str === null || str === undefined) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function fmtNum(val, fallback = "—") {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return fallback;
  return new Intl.NumberFormat("fr-FR").format(Number(val));
}

export function fmtPct(val, digits = 1, fallback = "—") {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return fallback;
  return `${Number(val).toFixed(digits)}%`;
}

export function fmtDate(iso) {
  if (!iso) return "—";
  const parts = iso.split("-");
  if (parts.length === 3) return `${parts[2]}/${parts[1]}/${parts[0]}`;
  return iso;
}

export function colorSwatches(colors) {
  if (!colors || !colors.length) return "";
  return `<span class="swatch-row" title="${esc(colors.map((c) => c.label).join(" / "))}">${colors
    .map((c) => `<span class="swatch-dot" style="background:${esc(c.hex)}"></span>`)
    .join("")}</span>`;
}

export function statusBadge(status) {
  const map = {
    PLAYED: ["Joué", "badge-mint"],
    SCHEDULED: ["À venir", "badge-blue"],
    FORFEIT: ["Forfait", "badge-red"],
    DOUBLE_FORFEIT: ["Double forfait", "badge-red"],
    PENALTY: ["Pénalité", "badge-amber"],
    POSTPONED: ["Reporté", "badge-amber"],
    CANCELLED: ["Annulé", "badge-red"],
    EXEMPT: ["Exempt", ""],
    UNKNOWN: ["Inconnu", ""],
  };
  const [lbl, cls] = map[status] || [status || "—", ""];
  return `<span class="badge ${cls}">${esc(lbl)}</span>`;
}

export function genderBadge(g) {
  if (g === "MASCULIN") return `<span class="badge badge-blue">Masculin</span>`;
  if (g === "FEMININ") return `<span class="badge badge-clay">Féminin</span>`;
  if (g === "MIXTE") return `<span class="badge badge-amber">Mixte</span>`;
  return `<span class="badge">${esc(g || "—")}</span>`;
}

export function breadcrumbs(items) {
  const parts = items.map((item, idx) =>
    idx < items.length - 1 && item.href
      ? `<a href="${esc(item.href)}" data-link>${esc(item.label)}</a>`
      : `<span>${esc(item.label)}</span>`
  );
  return `<div class="breadcrumbs">${parts.join("<span>/</span>")}</div>`;
}

export function paginationHtml(pag) {
  if (!pag || pag.total_pages <= 1) {
    return pag
      ? `<div class="pagination-bar"><span>${fmtNum(pag.total)} résultat(s)</span></div>`
      : "";
  }
  return `
    <div class="pagination-bar">
      <span>${fmtNum(pag.total)} résultat(s) · Page <strong>${pag.page}</strong> / ${pag.total_pages}</span>
      <div style="display:flex;gap:6px">
        <button type="button" class="btn btn-sm" data-page="${pag.page - 1}" ${pag.page <= 1 ? "disabled" : ""}>← Précédent</button>
        <button type="button" class="btn btn-sm" data-page="${pag.page + 1}" ${pag.page >= pag.total_pages ? "disabled" : ""}>Suivant →</button>
      </div>
    </div>
  `;
}

export function selectOptions(list, selected, placeholder = "Tous") {
  const opts = [`<option value="">${esc(placeholder)}</option>`];
  list.forEach((item) => {
    const val = typeof item === "object" ? item.value : item;
    const lbl = typeof item === "object" ? item.label : item;
    opts.push(`<option value="${esc(val)}" ${String(val) === String(selected ?? "") ? "selected" : ""}>${esc(lbl)}</option>`);
  });
  return opts.join("");
}

export function navigate(url) {
  if (window.location.pathname + window.location.search !== url) {
    window.history.pushState({}, "", url);
  }
  window.dispatchEvent(new CustomEvent("spyke:navigate"));
}

export const ROLE_META = {
  PASSEUR: { label: "Passeur", short: "Passeur", cls: "badge-role-s" },
  POINTU: { label: "Pointu", short: "Pointu", cls: "badge-role-opp" },
  RECEPTIONNEUR_ATTAQUANT: { label: "Récep-Attaquant (R4)", short: "R4", cls: "badge-role-oh" },
  CENTRAL: { label: "Central", short: "Central", cls: "badge-role-mb" },
  LIBERO: { label: "Libéro", short: "Libéro", cls: "badge-role-lib" },
  POLYVALENT: { label: "Polyvalent", short: "Polyvalent", cls: "badge-role-poly" },
  INDETERMINE: { label: "Indéterminé", short: "Inconnu", cls: "badge-role-unk" },
};

export function roleLabel(role, short = false) {
  if (!role) return "—";
  const m = ROLE_META[role];
  return m ? (short ? m.short : m.label) : role;
}

export function roleBadgeHtml(role, confidence = null, secondaryRole = null, { short = true } = {}) {
  if (!role) return "";
  const m = ROLE_META[role] || { label: role, short: role, cls: "" };
  const pct =
    confidence !== null && confidence !== undefined && Number(confidence) > 0
      ? ` ${Math.round(Number(confidence) * 100)}%`
      : "";
  const sec = secondaryRole && secondaryRole !== role ? ` / ${roleLabel(secondaryRole, true)}` : "";
  const tip = `${m.label}${sec}${pct}`;
  return `<span class="badge ${m.cls}" title="${esc(tip)}">${esc(short ? m.short : m.label)}${esc(pct)}</span>`;
}
