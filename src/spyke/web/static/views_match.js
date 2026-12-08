// Redesigned Match Detail Suite (7 Views + Event-by-Event Simulation) & Player-Match Deep Dive
import {
  apiGet,
  bindEntityTabs,
  breadcrumbs,
  clubAvatarHtml,
  colorSwatches,
  esc,
  fmtDate,
  fmtNum,
  fmtPct,
  jerseyMiniSvgHtml,
  jerseySvgHtml,
  levelBadgeHtml,
  navigate,
  renderEntityTabs,
  roleBadgeHtml,
  roleLabel,
  statusBadge,
} from "/static/api.js";
import { heroUtilityBarHtml, setReportContext } from "/static/error_report_ui.js";
import {
  renderBarChart,
  renderCourtDiagram,
  renderMatchOverviewMomentumChart,
  renderPlayerPresenceTimelineChart,
  renderPlayerServiceTurnsChart,
  renderSetMomentumChart,
} from "/static/charts.js";
import { destroyMap, renderGeoMap } from "/static/map.js";

const CHANNEL_COLORS = {
  direct_cues: "#DC4A23",
  lineup_5_1: "#1E5EB8",
  substitutions: "#D48806",
  team_season_cohesion: "#0F766E",
  career_cohesion: "#6D28D9",
  lnv_pro: "#0369A1",
};

const EVIDENCE_SOURCE_LABELS = {
  sheet_libero: "Libéro (feuille)",
  lnv_official_position: "Poste officiel LNV",
  lnv_scouting_profile: "Profil DataVolley LNV",
  double_sub_inversion: "Double changement",
  serve_receive_shift: "Glissement Srv/Réc",
  substitution_transfer: "Remplacement simple",
  lineup_propagation: "Propagation 5-1 & équipe",
  bench_unused: "Banc (non entré)",
  career_fallback: "Repli carrière",
};

function renderRoleTeamSummaryCard(teamName, sideLabel, badgeCls, summary) {
  const s = summary || {};
  const confPct = s.avg_confidence !== null && s.avg_confidence !== undefined ? `${Math.round(Number(s.avg_confidence) * 100)}%` : "—";
  const channels = s.channels_summary || [];
  const signals = s.signals_used || [];
  return `
    <div class="card">
      <div class="card-header">
        <div>
          <span class="badge ${badgeCls}">${esc(sideLabel)}</span>
          <h3 class="card-title" style="margin-top:4px">${esc(teamName)}</h3>
        </div>
        <div style="text-align:right">
          <div class="mono" style="font-size:18px;font-weight:700;color:var(--navy)">${s.players_resolved ?? 0}/${s.players_total ?? 0}</div>
          <div style="font-size:11.5px;color:var(--ink-muted)">confiance moy. ${confPct}</div>
        </div>
      </div>
      ${
        channels.length
          ? `<div style="margin-bottom:12px">
              <div style="font-size:11.5px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:var(--ink-muted);margin-bottom:6px">Poids moyens des canaux d'indices</div>
              <div class="role-stacked-bar">
                ${channels.map((ch) => `<div class="role-stacked-seg" style="width:${Math.max(2, ch.avg_weight_pct)}%;background:${CHANNEL_COLORS[ch.key] || "#64748B"}" title="${esc(ch.label)} : ${ch.avg_weight_pct}%"></div>`).join("")}
              </div>
              <div class="role-channel-legend">
                ${channels.map((ch) => `<span class="role-channel-pill"><i style="background:${CHANNEL_COLORS[ch.key] || "#64748B"}"></i>${esc(ch.label)} <strong>${ch.avg_weight_pct}%</strong></span>`).join("")}
              </div>
            </div>`
          : ""
      }
      ${
        signals.length
          ? `<div style="font-size:11.5px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:var(--ink-muted);margin-bottom:6px">Signaux détectés sur l'effectif</div>
             <div style="display:flex;flex-wrap:wrap;gap:5px">
               ${signals.slice(0, 8).map((sg) => `<span class="badge" title="Poids cumulé ${sg.total_weight}">${esc(sg.label)} · ${sg.count}j</span>`).join("")}
             </div>`
          : `<p class="card-subtitle">Aucun signal individuel détaillé disponible.</p>`
      }
    </div>
  `;
}

function renderMatchRoleDetectionPanel(data) {
  const m = data.match;
  const rd = data.role_detection || {};
  const players = data.players || [];
  const registry = rd.signals_registry || [];
  const totalResolved = (rd.home?.players_resolved || 0) + (rd.away?.players_resolved || 0);

  // Tactical starting lineup summary from Set 1 (or first set with formations)
  const firstFormSet = (data.sets || []).find((s) => s.formations && (s.formations.HOME || s.formations.AWAY));
  const renderLineupRoleStrip = (teamName, formObj, badgeCls) => {
    const slots = [4, 3, 2, 5, 6, 1].map((pos) => (formObj || {})[String(pos)]).filter(Boolean);
    if (!slots.length) return "";
    return `
      <div class="card">
        <div class="card-header">
          <div>
            <span class="badge ${badgeCls}">${esc(teamName)}</span>
            <h3 class="card-title" style="margin-top:4px">Six de départ &amp; postes (Set ${firstFormSet.set_number})</h3>
          </div>
        </div>
        <div class="role-lineup-grid">
          ${slots
            .map(
              (sl) => `
            <a href="${sl.person_id ? `/matches/${m.id}/players/${sl.person_id}` : "#"}" class="role-lineup-chip" ${sl.person_id ? "data-link" : ""}>
              <span class="mono" style="font-size:10.5px;color:var(--ink-muted)">P${sl.position}</span>
              <strong>#${esc(sl.jersey ?? "?")} ${esc((sl.full_name || "Joueur").split(" ")[0])}</strong>
              ${sl.estimated_role ? roleBadgeHtml(sl.estimated_role, sl.role_confidence) : `<span class="badge">—</span>`}
            </a>`
            )
            .join("")}
        </div>
      </div>
    `;
  };

  return `
    <div class="stack">
      ${
        !rd.has_match_roles
          ? `<div class="card" style="border-left:4px solid #D48806;background:#FFFBEB">
              <strong>Détection par match non encore calculée :</strong> Affichage basé sur les estimations carrière disponibles. Exécutez <code class="mono">spyke db roles</code> pour calculer la justification complète par rencontre.
            </div>`
          : ""
      }

      ${
        firstFormSet
          ? `<div class="grid-2">
              ${renderLineupRoleStrip(m.home_name, firstFormSet.formations?.HOME, "badge-clay")}
              ${renderLineupRoleStrip(m.away_name, firstFormSet.formations?.AWAY, "badge-blue")}
            </div>`
          : ""
      }

      <div class="grid-2">
        ${renderRoleTeamSummaryCard(m.home_name, "Domicile", "badge-clay", rd.home)}
        ${renderRoleTeamSummaryCard(m.away_name, "Extérieur", "badge-blue", rd.away)}
      </div>

      <div class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Postes déterminés &amp; justification (${totalResolved}/${players.length} résolus)</h2>
            <p class="card-subtitle">Modèle v${esc(rd.version || "2026.2")} — décomposition transparente des poids par canal d'information et signaux FDME</p>
          </div>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>Éq.</th>
                <th class="num">N°</th>
                <th>Joueur</th>
                <th>Poste déterminé</th>
                <th>Probabilités</th>
                <th>Poids des canaux</th>
                <th>Justification &amp; indices FDME</th>
              </tr>
            </thead>
            <tbody>
              ${players
                .map((pl) => {
                  const det = pl.role_evidence_details || {};
                  const chEntries = Object.entries(det.channels || {}).sort((a, b) => Number(b[1].weight_pct) - Number(a[1].weight_pct));
                  const sigs = det.signals || [];
                  const scoresSorted = Object.entries(pl.role_scores || {})
                    .filter(([, v]) => Number(v) >= 0.04)
                    .sort((a, b) => Number(b[1]) - Number(a[1]))
                    .slice(0, 3);
                  const diffCareer =
                    pl.career_role &&
                    pl.estimated_role &&
                    pl.career_role !== pl.estimated_role &&
                    pl.estimated_role !== "INDETERMINE" &&
                    pl.career_role !== "POLYVALENT";

                  return `
                    <tr>
                      <td><span class="badge ${pl.side === "HOME" ? "badge-clay" : "badge-blue"}">${pl.side === "HOME" ? "DOM" : "EXT"}</span></td>
                      <td class="num mono">${pl.jersey ?? "—"}</td>
                      <td>
                        <a href="/players/${pl.person_id}" class="link-strong" data-link>${esc(pl.full_name)}</a>
                        ${pl.is_captain ? `<span class="badge badge-amber">C</span>` : ""}
                        ${pl.is_libero ? `<span class="badge badge-blue">L</span>` : ""}
                        <div style="font-size:11px;color:var(--ink-muted)">${esc(EVIDENCE_SOURCE_LABELS[pl.role_evidence] || pl.role_evidence || "—")}</div>
                      </td>
                      <td>
                        <div>${pl.estimated_role ? roleBadgeHtml(pl.estimated_role, pl.role_confidence, pl.secondary_role, { short: false }) : "—"}</div>
                        ${diffCareer ? `<div style="margin-top:4px;font-size:11px;color:var(--ink-muted)">Carrière : <strong>${esc(roleLabel(pl.career_role, true))}</strong> (${Math.round(Number(pl.career_confidence || 0) * 100)}%)</div>` : ""}
                      </td>
                      <td style="min-width:140px">
                        ${
                          scoresSorted.length
                            ? scoresSorted
                                .map(
                                  ([rk, val]) => `<div style="display:flex;justify-content:space-between;gap:8px;font-size:11.5px"><span>${esc(roleLabel(rk, true))}</span><span class="mono">${Math.round(Number(val) * 100)}%</span></div>`
                                )
                                .join("")
                            : "—"
                        }
                      </td>
                      <td style="min-width:185px">
                        ${
                          chEntries.length
                            ? `<div style="display:flex;flex-direction:column;gap:4px">
                                ${chEntries
                                  .map(([ck, ch]) => {
                                    const alignMark = ch.alignment === "conflicts" ? "⚠ " : "";
                                    return `<div class="role-ch-mini">
                                      <span class="role-ch-mini-lbl"><i style="background:${CHANNEL_COLORS[ck] || "#64748B"}"></i>${alignMark}${esc(ch.label)}</span>
                                      <span class="mono" style="font-weight:700">${ch.weight_pct}%</span>
                                    </div>`;
                                  })
                                  .join("")}
                              </div>`
                            : `<span style="font-size:12px;color:var(--ink-muted)">—</span>`
                        }
                      </td>
                      <td style="min-width:250px">
                        ${
                          sigs.length
                            ? `<ul class="role-signal-list">
                                ${sigs
                                  .map(
                                    (s) => `<li><strong>${esc(s.label)}</strong> <span class="mono badge">poids ${s.weight}</span><br><span style="color:var(--ink-soft)">${esc(s.detail || "")}</span></li>`
                                  )
                                  .join("")}
                              </ul>`
                            : `<span style="font-size:12px;color:var(--ink-muted)">Déduit par contrainte cyclique 5-1 et propagation d'équipe</span>`
                        }
                      </td>
                    </tr>`;
                })
                .join("")}
            </tbody>
          </table>
        </div>
      </div>

      ${
        registry.length
          ? `<div class="card">
              <details>
                <summary style="cursor:pointer;font-weight:700;color:var(--navy)">Référentiel des ${registry.length} signaux &amp; poids utilisés par l'algorithme</summary>
                <div class="table-wrap" style="margin-top:12px">
                  <table class="data-table">
                    <thead><tr><th>Signal</th><th>Catégorie</th><th class="num">Poids de base</th><th>Règle d'inférence</th></tr></thead>
                    <tbody>
                      ${registry
                        .map(
                          (sp) => `<tr>
                            <td><strong>${esc(sp.label)}</strong><div class="mono" style="font-size:11px;color:var(--ink-muted)">${esc(sp.code)}</div></td>
                            <td><span class="badge">${esc(sp.category)}</span></td>
                            <td class="num mono"><strong>${sp.base_weight}</strong></td>
                            <td style="font-size:12.5px;color:var(--ink-soft)">${esc(sp.description)}</td>
                          </tr>`
                        )
                        .join("")}
                    </tbody>
                  </table>
                </div>
              </details>
            </div>`
          : ""
      }
    </div>
  `;
}

function renderH2hMirrorRow(label, leftVal, rightVal, leftNum, rightNum, { suffix = "", highlightHigher = true } = {}) {
  const lN = Number(leftNum ?? 0);
  const rN = Number(rightNum ?? 0);
  const maxN = Math.max(1, Math.abs(lN), Math.abs(rN));
  const lPct = Math.max(0, Math.min(100, Math.round((lN / maxN) * 100)));
  const rPct = Math.max(0, Math.min(100, Math.round((rN / maxN) * 100)));
  const lWin = highlightHigher ? lN > rN : lN < rN;
  const rWin = highlightHigher ? rN > lN : rN < lN;
  return `
    <div class="h2h-mirror-row">
      <div class="h2h-mirror-val left ${lWin ? "is-best" : ""}">${esc(leftVal)}${suffix}</div>
      <div class="h2h-mirror-track left"><div class="h2h-mirror-fill home" style="width:${lPct}%"></div></div>
      <div class="h2h-mirror-label">${esc(label)}</div>
      <div class="h2h-mirror-track right"><div class="h2h-mirror-fill away" style="width:${rPct}%"></div></div>
      <div class="h2h-mirror-val right ${rWin ? "is-best" : ""}">${esc(rightVal)}${suffix}</div>
    </div>
  `;
}

function formatProActionText(pa) {
  if (!pa) return "";
  const who = [pa.player_jersey ? `#${pa.player_jersey}` : "", pa.player_name ? pa.player_name.split(" ")[0] : ""].filter(Boolean).join(" ");
  const act = pa.action_text || pa.skill || "";
  return [act, who].filter(Boolean).join(" · ");
}

function renderProTeamCompareCardHtml(m, hp, ap, { title = "Statistiques DataVolley (LNV Pro)", subtitle = "Cumuls officiels attaque, réception, service et contre" } = {}) {
  if (!hp && !ap) return "";
  const h = hp || {};
  const a = ap || {};
  const signed = (v) => (v === null || v === undefined ? "—" : Number(v) > 0 ? `+${v}` : String(v));
  const rows = [
    ["Points marqués (Total)", h.points_total ?? 0, a.points_total ?? 0, h.points_total ?? 0, a.points_total ?? 0],
    ["Différentiel Gagne-Perd", signed(h.gain_loss), signed(a.gain_loss), h.gain_loss ?? 0, a.gain_loss ?? 0],
    ["Attaque % (Pts/Tot)", h.att_pct != null ? `${fmtPct(h.att_pct)} (${h.att_points}/${h.att_total})` : "—", a.att_pct != null ? `${fmtPct(a.att_pct)} (${a.att_points}/${a.att_total})` : "—", h.att_pct ?? 0, a.att_pct ?? 0],
    ["Efficacité Attaque", h.att_eff_pct != null ? fmtPct(h.att_eff_pct) : "—", a.att_eff_pct != null ? fmtPct(a.att_eff_pct) : "—", h.att_eff_pct ?? 0, a.att_eff_pct ?? 0],
    ["Réception Pos% (Exc%)", h.rec_pos_pct != null ? `${fmtPct(h.rec_pos_pct)} (${fmtPct(h.rec_exc_pct)})` : "—", a.rec_pos_pct != null ? `${fmtPct(a.rec_pos_pct)} (${fmtPct(a.rec_exc_pct)})` : "—", h.rec_pos_pct ?? 0, a.rec_pos_pct ?? 0],
    ["Aces / Services (Fautes)", `${h.serve_aces ?? 0} / ${h.serve_total ?? 0} (${h.serve_errors ?? 0}f)`, `${a.serve_aces ?? 0} / ${a.serve_total ?? 0} (${a.serve_errors ?? 0}f)`, h.serve_aces ?? 0, a.serve_aces ?? 0],
    ["Contres gagnants (Blk)", h.block_points ?? 0, a.block_points ?? 0, h.block_points ?? 0, a.block_points ?? 0],
  ];
  return `
    <div class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">${esc(title)}</h2>
          <p class="card-subtitle">${esc(subtitle)}</p>
        </div>
        <span class="badge badge-navy">DataVolley</span>
      </div>
      <div class="h2h-mirror-list">
        ${rows.map(([lbl, lv, rv, ln, rn]) => renderH2hMirrorRow(lbl, lv, rv, ln, rn)).join("")}
      </div>
    </div>
  `;
}

function renderCompactStandingsHtml(standings, { title = "", isProvisional = true } = {}) {
  if (!standings?.length) return "";
  return `
    <div class="card">
      <div class="card-header">
        <div>
          <h3 class="card-title">${esc(title)}</h3>
        </div>
        <span class="badge ${isProvisional ? "badge-amber" : "badge-mint"}">${isProvisional ? "Provisoire" : "Officiel"}</span>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>#</th><th>Équipe</th><th class="num">Pts</th><th class="num">MJ</th><th class="num">V-D</th><th class="num">Sets</th></tr></thead>
          <tbody>
            ${standings
              .map(
                (r) => `
              <tr class="${r.is_highlighted ? "row-highlighted" : ""}">
                <td class="mono"><strong>${r.rank}</strong></td>
                <td>
                  <div style="display:flex;align-items:center;gap:6px">
                    ${clubAvatarHtml(r.club_name || r.team_name, r.club_logo_url, r.club_colors, "sm")}
                    <a href="/teams/${r.team_season_id}" class="link-strong" data-link style="font-size:12.5px">${esc(r.team_name)}</a>
                  </div>
                </td>
                <td class="num mono"><strong>${r.ranking_points}</strong></td>
                <td class="num mono">${r.matches_played}</td>
                <td class="num mono">${r.wins}-${r.losses}</td>
                <td class="num mono">${r.sets_won}:${r.sets_lost}</td>
              </tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

/* ── MATCH SIMULATION ENGINE ──────────────────────────────────────────────── */
function mountMatchSimulation(container, data) {
  if (!container) return () => {};
  const m = data.match;
  const sets = data.sets || [];
  const flowSets = sets.filter((s) => (s.events || []).some((e) => e.type === "RALLY"));

  if (!flowSets.length) {
    container.innerHTML = `
      <div class="card empty-state" style="padding:38px 24px">
        <div style="font-size:32px;margin-bottom:8px">🏐</div>
        <h3 style="margin:0 0 6px;color:var(--navy)">Simulation indisponible pour ce match</h3>
        <p style="max-width:520px;margin:0 auto">Cette feuille de match ne contient pas la séquence détaillée des tours de service et formations nécessaire à la reconstitution point par point.</p>
      </div>
    `;
    return () => {};
  }

  let curSetIdx = 0;
  let curEvIdx = 0;
  let playing = false;
  let speed = 1;
  let timerId = null;

  const stopPlayback = () => {
    playing = false;
    if (timerId !== null) {
      window.clearTimeout(timerId);
      timerId = null;
    }
  };

  container.innerHTML = `
    <div class="sim-shell card">
      <div class="sim-topbar">
        <div class="tabs" id="sim-set-pills" style="border:none;padding:0;margin:0">
          ${flowSets
            .map(
              (s, idx) =>
                `<button type="button" class="tab-btn ${idx === 0 ? "active" : ""}" data-sim-set="${idx}">Set ${s.set_number} (${s.home_score}-${s.away_score})</button>`
            )
            .join("")}
        </div>
        <div class="sim-controls">
          <button type="button" class="btn btn-sm" id="sim-reset-btn" title="Début du set">⏮</button>
          <button type="button" class="btn btn-sm" id="sim-prev-btn" title="Événement précédent">◀</button>
          <button type="button" class="btn btn-sm btn-primary" id="sim-play-btn">▶ Lecture</button>
          <button type="button" class="btn btn-sm" id="sim-next-btn" title="Événement suivant">▶|</button>
          <select id="sim-speed-sel" class="sim-speed-select" aria-label="Vitesse">
            <option value="0.5">0.5×</option>
            <option value="1" selected>1×</option>
            <option value="2">2×</option>
            <option value="4">4×</option>
            <option value="8">8×</option>
          </select>
        </div>
      </div>

      <div class="sim-scoreboard">
        <div class="sim-sb-team home">
          ${clubAvatarHtml(m.home_name, m.home_logo_url, m.home_colors, "sm")}
          <div class="sim-sb-name">${esc(m.home_name)}</div>
          <span class="sim-serve-dot hidden" id="sim-srv-home" title="Au service">🏐</span>
        </div>
        <div class="sim-sb-center">
          <div class="sim-sb-score">
            <span id="sim-score-h" class="mono">0</span>
            <span class="sep">:</span>
            <span id="sim-score-a" class="mono">0</span>
          </div>
          <div class="sim-sb-meta" id="sim-sb-meta">Set 1 · Coup d'envoi</div>
        </div>
        <div class="sim-sb-team away">
          <span class="sim-serve-dot hidden" id="sim-srv-away" title="Au service">🏐</span>
          <div class="sim-sb-name">${esc(m.away_name)}</div>
          ${clubAvatarHtml(m.away_name, m.away_logo_url, m.away_colors, "sm")}
        </div>
      </div>

      <div class="sim-scrubber-row">
        <input type="range" id="sim-scrubber" min="0" max="1" value="0" style="flex:1" />
        <span class="mono" id="sim-progress-lbl" style="font-size:12px;color:var(--ink-muted);min-width:74px;text-align:right">0 / 0</span>
      </div>

      <div class="sim-arena-grid">
        <!-- Animated Volleyball Court -->
        <div class="sim-court-stage" id="sim-court-stage">
          <div class="sim-court-floor">
            <div class="sim-half home">
              <div class="sim-half-label">${esc(m.home_name)}</div>
              <div class="sim-attack-line home"></div>
              <div class="sim-players-layer" id="sim-players-home"></div>
            </div>
            <div class="sim-net-divider">
              <span class="sim-net-post top"></span>
              <span class="sim-net-mesh"></span>
              <span class="sim-net-post bottom"></span>
            </div>
            <div class="sim-half away">
              <div class="sim-half-label">${esc(m.away_name)}</div>
              <div class="sim-attack-line away"></div>
              <div class="sim-players-layer" id="sim-players-away"></div>
            </div>
            <div class="sim-ball-layer" id="sim-ball-layer">
              <svg class="sim-ball-svg" viewBox="0 0 40 40" width="28" height="28" fill="none">
                <circle cx="20" cy="20" r="17" fill="#FFFDF8" stroke="#0B192C" stroke-width="2.2"/>
                <path d="M4 15c8-5 24-5 32 0M4 25c8 5 24 5 32 0" stroke="#1E5EB8" stroke-width="2.2" fill="none"/>
                <path d="M20 3c4 9 4 25 0 34" stroke="#DC4A23" stroke-width="2.2" fill="none"/>
              </svg>
            </div>
          </div>
          <div class="sim-event-banner" id="sim-event-banner">Prêt pour le coup d'envoi</div>
        </div>

        <!-- Side panel: Live Momentum + Play-by-Play feed -->
        <div class="sim-side-col">
          <div class="sim-mini-mom" id="sim-mini-mom"></div>
          <div class="sim-feed" id="sim-feed"></div>
        </div>
      </div>
    </div>
  `;

  // Coordinate map inside half-court (0..100% x, 0..100% y)
  // Home (left half): net is on RIGHT (x ~ 76%), back row on LEFT (x ~ 24%)
  // Zones: Front row (IV top, III mid, II bottom) near net; Back row (V top, VI mid, I bottom) at back
  const HOME_POS_COORDS = {
    4: { x: 74, y: 18, roman: "IV" },
    3: { x: 74, y: 50, roman: "III" },
    2: { x: 74, y: 82, roman: "II" },
    5: { x: 26, y: 18, roman: "V" },
    6: { x: 26, y: 50, roman: "VI" },
    1: { x: 26, y: 82, roman: "I" },
  };
  // Away (right half): net is on LEFT (x ~ 26%), back row on RIGHT (x ~ 74%)
  // Facing net from Away side: IV is bottom-left, III is mid-left, II is top-left; V is bottom-right, VI is mid-right, I is top-right
  const AWAY_POS_COORDS = {
    2: { x: 26, y: 18, roman: "II" },
    3: { x: 26, y: 50, roman: "III" },
    4: { x: 26, y: 82, roman: "IV" },
    1: { x: 74, y: 18, roman: "I" },
    6: { x: 74, y: 50, roman: "VI" },
    5: { x: 74, y: 82, roman: "V" },
  };

  const scoreHEl = document.getElementById("sim-score-h");
  const scoreAEl = document.getElementById("sim-score-a");
  const metaEl = document.getElementById("sim-sb-meta");
  const srvHEl = document.getElementById("sim-srv-home");
  const srvAEl = document.getElementById("sim-srv-away");
  const scrubberEl = document.getElementById("sim-scrubber");
  const progressLbl = document.getElementById("sim-progress-lbl");
  const playersHEl = document.getElementById("sim-players-home");
  const playersAEl = document.getElementById("sim-players-away");
  const ballLayerEl = document.getElementById("sim-ball-layer");
  const bannerEl = document.getElementById("sim-event-banner");
  const momEl = document.getElementById("sim-mini-mom");
  const feedEl = document.getElementById("sim-feed");
  const playBtn = document.getElementById("sim-play-btn");

  const eventLabelText = (ev) => {
    if (ev.type === "SET_START") return `Début du Set ${ev.set_number} — Premier service : ${ev.serving_side === "HOME" ? m.home_name : m.away_name}`;
    if (ev.type === "SET_END") return `Fin du Set ${ev.set_number} (${ev.home_score}-${ev.away_score}) — Vainqueur : ${ev.winner_side === "HOME" ? m.home_name : m.away_name}`;
    if (ev.type === "TIMEOUT") {
      const noteTxt = ev.rating !== null && ev.rating !== undefined ? ` · Note ${Number(ev.rating).toFixed(1)}/10` : "";
      return `Temps-mort ${ev.side === "HOME" ? m.home_name : m.away_name} à ${ev.home_score}-${ev.away_score}${ev.stopped_opponent_run ? " (série stoppée ✓)" : ""}${noteTxt}`;
    }
    if (ev.type === "SUBSTITUTION") return `Changement ${ev.side === "HOME" ? m.home_name : m.away_name} (P${ev.position}) : #${ev.player_in_jersey || "?"} ${ev.player_in_name || ""} ↔ #${ev.player_out_jersey || "?"} ${ev.player_out_name || ""}`;
    if (ev.type === "COURT_SWITCH") return `Changement de côté à ${ev.home_score}-${ev.away_score}`;
    if (ev.type === "SANCTION") return `Sanction (${ev.sanction_type}) ${ev.side === "HOME" ? m.home_name : m.away_name}${ev.jersey ? ` #${ev.jersey}` : ""}`;
    if (ev.type === "RALLY") {
      const wName = ev.winner_side === "HOME" ? m.home_name : m.away_name;
      const srv = ev.server_name ? `#${ev.server_jersey || "?"} ${ev.server_name.split(" ")[0]}` : `#${ev.server_jersey || "?"}`;
      const kind = ev.is_break_point
        ? `Break point (+${ev.run_streak} série) · Serv. ${srv}`
        : `Side-out (rotation ${ev.rotated_side === "HOME" ? m.home_name : m.away_name})`;
      const actTxt = formatProActionText(ev.pro_action);
      return `${ev.home_score}-${ev.away_score} · Point ${wName} (${kind})${actTxt ? ` — ${actTxt}` : ""}`;
    }
    return ev.type;
  };

  function renderPlayersLayer(layerEl, lineup, coordsMap, colors, servingSideMatch, sideKey, subHighlightPid = null) {
    if (!layerEl) return;
    const slots = Object.values(lineup || {});
    if (!slots.length) {
      layerEl.innerHTML = `<div class="sim-no-lineup">Formation non renseignée</div>`;
      return;
    }
    layerEl.innerHTML = slots
      .map((slot) => {
        const pos = Number(slot.position || 1);
        const c = coordsMap[pos] || coordsMap[1];
        const isServer = servingSideMatch && pos === 1;
        const isSubHighlight = subHighlightPid && slot.person_id === subHighlightPid;
        const shortN = (slot.full_name || `#${slot.jersey || "?"}`).split(" ")[0];
        return `
          <div class="sim-player-token ${isServer ? "is-serving" : ""} ${isSubHighlight ? "is-sub-flash" : ""}"
               style="left:${c.x}%;top:${c.y}%"
               title="P${pos} (${c.roman}) · ${esc(slot.full_name || "")} #${esc(slot.jersey ?? "")}">
            <span class="sim-pos-pill">P${pos}</span>
            ${jerseyMiniSvgHtml({
              number: slot.jersey ?? "?",
              colors,
              isLibero: slot.is_libero || slot.estimated_role === "LIBERO",
              isCaptain: slot.is_captain,
              width: 34,
              height: 36,
            })}
            <span class="sim-player-name">${esc(shortN)}</span>
          </div>`;
      })
      .join("");
  }

  function renderMiniSparkline(events, upToIdx) {
    if (!momEl) return;
    const rallies = events.slice(0, upToIdx + 1).filter((e) => e.type === "RALLY" || e.type === "SET_START");
    const allRallies = events.filter((e) => e.type === "RALLY");
    const totalR = Math.max(1, allRallies.length);
    const maxAbs = Math.max(4, ...allRallies.map((e) => Math.abs((e.home_score || 0) - (e.away_score || 0))));
    const W = 320;
    const H = 94;
    const padX = 12;
    const padY = 12;
    const midY = H / 2;
    const pts = [{ x: padX, y: midY }];
    let rCount = 0;
    rallies.forEach((e) => {
      if (e.type === "RALLY") {
        rCount += 1;
        const x = padX + (rCount / totalR) * (W - padX * 2);
        const diff = (e.home_score || 0) - (e.away_score || 0);
        const y = midY - (diff / maxAbs) * (H / 2 - padY);
        pts.push({ x, y });
      }
    });
    const pathD = pts.map((p, i) => `${i === 0 ? "M" : "L"} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(" ");
    const last = pts[pts.length - 1];
    momEl.innerHTML = `
      <div style="font-size:11px;font-weight:700;color:var(--ink-muted);margin-bottom:4px;display:flex;justify-content:space-between">
        <span>Momentum du Set</span>
        <span class="mono">${rCount}/${totalR} pts</span>
      </div>
      <svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" style="width:100%;height:auto;background:var(--surface-alt);border-radius:8px;border:1px solid var(--border)">
        <line x1="${padX}" y1="${midY}" x2="${W - padX}" y2="${midY}" stroke="#CBD5E1" stroke-dasharray="3 3"/>
        <path d="${pathD}" fill="none" stroke="#0B192C" stroke-width="2" stroke-linejoin="round"/>
        <circle cx="${last.x.toFixed(1)}" cy="${last.y.toFixed(1)}" r="4" fill="#DC4A23" stroke="#FFF" stroke-width="1.5"/>
      </svg>
    `;
  }

  function renderEvent(animateBall = true) {
    const s = flowSets[curSetIdx];
    const events = s.events || [];
    if (!events.length) return;
    curEvIdx = Math.max(0, Math.min(curEvIdx, events.length - 1));
    const ev = events[curEvIdx];

    scoreHEl.textContent = String(ev.home_score ?? 0);
    scoreAEl.textContent = String(ev.away_score ?? 0);
    scrubberEl.max = String(Math.max(0, events.length - 1));
    scrubberEl.value = String(curEvIdx);
    progressLbl.textContent = `${curEvIdx + 1} / ${events.length}`;

    const srvSide = ev.serving_side || (ev.type === "RALLY" ? ev.winner_side : null);
    srvHEl.classList.toggle("hidden", srvSide !== "HOME");
    srvAEl.classList.toggle("hidden", srvSide !== "AWAY");

    const badges = [`Set ${s.set_number}`];
    if (ev.is_match_point) badges.push("BALLE DE MATCH");
    else if (ev.is_set_point) badges.push("BALLE DE SET");
    if (ev.run_streak >= 3) badges.push(`Série +${ev.run_streak}`);
    metaEl.textContent = badges.join(" · ");

    const subFlashPid = ev.type === "SUBSTITUTION" ? ev.player_in_id : null;
    renderPlayersLayer(playersHEl, ev.home_lineup, HOME_POS_COORDS, m.home_colors, srvSide === "HOME", "HOME", subFlashPid);
    renderPlayersLayer(playersAEl, ev.away_lineup, AWAY_POS_COORDS, m.away_colors, srvSide === "AWAY", "AWAY", subFlashPid);

    // Ball trajectory positioning
    if (ballLayerEl) {
      let xPct = 50;
      let yPct = 50;
      if (ev.type === "SET_START") {
        xPct = ev.serving_side === "HOME" ? 13 : 87;
        yPct = ev.serving_side === "HOME" ? 78 : 22;
      } else if (ev.type === "RALLY") {
        xPct = ev.winner_side === "HOME" ? 32 : 68;
        yPct = 36 + ((ev.rally_index * 19) % 34);
      } else if (ev.type === "TIMEOUT") {
        xPct = ev.side === "HOME" ? 20 : 80;
        yPct = 90;
      }
      ballLayerEl.classList.remove("is-arcing");
      if (animateBall && ev.type === "RALLY") {
        void ballLayerEl.offsetWidth;
        ballLayerEl.classList.add("is-arcing");
      }
      ballLayerEl.style.left = `${xPct}%`;
      ballLayerEl.style.top = `${yPct}%`;
    }

    bannerEl.className = `sim-event-banner type-${(ev.type || "").toLowerCase()}`;
    bannerEl.textContent = eventLabelText(ev);

    renderMiniSparkline(events, curEvIdx);

    // Feed: show recent up to curEvIdx
    const startFeed = Math.max(0, curEvIdx - 10);
    const slice = events.slice(startFeed, curEvIdx + 1).reverse();
    feedEl.innerHTML = slice
      .map(
        (item) => `
      <div class="sim-feed-item ${item.event_index === ev.event_index ? "is-current" : ""} type-${(item.type || "").toLowerCase()}" data-jump-ev="${item.event_index}">
        <span class="mono sim-feed-score">${item.home_score ?? 0}-${item.away_score ?? 0}</span>
        <span class="sim-feed-txt">${esc(eventLabelText(item))}</span>
      </div>`
      )
      .join("");
    feedEl.querySelectorAll("[data-jump-ev]").forEach((row) => {
      row.addEventListener("click", () => {
        stopPlayback();
        updatePlayButton();
        curEvIdx = Number(row.getAttribute("data-jump-ev"));
        renderEvent(false);
      });
    });
  }

  function updatePlayButton() {
    if (playBtn) playBtn.textContent = playing ? "⏸ Pause" : "▶ Lecture";
  }

  function scheduleNext() {
    if (!playing) return;
    const events = flowSets[curSetIdx]?.events || [];
    if (curEvIdx >= events.length - 1) {
      if (curSetIdx < flowSets.length - 1) {
        curSetIdx += 1;
        curEvIdx = 0;
        container.querySelectorAll("#sim-set-pills .tab-btn").forEach((b, i) => b.classList.toggle("active", i === curSetIdx));
        renderEvent(true);
      } else {
        stopPlayback();
        updatePlayButton();
        return;
      }
    } else {
      curEvIdx += 1;
      renderEvent(true);
    }
    const curEv = (flowSets[curSetIdx]?.events || [])[curEvIdx];
    const baseDelay = curEv?.type === "RALLY" ? 780 : 1200;
    timerId = window.setTimeout(scheduleNext, Math.max(90, Math.round(baseDelay / speed)));
  }

  container.querySelectorAll("#sim-set-pills .tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      stopPlayback();
      updatePlayButton();
      curSetIdx = Number(btn.getAttribute("data-sim-set"));
      curEvIdx = 0;
      container.querySelectorAll("#sim-set-pills .tab-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      renderEvent(false);
    });
  });

  playBtn?.addEventListener("click", () => {
    if (playing) {
      stopPlayback();
      updatePlayButton();
    } else {
      const events = flowSets[curSetIdx]?.events || [];
      if (curEvIdx >= events.length - 1) curEvIdx = 0;
      playing = true;
      updatePlayButton();
      scheduleNext();
    }
  });
  document.getElementById("sim-reset-btn")?.addEventListener("click", () => {
    stopPlayback();
    updatePlayButton();
    curEvIdx = 0;
    renderEvent(false);
  });
  document.getElementById("sim-prev-btn")?.addEventListener("click", () => {
    stopPlayback();
    updatePlayButton();
    if (curEvIdx > 0) curEvIdx -= 1;
    renderEvent(false);
  });
  document.getElementById("sim-next-btn")?.addEventListener("click", () => {
    stopPlayback();
    updatePlayButton();
    const events = flowSets[curSetIdx]?.events || [];
    if (curEvIdx < events.length - 1) curEvIdx += 1;
    renderEvent(true);
  });
  document.getElementById("sim-speed-sel")?.addEventListener("change", (ev) => {
    speed = Number(ev.currentTarget.value) || 1;
  });
  scrubberEl?.addEventListener("input", (ev) => {
    stopPlayback();
    updatePlayButton();
    curEvIdx = Number(ev.currentTarget.value) || 0;
    renderEvent(false);
  });

  renderEvent(false);
  return stopPlayback;
}

/* ── MAIN MATCH DETAIL VIEW (7 ORGANIZED SECTIONS) ────────────────────────── */
export async function renderMatchDetailView(root, id, query = new URLSearchParams()) {
  const requestedTab = query?.get("tab") || "summary";
  const requestedSet = query?.get("set") ? Number(query.get("set")) : null;

  const data = await apiGet(`/api/matches/${id}`);
  const m = data.match;
  const ht = data.home_stats;
  const at = data.away_stats;
  const sets = data.sets || [];
  const scCtx = data.pool_standings_context || {};
  const matchReportCtx = {
    entityType: "match",
    entityId: m.id,
    entityLabel: `${m.code} (${m.home_name} vs ${m.away_name})`,
    season: m.season || "",
  };
  setReportContext(matchReportCtx);

  const validTabs = ["summary", "sets", "rosters", "h2h", "players", "roles", "simulation"];
  const initialTab = validTabs.includes(requestedTab) ? requestedTab : "summary";

  const homePlayers = (data.players || []).filter((p) => p.side === "HOME");
  const awayPlayers = (data.players || []).filter((p) => p.side === "AWAY");
  const homeCoaches = (data.coaches || []).filter((c) => c.side === "HOME");
  const awayCoaches = (data.coaches || []).filter((c) => c.side === "AWAY");

  const renderRosterSideCard = (teamName, logoUrl, colors, sidePlayers, sideCoaches, badgeCls, sideLabel) => `
    <div class="card">
      <div class="card-header">
        <div style="display:flex;align-items:center;gap:12px">
          ${clubAvatarHtml(teamName, logoUrl, colors, "md")}
          <div>
            <span class="badge ${badgeCls}">${esc(sideLabel)}</span>
            <h2 class="card-title" style="margin-top:3px">${esc(teamName)}</h2>
            <p class="card-subtitle">${sidePlayers.length} joueur(s) · ${sideCoaches.length} officiel(s)</p>
          </div>
        </div>
      </div>
      <div class="roster-player-list">
        ${sidePlayers
          .map((pl) => {
            const statusTag = pl.is_libero
              ? `<span class="badge badge-blue">Libéro</span>`
              : pl.sets_started > 0
                ? `<span class="badge badge-mint">Tit. (${pl.sets_started}s)</span>`
                : pl.sets_subbed_in > 0
                  ? `<span class="badge badge-amber">Rempl. (${pl.sets_subbed_in}s)</span>`
                  : `<span class="badge">Banc</span>`;
            return `
              <div class="roster-player-row">
                <div style="display:flex;align-items:center;gap:10px;min-width:0">
                  ${jerseyMiniSvgHtml({
                    number: pl.jersey ?? "?",
                    colors,
                    isLibero: pl.is_libero,
                    isCaptain: pl.is_captain,
                    width: 34,
                    height: 36,
                  })}
                  <div style="min-width:0">
                    <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap">
                      <a href="/players/${pl.person_id}" class="link-strong" data-link>${esc(pl.full_name)}</a>
                      ${pl.is_captain ? `<span class="badge badge-amber" title="Capitaine">C</span>` : ""}
                      ${pl.is_libero ? `<span class="badge badge-blue" title="Libéro">L</span>` : ""}
                    </div>
                    <div style="display:flex;align-items:center;gap:6px;margin-top:2px;flex-wrap:wrap">
                      ${pl.estimated_role ? roleBadgeHtml(pl.estimated_role, pl.role_confidence) : ""}
                      ${statusTag}
                    </div>
                  </div>
                </div>
                <div style="display:flex;align-items:center;gap:6px;flex-shrink:0">
                  ${pl.has_detailed_stats ? `<a href="/matches/${m.id}/players/${pl.person_id}" class="btn btn-sm" data-link title="Toutes les stats de ${esc(pl.full_name)} sur ce match">Stats →</a>` : ""}
                </div>
              </div>`;
          })
          .join("") || `<p class="empty-state" style="padding:14px">Aucun joueur enregistré.</p>`}
      </div>
      <div style="margin-top:14px;padding-top:12px;border-top:1px solid var(--border)">
        <div style="font-size:11.5px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:var(--ink-muted);margin-bottom:8px">Coachs &amp; Staff</div>
        ${
          sideCoaches.length
            ? sideCoaches
                .map(
                  (co) => `<div style="display:flex;justify-content:space-between;align-items:center;padding:5px 0;border-bottom:1px dashed var(--border)">
                    <a href="/coaches/${co.person_id}" class="link-strong" data-link>${esc(co.full_name)}</a>
                    <span class="badge">${esc(co.role)}</span>
                  </div>`
                )
                .join("")
            : `<span style="font-size:12.5px;color:var(--ink-muted)">Aucun coach enregistré.</span>`
        }
      </div>
    </div>
  `;

  root.innerHTML = `
    ${breadcrumbs([
      { label: "Accueil", href: "/" },
      { label: "Matchs", href: "/matches" },
      { label: m.pool_code, href: `/pools/${m.pool_id}` },
      { label: m.code },
    ])}

    <section class="scoreboard-banner">
      <div style="display:flex;flex-wrap:wrap;justify-content:space-between;gap:10px;align-items:center;font-size:12.5px;color:rgba(255,255,255,0.84)">
        <span style="display:flex;flex-wrap:wrap;align-items:center;gap:8px">
          ${levelBadgeHtml(m.level_meta || m.division)}
          <span>${esc(m.season)} · <a href="/pools/${m.pool_id}" data-link style="text-decoration:underline">${esc(m.pool_name)} (${esc(m.pool_code)})</a></span>
          ${m.journee ? `<span class="badge" style="background:rgba(255,255,255,0.14);color:#fff">J${m.journee}</span>` : ""}
        </span>
        <span class="mono">${fmtDate(m.date)} ${m.time ? `à ${m.time}` : ""} ${m.duration_minutes ? `· ${m.duration_minutes} min` : ""}</span>
      </div>
      <div class="scoreboard-grid">
        <div class="scoreboard-team" style="display:flex;align-items:center;gap:14px">
          ${clubAvatarHtml(m.home_name, m.home_logo_url, m.home_colors, "lg")}
          <div>
            <div style="font-size:11px;text-transform:uppercase;letter-spacing:.08em;color:#F59E0B">Domicile ${colorSwatches(m.home_colors)}</div>
            <h2>${m.home_team_id ? `<a href="/teams/${m.home_team_id}" data-link>${esc(m.home_name)}</a>` : esc(m.home_name)}</h2>
            ${m.home_club_id ? `<div style="font-size:12px;color:rgba(255,255,255,0.72)"><a href="/clubs/${m.home_club_id}" data-link style="text-decoration:underline">Fiche club</a></div>` : ""}
          </div>
        </div>
        <div class="scoreboard-score">
          <div class="big">${m.home_sets ?? "—"} : ${m.away_sets ?? "—"}</div>
          <div style="font-size:12.5px;color:rgba(255,255,255,0.84);margin-top:4px" class="mono">
            ${sets.map((s) => `${s.home_score}-${s.away_score}`).join(" · ")}
          </div>
          <div style="margin-top:6px;display:flex;gap:6px;justify-content:center;flex-wrap:wrap">
            ${statusBadge(m.status)}
            ${m.organizer_code === "AALNV" || m.has_pro_stats ? `<span class="badge badge-navy">LNV Pro</span>` : ""}
            ${m.comeback_match ? `<span class="badge badge-clay">Comeback</span>` : ""}
            ${m.tiebreak_played ? `<span class="badge badge-amber">Tie-break</span>` : ""}
            ${m.spectators ? `<span class="badge" style="background:rgba(255,255,255,0.14);color:#fff">${fmtNum(m.spectators)} spect.</span>` : ""}
            ${m.mvp_name ? (m.mvp_person_id ? `<a href="/players/${m.mvp_person_id}" data-link class="badge badge-amber">★ MVP : ${esc(m.mvp_name)}</a>` : `<span class="badge badge-amber">★ MVP : ${esc(m.mvp_name)}</span>`) : ""}
          </div>
        </div>
        <div class="scoreboard-team away" style="display:flex;align-items:center;justify-content:flex-end;gap:14px">
          <div>
            <div style="font-size:11px;text-transform:uppercase;letter-spacing:.08em;color:#93C5FD">Extérieur ${colorSwatches(m.away_colors)}</div>
            <h2>${m.away_team_id ? `<a href="/teams/${m.away_team_id}" data-link>${esc(m.away_name)}</a>` : esc(m.away_name)}</h2>
            ${m.away_club_id ? `<div style="font-size:12px;color:rgba(255,255,255,0.72)"><a href="/clubs/${m.away_club_id}" data-link style="text-decoration:underline">Fiche club</a></div>` : ""}
          </div>
          ${clubAvatarHtml(m.away_name, m.away_logo_url, m.away_colors, "lg")}
        </div>
      </div>
      ${heroUtilityBarHtml(data.ffvb_links?.items, matchReportCtx, { ffvbTitle: m.organizer_code === "AALNV" ? "Sources LNV & FFVB" : "Source FFVB" })}
    </section>

    ${renderEntityTabs(
      [
        { key: "summary", label: "Résumé & Momentum" },
        { key: "sets", label: "Détail par Set", count: sets.length },
        { key: "rosters", label: "Effectifs & Arbitres", count: (data.players || []).length },
        { key: "h2h", label: "Head-to-Head & Classement" },
        { key: "players", label: "Stats Joueurs", count: (data.players || []).length },
        {
          key: "roles",
          label: "Postes Déterminés",
          count: (data.role_detection?.home?.players_resolved || 0) + (data.role_detection?.away?.players_resolved || 0),
        },
        { key: "simulation", label: "Simulation Live" },
      ],
      initialTab
    )}

    <!-- 1. PAGE RÉSUMÉ -->
    <div class="tab-panel" data-tab-panel="summary">
      <div class="kpi-strip">
        <div class="kpi-box"><div class="kpi-label">Points totaux</div><div class="kpi-val">${m.home_points} – ${m.away_points}</div><div class="kpi-sub">${m.total_rallies} échanges · ${m.total_sets} sets</div></div>
        <div class="kpi-box"><div class="kpi-label">BP% Dom / Ext</div><div class="kpi-val">${fmtPct(ht.break_point_pct)} / ${fmtPct(at.break_point_pct)}</div><div class="kpi-sub">${ht.break_points}/${ht.serves_attempted} vs ${at.break_points}/${at.serves_attempted}</div></div>
        <div class="kpi-box"><div class="kpi-label">FBSO% Dom / Ext</div><div class="kpi-val">${fmtPct(ht.immediate_sideout_pct)} / ${fmtPct(at.immediate_sideout_pct)}</div><div class="kpi-sub">Side-out immédiat</div></div>
        <div class="kpi-box"><div class="kpi-label">Série max / Bascules</div><div class="kpi-val">${m.max_service_run} srv / ${m.lead_changes}</div><div class="kpi-sub">${m.ties_count} égalités · ${m.timeline_valid_sets}/${m.total_sets} sets détaillés</div></div>
      </div>

      ${
        m.total_sets > 0 && !m.has_flow_data
          ? `<div class="card" style="padding:12px 16px;margin-bottom:14px;border-left:4px solid #D48806;background:#FFFBEB">
              <strong>Déroulé détaillé absent :</strong> Cette feuille ne contient que les scores finaux (sans tours de service ni rotations).
            </div>`
          : ""
      }

      <div class="stack">
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Momentum sur l'ensemble du match</h2>
              <p class="card-subtitle">Évolution de l'écart de points set par set (${esc(m.home_name)} vs ${esc(m.away_name)})</p>
            </div>
            ${m.has_flow_data ? `<button type="button" class="btn btn-sm btn-primary" id="summary-goto-sim">▶ Lancer la simulation</button>` : ""}
          </div>
          <div id="match-overview-momentum-box"></div>
        </div>

        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Feuille de route par set</h2>
              <p class="card-subtitle">Cliquez sur un set pour ouvrir son analyse détaillée, sa courbe d'événements et ses formations</p>
            </div>
          </div>
          <div class="set-summary-grid">
            ${sets
              .map(
                (s, idx) => `
              <button type="button" class="set-summary-card ${s.winner_side === "HOME" ? "win-home" : "win-away"}" data-open-set="${idx}">
                <div style="display:flex;justify-content:space-between;align-items:center">
                  <strong style="color:var(--navy)">Set ${s.set_number}</strong>
                  <span class="mono" style="font-size:11.5px;color:var(--ink-muted)">${s.duration_minutes ? `${s.duration_minutes} min` : "—"}</span>
                </div>
                <div class="mono" style="font-size:24px;font-weight:800;margin:6px 0;color:var(--navy)">${s.home_score} – ${s.away_score}</div>
                <div style="font-size:11.5px;color:var(--ink-soft)">
                  BP% : <strong>${fmtPct(s.home?.break_point_pct, 0)}</strong> vs <strong>${fmtPct(s.away?.break_point_pct, 0)}</strong>
                </div>
                <div style="font-size:11px;color:var(--ink-muted);margin-top:3px">
                  ${(s.timeouts || []).length} TM · ${(s.substitutions || []).length} rempl. · ${s.lead_changes ?? 0} bascules
                </div>
                ${(s.partial_scores || []).length ? `<div class="mono" style="font-size:10.5px;color:var(--ink-muted);margin-top:3px">Partiels : ${esc(s.partial_scores.join(" · "))}</div>` : ""}
              </button>`
              )
              .join("") || `<p class="empty-state">Aucun set enregistré.</p>`}
          </div>
        </div>

        ${renderProTeamCompareCardHtml(m, ht.pro, at.pro)}

        <div class="grid-2">
          <div class="card">
            <div class="card-header"><h2 class="card-title">Cadre &amp; Lieu de la rencontre</h2></div>
            <div style="display:flex;flex-direction:column;gap:8px;font-size:13.5px">
              <div><strong>Compétition :</strong> <a href="/competitions/${m.competition_id}" class="link-strong" data-link>${esc(m.competition_name)}</a></div>
              <div><strong>Organisateur :</strong> <a href="/entities/${m.organizer_id}" class="link-strong" data-link>${esc(m.organizer)}</a></div>
              ${data.venue ? `<div><strong>Gymnase :</strong> <a href="/venues/${data.venue.id}" class="link-strong" data-link>${esc(data.venue.name)}</a> (${esc(data.venue.postal_code || "")} ${esc(data.venue.city || "")})</div>` : ""}
              ${data.travel_distance_km ? `<div><strong>Déplacement visiteur estimé :</strong> ~${fmtNum(data.travel_distance_km)} km</div>` : ""}
              ${m.spectators ? `<div><strong>Affluence :</strong> ${fmtNum(m.spectators)} spectateurs</div>` : ""}
              ${m.mvp_name ? `<div><strong>MVP officiel (LNV) :</strong> ${m.mvp_person_id ? `<a href="/players/${m.mvp_person_id}" class="link-strong" data-link>★ ${esc(m.mvp_name)}</a>` : `★ ${esc(m.mvp_name)}`}</div>` : ""}
              ${m.started_at || m.ended_at ? `<div><strong>Horaires réels :</strong> ${esc(m.started_at || "—")} → ${esc(m.ended_at || "—")} (${m.duration_minutes ? `${m.duration_minutes} min` : "—"})</div>` : ""}
              ${m.remarks ? `<div style="background:var(--surface-alt);padding:9px;border-radius:8px;font-size:12.5px"><strong>Remarques FDME :</strong> ${esc(m.remarks)}</div>` : ""}
            </div>
          </div>

          <div class="card">
            <div class="card-header">
              <h2 class="card-title">Impact au classement</h2>
              <a href="/pools/${m.pool_id}" class="btn btn-sm" data-link>Poule complète →</a>
            </div>
            ${
              scCtx.is_relevant && scCtx.home_after && scCtx.away_after
                ? `<div class="stack" style="gap:10px">
                    <div class="standing-delta-row">
                      <span><strong>${esc(m.home_name)}</strong></span>
                      <span class="mono">#${scCtx.home_before?.rank ?? "—"} (${scCtx.home_before?.ranking_points ?? 0} pts) → <strong>#${scCtx.home_after.rank} (${scCtx.home_after.ranking_points} pts)</strong></span>
                    </div>
                    <div class="standing-delta-row">
                      <span><strong>${esc(m.away_name)}</strong></span>
                      <span class="mono">#${scCtx.away_before?.rank ?? "—"} (${scCtx.away_before?.ranking_points ?? 0} pts) → <strong>#${scCtx.away_after.rank} (${scCtx.away_after.ranking_points} pts)</strong></span>
                    </div>
                    <button type="button" class="btn btn-sm" id="summary-goto-h2h">Voir classement avant/après &amp; H2H →</button>
                  </div>`
                : `<p class="card-subtitle">Classement comparatif détaillé disponible dans l'onglet Head-to-Head / Poule.</p>`
            }
          </div>
        </div>
      </div>
    </div>

    <!-- 2. PAGE DÉDIÉE AU SET -->
    <div class="tab-panel" data-tab-panel="sets">
      ${
        sets.length
          ? `<div class="stack">
              <div class="card" style="padding:12px 16px">
                <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px">
                  <span style="font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:var(--ink-muted)">Sélectionner un set</span>
                  <div class="tabs" id="match-set-tabs" style="border:none;padding:0;margin:0">
                    ${sets
                      .map(
                        (s, idx) =>
                          `<button type="button" class="tab-btn ${idx === 0 ? "active" : ""}" data-set-idx="${idx}">Set ${s.set_number} (${s.home_score}-${s.away_score})</button>`
                      )
                      .join("")}
                  </div>
                </div>
              </div>
              <div id="set-kpi-strip"></div>
              <div class="card">
                <div class="card-header">
                  <div>
                    <h2 class="card-title">Momentum &amp; Événements du Set</h2>
                    <p class="card-subtitle">Courbe point par point avec temps morts (TM), changements (⇄), sanctions et séries</p>
                  </div>
                </div>
                <div id="match-momentum-box"></div>
              </div>
              <div class="card">
                <div class="card-header">
                  <div>
                    <h2 class="card-title">Positions initiales (Zones I–VI)</h2>
                    <p class="card-subtitle">Maillot, numéro, nom et poste détecté au coup d'envoi du set</p>
                  </div>
                </div>
                <div class="grid-2">
                  <div id="match-court-home"></div>
                  <div id="match-court-away"></div>
                </div>
              </div>
              <div id="set-events-panels"></div>
              <div id="match-pro-rallies"></div>
              <div id="match-timeline-table"></div>
            </div>`
          : `<div class="card empty-state">Aucun set enregistré pour ce match.</div>`
      }
    </div>

    <!-- 3. PAGE EFFECTIFS & ARBITRES -->
    <div class="tab-panel" data-tab-panel="rosters">
      <div class="stack">
        <div class="grid-2">
          ${renderRosterSideCard(m.home_name, m.home_logo_url, m.home_colors, homePlayers, homeCoaches, "badge-clay", "Domicile")}
          ${renderRosterSideCard(m.away_name, m.away_logo_url, m.away_colors, awayPlayers, awayCoaches, "badge-blue", "Extérieur")}
        </div>
        <div class="grid-2">
          <div class="card">
            <div class="card-header"><h2 class="card-title">Corps Arbitral (${(data.referees || []).length})</h2></div>
            ${
              (data.referees || []).length
                ? data.referees
                    .map(
                      (rf) => `<div style="display:flex;justify-content:space-between;align-items:center;padding:8px 0;border-bottom:1px solid var(--border)">
                        <div>
                          <a href="/referees/${rf.person_id}" class="link-strong" data-link>${esc(rf.full_name)}</a>
                          ${rf.league_code ? `<span class="mono badge" style="margin-left:6px">${esc(rf.league_code)}</span>` : ""}
                        </div>
                        <span class="badge badge-navy">${esc(rf.role)}</span>
                      </div>`
                    )
                    .join("")
                : `<p class="card-subtitle">Aucun arbitre enregistré sur cette feuille.</p>`
            }
          </div>
          <div class="card">
            <div class="card-header"><h2 class="card-title">Sanctions &amp; Discipline (${(data.sanctions || []).length})</h2></div>
            ${
              (data.sanctions || []).length
                ? data.sanctions
                    .map(
                      (sc) => `<div style="display:flex;justify-content:space-between;align-items:center;padding:7px 0;border-bottom:1px solid var(--border);font-size:13px">
                        <span><strong>Set ${sc.set_number}</strong> · ${esc(sc.side === "HOME" ? m.home_name : m.away_name)} ${sc.jersey ? `#${sc.jersey}` : ""}</span>
                        <span class="badge badge-amber">${esc(sc.type)} (${sc.team_score ?? "?"}-${sc.opponent_score ?? "?"})</span>
                      </div>`
                    )
                    .join("")
                : `<p class="card-subtitle">Aucune sanction disciplinaire enregistrée.</p>`
            }
          </div>
        </div>
      </div>
    </div>

    <!-- 4. PAGE HEAD-TO-HEAD & CLASSEMENT -->
    <div class="tab-panel" data-tab-panel="h2h">
      <div class="stack">
        <div class="card">
          <div class="card-header">
            <div style="display:flex;align-items:center;gap:10px">
              ${clubAvatarHtml(m.home_name, m.home_logo_url, m.home_colors, "sm")}
              <strong>${esc(m.home_name)}</strong>
            </div>
            <h2 class="card-title">Comparatif Head-to-Head</h2>
            <div style="display:flex;align-items:center;gap:10px">
              <strong>${esc(m.away_name)}</strong>
              ${clubAvatarHtml(m.away_name, m.away_logo_url, m.away_colors, "sm")}
            </div>
          </div>
          <div class="h2h-mirror-list">
            ${renderH2hMirrorRow("Points marqués", m.home_points, m.away_points, m.home_points, m.away_points)}
            ${renderH2hMirrorRow("Break Points % (Service)", fmtPct(ht.break_point_pct), fmtPct(at.break_point_pct), ht.break_point_pct, at.break_point_pct)}
            ${renderH2hMirrorRow("Side-Out Immédiat (FBSO%)", fmtPct(ht.immediate_sideout_pct), fmtPct(at.immediate_sideout_pct), ht.immediate_sideout_pct, at.immediate_sideout_pct)}
            ${renderH2hMirrorRow("Side-Out par échange (SO%)", fmtPct(ht.sideout_rally_pct), fmtPct(at.sideout_rally_pct), ht.sideout_rally_pct, at.sideout_rally_pct)}
            ${renderH2hMirrorRow("Série max au service", `${ht.max_service_run} srv`, `${at.max_service_run} srv`, ht.max_service_run, at.max_service_run)}
            ${renderH2hMirrorRow("Séries ≥ 3 services", ht.runs_3_plus, at.runs_3_plus, ht.runs_3_plus, at.runs_3_plus)}
            ${renderH2hMirrorRow("Avance max dans un set", `+${ht.max_lead}`, `+${at.max_lead}`, ht.max_lead, at.max_lead)}
            ${renderH2hMirrorRow("Money Time BP (≥20 pts)", ht.money_time_bp ?? 0, at.money_time_bp ?? 0, ht.money_time_bp ?? 0, at.money_time_bp ?? 0)}
            ${renderH2hMirrorRow("Temps morts efficaces / pris", `${ht.timeouts_effective}/${ht.timeouts_called}`, `${at.timeouts_effective}/${at.timeouts_called}`, ht.timeouts_effective, at.timeouts_effective)}
            ${
              ht.avg_timeout_rating !== null && ht.avg_timeout_rating !== undefined ||
              at.avg_timeout_rating !== null && at.avg_timeout_rating !== undefined
                ? renderH2hMirrorRow(
                    "Note moyenne Temps-Morts (/10)",
                    ht.avg_timeout_rating !== null && ht.avg_timeout_rating !== undefined ? `${Number(ht.avg_timeout_rating).toFixed(1)} /10` : "—",
                    at.avg_timeout_rating !== null && at.avg_timeout_rating !== undefined ? `${Number(at.avg_timeout_rating).toFixed(1)} /10` : "—",
                    ht.avg_timeout_rating ?? 0,
                    at.avg_timeout_rating ?? 0
                  )
                : ""
            }
            ${renderH2hMirrorRow("Changements effectués", ht.substitutions_made, at.substitutions_made, ht.substitutions_made, at.substitutions_made)}
          </div>
        </div>

        ${renderProTeamCompareCardHtml(m, ht.pro, at.pro, { title: "Comparatif DataVolley (LNV Pro)", subtitle: "Points, efficacité offensive, réception, service et contre" })}

        <div class="grid-2">
          <div class="card">
            <div class="card-header"><h2 class="card-title">Détails tactiques complets</h2></div>
            <div class="table-wrap">
              <table class="data-table">
                <thead><tr><th>Indicateur</th><th class="num">${esc(m.home_name)}</th><th class="num">${esc(m.away_name)}</th></tr></thead>
                <tbody>
                  <tr><td>Break Points / Services</td><td class="num mono">${ht.break_points} / ${ht.serves_attempted}</td><td class="num mono">${at.break_points} / ${at.serves_attempted}</td></tr>
                  <tr><td>Moy. / Médiane série</td><td class="num mono">${ht.avg_service_run ?? "—"} / ${ht.median_service_run ?? "—"}</td><td class="num mono">${at.avg_service_run ?? "—"} / ${at.median_service_run ?? "—"}</td></tr>
                  <tr><td>Séries ≥ 5 services</td><td class="num mono">${ht.runs_5_plus}</td><td class="num mono">${at.runs_5_plus}</td></tr>
                  <tr><td>Balles de set sauv. / conv.</td><td class="num mono">${ht.set_points_saved ?? 0}/${ht.set_points_faced ?? 0} · ${ht.set_points_converted ?? 0}/${ht.set_points_for ?? 0}</td><td class="num mono">${at.set_points_saved ?? 0}/${at.set_points_faced ?? 0} · ${at.set_points_converted ?? 0}/${at.set_points_for ?? 0}</td></tr>
                  <tr><td>Balles de match sauv. / conv.</td><td class="num mono">${ht.match_points_saved ?? 0}/${ht.match_points_faced ?? 0} · ${ht.match_points_converted ?? 0}/${ht.match_points_for ?? 0}</td><td class="num mono">${at.match_points_saved ?? 0}/${at.match_points_faced ?? 0} · ${at.match_points_converted ?? 0}/${at.match_points_for ?? 0}</td></tr>
                  <tr><td>Remontée max dans un set</td><td class="num mono">-${ht.max_deficit_overcome_set}</td><td class="num mono">-${at.max_deficit_overcome_set}</td></tr>
                  <tr><td>Sets gagnés (1er serv. / réc.)</td><td class="num mono">${ht.sets_won_serving_first ?? 0}/${ht.sets_played_serving_first ?? 0} · ${ht.sets_won_receiving_first ?? 0}/${ht.sets_played_receiving_first ?? 0}</td><td class="num mono">${at.sets_won_serving_first ?? 0}/${at.sets_played_serving_first ?? 0} · ${at.sets_won_receiving_first ?? 0}/${at.sets_played_receiving_first ?? 0}</td></tr>
                  <tr><td>Remplacements (fermés / tot.)</td><td class="num mono">${ht.substitutions_closed} / ${ht.substitutions_made}</td><td class="num mono">${at.substitutions_closed} / ${at.substitutions_made}</td></tr>
                  <tr><td>Joueurs utilisés / listés</td><td class="num mono">${ht.players_used} / ${ht.players_listed}</td><td class="num mono">${at.players_used} / ${at.players_listed}</td></tr>
                </tbody>
              </table>
            </div>
          </div>

          <div class="card">
            <div class="card-header"><h2 class="card-title">Performance par rotation (P1–P6)</h2></div>
            <div class="table-wrap">
              <table class="data-table">
                <thead><tr><th>Rot.</th><th class="num">${esc(m.home_name)}</th><th class="num">${esc(m.away_name)}</th></tr></thead>
                <tbody>
                  ${[1, 2, 3, 4, 5, 6]
                    .map((pos) => {
                      const hr = (ht.rotation_stats || {})[String(pos)];
                      const ar = (at.rotation_stats || {})[String(pos)];
                      const fmtRot = (r) => {
                        if (!r) return "—";
                        const diff = r.point_diff ?? ((r.break_points || 0) + (r.sideouts_earned || 0) - (r.points_lost_serving || 0) - (r.points_lost_receiving || 0));
                        const diffS = diff > 0 ? `+${diff}` : String(diff);
                        const soS = r.sideout_pct != null ? ` · SO ${fmtPct(r.sideout_pct, 0)}` : "";
                        return `BP ${fmtPct(r.break_point_pct, 0)} (${r.break_points}/${r.serves_attempted})${soS} · ${diffS}`;
                      };
                      return `<tr><td class="mono"><strong>P${pos}</strong></td><td class="num mono" style="font-size:12px">${fmtRot(hr)}</td><td class="num mono" style="font-size:12px">${fmtRot(ar)}</td></tr>`;
                    })
                    .join("")}
                </tbody>
              </table>
            </div>
          </div>
        </div>

        <div class="grid-2">
          <div class="card"><div id="h2h-rot-home"></div></div>
          <div class="card"><div id="h2h-rot-away"></div></div>
        </div>

        ${
          scCtx.is_relevant
            ? `<div class="grid-2">
                ${renderCompactStandingsHtml(scCtx.standings_before, { title: `Classement ${data.pool_is_provisional ? "provisoire " : ""}AVANT le match (${scCtx.matches_before_count} M joués)`, isProvisional: data.pool_is_provisional })}
                ${renderCompactStandingsHtml(scCtx.standings_after, { title: `Classement ${data.pool_is_provisional ? "provisoire " : ""}APRÈS le match (${scCtx.matches_after_count} M joués)`, isProvisional: data.pool_is_provisional })}
              </div>`
            : (data.pool_standings_snapshot || []).length
              ? renderCompactStandingsHtml(data.pool_standings_snapshot, { title: `Classement de la poule ${m.pool_code}`, isProvisional: data.pool_is_provisional })
              : ""
        }

        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Localisation de la rencontre &amp; déplacement</h2>
              <p class="card-subtitle">Gymnase hôte, clubs domicile/extérieur et trajet estimé${data.travel_distance_km ? ` (~${fmtNum(data.travel_distance_km)} km)` : ""}</p>
            </div>
          </div>
          <div id="match-mini-map" class="mini-map-box" style="height:300px"></div>
        </div>
      </div>
    </div>

    <!-- 5. PAGE STATISTIQUES INDIVIDUELLES -->
    <div class="tab-panel" data-tab-panel="players">
      <div class="stack">
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Statistiques individuelles des joueurs (${data.players.length})</h2>
              <p class="card-subtitle">Tableau condensé des indicateurs clés — cliquez sur « Stats complètes » pour l'analyse graphique individuelle</p>
            </div>
            <div class="tabs" id="players-side-filter" style="border:none;padding:0;margin:0">
              <button type="button" class="tab-btn active" data-side="ALL">Tous</button>
              <button type="button" class="tab-btn" data-side="HOME">${esc(m.home_name)}</button>
              <button type="button" class="tab-btn" data-side="AWAY">${esc(m.away_name)}</button>
            </div>
          </div>
          <div class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th>Éq.</th><th class="num">N°</th><th>Joueur</th><th>Poste</th><th class="num">Tit/Ent/Sets</th><th class="num">Prés% (min)</th><th class="num">Tours (Srv)</th><th class="num">BP</th><th class="num">BP%</th><th class="num">Max</th><th class="num">+/-</th><th>Détail</th>
                </tr>
              </thead>
              <tbody id="match-players-tbody"></tbody>
            </table>
          </div>
        </div>
        ${
          (data.players || []).some((pl) => pl.pro)
            ? `<div class="card">
                <div class="card-header">
                  <div>
                    <h2 class="card-title">Box-Score DataVolley (LNV Pro)</h2>
                    <p class="card-subtitle">Points, différentiel G-P, services, réceptions, attaques et contres</p>
                  </div>
                  <span class="badge badge-navy">DataVolley</span>
                </div>
                <div class="table-wrap">
                  <table class="data-table">
                    <thead>
                      <tr>
                        <th>Éq.</th><th class="num">N°</th><th>Joueur</th><th>Poste</th><th class="num">Pts</th><th class="num">BP</th><th class="num">G-P</th><th class="num">Srv (Fau/Ace)</th><th class="num">Réc (Fau/Pos%/Exc%)</th><th class="num">Att (Fau/Blk/Pts/%)</th><th class="num">Blk</th>
                      </tr>
                    </thead>
                    <tbody id="match-players-pro-tbody"></tbody>
                  </table>
                </div>
              </div>`
            : ""
        }
      </div>
    </div>

    <!-- 6. PAGE POSTES DÉTERMINÉS -->
    <div class="tab-panel" data-tab-panel="roles">
      ${renderMatchRoleDetectionPanel(data)}
    </div>

    <!-- 7. PAGE SIMULATION -->
    <div class="tab-panel" data-tab-panel="simulation">
      <div id="match-simulation-mount"></div>
    </div>
  `;

  function showSet(idx) {
    const s = sets[idx];
    if (!s) return;
    const swTxt =
      s.court_switch_home_score !== null && s.court_switch_home_score !== undefined
        ? `${s.court_switch_home_score}-${s.court_switch_away_score}`
        : "—";
    const partTxt = (s.partial_scores || []).length ? ` · Partiels : ${esc(s.partial_scores.join(" / "))}` : "";
    document.getElementById("set-kpi-strip").innerHTML = `
      <div class="kpi-strip">
        <div class="kpi-box"><div class="kpi-label">Score Set ${s.set_number}</div><div class="kpi-val">${s.home_score} – ${s.away_score}</div><div class="kpi-sub">${s.duration_minutes ? `${s.duration_minutes} min` : "Durée n/d"} ${s.points_per_minute ? `· ${s.points_per_minute} pts/min` : ""}${partTxt}</div></div>
        <div class="kpi-box"><div class="kpi-label">BP% Dom / Ext</div><div class="kpi-val">${fmtPct(s.home?.break_point_pct)} / ${fmtPct(s.away?.break_point_pct)}</div><div class="kpi-sub">${s.home?.break_points ?? 0}/${s.home?.serves_attempted ?? 0} vs ${s.away?.break_points ?? 0}/${s.away?.serves_attempted ?? 0}</div></div>
        <div class="kpi-box"><div class="kpi-label">FBSO% Dom / Ext</div><div class="kpi-val">${fmtPct(s.home?.immediate_sideout_pct)} / ${fmtPct(s.away?.immediate_sideout_pct)}</div><div class="kpi-sub">1er serveur : ${s.first_serving_side === "HOME" ? esc(m.home_name) : s.first_serving_side === "AWAY" ? esc(m.away_name) : "—"}</div></div>
        <div class="kpi-box"><div class="kpi-label">Bascules / Égalités</div><div class="kpi-val">${s.lead_changes ?? 0} / ${s.ties_count ?? 0}</div><div class="kpi-sub">Série max : ${Math.max(s.home?.max_service_run || 0, s.away?.max_service_run || 0)} srv · Chgt côté : ${swTxt}</div></div>
      </div>
    `;

    renderSetMomentumChart(document.getElementById("match-momentum-box"), s, m.home_name, m.away_name);
    renderCourtDiagram(document.getElementById("match-court-home"), {
      mode: "formation",
      title: `${m.home_name} (Domicile)`,
      data: (s.formations || {}).HOME || {},
      colors: m.home_colors || [],
      side: "HOME",
      onPlayerClick: (href) => navigate(href),
    });
    renderCourtDiagram(document.getElementById("match-court-away"), {
      mode: "formation",
      title: `${m.away_name} (Extérieur)`,
      data: (s.formations || {}).AWAY || {},
      colors: m.away_colors || [],
      side: "AWAY",
      onPlayerClick: (href) => navigate(href),
    });

    const tos = s.timeouts || [];
    const subs = s.substitutions || [];
    const sancs = s.sanctions || [];
    document.getElementById("set-events-panels").innerHTML = `
      <div class="grid-2">
        <div class="card">
          <div class="card-header"><h3 class="card-title">Temps-morts du Set ${s.set_number} (${tos.length})</h3></div>
          ${
            tos.length
              ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Équipe</th><th class="num">Score</th><th>Impact</th><th>Note / Tendance</th></tr></thead><tbody>
                  ${tos
                    .map((to) => {
                      const hasNote = to.rating !== null && to.rating !== undefined;
                      const noteVal = hasNote ? Number(to.rating) : null;
                      const noteCls = noteVal === null ? "" : noteVal >= 5.5 ? "badge-mint" : noteVal < 4.5 ? "badge-red" : "";
                      const trendTxt =
                        to.pre_trend !== null && to.pre_trend !== undefined && to.post_trend !== null && to.post_trend !== undefined
                          ? ` <span class="mono" style="font-size:11px;color:var(--ink-soft)">(${Number(to.pre_trend).toFixed(0)}% → ${Number(to.post_trend).toFixed(0)}%)</span>`
                          : "";
                      return `<tr>
                        <td><span class="badge ${to.side === "HOME" ? "badge-clay" : "badge-blue"}">${esc(to.side === "HOME" ? m.home_name : m.away_name)}</span></td>
                        <td class="num mono"><strong>${to.home_score}-${to.away_score}</strong></td>
                        <td>${to.stopped_opponent_run === true ? `<span class="badge badge-mint">Série stoppée ✓</span>` : to.stopped_opponent_run === false ? `<span class="badge badge-red">+${to.opponent_points_after_on_turn ?? 1} pt concédé</span>` : "—"}</td>
                        <td>${hasNote ? `<span class="badge ${noteCls}">${noteVal.toFixed(1)}/10</span>${trendTxt}` : "—"}</td>
                      </tr>`;
                    })
                    .join("")}
                </tbody></table></div>`
              : `<p class="card-subtitle">Aucun temps-mort pris dans ce set.</p>`
          }
        </div>
        <div class="card">
          <div class="card-header"><h3 class="card-title">Changements &amp; Sanctions (${subs.length} / ${sancs.length})</h3></div>
          ${
            subs.length || sancs.length
              ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Éq.</th><th>Pos.</th><th>Mouvement</th><th class="num">Score</th></tr></thead><tbody>
                  ${subs
                    .map(
                      (sb) => `<tr>
                        <td><span class="badge ${sb.side === "HOME" ? "badge-clay" : "badge-blue"}">${sb.side === "HOME" ? "DOM" : "EXT"}</span></td>
                        <td class="mono">P${sb.position}</td>
                        <td style="font-size:12.5px"><strong style="color:var(--mint)">↗ #${sb.player_in_jersey ?? "?"} ${esc(sb.player_in_name || "")}</strong><br><span style="color:var(--ink-muted)">↙ #${sb.player_out_jersey ?? "?"} ${esc(sb.player_out_name || "")}</span></td>
                        <td class="num mono">${sb.home_score ?? "?"}-${sb.away_score ?? "?"}${sb.is_closed ? ` <span class="badge" title="Remplacement fermé">F</span>` : ""}</td>
                      </tr>`
                    )
                    .join("")}
                  ${sancs
                    .map(
                      (sc) => `<tr>
                        <td><span class="badge badge-amber">Sanction</span></td>
                        <td>${esc(sc.type)}</td>
                        <td>${esc(sc.side === "HOME" ? m.home_name : m.away_name)} ${sc.jersey ? `#${sc.jersey}` : ""}</td>
                        <td class="num mono">${sc.home_score ?? "?"}-${sc.away_score ?? "?"}</td>
                      </tr>`
                    )
                    .join("")}
                </tbody></table></div>`
              : `<p class="card-subtitle">Aucun changement ni sanction dans ce set.</p>`
          }
        </div>
      </div>
    `;

    const proRallies = (s.events || []).filter((ev) => ev.pro_action);
    const proRalliesEl = document.getElementById("match-pro-rallies");
    if (proRalliesEl) {
      proRalliesEl.innerHTML = proRallies.length
        ? `<div class="card"><details>
            <summary style="cursor:pointer;font-weight:700;color:var(--navy);padding:4px 0">Points par points DataVolley : ${proRallies.length} actions décisives (Set ${s.set_number})</summary>
            <div class="table-wrap" style="margin-top:10px;max-height:340px;overflow-y:auto">
              <table class="data-table">
                <thead><tr><th>Score</th><th>Équipe</th><th>Type</th><th>Action / Joueur</th></tr></thead>
                <tbody>
                  ${proRallies
                    .map(
                      (ev) => `<tr>
                        <td class="mono"><strong>${ev.home_score}-${ev.away_score}</strong></td>
                        <td><span class="badge ${ev.winner_side === "HOME" ? "badge-clay" : "badge-blue"}">${esc(ev.winner_side === "HOME" ? m.home_name : m.away_name)}</span></td>
                        <td><span class="badge ${ev.is_break_point ? "badge-amber" : ""}">${ev.is_break_point ? "Break" : "Side-out"}</span></td>
                        <td>${esc(formatProActionText(ev.pro_action))}</td>
                      </tr>`
                    )
                    .join("")}
                </tbody>
              </table>
            </div>
          </details></div>`
        : "";
    }

    const turns = s.timeline?.turns || [];
    document.getElementById("match-timeline-table").innerHTML = turns.length
      ? `<div class="card"><details>
          <summary style="cursor:pointer;font-weight:700;color:var(--navy);padding:4px 0">Séquence complète des ${turns.length} tours de service (Set ${s.set_number})</summary>
          <div class="table-wrap" style="margin-top:10px;max-height:340px;overflow-y:auto">
            <table class="data-table">
              <thead><tr><th>#</th><th>Équipe</th><th>Rot.</th><th>Serveur</th><th>Début</th><th>Fin</th><th class="num">Srv</th><th class="num">BP</th></tr></thead>
              <tbody>
                ${turns
                  .map(
                    (t) => `
                  <tr>
                    <td class="mono">${t.turn_index + 1}</td>
                    <td><span class="badge ${t.side === "HOME" ? "badge-clay" : "badge-blue"}">${esc(t.side === "HOME" ? m.home_name : m.away_name)}</span></td>
                    <td class="mono">P${t.rotation_pos}</td>
                    <td>${t.server_person_id ? `<a href="/players/${t.server_person_id}" class="link-strong" data-link>#${t.server_jersey || "?"} ${esc(t.server_name || "")}</a>` : `#${t.server_jersey || "?"}`}</td>
                    <td class="mono">${t.start_score_home}-${t.start_score_away}</td>
                    <td class="mono"><strong>${t.end_score_home}-${t.end_score_away}</strong></td>
                    <td class="num mono">${t.serves_attempted}</td>
                    <td class="num mono" style="color:${t.break_points >= 3 ? "var(--clay)" : "inherit"}">${t.break_points > 0 ? `+${t.break_points}` : "0"}</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </details></div>`
      : "";
  }

  // Render Match-wide Momentum on Summary tab
  renderMatchOverviewMomentumChart(document.getElementById("match-overview-momentum-box"), sets, m.home_name, m.away_name);

  // Set tab initialization
  if (sets.length) {
    const startSetIdx = requestedSet ? Math.max(0, sets.findIndex((s) => s.set_number === requestedSet)) : 0;
    showSet(startSetIdx);
    root.querySelectorAll("#match-set-tabs .tab-btn").forEach((btn, i) => {
      btn.classList.toggle("active", i === startSetIdx);
      btn.addEventListener("click", () => {
        root.querySelectorAll("#match-set-tabs .tab-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        showSet(Number(btn.getAttribute("data-set-idx")));
      });
    });
  }

  // Players table with side filter
  const pTbody = document.getElementById("match-players-tbody");
  const pProTbody = document.getElementById("match-players-pro-tbody");
  const renderPlayersRows = (sideFilter = "ALL") => {
    const list = (data.players || []).filter((pl) => sideFilter === "ALL" || pl.side === sideFilter);
    pTbody.innerHTML = list
      .map(
        (pl) => `
      <tr>
        <td><span class="badge ${pl.side === "HOME" ? "badge-clay" : "badge-blue"}">${pl.side === "HOME" ? "DOM" : "EXT"}</span></td>
        <td class="num mono">${pl.jersey ?? "—"}</td>
        <td>
          <a href="/players/${pl.person_id}" class="link-strong" data-link>${esc(pl.full_name)}</a>
          ${pl.is_captain ? `<span class="badge badge-amber">C</span>` : ""}
          ${pl.is_libero ? `<span class="badge badge-blue">L</span>` : ""}
          ${pl.pro?.is_mvp ? `<span class="badge badge-amber">★ MVP</span>` : ""}
        </td>
        <td class="mono">${pl.estimated_role ? roleBadgeHtml(pl.estimated_role, pl.role_confidence, pl.secondary_role) : "—"}</td>
        <td class="num mono">${pl.sets_started}/${pl.sets_subbed_in}/${pl.sets_played}</td>
        <td class="num mono">${pl.is_libero ? "Inconnu (L)" : (pl.court_presence_pct !== null && pl.court_presence_pct !== undefined ? `${fmtPct(pl.court_presence_pct)}${pl.court_time_minutes !== null && pl.court_time_minutes !== undefined ? ` (${pl.court_time_minutes}m)` : ""}` : "—")}</td>
        <td class="num mono">${pl.service_turns} (${pl.serves_attempted})</td>
        <td class="num mono"><strong>${pl.points_won_serving}</strong></td>
        <td class="num mono">${fmtPct(pl.break_point_pct)}</td>
        <td class="num mono">${pl.max_service_run ? `${pl.max_service_run} srv` : "—"}</td>
        <td class="num mono">${pl.on_court_point_diff !== undefined ? (pl.on_court_point_diff > 0 ? `+${pl.on_court_point_diff}` : pl.on_court_point_diff) : "—"}</td>
        <td>${pl.has_detailed_stats ? `<a href="/matches/${m.id}/players/${pl.person_id}" class="btn btn-sm" data-link>Stats complètes →</a>` : "—"}</td>
      </tr>`
      )
      .join("");
    if (pProTbody) {
      const proList = list.filter((pl) => pl.pro);
      pProTbody.innerHTML = proList
        .map((pl) => {
          const pr = pl.pro;
          const gl = pr.gain_loss;
          return `
        <tr>
          <td><span class="badge ${pl.side === "HOME" ? "badge-clay" : "badge-blue"}">${pl.side === "HOME" ? "DOM" : "EXT"}</span></td>
          <td class="num mono">${pl.jersey ?? "—"}</td>
          <td>
            <a href="/players/${pl.person_id}" class="link-strong" data-link>${esc(pl.full_name)}</a>
            ${pr.is_mvp ? `<span class="badge badge-amber">★ MVP</span>` : ""}
          </td>
          <td>${pr.official_position ? `<span class="badge">${esc(pr.official_position)}</span>` : "—"}</td>
          <td class="num mono"><strong>${pr.points_total ?? 0}</strong></td>
          <td class="num mono">${pr.break_points ?? 0}</td>
          <td class="num mono">${gl !== null && gl !== undefined ? (gl > 0 ? `+${gl}` : gl) : "—"}</td>
          <td class="num mono">${pr.serve_total ? `${pr.serve_total} (${pr.serve_errors}/${pr.serve_aces})` : "—"}</td>
          <td class="num mono">${pr.rec_total ? `${pr.rec_total} (${pr.rec_errors}/${pr.rec_pos_pct != null ? fmtPct(pr.rec_pos_pct, 0) : "—"}/${pr.rec_exc_pct != null ? fmtPct(pr.rec_exc_pct, 0) : "—"})` : "—"}</td>
          <td class="num mono">${pr.att_total ? `${pr.att_total} (${pr.att_errors}/${pr.att_blocked}/${pr.att_points}/${pr.att_pct != null ? fmtPct(pr.att_pct, 0) : "—"})` : "—"}</td>
          <td class="num mono"><strong>${pr.block_points ?? 0}</strong></td>
        </tr>`;
        })
        .join("");
    }
  };
  renderPlayersRows("ALL");
  root.querySelectorAll("#players-side-filter .tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      root.querySelectorAll("#players-side-filter .tab-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      renderPlayersRows(btn.getAttribute("data-side") || "ALL");
    });
  });

  // H2H Rotations courts + Map lazy mount + Simulation lazy mount
  let h2hChartsMounted = false;
  const ensureH2h = () => {
    if (!h2hChartsMounted) {
      h2hChartsMounted = true;
      renderCourtDiagram(document.getElementById("h2h-rot-home"), {
        mode: "rotation",
        title: `Rotations ${m.home_name} (Domicile)`,
        data: ht.rotation_stats || {},
      });
      renderCourtDiagram(document.getElementById("h2h-rot-away"), {
        mode: "rotation",
        title: `Rotations ${m.away_name} (Extérieur)`,
        data: at.rotation_stats || {},
      });
    }
    ensureMap();
  };

  const matchMapBox = document.getElementById("match-mini-map");
  let mapMounted = false;
  const ensureMap = () => {
    if (mapMounted || !matchMapBox) return;
    mapMounted = true;
    const mPts = [];
    const mRoutes = [];
    const vGeo = data.venue;
    const hcGeo = data.home_club_geo;
    const acGeo = data.away_club_geo;
    if (hcGeo?.latitude && hcGeo?.longitude) {
      mPts.push({
        kind: "club_home",
        color: "#DC4A23",
        strokeColor: "#FFFFFF",
        radius: 9.5,
        latitude: hcGeo.latitude,
        longitude: hcGeo.longitude,
        title: `Domicile · ${m.home_name}`,
        subtitle: `${hcGeo.name} (${hcGeo.city || ""})`,
        popupHtml: `<div class="map-pop-card"><div class="map-pop-kicker" style="color:#DC4A23">Club Domicile</div><div class="map-pop-title">${esc(hcGeo.name)}</div><div class="map-pop-foot"><span>${esc(hcGeo.city || "")}</span><a href="/clubs/${hcGeo.id}" data-link class="map-pop-cta">Fiche club →</a></div></div>`,
      });
    }
    if (vGeo?.latitude && vGeo?.longitude) {
      mPts.push({
        kind: "venue",
        color: "#F59E0B",
        strokeColor: "#0B192C",
        radius: 10,
        latitude: vGeo.latitude,
        longitude: vGeo.longitude,
        title: `Salle · ${vGeo.name}`,
        subtitle: `${vGeo.postal_code || ""} ${vGeo.city || ""}`,
        popupHtml: `<div class="map-pop-card"><div class="map-pop-kicker" style="color:#D97706">Lieu du match</div><div class="map-pop-title">${esc(vGeo.name)}</div><div class="map-pop-foot"><span>${esc(vGeo.city || "")}</span><a href="/venues/${vGeo.id}" data-link class="map-pop-cta">Fiche salle →</a></div></div>`,
      });
    }
    if (acGeo?.latitude && acGeo?.longitude) {
      mPts.push({
        kind: "club_away",
        color: "#38BDF8",
        strokeColor: "#FFFFFF",
        radius: 9.5,
        latitude: acGeo.latitude,
        longitude: acGeo.longitude,
        title: `Extérieur · ${m.away_name}`,
        subtitle: `${acGeo.name} (${acGeo.city || ""})`,
        popupHtml: `<div class="map-pop-card"><div class="map-pop-kicker" style="color:#0284C7">Club Visiteur</div><div class="map-pop-title">${esc(acGeo.name)}</div><div class="map-pop-foot"><span>${esc(acGeo.city || "")}</span><a href="/clubs/${acGeo.id}" data-link class="map-pop-cta">Fiche club →</a></div></div>`,
      });
      const dest = vGeo?.latitude ? vGeo : hcGeo;
      if (dest?.latitude && dest?.longitude) {
        mRoutes.push({ from: [acGeo.longitude, acGeo.latitude], to: [dest.longitude, dest.latitude], color: "#38BDF8" });
      }
    }
    renderGeoMap(matchMapBox, {
      entityType: "mixed",
      mixedPoints: mPts,
      routes: mRoutes,
      compact: true,
      height: 300,
      legendItems: [
        { color: "#F59E0B", label: "Gymnase" },
        { color: "#DC4A23", label: "Domicile" },
        { color: "#38BDF8", label: "Visiteur" },
      ],
    });
  };

  let simMounted = false;
  let simCleanup = null;
  const ensureSim = () => {
    if (simMounted) return;
    simMounted = true;
    simCleanup = mountMatchSimulation(document.getElementById("match-simulation-mount"), data);
  };

  const activateTab = bindEntityTabs(root, initialTab, (key) => {
    if (key === "h2h") ensureH2h();
    if (key === "simulation") ensureSim();
  });

  if (initialTab === "h2h") ensureH2h();
  if (initialTab === "simulation") ensureSim();

  root.querySelectorAll("[data-open-set]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const sIdx = Number(btn.getAttribute("data-open-set"));
      activateTab("sets");
      root.querySelectorAll("#match-set-tabs .tab-btn").forEach((b, i) => b.classList.toggle("active", i === sIdx));
      showSet(sIdx);
    });
  });
  document.getElementById("summary-goto-sim")?.addEventListener("click", () => activateTab("simulation"));
  document.getElementById("summary-goto-h2h")?.addEventListener("click", () => activateTab("h2h"));

  return () => {
    destroyMap(matchMapBox);
    if (typeof simCleanup === "function") simCleanup();
  };
}

/* ── PLAYER-MATCH DEEP DIVE VIEW (/matches/:matchId/players/:personId) ──── */
export async function renderPlayerMatchDetailView(root, matchId, personId) {
  const data = await apiGet(`/api/matches/${matchId}/players/${personId}`);
  const m = data.match;
  const p = data.player;
  const st = data.stats;
  const pmReportCtx = {
    entityType: "match",
    entityId: m.id,
    entityLabel: `${m.code} · ${p.full_name}`,
    season: m.season || "",
  };
  setReportContext(pmReportCtx);
  const posStatsMap = {};
  (data.position_stats || []).forEach((ps) => {
    posStatsMap[String(ps.position)] = ps;
  });

  root.innerHTML = `
    ${breadcrumbs([
      { label: "Accueil", href: "/" },
      { label: "Matchs", href: "/matches" },
      { label: m.code, href: `/matches/${m.id}` },
      { label: p.full_name },
    ])}

    <section class="entity-hero">
      <div class="entity-hero-grid">
        <div class="entity-hero-identity">
          <div style="background:rgba(255,255,255,0.1);border-radius:14px;padding:6px;display:flex;align-items:center;justify-content:center">
            ${jerseySvgHtml({
              number: p.jersey ?? "?",
              playerName: p.full_name,
              clubName: p.club_name || p.team_name || "",
              colors: p.club_colors || [],
              isLibero: p.is_libero,
              isCaptain: p.is_captain,
            })}
          </div>
          <div>
            <div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:4px">
              <span class="eyebrow" style="color:#FDE68A;margin:0">Performance Individuelle · ${esc(m.code)}</span>
              ${p.is_captain ? `<span class="badge badge-amber">Capitaine</span>` : ""}
              ${p.is_libero ? `<span class="badge badge-blue">Libéro</span>` : ""}
              ${st.pro?.is_mvp ? `<span class="badge badge-amber">★ MVP du match</span>` : ""}
              ${st.pro?.official_position ? `<span class="badge" style="background:rgba(255,255,255,0.16);color:#fff">${esc(st.pro.official_position)} (LNV)</span>` : ""}
              ${p.estimated_role ? roleBadgeHtml(p.estimated_role, p.role_confidence, p.secondary_role, { short: false }) : ""}
            </div>
            <h1 class="entity-hero-title"><a href="/players/${p.person_id}" data-link style="text-decoration:underline">${esc(p.full_name)}</a></h1>
            <p style="margin:4px 0 0;color:rgba(255,255,255,0.85);font-size:13.5px">
              <strong>${esc(p.team_name || "")}</strong> vs ${esc(p.opponent_name || "")} · Score final <strong class="mono">${m.home_sets}-${m.away_sets}</strong> (${(m.set_scores || []).join(", ")})
              · ${fmtDate(m.date)}
            </p>
            <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">
              <a href="/matches/${m.id}" class="btn btn-sm btn-primary" data-link>← Retour au match</a>
              <a href="/players/${p.person_id}" class="btn btn-sm btn-ghost" data-link>Fiche carrière joueur →</a>
            </div>
          </div>
        </div>

        <div class="entity-hero-aside">
          <div class="hero-stat-chip">
            <div class="hero-stat-chip-label">Présence Terrain</div>
            <div class="hero-stat-chip-val">${p.is_libero ? "Libéro" : st.court_presence_pct !== null && st.court_presence_pct !== undefined ? fmtPct(st.court_presence_pct) : "—"}</div>
            <div class="hero-stat-chip-sub">${st.sets_played} sets (${st.sets_started} tit. · ${st.sets_subbed_in} ent.) ${st.court_time_minutes ? `· ~${st.court_time_minutes}m` : ""}</div>
          </div>
          <div class="hero-stat-chip">
            <div class="hero-stat-chip-label">Efficacité Service</div>
            <div class="hero-stat-chip-val">${fmtPct(st.break_point_pct)}</div>
            <div class="hero-stat-chip-sub">${st.points_won_serving} BP / ${st.serves_attempted} srv · Max ${st.max_service_run} srv</div>
          </div>
          <div class="hero-stat-chip">
            <div class="hero-stat-chip-label">Différentiel +/-</div>
            <div class="hero-stat-chip-val">${st.on_court_point_diff > 0 ? `+${st.on_court_point_diff}` : st.on_court_point_diff}</div>
            <div class="hero-stat-chip-sub">${st.on_court_points_for} pour · ${st.on_court_points_against} contre</div>
          </div>
        </div>
      </div>
      ${heroUtilityBarHtml(data.ffvb_links?.items, pmReportCtx, { ffvbTitle: m.organizer_code === "AALNV" ? "Sources LNV & FFVB" : "Source FFVB" })}
    </section>

    <div class="kpi-strip">
      <div class="kpi-box"><div class="kpi-label">Sets joués / complétés</div><div class="kpi-val">${st.sets_played} / ${st.sets_completed}</div><div class="kpi-sub">${st.sets_started} titularisations · ${st.sets_subbed_in} entrées</div></div>
      <div class="kpi-box"><div class="kpi-label">Tours au service</div><div class="kpi-val">${st.service_turns}</div><div class="kpi-sub">Moy. ${st.avg_service_run ?? "—"} srv/tour · ${st.runs_3_plus} séries ≥3</div></div>
      <div class="kpi-box"><div class="kpi-label">Money Time (≥20 pts)</div><div class="kpi-val">${st.money_time_bp ?? 0} / ${st.money_time_serves ?? 0}</div><div class="kpi-sub">BP / Services en fin de set</div></div>
      <div class="kpi-box"><div class="kpi-label">Clutch (Balles Set/Match)</div><div class="kpi-val">${(st.serves_for_sp_converted ?? 0) + (st.serves_for_mp_converted ?? 0)} / ${(st.serves_for_sp ?? 0) + (st.serves_for_mp ?? 0)}</div><div class="kpi-sub">Sauvées : ${(st.serves_under_sp_saved ?? 0) + (st.serves_under_mp_saved ?? 0)}</div></div>
    </div>

    <div class="stack">
      ${
        st.pro
          ? `<div class="card">
              <div class="card-header">
                <div>
                  <h2 class="card-title">Statistiques DataVolley (LNV Pro)</h2>
                  <p class="card-subtitle">Scouting officiel du match${st.pro.official_position ? ` · Poste : ${esc(st.pro.official_position)}` : ""}</p>
                </div>
                <span class="badge badge-navy">DataVolley</span>
              </div>
              <div class="kpi-strip" style="margin-bottom:${Object.keys(st.pro.per_set || {}).length ? "12px" : "0"}">
                <div class="kpi-box"><div class="kpi-label">Points / BP / G-P</div><div class="kpi-val">${st.pro.points_total ?? 0}</div><div class="kpi-sub">BP : ${st.pro.break_points ?? 0} · G-P : ${st.pro.gain_loss != null ? (st.pro.gain_loss > 0 ? `+${st.pro.gain_loss}` : st.pro.gain_loss) : "—"}</div></div>
                <div class="kpi-box"><div class="kpi-label">Attaque</div><div class="kpi-val">${st.pro.att_pct != null ? fmtPct(st.pro.att_pct) : "—"}</div><div class="kpi-sub">${st.pro.att_points ?? 0}/${st.pro.att_total ?? 0} pts · ${st.pro.att_errors ?? 0} fau · ${st.pro.att_blocked ?? 0} blk</div></div>
                <div class="kpi-box"><div class="kpi-label">Réception Pos% (Exc%)</div><div class="kpi-val">${st.pro.rec_pos_pct != null ? fmtPct(st.pro.rec_pos_pct) : "—"}</div><div class="kpi-sub">Exc : ${st.pro.rec_exc_pct != null ? fmtPct(st.pro.rec_exc_pct) : "—"} · ${st.pro.rec_total ?? 0} réc (${st.pro.rec_errors ?? 0} fau)</div></div>
                <div class="kpi-box"><div class="kpi-label">Service &amp; Contre</div><div class="kpi-val">${st.pro.serve_aces ?? 0} ace(s) · ${st.pro.block_points ?? 0} blk</div><div class="kpi-sub">${st.pro.serve_total ?? 0} services (${st.pro.serve_errors ?? 0} fautes)</div></div>
              </div>
              ${(() => {
                const perSet = Object.entries(st.pro.per_set || {}).sort((a, b) => Number(a[0]) - Number(b[0]));
                if (!perSet.length) return "";
                return `<div class="table-wrap"><table class="data-table">
                  <thead><tr><th>Set</th><th class="num">Pts</th><th class="num">BP</th><th class="num">G-P</th><th class="num">Srv (Fau/Ace)</th><th class="num">Réc (Fau/Pos%/Exc%)</th><th class="num">Att (Fau/Blk/Pts/%)</th><th class="num">Blk</th></tr></thead>
                  <tbody>${perSet
                    .map(
                      ([sk, sv]) => `<tr>
                        <td class="mono"><strong>Set ${esc(sk)}</strong></td>
                        <td class="num mono"><strong>${sv.points ?? sv.points_total ?? 0}</strong></td>
                        <td class="num mono">${sv.bp ?? sv.break_points ?? 0}</td>
                        <td class="num mono">${sv.gain_loss != null ? (sv.gain_loss > 0 ? `+${sv.gain_loss}` : sv.gain_loss) : "—"}</td>
                        <td class="num mono">${sv.serve_tot ?? sv.serve_total ?? 0} (${sv.serve_err ?? sv.serve_errors ?? 0}/${sv.serve_ace ?? sv.serve_aces ?? 0})</td>
                        <td class="num mono">${sv.rec_tot ?? sv.rec_total ?? 0} (${sv.rec_err ?? sv.rec_errors ?? 0}/${sv.rec_pos_pct != null ? fmtPct(sv.rec_pos_pct, 0) : "—"}/${sv.rec_exc_pct != null ? fmtPct(sv.rec_exc_pct, 0) : "—"})</td>
                        <td class="num mono">${sv.att_tot ?? sv.att_total ?? 0} (${sv.att_err ?? sv.att_errors ?? 0}/${sv.att_blk ?? sv.att_blocked ?? 0}/${sv.att_pts ?? sv.att_points ?? 0}/${sv.att_pct != null ? fmtPct(sv.att_pct, 0) : "—"})</td>
                        <td class="num mono"><strong>${sv.block_pts ?? sv.block_points ?? 0}</strong></td>
                      </tr>`
                    )
                    .join("")}</tbody>
                </table></div>`;
              })()}
            </div>`
          : ""
      }
      <!-- 1. Présence terrain set par set -->
      <div class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Présence sur le terrain set par set</h2>
            <p class="card-subtitle">Intervalles d'activité par rallye, positions de départ, entrées/sorties et différentiel +/- par set</p>
          </div>
        </div>
        <div id="pm-presence-chart"></div>
      </div>

      <!-- 2. Séries de service -->
      <div class="grid-2">
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Chronologie des tours de service</h2>
              <p class="card-subtitle">Services tentés et break points gagnés à chaque passage au service</p>
            </div>
          </div>
          <div id="pm-turns-chart"></div>
        </div>
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Distribution des séries de service</h2>
              <p class="card-subtitle">Longueur des passages au service (${st.zero_point_turns} tour(s) à 0 BP)</p>
            </div>
          </div>
          <div id="pm-run-dist-chart"></div>
        </div>
      </div>

      <!-- 3. Résultats par rotation sur le terrain -->
      <div class="grid-2">
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Performance par rotation (Zones I–VI)</h2>
              <p class="card-subtitle">Ratio gagnés / perdus en prenant en compte chaque rotation jouée</p>
            </div>
          </div>
          <div id="pm-positions-court"></div>
        </div>
        <div class="card">
          <div class="card-header"><h2 class="card-title">Détail chiffré par rotation (P1–P6)</h2></div>
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>Rot.</th><th class="num">Échanges</th><th class="num">Gagnés-Perdus</th><th class="num">Ratio G/P</th><th class="num">Win%</th><th class="num">+/-</th><th class="num">BP / Srv</th></tr></thead>
              <tbody>
                ${(data.position_stats || [])
                  .map((ps) => {
                    const diff = ps.point_diff ?? ((ps.points_won || 0) - (ps.points_lost || 0));
                    const ratioTxt =
                      ps.win_loss_ratio !== null && ps.win_loss_ratio !== undefined
                        ? Number(ps.win_loss_ratio).toFixed(2)
                        : "—";
                    const srvTxt =
                      ps.serves_attempted > 0
                        ? `<strong>${ps.break_points}</strong>/${ps.serves_attempted} (${fmtPct(ps.break_point_pct, 0)})`
                        : "—";
                    return `
                  <tr>
                    <td class="mono"><strong>P${ps.position}</strong></td>
                    <td class="num mono">${ps.rallies_played ?? 0}</td>
                    <td class="num mono">${ps.points_won ?? 0}-${ps.points_lost ?? 0}</td>
                    <td class="num mono"><strong>${ratioTxt}</strong></td>
                    <td class="num mono">${fmtPct(ps.win_pct)}</td>
                    <td class="num mono">${diff > 0 ? `+${diff}` : diff}</td>
                    <td class="num mono">${srvTxt}</td>
                  </tr>`;
                  })
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <!-- 4. Mouvements & Rôle détecté -->
      <div class="grid-2">
        <div class="card">
          <div class="card-header"><h2 class="card-title">Remplacements &amp; Sanctions (${(data.substitutions || []).length} / ${(data.sanctions || []).length})</h2></div>
          ${
            (data.substitutions || []).length
              ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Set</th><th>Mouvement</th><th>Pos.</th><th>Partenaire</th><th class="num">Score</th></tr></thead><tbody>
                  ${data.substitutions
                    .map(
                      (sb) => `<tr>
                        <td class="mono">Set ${sb.set_number}</td>
                        <td><span class="badge ${sb.direction === "IN" ? "badge-mint" : "badge-amber"}">${sb.direction === "IN" ? "Entrée ↗" : "Sortie ↙"}</span></td>
                        <td class="mono">P${sb.position}</td>
                        <td>${sb.partner_person_id ? `<a href="/matches/${m.id}/players/${sb.partner_person_id}" class="link-strong" data-link>#${sb.partner_jersey ?? "?"} ${esc(sb.partner_name || "")}</a>` : `#${sb.partner_jersey ?? "?"}`}</td>
                        <td class="num mono">${sb.team_score ?? "?"}-${sb.opponent_score ?? "?"}</td>
                      </tr>`
                    )
                    .join("")}
                </tbody></table></div>`
              : `<p class="card-subtitle">Aucun remplacement impliquant ce joueur.</p>`
          }
        </div>
        <div class="card">
          <div class="card-header"><h2 class="card-title">Justification du poste sur ce match</h2></div>
          ${
            (p.role_evidence_details?.signals || []).length
              ? `<ul class="role-signal-list">
                  ${p.role_evidence_details.signals
                    .map(
                      (s) => `<li><strong>${esc(s.label)}</strong> <span class="mono badge">poids ${s.weight}</span><br><span style="color:var(--ink-soft)">${esc(s.detail || "")}</span></li>`
                    )
                    .join("")}
                </ul>`
              : `<p class="card-subtitle">Poste estimé : ${p.estimated_role ? roleBadgeHtml(p.estimated_role, p.role_confidence, p.secondary_role, { short: false }) : "Indéterminé"}</p>`
          }
        </div>
      </div>
    </div>
  `;

  renderPlayerPresenceTimelineChart(document.getElementById("pm-presence-chart"), data.set_presence || [], p.is_libero);
  renderPlayerServiceTurnsChart(document.getElementById("pm-turns-chart"), data.service_turns || []);

  const dist = st.service_run_distribution || {};
  const keys = Object.keys(dist).map(Number).filter((k) => k >= 1).sort((a, b) => a - b);
  const distItems = keys.map((k) => ({
    label: k === 1 ? "1 service (0 BP)" : `${k} services (+${k - 1} BP)`,
    value: dist[String(k)] || 0,
    color: k === 1 ? "#64748B" : k <= 2 ? "#1E5EB8" : k <= 4 ? "#DC4A23" : "#D48806",
  }));
  renderBarChart(document.getElementById("pm-run-dist-chart"), distItems, { suffix: " tours" });

  renderCourtDiagram(document.getElementById("pm-positions-court"), {
    mode: "player_match",
    data: posStatsMap,
  });
}
