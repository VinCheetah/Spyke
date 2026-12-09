// Detailed, Tabbed & Visual Entity Profile Views for Spyke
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
  genderBadge,
  jerseySvgHtml,
  levelBadgeHtml,
  navigate,
  renderEntityTabs,
  roleBadgeHtml,
  roleLabel,
  selectOptions,
  statusBadge,
  volleyLoaderHtml,
} from "/static/api.js";
import { heroUtilityBarHtml, setReportContext } from "/static/error_report_ui.js";
import {
  renderBarChart,
  renderCourtDiagram,
  renderDonutChart,
  renderLineChart,
  renderPlayerLevelTimelineChart,
  renderPlayerMatchesBarChart,
  renderStandingsEvolutionChart,
} from "/static/charts.js";
import { bindFollowButtons, followButtonHtml } from "/static/auth_ui.js";
import { destroyMap, renderGeoMap } from "/static/map.js";

function multiRolePills(person, activeRole) {
  const pills = [];
  if (person.is_player) {
    pills.push(
      `<a href="/players/${person.id}" data-link class="badge ${activeRole === "player" ? "badge-clay" : ""}" style="${activeRole === "player" ? "" : "background:rgba(255,255,255,0.14);color:#fff"}">Joueur</a>`
    );
  }
  if (person.is_coach) {
    pills.push(
      `<a href="/coaches/${person.id}" data-link class="badge ${activeRole === "coach" ? "badge-blue" : ""}" style="${activeRole === "coach" ? "" : "background:rgba(255,255,255,0.14);color:#fff"}">Coach / Staff</a>`
    );
  }
  if (person.is_referee) {
    pills.push(
      `<a href="/referees/${person.id}" data-link class="badge ${activeRole === "referee" ? "badge-mint" : ""}" style="${activeRole === "referee" ? "" : "background:rgba(255,255,255,0.14);color:#fff"}">Arbitre</a>`
    );
  }
  return pills.join(" ");
}

function buildMatchMapData(matches, { roleLabelFn = null } = {}) {
  const points = [];
  const venueStats = new Map();
  (matches || []).forEach((m) => {
    if (m.latitude === null || m.latitude === undefined || m.longitude === null || m.longitude === undefined) return;
    const won = m.won === true;
    const lost = m.won === false;
    const col = won ? "#137A3D" : lost ? "#C81E1E" : "#1E5EB8";
    const resBadge = won
      ? `<span class="badge badge-mint">V</span>`
      : lost
        ? `<span class="badge badge-red">D</span>`
        : "";
    const placeName = m.venue_name || m.venue_city || "Terrain";
    const opp = m.opponent_name || (m.away_name ? `${m.home_name} vs ${m.away_name}` : "Match");
    const extraRole = roleLabelFn ? roleLabelFn(m) : "";
    const itemHtml = `
      <div style="padding:6px 0;border-bottom:1px solid var(--border);display:flex;justify-content:space-between;align-items:center;gap:8px;font-size:12px">
        <div style="min-width:0">
          <div style="font-weight:700;color:var(--navy);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(opp)}</div>
          <div style="font-size:11px;color:var(--ink-muted)">${fmtDate(m.date)} · ${esc(m.level_short || m.division || "")}${extraRole ? ` · ${esc(extraRole)}` : ""}</div>
        </div>
        <div style="display:flex;align-items:center;gap:5px;flex-shrink:0">
          <span class="mono" style="font-weight:700">${esc(m.score || "—")}</span>
          ${resBadge}
          <a href="/matches/${m.match_id}" data-link class="map-pop-cta">→</a>
        </div>
      </div>
    `;
    const popupHtml = `
      <div class="map-pop-card">
        <div class="map-pop-kicker" style="color:${col}">${esc(m.level_label || m.division || "")} · ${fmtDate(m.date)}</div>
        <div class="map-pop-title">${esc(opp)}</div>
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
          <span class="map-pop-score">${esc(m.score || "—")}</span>
          ${resBadge}
        </div>
        <div class="map-pop-muted" style="margin-bottom:6px">${esc(placeName)} (${esc(m.venue_city || "")})</div>
        <div class="map-pop-foot">
          <span class="mono">${esc(m.code)}</span>
          <a href="/matches/${m.match_id}" data-link class="map-pop-cta">Ouvrir le match →</a>
        </div>
      </div>
    `;
    points.push({
      kind: "match",
      color: col,
      strokeColor: "#FFFFFF",
      radius: 7.5,
      won: m.won,
      venue_name: placeName,
      city: m.venue_city || "",
      latitude: m.latitude,
      longitude: m.longitude,
      title: `${opp} (${m.score || "—"})`,
      subtitle: `${fmtDate(m.date)} · ${placeName}`,
      popupHtml,
      itemHtml,
    });

    const vKey = `${placeName}|${m.venue_city || ""}`;
    const prev = venueStats.get(vKey) || { name: placeName, city: m.venue_city || "", total: 0, wins: 0, losses: 0, venue_id: m.venue_id };
    prev.total += 1;
    if (won) prev.wins += 1;
    if (lost) prev.losses += 1;
    venueStats.set(vKey, prev);
  });
  const venuesList = [...venueStats.values()].sort((a, b) => b.total - a.total);
  return { points, venuesList };
}

function renderStandingsTableHtml(standings, { isProvisional = false, compact = false } = {}) {
  if (!standings?.length) {
    return `<p class="empty-state" style="padding:20px">Aucun classement disponible pour cette poule.</p>`;
  }
  return `
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px">
      <div style="display:flex;align-items:center;gap:8px">
        <span class="badge ${isProvisional ? "badge-amber" : "badge-mint"}">
          ${isProvisional ? "Classement provisoire" : "Classement officiel / complet"}
        </span>
      </div>
      <span style="font-size:12px;color:var(--ink-muted)">Barème FFVB (3 pts 3-0/3-1 · 2 pts 3-2 · 1 pt 2-3)</span>
    </div>
    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th>#</th>
            <th>Équipe</th>
            <th class="num">Pts</th>
            <th class="num">MJ</th>
            <th class="num">V-D</th>
            <th class="num">Sets</th>
            ${compact ? "" : `<th class="num">Points</th><th class="num">BP%</th><th class="num">FBSO%</th><th>Forme</th>`}
          </tr>
        </thead>
        <tbody>
          ${standings
            .map((r) => {
              const rowCls = [
                r.is_highlighted ? "row-highlighted" : "",
                r.rank === 1 ? "row-leader" : "",
              ]
                .filter(Boolean)
                .join(" ");
              const formHtml = (r.form || [])
                .map((f) => `<span class="form-dot ${f === "V" ? "form-dot-v" : "form-dot-d"}">${f}</span>`)
                .join("");
              return `
                <tr class="${rowCls}">
                  <td class="mono"><strong>${r.rank}</strong></td>
                  <td>
                    <div style="display:flex;align-items:center;gap:8px">
                      ${clubAvatarHtml(r.club_name || r.team_name, r.club_logo_url, r.club_colors, "sm")}
                      <div>
                        <a href="/teams/${r.team_season_id}" class="link-strong" data-link>${esc(r.team_name)}</a>
                        ${!compact && r.club_id ? `<div style="font-size:11px;color:var(--ink-muted)"><a href="/clubs/${r.club_id}" data-link>${esc(r.club_name || "")}</a></div>` : ""}
                      </div>
                    </div>
                  </td>
                  <td class="num mono"><strong>${r.ranking_points}</strong></td>
                  <td class="num mono">${r.matches_played}</td>
                  <td class="num mono">${r.wins}-${r.losses}</td>
                  <td class="num mono">${r.sets_won}:${r.sets_lost}</td>
                  ${
                    compact
                      ? ""
                      : `<td class="num mono">${r.points_for}:${r.points_against}</td>
                         <td class="num mono">${fmtPct(r.break_point_pct)}</td>
                         <td class="num mono">${fmtPct(r.immediate_sideout_pct)}</td>
                         <td><div class="form-dots">${formHtml || "—"}</div></td>`
                  }
                </tr>`;
            })
            .join("")}
        </tbody>
      </table>
    </div>
  `;
}

function renderBracketMatchCardHtml(m, { extraClass = "", label = "" } = {}) {
  const hWin = m.winner_team_id && m.winner_team_id === m.home_team_id;
  const aWin = m.winner_team_id && m.winner_team_id === m.away_team_id;
  const hasWinner = Boolean(m.winner_team_id);
  const hKey = m.home_key || (m.home_team_id ? `ts:${m.home_team_id}` : "");
  const aKey = m.away_key || (m.away_team_id ? `ts:${m.away_team_id}` : "");
  const hBye = !m.home_team_id;
  const aBye = !m.away_team_id;
  const setChips = (m.set_scores || [])
    .slice(0, 5)
    .map((sc) => `<span class="bracket-set-chip">${esc(sc)}</span>`)
    .join("");
  return `
    <a href="/matches/${m.id}"
       class="bracket-match ${extraClass}"
       data-link
       data-match-id="${m.id}"
       ${m.feeds_match_id ? `data-feeds-match-id="${m.feeds_match_id}"` : ""}>
      ${label ? `<div style="padding:3px 10px;background:var(--bg-subtle);font-size:10.5px;font-weight:700;color:var(--navy);border-bottom:1px solid var(--border)">${esc(label)}</div>` : ""}
      <div class="bracket-team ${hWin ? "is-winner" : hasWinner ? "is-loser" : ""} ${hBye ? "is-bye" : ""}" ${hKey ? `data-team-key="${esc(hKey)}"` : ""}>
        <span class="bracket-team-name">
          ${hBye ? "" : clubAvatarHtml(m.home_name, m.home_logo_url, m.home_colors || [], "sm")}
          <span style="overflow:hidden;text-overflow:ellipsis">${esc(m.home_name)}</span>
        </span>
        <span class="bracket-score">${m.home_sets ?? "—"}</span>
      </div>
      <div class="bracket-team ${aWin ? "is-winner" : hasWinner ? "is-loser" : ""} ${aBye ? "is-bye" : ""}" ${aKey ? `data-team-key="${esc(aKey)}"` : ""}>
        <span class="bracket-team-name">
          ${aBye ? "" : clubAvatarHtml(m.away_name, m.away_logo_url, m.away_colors || [], "sm")}
          <span style="overflow:hidden;text-overflow:ellipsis">${esc(m.away_name)}</span>
        </span>
        <span class="bracket-score">${m.away_sets ?? "—"}</span>
      </div>
      <div class="bracket-match-foot">
        <span class="mono">${esc(m.code)}${m.date ? ` · ${fmtDate(m.date).slice(0, 5)}` : ""}</span>
        ${setChips ? `<span class="bracket-set-chips">${setChips}</span>` : `<span>${m.status === "SCHEDULED" ? "À venir" : ""}</span>`}
      </div>
    </a>
  `;
}

function renderBracketSectionTreeHtml(sec) {
  const rounds = sec.rounds || [];
  if (!rounds.length) return "";
  const champ = sec.champion || null;
  const thirdM = sec.third_place_match || null;
  return `
    <div class="bracket-section" data-bracket-section="${esc(sec.key || "")}">
      ${
        champ
          ? `<div class="bracket-champion-banner">
              <span>🏆</span>
              ${clubAvatarHtml(champ.team_name, champ.club_logo_url, champ.club_colors || [], "sm")}
              <span>Vainqueur : ${champ.team_season_id ? `<a href="/teams/${champ.team_season_id}" data-link style="color:inherit;text-decoration:underline">${esc(champ.team_name)}</a>` : esc(champ.team_name)}</span>
            </div>`
          : ""
      }
      <div class="bracket-tree-wrap">
        <div class="bracket-tree">
          <svg class="bracket-connectors" aria-hidden="true"></svg>
          ${rounds
            .map(
              (rd) => `
            <div class="bracket-round">
              <div class="bracket-round-title">${esc(rd.label)} (${(rd.matches || []).length})</div>
              <div class="bracket-col-slots">
                ${(rd.matches || []).map((m) => renderBracketMatchCardHtml(m)).join("")}
              </div>
            </div>`
            )
            .join("")}
        </div>
      </div>
      ${
        thirdM
          ? `<div class="bracket-third-wrap">
              <div class="bracket-third-card">
                ${renderBracketMatchCardHtml(thirdM, { label: thirdM.placement_label || "🥉 Petite Finale (3e – 4e)" })}
              </div>
            </div>`
          : ""
      }
    </div>
  `;
}

function renderBracketHtml(rounds, sections = null) {
  if (sections && sections.length) {
    const mainSecs = sections.filter((s) => s.tier === "main");
    const classSecs = sections.filter((s) => s.tier !== "main");
    const mainHtml = (mainSecs.length ? mainSecs : [sections[0]])
      .map(
        (sec) => `
        <div style="margin-bottom:8px">
          ${mainSecs.length > 1 ? `<h3 style="margin:0 0 8px;font-size:14px;color:var(--navy)">${esc(sec.title)}</h3>` : ""}
          ${renderBracketSectionTreeHtml(sec)}
        </div>`
      )
      .join("");

    const remainingSecs = mainSecs.length ? classSecs : sections.slice(1);
    let classHtml = "";
    if (remainingSecs.length === 1) {
      const cs = remainingSecs[0];
      classHtml = `
        <div class="bracket-class-box">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
            <h3 style="margin:0;font-size:14px;color:var(--navy)">${esc(cs.title)}</h3>
          </div>
          ${renderBracketSectionTreeHtml(cs)}
        </div>
      `;
    } else if (remainingSecs.length > 1) {
      const uid = `bc-${Math.random().toString(36).slice(2, 7)}`;
      classHtml = `
        <div class="bracket-class-box" data-bracket-class-tabs="${uid}">
          <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px;margin-bottom:10px">
            <h3 style="margin:0;font-size:14px;color:var(--navy)">Tableaux de classement (${remainingSecs.length})</h3>
            <div class="tour-pills-bar" style="margin-bottom:0">
              ${remainingSecs
                .map(
                  (cs, idx) => `
                <button type="button" class="pool-pill ${idx === 0 ? "active" : ""}" data-class-target="${uid}-${idx}">
                  ${esc(cs.title.replace("Tableau de classement ", "").replace("Tableau ", ""))}
                </button>`
                )
                .join("")}
            </div>
          </div>
          ${remainingSecs
            .map(
              (cs, idx) => `
            <div data-class-panel="${uid}-${idx}" style="${idx === 0 ? "" : "display:none"}">
              ${renderBracketSectionTreeHtml(cs)}
            </div>`
            )
            .join("")}
        </div>
      `;
    }

    return `<div class="bracket-root">${mainHtml}${classHtml}</div>`;
  }

  if (!rounds?.length) return `<p class="empty-state" style="padding:20px">Aucun tableau détecté.</p>`;
  return `
    <div class="bracket-scroll">
      ${rounds
        .map(
          (rd) => `
        <div class="bracket-round">
          <div class="bracket-round-title">${esc(rd.label)} (${rd.matches.length})</div>
          ${rd.matches.map((m) => renderBracketMatchCardHtml(m)).join("")}
        </div>`
        )
        .join("")}
    </div>
  `;
}

function drawBracketConnectors(scopeEl) {
  if (!scopeEl) return;
  scopeEl.querySelectorAll(".bracket-tree").forEach((tree) => {
    const svg = tree.querySelector("svg.bracket-connectors");
    if (!svg) return;
    const treeRect = tree.getBoundingClientRect();
    if (treeRect.width === 0 || treeRect.height === 0) return;

    svg.setAttribute("viewBox", `0 0 ${treeRect.width} ${treeRect.height}`);
    const matchMap = new Map();
    tree.querySelectorAll(".bracket-match[data-match-id]").forEach((el) => {
      matchMap.set(el.getAttribute("data-match-id"), el);
    });

    const paths = [];
    tree.querySelectorAll(".bracket-match[data-feeds-match-id]").forEach((child) => {
      const targetId = child.getAttribute("data-feeds-match-id");
      const parent = matchMap.get(targetId);
      if (!parent) return;
      const cRect = child.getBoundingClientRect();
      const pRect = parent.getBoundingClientRect();
      const x1 = cRect.right - treeRect.left;
      const y1 = cRect.top + cRect.height / 2 - treeRect.top;
      const x2 = pRect.left - treeRect.left;
      const y2 = pRect.top + pRect.height / 2 - treeRect.top;
      if (x2 <= x1) return;
      const midX = (x1 + x2) / 2;
      const d = `M ${x1.toFixed(1)} ${y1.toFixed(1)} H ${midX.toFixed(1)} V ${y2.toFixed(1)} H ${x2.toFixed(1)}`;
      paths.push(
        `<path class="bracket-connector-path" data-from-match="${esc(child.getAttribute("data-match-id"))}" data-to-match="${esc(targetId)}" d="${d}" />`
      );
    });
    svg.innerHTML = paths.join("");
  });
}

function bindBracketInteractions(scopeEl) {
  if (!scopeEl) return;
  // Classification section switcher pills
  scopeEl.querySelectorAll("[data-bracket-class-tabs]").forEach((box) => {
    box.querySelectorAll("[data-class-target]").forEach((btn) => {
      if (btn.dataset.boundClass) return;
      btn.dataset.boundClass = "1";
      btn.addEventListener("click", () => {
        const tgt = btn.getAttribute("data-class-target");
        box.querySelectorAll("[data-class-target]").forEach((b) => {
          b.classList.toggle("active", b.getAttribute("data-class-target") === tgt);
        });
        box.querySelectorAll("[data-class-panel]").forEach((p) => {
          p.style.display = p.getAttribute("data-class-panel") === tgt ? "" : "none";
        });
        requestAnimationFrame(() => drawBracketConnectors(box));
      });
    });
  });

  // Hover team path highlighting across the whole bracket
  scopeEl.querySelectorAll(".bracket-root, .bracket-scroll").forEach((br) => {
    if (br.dataset.boundHover) return;
    br.dataset.boundHover = "1";
    const clearHighlights = () => {
      br.querySelectorAll(".is-team-highlight").forEach((el) => el.classList.remove("is-team-highlight"));
      br.querySelectorAll(".is-path-highlight").forEach((el) => el.classList.remove("is-path-highlight"));
      br.querySelectorAll(".bracket-connector-path.is-highlight").forEach((el) => el.classList.remove("is-highlight"));
    };
    br.addEventListener("mouseover", (ev) => {
      const teamRow = ev.target.closest?.(".bracket-team[data-team-key]");
      if (!teamRow) return;
      const tkey = teamRow.getAttribute("data-team-key");
      if (!tkey) return;
      clearHighlights();
      const matchedIds = new Set();
      br.querySelectorAll(`.bracket-team[data-team-key="${CSS.escape(tkey)}"]`).forEach((el) => {
        el.classList.add("is-team-highlight");
        const mCard = el.closest(".bracket-match");
        if (mCard) {
          mCard.classList.add("is-path-highlight");
          matchedIds.add(mCard.getAttribute("data-match-id"));
        }
      });
      br.querySelectorAll(".bracket-connector-path").forEach((p) => {
        if (matchedIds.has(p.getAttribute("data-from-match")) && matchedIds.has(p.getAttribute("data-to-match"))) {
          p.classList.add("is-highlight");
        }
      });
    });
    br.addEventListener("mouseleave", clearHighlights);
  });

  requestAnimationFrame(() => drawBracketConnectors(scopeEl));
}

function renderH2hMatrixHtml(matrix) {
  if (!matrix?.teams?.length) {
    return `<p class="empty-state" style="padding:20px">Matrice de confrontation indisponible pour ce format.</p>`;
  }
  const teams = matrix.teams;
  const cells = matrix.cells || {};
  return `
    <div class="table-wrap">
      <table class="h2h-table">
        <thead>
          <tr>
            <th class="h2h-team-col">Domicile ↓ \\ Extérieur →</th>
            ${teams
              .map((t, idx) => `<th title="${esc(t.team_name)}"><span class="mono" style="font-size:11px">#${idx + 1}</span><div style="font-size:10.5px;max-width:74px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(t.team_name)}</div></th>`)
              .join("")}
          </tr>
        </thead>
        <tbody>
          ${teams
            .map((ht, rIdx) => `
            <tr>
              <th class="h2h-team-col">
                <div style="display:flex;align-items:center;gap:6px">
                  <span class="mono" style="color:var(--ink-muted);width:18px">#${rIdx + 1}</span>
                  ${clubAvatarHtml(ht.team_name, ht.club_logo_url, ht.club_colors, "sm")}
                  <a href="/teams/${ht.team_season_id}" class="link-strong" data-link style="font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:140px">${esc(ht.team_name)}</a>
                </div>
              </th>
              ${teams
                .map((at) => {
                  if (ht.team_season_id === at.team_season_id) return `<td class="h2h-diag"></td>`;
                  const list = cells[`${ht.team_season_id}:${at.team_season_id}`] || [];
                  if (!list.length) return `<td style="color:var(--ink-muted)">·</td>`;
                  return `<td>${list
                    .map((m) => {
                      const cls = m.home_won === true ? "h2h-win" : m.home_won === false ? "h2h-loss" : "h2h-sched";
                      const lbl = m.home_sets !== null && m.away_sets !== null ? `${m.home_sets}-${m.away_sets}` : fmtDate(m.date).slice(0, 5);
                      return `<a href="/matches/${m.match_id}" data-link class="h2h-cell-link ${cls}" title="${esc(m.code)} · ${(m.set_scores || []).join(" ")}">${esc(lbl)}</a>`;
                    })
                    .join(" ")}</td>`;
                })
                .join("")}
            </tr>`)
            .join("")}
        </tbody>
      </table>
    </div>
  `;
}

function presenceBarHtml(pct, played = null, listed = null, minutes = null) {
  if (pct !== null && pct !== undefined && !Number.isNaN(Number(pct))) {
    const val = Math.min(100, Math.max(0, Number(pct)));
    const tip = minutes ? `${val.toFixed(1)}% · ${minutes} min sur le terrain` : `${val.toFixed(1)}% des échanges joués`;
    return `
      <span class="presence-cell" title="${esc(tip)}">
        <span class="mono" style="font-weight:700;min-width:44px;text-align:right">${val.toFixed(1)}%</span>
        <span class="presence-bar-track"><span class="presence-bar-fill" style="width:${val}%"></span></span>
      </span>
    `;
  }
  if (played !== null && listed !== null && listed > 0) {
    return `<span class="mono" style="color:var(--ink-muted);font-size:12px" title="Présence points n/d — ${played} matchs joués sur ${listed} feuilles">${played}/${listed} M</span>`;
  }
  return `<span style="color:var(--ink-muted)">—</span>`;
}

function resultBadgeHtml(row) {
  const lbl = row.result_label;
  if (!lbl) return `<span style="color:var(--ink-muted)">—</span>`;
  const r = row.final_rank ?? row.pool_rank;
  const prov = row.pool_is_provisional && row.final_rank === null;
  let cls = "";
  if (!prov && r === 1) cls = "badge-amber";
  else if (!prov && r !== null && r <= 3) cls = "badge-mint";
  else if (row.reached_phase_finale) cls = "badge-clay";
  else if (prov) cls = "";
  else cls = "badge-navy";
  return `<span class="badge ${cls}">${esc(lbl)}${prov ? " (prov.)" : ""}</span>`;
}

function renderSingleMatchCardHtml(sm, title = "") {
  if (!sm) return "";
  const homeWin = sm.winner_team_id && sm.winner_team_id === sm.home_team_id;
  const awayWin = sm.winner_team_id && sm.winner_team_id === sm.away_team_id;
  return `
    <div class="single-match-hero">
      <div class="single-match-meta">
        <span><strong>${esc(title || "Affiche unique")}</strong> · Match <a href="/matches/${sm.id}" data-link style="color:#FDE68A;text-decoration:underline">${esc(sm.code)}</a></span>
        <span>${fmtDate(sm.date)}${sm.time ? ` · ${esc(sm.time)}` : ""}${sm.venue_name ? ` · ${esc(sm.venue_name)}${sm.venue_city ? ` (${esc(sm.venue_city)})` : ""}` : ""}</span>
      </div>
      <div class="single-match-board">
        <div class="single-match-side ${homeWin ? "is-winner" : ""}">
          ${clubAvatarHtml(sm.home_name, sm.home_logo_url, sm.home_colors, "lg")}
          <div style="font-size:16px;font-weight:700;margin-top:4px">${sm.home_team_id ? `<a href="/teams/${sm.home_team_id}" data-link style="color:#fff">${esc(sm.home_name)}</a>` : esc(sm.home_name)}</div>
          ${homeWin ? `<span class="badge badge-amber">🏆 Vainqueur</span>` : ""}
        </div>
        <div class="single-match-scorebox">
          <div class="single-match-sets-big">${sm.home_sets ?? "—"} – ${sm.away_sets ?? "—"}</div>
          <div class="set-chips">${(sm.set_scores || []).map((s) => `<span class="set-chip" style="background:rgba(255,255,255,0.12);color:#fff;border-color:rgba(255,255,255,0.2)">${esc(s)}</span>`).join("")}</div>
          <div style="display:flex;gap:8px;margin-top:4px">
            <a href="/matches/${sm.id}" class="btn btn-sm btn-primary" data-link>Analyser le match →</a>
          </div>
        </div>
        <div class="single-match-side ${awayWin ? "is-winner" : ""}">
          ${clubAvatarHtml(sm.away_name, sm.away_logo_url, sm.away_colors, "lg")}
          <div style="font-size:16px;font-weight:700;margin-top:4px">${sm.away_team_id ? `<a href="/teams/${sm.away_team_id}" data-link style="color:#fff">${esc(sm.away_name)}</a>` : esc(sm.away_name)}</div>
          ${awayWin ? `<span class="badge badge-amber">🏆 Vainqueur</span>` : ""}
        </div>
      </div>
    </div>
  `;
}

function renderCdfMiniPoolHtml(mp) {
  return `
    <div class="cdf-mini-card">
      <div class="cdf-mini-head">
        <span>${mp.pool_id ? `<a href="/pools/${mp.pool_id}" data-link>${esc(mp.label || mp.pool_code)}</a>` : esc(mp.label || mp.pool_code)}</span>
        ${mp.pool_code ? `<span class="badge">${esc(mp.pool_code)}</span>` : ""}
      </div>
      <div class="table-wrap" style="border:none">
        <table class="data-table" style="font-size:12px">
          <thead><tr><th>#</th><th>Équipe</th><th class="num">Pts</th><th class="num">V-D</th><th class="num">Sets</th></tr></thead>
          <tbody>
            ${(mp.standings || [])
              .map(
                (s) => `
              <tr>
                <td class="mono" style="width:24px;color:var(--ink-muted)"><strong>${s.rank}</strong></td>
                <td>
                  <div style="display:flex;align-items:center;gap:6px">
                    ${clubAvatarHtml(s.team_name, s.club_logo_url, s.club_colors, "sm")}
                    <a href="/teams/${s.team_season_id}" class="link-strong" data-link style="font-size:12px">${esc(s.team_name)}</a>
                  </div>
                </td>
                <td class="num mono"><strong>${s.ranking_points}</strong></td>
                <td class="num mono">${s.wins}-${s.losses}</td>
                <td class="num mono">${s.sets_won}:${s.sets_lost}</td>
              </tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>
      ${
        (mp.matches || []).length
          ? `<div class="cdf-mini-matches">
              ${mp.matches
                .map(
                  (m) => `
                <a href="/matches/${m.id}" data-link style="display:flex;justify-content:space-between;gap:6px;text-decoration:none;color:var(--ink-soft)">
                  <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(m.home_name)} – ${esc(m.away_name)}</span>
                  <span class="mono" style="font-weight:700;color:var(--navy);flex-shrink:0">${m.home_sets ?? "—"}:${m.away_sets ?? "—"}</span>
                </a>`
                )
                .join("")}
            </div>`
          : ""
      }
    </div>
  `;
}

function renderCdfTournamentHtml(cdf) {
  if (!cdf) return "";
  const tours = cdf.preliminary_tours || [];
  const pf = cdf.phase_finale;
  const campaigns = cdf.club_campaigns || [];
  const defaultPhase = pf ? "pf" : (tours.length ? `tour:${tours[tours.length - 1].tour}` : "clubs");

  return `
    <div id="cdf-tourney-root">
      <div class="tour-pills-bar">
        ${pf ? `<button type="button" class="pool-pill ${defaultPhase === "pf" ? "active" : ""}" data-cdf-phase="pf">🏆 Phase Finale (${(pf.final_ranking || []).length} éq.)</button>` : ""}
        ${tours
          .map(
            (t) => `
          <button type="button" class="pool-pill ${defaultPhase === `tour:${t.tour}` ? "active" : ""}" data-cdf-phase="tour:${t.tour}">
            Tour ${t.tour} <span style="opacity:0.75;font-size:11px">(${t.pools_count} poules · ${t.teams_count} éq.)</span>
          </button>`
          )
          .join("")}
        <button type="button" class="pool-pill" data-cdf-phase="clubs">Bilan par club (${campaigns.length})</button>
      </div>
      <div id="cdf-phase-body"></div>
    </div>
  `;
}

function bindCdfTournamentEvents(root, cdf) {
  if (!cdf) return;
  const mount = root.querySelector("#cdf-phase-body");
  if (!mount) return;
  const tours = cdf.preliminary_tours || [];
  const pf = cdf.phase_finale;
  const campaigns = cdf.club_campaigns || [];

  const renderPhase = (key) => {
    root.querySelectorAll("[data-cdf-phase]").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-cdf-phase") === key);
    });
    if (key === "pf" && pf) {
      mount.innerHTML = `
        <div class="stack">
          ${
            (pf.final_ranking || []).length
              ? `<div class="card">
                  <div class="card-header">
                    <div>
                      <h2 class="card-title">Classement Final Officiel — Phase Finale</h2>
                      <p class="card-subtitle">Synthèse du brassage, des tableaux à élimination directe et des matchs de classement</p>
                    </div>
                  </div>
                  <div class="table-wrap">
                    <table class="data-table">
                      <thead><tr><th class="num">Rang</th><th>Club / Équipe</th><th class="num">MJ</th><th class="num">V-D</th><th class="num">Sets</th></tr></thead>
                      <tbody>
                        ${pf.final_ranking
                          .map(
                            (r) => `
                          <tr>
                            <td class="num mono"><strong>${r.rank <= 3 ? (r.rank === 1 ? "🥇" : r.rank === 2 ? "🥈" : "🥉") : ""} ${esc(r.label)}</strong></td>
                            <td>
                              <div style="display:flex;align-items:center;gap:8px">
                                ${clubAvatarHtml(r.team_name, r.club_logo_url, r.club_colors, "sm")}
                                <a href="/teams/${r.team_season_id}" class="link-strong" data-link>${esc(r.team_name)}</a>
                              </div>
                            </td>
                            <td class="num mono">${r.matches_played}</td>
                            <td class="num mono">${r.wins}-${r.losses}</td>
                            <td class="num mono">${r.sets_won}:${r.sets_lost}</td>
                          </tr>`
                          )
                          .join("")}
                      </tbody>
                    </table>
                  </div>
                </div>`
              : ""
          }
          ${
            (pf.brassage_pools || []).length
              ? `<div class="card">
                  <div class="card-header"><h2 class="card-title">1. Poules de brassage (${pf.brassage_pools.length})</h2></div>
                  <div class="cdf-mini-grid">${pf.brassage_pools.map(renderCdfMiniPoolHtml).join("")}</div>
                </div>`
              : ""
          }
          ${
            (pf.intermediate_pools || []).length
              ? `<div class="card">
                  <div class="card-header"><h2 class="card-title">2. Poules intermédiaires (${pf.intermediate_pools.length})</h2></div>
                  <div class="cdf-mini-grid">${pf.intermediate_pools.map(renderCdfMiniPoolHtml).join("")}</div>
                </div>`
              : ""
          }
          ${
            (pf.bracket_rounds || []).length || (pf.bracket_sections || []).length
              ? `<div class="card">
                  <div class="card-header">
                    <div>
                      <h2 class="card-title">Tableau à élimination directe &amp; Matchs de classement</h2>
                      <p class="card-subtitle">Arbre connecté des tours finaux et tableaux de classement (survolez une équipe pour suivre son parcours)</p>
                    </div>
                  </div>
                  ${renderBracketHtml(pf.bracket_rounds, pf.bracket_sections)}
                </div>`
              : ""
          }
          ${
            (pf.placement_pools || []).length
              ? `<div class="card">
                  <div class="card-header"><h2 class="card-title">Poules de classement (${pf.placement_pools.length})</h2></div>
                  <div class="cdf-mini-grid">${pf.placement_pools.map(renderCdfMiniPoolHtml).join("")}</div>
                </div>`
              : ""
          }
        </div>
      `;
      return;
    }
    if (key.startsWith("tour:")) {
      const tNum = Number(key.split(":")[1]);
      const tour = tours.find((x) => x.tour === tNum);
      if (!tour) return;
      mount.innerHTML = `
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Tour ${tour.tour} — Poules isolées (${tour.pools_count})</h2>
              <p class="card-subtitle">${tour.date ? `${fmtDate(tour.date)} · ` : ""}${tour.teams_count} équipes · ${tour.matches_played}/${tour.matches_total} matchs joués</p>
            </div>
          </div>
          <div class="cdf-mini-grid">${(tour.pools || []).map(renderCdfMiniPoolHtml).join("")}</div>
        </div>
      `;
      return;
    }
    // Clubs campaign table
    mount.innerHTML = `
      <div class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Parcours consolidé des ${campaigns.length} clubs</h2>
            <p class="card-subtitle">Une ligne unique par club engagé, triée par stade atteint et classement final</p>
          </div>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Club / Équipe</th><th>Parcours / Résultat</th><th class="num">Tours</th><th class="num">MJ</th><th class="num">V-D</th><th class="num">% Vic.</th><th class="num">Sets</th></tr></thead>
            <tbody>
              ${campaigns
                .map(
                  (cc) => `
                <tr>
                  <td>
                    <div style="display:flex;align-items:center;gap:8px">
                      ${clubAvatarHtml(cc.team_name, cc.club_logo_url, cc.club_colors, "sm")}
                      <div>
                        <a href="/teams/${cc.team_season_id}" class="link-strong" data-link>${esc(cc.team_name)}</a>
                        ${cc.club_id ? `<div style="font-size:11px;color:var(--ink-muted)"><a href="/clubs/${cc.club_id}" data-link>${esc(cc.club_name || "")}</a></div>` : ""}
                      </div>
                    </div>
                  </td>
                  <td>${resultBadgeHtml(cc)}</td>
                  <td class="num mono">${cc.tours_played}</td>
                  <td class="num mono">${cc.matches_played}</td>
                  <td class="num mono">${cc.wins}-${cc.losses}</td>
                  <td class="num mono">${fmtPct(cc.win_pct)}</td>
                  <td class="num mono">${cc.sets_won}:${cc.sets_lost}</td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    `;
  };

  root.querySelectorAll("[data-cdf-phase]").forEach((btn) => {
    btn.addEventListener("click", () => {
      renderPhase(btn.getAttribute("data-cdf-phase"));
      bindBracketInteractions(mount);
    });
  });
  const initPhase = pf ? "pf" : (tours.length ? `tour:${tours[tours.length - 1].tour}` : "clubs");
  renderPhase(initPhase);
  bindBracketInteractions(mount);
}

function renderClubResultRowHtml(t) {
  return `
    <a href="/teams/${t.id}" class="club-result-row" data-link>
      <div style="min-width:0">
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
          ${levelBadgeHtml(t.level_meta || t.division, { short: true })}
          <strong style="font-size:13px;color:var(--navy)">${esc(t.name)}</strong>
        </div>
        <div style="font-size:11.5px;color:var(--ink-muted);margin-top:3px">
          ${esc(t.category)} · ${esc(t.pool_code)}${t.is_cdf_consolidated && t.tours_played ? ` · ${t.tours_played} tour(s)` : ""}
        </div>
      </div>
      <div style="text-align:right;flex-shrink:0">
        <div>${resultBadgeHtml(t)}</div>
        <div class="mono" style="font-size:11.5px;color:var(--ink-soft);margin-top:3px">${t.wins}V–${t.losses}D · ${t.sets_won}:${t.sets_lost}</div>
      </div>
    </a>
  `;
}

function renderClubCompetitionResultsHtml(seasonsList) {
  if (!seasonsList || !seasonsList.length) {
    return `<div class="card empty-state">Aucun résultat en compétition disponible pour ces filtres.</div>`;
  }
  const sections = [
    { key: "seniors", title: "Championnats Seniors & Coupes (par niveau)" },
    { key: "cdf_jeunes", title: "Coupes & Challenges de France Jeunes (par âge)" },
    { key: "jeunes", title: "Championnats Jeunes Ligue & Comité (par âge)" },
    { key: "loisir_autres", title: "Compet'Lib, Loisirs, Vétérans & Autres" },
  ];
  return seasonsList
    .map((secSeason) => {
      const blocks = sections
        .map((s) => {
          const g = secSeason[s.key] || {};
          const masc = g.MASCULIN || [];
          const fem = g.FEMININ || [];
          const mix = g.MIXTE || [];
          if (!masc.length && !fem.length && !mix.length) return "";
          return `
            <div style="margin-top:14px">
              <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px">
                <h3 style="margin:0;font-size:14.5px;font-weight:700;color:var(--navy)">${esc(s.title)}</h3>
                <span class="badge">${masc.length + fem.length + mix.length}</span>
              </div>
              <div class="gender-split-grid">
                <div class="gender-col-card">
                  <div class="gender-col-head">${genderBadge("MASCULIN")} <span class="mono" style="font-size:11.5px;color:var(--ink-muted)">${masc.length} éq.</span></div>
                  <div class="club-result-list">
                    ${masc.length ? masc.map(renderClubResultRowHtml).join("") : `<div style="font-size:12px;color:var(--ink-muted);padding:8px 0">Aucune équipe masculine</div>`}
                  </div>
                </div>
                <div class="gender-col-card">
                  <div class="gender-col-head">${genderBadge("FEMININ")} <span class="mono" style="font-size:11.5px;color:var(--ink-muted)">${fem.length} éq.</span></div>
                  <div class="club-result-list">
                    ${fem.length ? fem.map(renderClubResultRowHtml).join("") : `<div style="font-size:12px;color:var(--ink-muted);padding:8px 0">Aucune équipe féminine</div>`}
                  </div>
                </div>
              </div>
              ${
                mix.length
                  ? `<div class="gender-col-card" style="margin-top:10px">
                      <div class="gender-col-head">${genderBadge("MIXTE")} <span class="mono" style="font-size:11.5px;color:var(--ink-muted)">${mix.length} éq.</span></div>
                      <div class="club-result-list">${mix.map(renderClubResultRowHtml).join("")}</div>
                    </div>`
                  : ""
              }
            </div>
          `;
        })
        .filter(Boolean)
        .join("");

      if (!blocks) return "";
      return `
        <div class="card">
          <div class="card-header" style="margin-bottom:4px">
            <div style="display:flex;align-items:center;gap:10px">
              <span class="badge badge-navy" style="font-size:13px">${esc(secSeason.season)}</span>
              <h2 class="card-title">Bilan sportif par compétition</h2>
            </div>
          </div>
          ${blocks}
        </div>
      `;
    })
    .filter(Boolean)
    .join("");
}

function matchPresenceCellHtml(r) {
  const listed = Number(r.player_matches_listed ?? 0);
  const played = Number(r.player_matches_played ?? 0);
  const teamMj = Number(r.team_matches_played ?? 0);
  const pct =
    r.match_presence_pct !== null && r.match_presence_pct !== undefined
      ? Math.min(100, Math.max(0, Number(r.match_presence_pct)))
      : teamMj > 0
        ? Math.min(100, Math.round((listed / teamMj) * 1000) / 10)
        : null;
  if (pct === null && listed <= 0) return `<span style="color:var(--ink-muted)">—</span>`;
  const valStr = pct !== null ? `${pct.toFixed(0)}%` : `${played} M`;
  const fracStr = teamMj > 0 ? `${listed}/${teamMj} M` : `${listed} feuilles`;
  const subParts = [];
  if (played < listed) {
    subParts.push(`${played} joué(s) · ${listed - played} DNP`);
  } else if (played > 0) {
    subParts.push(`${played} joué(s)`);
  }
  return `
    <div class="presence-stack" title="${esc(`${listed} feuille(s) de match sur ${teamMj || listed} match(s) d'équipe`)}">
      <div class="presence-top">
        <span class="presence-pct-val">${esc(valStr)}</span>
        <span class="presence-frac">${esc(fracStr)}</span>
      </div>
      ${
        pct !== null
          ? `<div class="presence-bar-track"><div class="presence-bar-fill is-match" style="width:${pct}%"></div></div>`
          : ""
      }
      ${subParts.length ? `<div class="presence-sub">${esc(subParts.join(" · "))}</div>` : ""}
    </div>
  `;
}

function courtPresenceCellHtml(r) {
  const pct = r.court_presence_pct;
  const setsPlayed = Number(r.player_sets_played ?? 0);
  const setsStarted = Number(r.player_sets_started ?? 0);
  const mins = r.court_time_minutes;
  const liberoM = Number(r.libero_matches ?? 0);

  if (pct !== null && pct !== undefined && !Number.isNaN(Number(pct))) {
    const val = Math.min(100, Math.max(0, Number(pct)));
    const subParts = [`${setsPlayed} set(s)`];
    if (mins !== null && mins !== undefined) subParts.push(`${Math.round(Number(mins))} min`);
    else if (setsStarted > 0) subParts.push(`${setsStarted} tit.`);
    return `
      <div class="presence-stack" title="${esc(`${val.toFixed(1)}% des échanges sur le terrain`)}">
        <div class="presence-top">
          <span class="presence-pct-val" style="color:var(--mint)">${val.toFixed(1)}%</span>
          <span class="presence-frac">${setsPlayed}s</span>
        </div>
        <div class="presence-bar-track"><div class="presence-bar-fill is-court" style="width:${val}%"></div></div>
        <div class="presence-sub">${esc(subParts.join(" · "))}</div>
      </div>
    `;
  }
  if (liberoM > 0) {
    return `
      <div class="presence-stack">
        <div class="presence-top">
          <span class="badge badge-blue" style="padding:1px 6px;font-size:10.5px">Libéro</span>
          <span class="presence-frac">${setsPlayed}s</span>
        </div>
        <div class="presence-sub">${liberoM} match(s) libéro</div>
      </div>
    `;
  }
  if (setsPlayed > 0) {
    return `
      <div class="presence-stack">
        <div class="presence-top">
          <span class="presence-pct-val">${setsPlayed} set(s)</span>
        </div>
        <div class="presence-sub">Échanges n/d</div>
      </div>
    `;
  }
  return `<span class="presence-sub">${Number(r.player_matches_listed ?? 0) > 0 ? "Non entré" : "—"}</span>`;
}

function computePalmaresSummary(rows) {
  let titles = 0;
  let podiums = 0;
  let pf = 0;
  let totRal = 0;
  let totKral = 0;
  const courtPcts = [];
  let totListed = 0;
  let totTeamMj = 0;
  rows.forEach((r) => {
    if (r.final_rank === 1) titles += 1;
    if (r.final_rank !== null && r.final_rank !== undefined && Number(r.final_rank) <= 3) podiums += 1;
    if (r.reached_phase_finale) pf += 1;
    totRal += Number(r.rallies_played || 0);
    totKral += Number(r.match_rallies_known || 0);
    if (r.court_presence_pct !== null && r.court_presence_pct !== undefined) {
      courtPcts.push(Number(r.court_presence_pct));
    }
    totListed += Number(r.player_matches_listed || 0);
    totTeamMj += Number(r.team_matches_played || 0);
  });
  const avgCourt =
    totKral > 0
      ? Math.round((totRal / totKral) * 1000) / 10
      : courtPcts.length
        ? Math.round((courtPcts.reduce((a, b) => a + b, 0) / courtPcts.length) * 10) / 10
        : null;
  const avgMatch = totTeamMj > 0 ? Math.min(100, Math.round((totListed / totTeamMj) * 1000) / 10) : null;
  return {
    titles_count: titles,
    podiums_count: podiums,
    phase_finale_count: pf,
    avg_match_presence_pct: avgMatch,
    avg_court_presence_pct: avgCourt,
  };
}

function buildPlayerPalmaresInnerHtml(allRows, minTeamMatches = 3) {
  const rows = allRows.filter((r) => Number(r.team_matches_played || 0) >= minTeamMatches);
  const hiddenCount = allRows.length - rows.length;
  const ps = computePalmaresSummary(rows);
  const minOpts = [
    { value: 0, label: "Tous (≥ 0 M)" },
    { value: 1, label: "≥ 1 match d'équipe" },
    { value: 2, label: "≥ 2 matchs d'équipe" },
    { value: 3, label: "≥ 3 matchs d'équipe" },
    { value: 5, label: "≥ 5 matchs d'équipe" },
    { value: 10, label: "≥ 10 matchs d'équipe" },
  ];

  return `
    <div class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">Palmarès &amp; Parcours en compétitions (${rows.length}${hiddenCount ? ` / ${allRows.length}` : ""})</h2>
          <p class="card-subtitle">Classement de l'équipe, présence aux matchs et temps effectif sur le terrain (CDF Jeunes consolidées par campagne)</p>
        </div>
        <div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px">
          ${ps.titles_count ? `<span class="badge badge-amber">🥇 ${ps.titles_count} titre(s)</span>` : ""}
          ${ps.podiums_count ? `<span class="badge badge-mint">🏅 ${ps.podiums_count} podium(s)</span>` : ""}
          ${ps.phase_finale_count ? `<span class="badge badge-clay">${ps.phase_finale_count} Phase(s) Finale(s) CDF</span>` : ""}
          ${ps.avg_match_presence_pct !== null ? `<span class="badge" title="Présence moyenne sur feuille de match">Feuille moy. ${fmtPct(ps.avg_match_presence_pct)}</span>` : ""}
          ${ps.avg_court_presence_pct !== null ? `<span class="badge badge-blue" title="Part moyenne des échanges joués sur le terrain">Terrain moy. ${fmtPct(ps.avg_court_presence_pct)}</span>` : ""}
          <label style="display:inline-flex;align-items:center;gap:5px;font-size:12px;color:var(--ink-soft)">
            <span>Min. matchs éq. :</span>
            <select id="palmares-min-matches" style="height:30px;border-radius:6px;border:1px solid var(--border-strong);padding:0 8px;background:var(--surface)">
              ${minOpts.map((o) => `<option value="${o.value}" ${o.value === minTeamMatches ? "selected" : ""}>${esc(o.label)}</option>`).join("")}
            </select>
          </label>
        </div>
      </div>
      ${
        hiddenCount > 0
          ? `<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;padding:8px 12px;margin-bottom:10px;border-radius:8px;background:var(--surface-alt);border:1px solid var(--border);font-size:12px;color:var(--ink-soft)">
              <span><strong>${hiddenCount}</strong> compétition(s) masquée(s) car l'équipe y a disputé moins de ${minTeamMatches} match(s).</span>
              <button type="button" class="btn btn-sm" id="palmares-show-all-btn">Tout afficher (${allRows.length})</button>
            </div>`
          : ""
      }
      ${
        rows.length
          ? `<div class="table-wrap">
              <table class="data-table">
                <thead>
                  <tr>
                    <th>Saison</th>
                    <th>Équipe / Compétition</th>
                    <th>Niveau</th>
                    <th>Résultat équipe</th>
                    <th class="num">Bilan Éq.</th>
                    <th>Présence matchs</th>
                    <th>Présence terrain</th>
                    <th class="num">BP%</th>
                  </tr>
                </thead>
                <tbody>
                  ${rows
                    .map(
                      (r) => `
                    <tr>
                      <td class="mono">${esc(r.season)}</td>
                      <td>
                        <div style="display:flex;align-items:center;gap:7px">
                          ${clubAvatarHtml(r.club_name || r.team_name, r.club_logo_url, r.club_colors, "sm")}
                          <div>
                            <a href="/teams/${r.team_season_id}" class="link-strong" data-link>${esc(r.is_cdf_consolidated ? r.competition_name : r.team_name)}</a>
                            <div style="font-size:11px;color:var(--ink-muted)">
                              <a href="/competitions/${r.competition_id}" data-link>${esc(r.competition_name)}</a>
                              ${r.is_cdf_consolidated ? ` · <span class="badge badge-clay" style="padding:1px 5px;font-size:10px">${r.tours_played} tour(s)</span>` : ""}
                            </div>
                          </div>
                        </div>
                      </td>
                      <td>${levelBadgeHtml(r.level_meta || r.division, { short: true })} <span style="font-size:11px;color:var(--ink-muted)">${esc(r.category)}</span></td>
                      <td>${resultBadgeHtml(r)}</td>
                      <td class="num mono">${r.team_wins}V–${r.team_losses}D</td>
                      <td>${matchPresenceCellHtml(r)}</td>
                      <td>${courtPresenceCellHtml(r)}</td>
                      <td class="num mono">${fmtPct(r.break_point_pct)}</td>
                    </tr>`
                    )
                    .join("")}
                </tbody>
              </table>
            </div>`
          : `<div class="empty-state" style="padding:20px">Aucune compétition ne satisfait ce filtre (minimum ${minTeamMatches} matchs d'équipe).</div>`
      }
    </div>
  `;
}

function renderPlayerPalmaresCardHtml(data, minTeamMatches = 3) {
  const allRows = data.palmares || [];
  if (!allRows.length) return "";
  return `<div id="player-palmares-mount">${buildPlayerPalmaresInnerHtml(allRows, minTeamMatches)}</div>`;
}

function bindPlayerPalmaresEvents(root, data) {
  const mount = root.querySelector("#player-palmares-mount");
  if (!mount) return;
  const allRows = data.palmares || [];
  const rerender = (minM) => {
    mount.innerHTML = buildPlayerPalmaresInnerHtml(allRows, minM);
    bindControls();
  };
  const bindControls = () => {
    mount.querySelector("#palmares-min-matches")?.addEventListener("change", (ev) => {
      rerender(Math.max(0, Number(ev.currentTarget.value) || 0));
    });
    mount.querySelector("#palmares-show-all-btn")?.addEventListener("click", () => {
      rerender(0);
    });
  };
  bindControls();
}

function renderProScoutingCardHtml(pro, { title = "Statistiques DataVolley (LNV Pro)", subtitle = "" } = {}) {
  if (!pro) return "";
  const gl = pro.gain_loss;
  return `
    <div class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">${esc(title)}</h2>
          <p class="card-subtitle">${esc(subtitle || `${pro.matches ?? 0} match(s) · ${pro.sets ?? 0} sets scoutés${pro.official_position ? ` · Poste officiel : ${pro.official_position}` : ""}`)}</p>
        </div>
        <div style="display:flex;gap:6px;align-items:center">
          ${pro.mvp_count > 0 ? `<span class="badge badge-amber">★ ${pro.mvp_count}× MVP</span>` : ""}
          <span class="badge badge-navy">DataVolley</span>
        </div>
      </div>
      <div class="kpi-strip" style="margin-bottom:0">
        <div class="kpi-box"><div class="kpi-label">Points / Set</div><div class="kpi-val">${pro.pts_per_set != null ? Number(pro.pts_per_set).toFixed(2) : (pro.points_total ?? 0)}</div><div class="kpi-sub">${pro.points_total ?? 0} pts (${pro.break_points ?? 0} BP · G-P ${gl != null ? (gl > 0 ? `+${gl}` : gl) : "—"})</div></div>
        <div class="kpi-box"><div class="kpi-label">Attaque % (Eff%)</div><div class="kpi-val">${pro.att_pct != null ? fmtPct(pro.att_pct) : "—"}</div><div class="kpi-sub">${pro.att_points ?? 0}/${pro.att_total ?? 0} pts · Eff ${pro.att_eff_pct != null ? fmtPct(pro.att_eff_pct) : "—"}</div></div>
        <div class="kpi-box"><div class="kpi-label">Réception Pos% (Exc%)</div><div class="kpi-val">${pro.rec_pos_pct != null ? fmtPct(pro.rec_pos_pct) : "—"}</div><div class="kpi-sub">Exc ${pro.rec_exc_pct != null ? fmtPct(pro.rec_exc_pct) : "—"} · ${pro.rec_total ?? 0} réc (${pro.rec_errors ?? 0}f)</div></div>
        <div class="kpi-box"><div class="kpi-label">Aces &amp; Contres</div><div class="kpi-val">${pro.serve_aces ?? 0} ace · ${pro.block_points ?? 0} blk</div><div class="kpi-sub">${pro.aces_per_set != null ? `${Number(pro.aces_per_set).toFixed(2)} ace/s` : `${pro.serve_total ?? 0} srv`} · ${pro.blocks_per_set != null ? `${Number(pro.blocks_per_set).toFixed(2)} blk/s` : ""}</div></div>
      </div>
    </div>
  `;
}

/* ── 1. PLAYER DETAIL (REBUILT) ───────────────────────────────────────────── */
export async function renderPlayerDetailView(root, id, query) {
  const season = query.get("season") || "";
  const teamSeasonId = query.get("team_season_id") || "";
  const activeTab = query.get("tab") || "overview";

  const data = await apiGet(`/api/players/${id}`, { season, team_season_id: teamSeasonId });
  const p = data.person;
  const sum = data.filtered_summary;
  const sen = data.seniority || {};
  const lvl = data.level_summary || {};
  const hasMultiSeason = (data.season_evolution || []).length > 1;
  const currentClub = (data.clubs || []).find((c) => c.is_current) || (data.clubs || [])[0] || null;
  const otherClubs = (data.clubs || []).filter((c) => !currentClub || c.id !== currentClub.id);

  const recentMatches = (data.matches || []).slice(0, 6);
  const mapInfo = buildMatchMapData(data.matches || []);
  const jerseys = data.jerseys || [];
  const ageEst = data.age_estimate || null;
  const hasProSeasons = (data.seasons || []).some((s) => s.pro);
  const hasProMatches = (data.matches || []).some((m) => m.pro);

  const maxCurr = lvl.max_level_current_season;
  const maxCareer = lvl.max_level_career;
  const playerReportCtx = {
    entityType: "player",
    entityId: id,
    entityLabel: p.full_name,
    season,
  };
  setReportContext(playerReportCtx);

  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Joueurs", href: "/players" }, { label: p.full_name }])}

    <section class="entity-hero">
      <div class="entity-hero-grid">
        <div class="entity-hero-identity">
          ${currentClub ? clubAvatarHtml(currentClub.name, currentClub.logo_url, currentClub.colors, "lg") : ""}
          <div>
            <div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:4px">
              <span class="eyebrow" style="color:#FDE68A;margin:0">${sum.pro ? "Fiche Joueur LNV / FFVB" : "Fiche Joueur FFVB"}</span>
              <span class="mono badge" style="background:rgba(255,255,255,0.14);color:#fff">Licence ${esc(p.licence || "N/A")}</span>
              ${sum.pro?.official_position ? `<span class="badge badge-navy">${esc(sum.pro.official_position)} LNV</span>` : ""}
              ${sum.pro?.mvp_count > 0 ? `<span class="badge badge-amber">★ ${sum.pro.mvp_count}× MVP</span>` : ""}
              ${p.estimated_role ? roleBadgeHtml(p.estimated_role, p.role_confidence, p.secondary_role, { short: false }) : ""}
              ${
                ageEst
                  ? `<span class="badge" style="background:rgba(16,185,129,0.22);color:#D1FAE5;border:1px solid rgba(16,185,129,0.4)" title="${esc(
                      `Estimation basée sur la participation en ${ageEst.source?.category || "Jeune"} (${ageEst.source?.season || ""}) · Année min. ${ageEst.min_birth_year}`
                    )}">Âge max ≤ ${ageEst.estimated_max_age} ans (né ≥ ${ageEst.min_birth_year})</span>`
                  : ""
              }
              ${multiRolePills(p, "player")}
            </div>
            <h1 class="entity-hero-title">${esc(p.full_name)}</h1>
            <div class="entity-hero-meta">
              ${
                currentClub
                  ? `<a href="/clubs/${currentClub.id}" data-link style="display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;background:rgba(255,255,255,0.14);font-size:12.5px;font-weight:700">
                      <span>Club actuel : ${esc(currentClub.name)}</span>
                      ${colorSwatches(currentClub.colors)}
                    </a>`
                  : ""
              }
              ${otherClubs
                .map(
                  (c) => `<a href="/clubs/${c.id}" data-link style="display:inline-flex;align-items:center;gap:5px;padding:3px 9px;border-radius:999px;background:rgba(255,255,255,0.07);color:rgba(255,255,255,0.8);font-size:12px">
                    ${clubAvatarHtml(c.name, c.logo_url, c.colors, "sm")}
                    <span>${esc(c.name)}</span>
                  </a>`
                )
                .join("")}
              ${jerseys[0] ? `<span class="badge" style="background:rgba(220,74,35,0.28);color:#FFE4DC">Maillot #${jerseys[0].number}</span>` : ""}
            </div>
          </div>
        </div>

        <div class="entity-hero-aside">
          <div class="hero-stat-chip">
            <div class="hero-stat-chip-label">Matchs &amp; Win Rate</div>
            <div class="hero-stat-chip-val">${sum.matches_played} MJ · ${fmtPct(sum.win_pct)}</div>
            <div class="hero-stat-chip-sub">${sum.wins}V – ${sum.losses}D (${sum.matches_listed} feuilles)</div>
          </div>
          <div class="hero-stat-chip">
            <div class="hero-stat-chip-label">Niveau Max (${esc(maxCurr?.season || "Saison")})</div>
            <div class="hero-stat-chip-val" style="margin-top:4px">${maxCurr ? levelBadgeHtml(maxCurr, { large: true }) : "—"}</div>
            ${
              lvl.is_career_higher && maxCareer
                ? `<div class="hero-stat-chip-sub" style="margin-top:4px">Carrière : <strong>${esc(maxCareer.label)}</strong> (${esc(maxCareer.season)})</div>`
                : `<div class="hero-stat-chip-sub" style="margin-top:4px">Plus haut niveau connu</div>`
            }
          </div>
          <div class="hero-stat-chip">
            <div class="hero-stat-chip-label">Ancienneté connue</div>
            <div class="hero-stat-chip-val" style="font-size:15px">${esc(sen.known_span_label || "—")}</div>
            <div class="hero-stat-chip-sub">${sen.first_match_date ? `1er match : ${fmtDate(sen.first_match_date)}` : ""}</div>
          </div>
          ${followButtonHtml("player", id, { label: p.full_name })}
        </div>
      </div>
      ${heroUtilityBarHtml([], playerReportCtx)}
    </section>

    <form class="filter-bar" id="player-filter-form">
      <div class="filter-field">
        <label>Saison</label>
        <select name="season">${selectOptions(data.filters.available_seasons, season, "Toutes saisons (Carrière)")}</select>
      </div>
      <div class="filter-field wide">
        <label>Équipe / Poule</label>
        <select name="team_season_id">${selectOptions(
          data.filters.available_teams.map((t) => ({
            value: t.team_season_id,
            label: `${t.season} · ${t.name} (${t.pool_code} — ${t.division})`,
          })),
          teamSeasonId,
          "Toutes équipes"
        )}</select>
      </div>
      <button type="submit" class="btn btn-primary">Appliquer</button>
      ${season || teamSeasonId ? `<a href="/players/${id}" class="btn" data-link>Réinitialiser</a>` : ""}
    </form>

    ${renderEntityTabs(
      [
        { key: "overview", label: "Synthèse" },
        { key: "stats", label: "Statistiques détaillées" },
        { key: "matches", label: "Tous les matchs", count: (data.matches || []).length },
        { key: "map", label: "Carte des matchs", count: mapInfo.venuesList.length },
        { key: "jerseys", label: "Maillots & Clubs", count: jerseys.length },
      ],
      activeTab
    )}

    <!-- TAB 1: OVERVIEW -->
    <div class="tab-panel" data-tab-panel="overview">
      <div class="kpi-strip">
        <div class="kpi-box">
          <div class="kpi-label">Matchs joués / listés</div>
          <div class="kpi-val">${sum.matches_played} / ${sum.matches_listed}</div>
          <div class="kpi-sub">${sum.sets_played} sets (${sum.sets_started} tit. · ${sum.sets_subbed_in} ent. · ${sum.matches_dnp ?? "—"} DNP)</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">Victoires (Win Rate)</div>
          <div class="kpi-val" style="color:var(--mint)">${fmtPct(sum.win_pct)}</div>
          <div class="kpi-sub">${sum.wins}V – ${sum.losses}D</div>
          <div class="wl-bar-track"><div class="wl-bar-fill" style="width:${Math.min(100, Math.max(0, Number(sum.win_pct || 0)))}%"></div></div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">Niveau max saison${lvl.is_career_higher ? " / carrière" : ""}</div>
          <div class="kpi-val" style="font-size:17px;margin-top:4px">${maxCurr ? levelBadgeHtml(maxCurr, { large: true }) : "—"}</div>
          <div class="kpi-sub">${lvl.is_career_higher && maxCareer ? `Max carrière : ${esc(maxCareer.label)} (${esc(maxCareer.season)})` : `Identique au max carrière`}</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">Efficacité Service (BP%)</div>
          <div class="kpi-val" style="color:var(--clay)">${fmtPct(sum.break_point_pct)}</div>
          <div class="kpi-sub">${sum.points_won_serving} BP / ${sum.serves_attempted} srv · Max ${sum.max_service_run} srv</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">Présence &amp; +/- Terrain</div>
          <div class="kpi-val">${sum.court_presence_pct !== null && sum.court_presence_pct !== undefined ? fmtPct(sum.court_presence_pct) : (sum.libero_matches > 0 ? "Libéro" : "—")}</div>
          <div class="kpi-sub">+/- : <strong style="color:${sum.on_court_point_diff >= 0 ? "var(--mint)" : "var(--red)"}">${sum.on_court_point_diff > 0 ? `+${sum.on_court_point_diff}` : sum.on_court_point_diff}</strong> · ${sum.court_time_minutes !== null && sum.court_time_minutes !== undefined ? `${sum.court_time_minutes} min` : "Durée n/d"}</div>
        </div>
      </div>

      <div class="stack">
        ${renderProScoutingCardHtml(sum.pro, { title: "Bilan DataVolley (LNV Pro)", subtitle: `${sum.pro?.matches ?? 0} match(s) pro · ${sum.pro?.sets ?? 0} sets scoutés${sum.pro?.official_position ? ` · Poste : ${sum.pro.official_position}` : ""}` })}
        ${renderPlayerPalmaresCardHtml(data)}

        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Chronologie des niveaux joués</h2>
              <p class="card-subtitle">Évolution chronologique entre les extrêmes de niveau (${esc(lvl.min_level_career?.short || "—")} → ${esc(lvl.max_level_career?.short || "—")}), colorée par victoire / défaite</p>
            </div>
          </div>
          <div id="player-level-timeline"></div>
        </div>

        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Aperçu rapide des derniers matchs</h2>
              <p class="card-subtitle">Les ${recentMatches.length} rencontres les plus récentes (du plus récent au plus ancien)</p>
            </div>
            <button type="button" class="btn btn-sm" id="player-goto-matches">Voir tous les matchs (${(data.matches || []).length}) →</button>
          </div>
          ${
            recentMatches.length
              ? `<div class="recent-match-strip">
              ${recentMatches
                .map(
                  (m) => `
                <div class="recent-match-tile ${m.won === true ? "is-win" : m.won === false ? "is-loss" : ""}">
                  <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
                    ${levelBadgeHtml({ label: m.level_short || m.division, tier: m.level_tier })}
                    <span class="mono" style="font-size:11.5px;color:var(--ink-muted)">${fmtDate(m.date)}</span>
                  </div>
                  <a href="/matches/${m.match_id}" data-link style="display:flex;align-items:center;justify-content:space-between;gap:8px">
                    <div style="display:flex;align-items:center;gap:7px;min-width:0">
                      ${clubAvatarHtml(m.opponent_name || "", m.opponent_logo_url, m.opponent_colors, "sm")}
                      <div style="min-width:0">
                        <div style="font-weight:700;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${m.is_home ? "vs" : "@"} ${esc(m.opponent_name || "Adversaire")}</div>
                        <div style="font-size:11px;color:var(--ink-muted)">${esc(m.team_name || "")} · #${m.jersey ?? "?"}</div>
                      </div>
                    </div>
                    <div style="text-align:right;flex-shrink:0">
                      <div class="mono" style="font-weight:700;font-size:15px">${esc(m.score || "—")}</div>
                      ${m.won === true ? `<span class="badge badge-mint">Victoire</span>` : m.won === false ? `<span class="badge badge-red">Défaite</span>` : ""}
                    </div>
                  </a>
                  <div style="font-size:11.5px;color:var(--ink-soft);display:flex;justify-content:space-between;align-items:center;border-top:1px dashed var(--border);padding-top:6px;gap:6px">
                    <span>${m.sets_played} set(s) · BP <strong>${m.points_won_serving}</strong>/${m.serves_attempted}</span>
                    <div style="display:flex;gap:5px;align-items:center">
                      ${m.has_detailed_stats ? `<a href="/matches/${m.match_id}/players/${id}" data-link class="badge badge-clay" style="font-weight:700">Stats match →</a>` : ""}
                    </div>
                  </div>
                </div>`
                )
                .join("")}
                </div>`
              : `<p class="empty-state" style="padding:18px">Aucun match enregistré.</p>`
          }
        </div>

        ${
          jerseys.length
            ? `<div class="card">
                <div class="card-header">
                  <div>
                    <h2 class="card-title">Maillots portés</h2>
                    <p class="card-subtitle">Mise en avant du maillot le plus récent et du numéro le plus utilisé</p>
                  </div>
                  <button type="button" class="btn btn-sm" id="player-goto-jerseys">Tous les maillots (${jerseys.length}) →</button>
                </div>
                <div class="jersey-showcase-grid">
                  ${jerseys
                    .slice(0, 4)
                    .map(
                      (j) => `
                    <div class="jersey-card ${j.is_most_recent || j.is_most_used ? "is-featured" : ""}">
                      <div style="display:flex;flex-wrap:wrap;gap:4px;justify-content:center">
                        ${j.is_most_recent ? `<span class="badge badge-clay">Plus récent</span>` : ""}
                        ${j.is_most_used ? `<span class="badge badge-navy">Plus utilisé</span>` : ""}
                        ${j.is_libero ? `<span class="badge badge-blue">Libéro</span>` : ""}
                      </div>
                      <div class="jersey-svg-wrap">
                        ${jerseySvgHtml({
                          number: j.number,
                          playerName: p.full_name,
                          clubName: j.club_name || "",
                          colors: j.club_colors || [],
                          isLibero: j.is_libero,
                        })}
                      </div>
                      <div style="display:flex;align-items:center;gap:6px;justify-content:center">
                        ${clubAvatarHtml(j.club_name || "", j.club_logo_url, j.club_colors, "sm")}
                        <strong style="font-size:12.5px">${esc(j.club_name || "Club")}</strong>
                      </div>
                      <div class="mono" style="font-size:11.5px;color:var(--ink-muted)">${j.matches} match(s) · ${esc((j.seasons || []).join(", "))}</div>
                    </div>`
                    )
                    .join("")}
                </div>
              </div>`
            : ""
        }
      </div>
    </div>

    <!-- TAB 2: DETAILED STATS -->
    <div class="tab-panel" data-tab-panel="stats">
      <div class="stack">
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Performance match par match</h2>
              <p class="card-subtitle">Visualisation chronologique match par match (cliquer une barre pour ouvrir la feuille)</p>
            </div>
            <select id="player-metric-select" style="height:34px;border-radius:7px;border:1px solid var(--border-strong);padding:0 10px;font-family:inherit;font-size:13px">
              <option value="points_won_serving">Break Points au service (BP)</option>
              <option value="break_point_pct">Efficacité Service (BP%)</option>
              <option value="court_presence_pct">Présence sur le terrain (%)</option>
              <option value="on_court_point_diff">Différentiel +/- sur le terrain</option>
              <option value="max_service_run">Série max au service</option>
            </select>
          </div>
          <div id="player-match-bars-box"></div>
        </div>

        <div class="grid-2">
          <div class="card">
            <div class="card-header">
              <div>
                <h2 class="card-title">Performance par rotation (Zones I–VI)</h2>
                <p class="card-subtitle">Ratio gagnés / perdus en prenant en compte chaque rotation jouée sur le terrain</p>
              </div>
            </div>
            <div id="player-court-box"></div>
            ${(() => {
              const rots = Object.values(sum.rotation_stats || {}).sort((a, b) => (a.rotation_pos || 0) - (b.rotation_pos || 0));
              if (!rots.length) return "";
              return `<div class="table-wrap" style="margin-top:12px">
                <table class="data-table">
                  <thead><tr><th>Rot.</th><th class="num">Échanges</th><th class="num">Gagnés-Perdus</th><th class="num">Ratio G/P</th><th class="num">Win%</th><th class="num">+/-</th></tr></thead>
                  <tbody>${rots
                    .map((r) => {
                      const ratioTxt = r.win_loss_ratio !== null && r.win_loss_ratio !== undefined ? Number(r.win_loss_ratio).toFixed(2) : "—";
                      const diff = r.point_diff ?? ((r.points_won || 0) - (r.points_lost || 0));
                      return `<tr>
                        <td class="mono"><strong>P${r.rotation_pos}</strong></td>
                        <td class="num mono">${r.rallies_played}</td>
                        <td class="num mono">${r.points_won}-${r.points_lost}</td>
                        <td class="num mono"><strong>${ratioTxt}</strong></td>
                        <td class="num mono">${fmtPct(r.win_pct)}</td>
                        <td class="num mono">${diff > 0 ? `+${diff}` : diff}</td>
                      </tr>`;
                    })
                    .join("")}</tbody>
                </table>
              </div>`;
            })()}
          </div>

          <div class="card">
            <div class="card-header">
              <div>
                <h2 class="card-title">${hasMultiSeason ? "Évolution sur les saisons" : "Profil des tours au service"}</h2>
                <p class="card-subtitle">${hasMultiSeason ? "Progression BP%, victoires et volume de jeu" : "Répartition des séries de services"}</p>
              </div>
            </div>
            <div id="player-chart-box"></div>
          </div>
        </div>

        <div class="card">
          <div class="card-header"><h2 class="card-title">Indicateurs de jeu, clutch &amp; remplacements</h2></div>
          <div class="kpi-strip" style="margin-bottom:0">
            <div class="kpi-box"><div class="kpi-label">Titulaire tous sets</div><div class="kpi-val">${sum.matches_full_starter ?? "—"}</div><div class="kpi-sub">100% présent : ${sum.matches_ever_present ?? "—"}</div></div>
            <div class="kpi-box"><div class="kpi-label">Remplacements</div><div class="kpi-val">+${sum.subs_in ?? 0} / -${sum.subs_out ?? 0}</div><div class="kpi-sub">${sum.closed_subs ?? 0} fermés · Rempl. pur : ${sum.matches_sub_only ?? "—"}</div></div>
            <div class="kpi-box"><div class="kpi-label">Écart moyen à l'entrée</div><div class="kpi-val">${sum.avg_entry_score_diff !== null && sum.avg_entry_score_diff !== undefined ? (sum.avg_entry_score_diff > 0 ? `+${sum.avg_entry_score_diff}` : sum.avg_entry_score_diff) : "—"}</div><div class="kpi-sub">Sets complets : ${sum.sets_completed ?? 0}</div></div>
            <div class="kpi-box"><div class="kpi-label">Sous pression BDM</div><div class="kpi-val">${sum.serves_under_mp_saved ?? 0} / ${sum.serves_under_mp_pressure ?? 0}</div><div class="kpi-sub">Pour BDM : ${sum.serves_for_mp_converted ?? 0}/${sum.serves_for_mp ?? 0}</div></div>
            <div class="kpi-box"><div class="kpi-label">Money Time</div><div class="kpi-val">${sum.money_time_bp ?? 0} / ${sum.money_time_serves ?? 0}</div><div class="kpi-sub">Séries ≥3 srv : ${sum.runs_3_plus} · ≥5 : ${sum.runs_5_plus}</div></div>
          </div>
        </div>

        ${
          data.role_estimation
            ? `<div class="card">
                <div class="card-header">
                  <div>
                    <h2 class="card-title">Rôle tactique estimé — ${roleBadgeHtml(data.role_estimation.primary_role, data.role_estimation.confidence, data.role_estimation.secondary_role, { short: false })}</h2>
                    <p class="card-subtitle">Propagation multi-matchs &amp; recoupement (${data.role_estimation.matches_analyzed} match(s) analysés)</p>
                  </div>
                </div>
                <div class="grid-2">
                  <div>
                    ${Object.entries(data.role_estimation.role_scores || {})
                      .sort((a, b) => Number(b[1]) - Number(a[1]))
                      .map(
                        ([rk, val]) => `
                      <div class="layer-prob-row">
                        <span style="min-width:160px;font-size:12.5px;font-weight:600">${esc(roleLabel(rk))}</span>
                        <div class="layer-bar-track"><div class="layer-bar-fill" style="width:${Math.min(100, Math.round(Number(val) * 100))}%"></div></div>
                        <span class="mono" style="width:46px;text-align:right;font-size:12px">${Math.round(Number(val) * 100)}%</span>
                      </div>`
                      )
                      .join("")}
                  </div>
                  <div>
                    <div style="font-size:12.5px;color:var(--ink-soft);margin-bottom:8px"><strong>Par équipe :</strong></div>
                    <div style="display:flex;flex-wrap:wrap;gap:6px">
                      ${Object.entries(data.role_estimation.team_roles || {})
                        .map(
                          ([tsId, tr]) => `
                        <a href="/teams/${esc(tsId)}" data-link class="badge">Éq. #${esc(tsId)} · ${esc(roleLabel(tr.role, true))} (${Math.round(Number(tr.confidence || 0) * 100)}% · ${tr.matches}m)</a>`
                        )
                        .join("") || `<span class="badge">Données insuffisantes</span>`}
                    </div>
                  </div>
                </div>
              </div>`
            : ""
        }

        <div class="card">
          <div class="card-header"><h2 class="card-title">Parcours par saison &amp; équipe</h2></div>
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>Saison</th><th>Équipe &amp; Club</th><th>Poule / Niveau</th><th class="num">MJ/L</th><th class="num">Prés%</th><th class="num">Sets</th><th class="num">V-D</th><th class="num">BP / Srv</th><th class="num">BP%</th><th class="num">Max Srv</th><th class="num">+/-</th>${hasProSeasons ? `<th class="num">Pts (Pts/S)</th><th class="num">Att% / Réc%</th><th class="num">Ace / Blk</th>` : ""}</tr></thead>
              <tbody>
                ${data.seasons
                  .map(
                    (s) => `
                  <tr>
                    <td class="mono">${esc(s.season)}</td>
                    <td>
                      <div style="display:flex;align-items:center;gap:8px">
                        ${clubAvatarHtml(s.club_name || s.team_name, s.club_logo_url, s.club_colors, "sm")}
                        <div>
                          <a href="/teams/${s.team_season_id}" class="link-strong" data-link>${esc(s.team_name)}</a>
                          ${s.club_id ? `<div style="font-size:11px;color:var(--ink-muted)"><a href="/clubs/${s.club_id}" data-link>${esc(s.club_name)}</a></div>` : ""}
                        </div>
                      </div>
                    </td>
                    <td><a href="/pools/${s.pool_id}" data-link class="badge">${esc(s.pool_code)}</a> ${levelBadgeHtml(s.level_meta || s.division, { short: true })}</td>
                    <td class="num mono">${s.matches_played}/${s.matches_listed}</td>
                    <td class="num mono">${s.court_presence_pct !== null && s.court_presence_pct !== undefined ? fmtPct(s.court_presence_pct) : (s.libero_matches > 0 ? "Inconnu (L)" : "—")}</td>
                    <td class="num mono">${s.sets_played} (${s.sets_started})</td>
                    <td class="num mono">${s.wins}-${s.losses}</td>
                    <td class="num mono"><strong>${s.points_won_serving}</strong>/${s.serves_attempted}</td>
                    <td class="num mono">${fmtPct(s.break_point_pct)}</td>
                    <td class="num mono">${s.max_service_run} srv <span style="color:var(--ink-muted)">(+${s.max_bp_run ?? 0})</span></td>
                    <td class="num mono">${s.team_point_diff > 0 ? `+${s.team_point_diff}` : s.team_point_diff}</td>
                    ${hasProSeasons ? (s.pro ? `<td class="num mono"><strong>${s.pro.points_total ?? 0}</strong>${s.pro.pts_per_set != null ? ` (${Number(s.pro.pts_per_set).toFixed(1)})` : ""}</td><td class="num mono">${s.pro.att_pct != null ? fmtPct(s.pro.att_pct, 0) : "—"} / ${s.pro.rec_pos_pct != null ? fmtPct(s.pro.rec_pos_pct, 0) : "—"}</td><td class="num mono">${s.pro.serve_aces ?? 0} / ${s.pro.block_points ?? 0}</td>` : `<td class="num mono">—</td><td class="num mono">—</td><td class="num mono">—</td>`) : ""}
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>

    <!-- TAB 3: EXHAUSTIVE MATCH LOG -->
    <div class="tab-panel" data-tab-panel="matches">
      <div class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Liste exhaustive des matchs (${(data.matches || []).length})</h2>
            <p class="card-subtitle">Classés du plus récent au plus ancien</p>
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center">
            <input type="search" id="player-matches-search" placeholder="Filtrer adversaire, code, salle..." style="height:34px;border:1px solid var(--border-strong);border-radius:7px;padding:0 10px;font-size:13px" />
            <select id="player-matches-res" style="height:34px;border:1px solid var(--border-strong);border-radius:7px;padding:0 8px;font-size:13px">
              <option value="">Tous résultats</option>
              <option value="V">Victoires uniquement</option>
              <option value="D">Défaites uniquement</option>
            </select>
          </div>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Date</th><th>Match</th><th>Niveau / Poule</th><th>Équipe vs Adversaire</th><th>Score</th><th class="num">N°</th><th>Rôle</th><th class="num">Prés%</th><th class="num">Sets</th><th class="num">BP / Srv</th><th class="num">BP%</th><th class="num">+/-</th>${hasProMatches ? `<th>Stats Pro (DataVolley)</th>` : ""}<th>Analyse &amp; FFVB</th></tr></thead>
            <tbody id="player-matches-tbody"></tbody>
          </table>
        </div>
      </div>
    </div>

    <!-- TAB 4: PLAYER MATCH MAP -->
    <div class="tab-panel" data-tab-panel="map">
      <div class="map-layout">
        <div class="card" style="padding:12px">
          <div class="card-header" style="margin-bottom:8px">
            <div>
              <h2 class="card-title">Carte des matchs joués (${mapInfo.points.length})</h2>
              <p class="card-subtitle">Les matchs disputés dans la même salle sont regroupés avec compteur cliquable</p>
            </div>
          </div>
          <div id="player-matches-map" class="mini-map-box" style="height:490px"></div>
        </div>
        <div class="card">
          <div class="card-header"><h2 class="card-title">Salles visitées (${mapInfo.venuesList.length})</h2></div>
          <div style="max-height:470px;overflow-y:auto">
            ${
              mapInfo.venuesList.length
                ? mapInfo.venuesList
                    .map(
                      (v) => `
                  <div style="padding:8px 4px;border-bottom:1px solid var(--border);display:flex;justify-content:space-between;align-items:center;gap:8px">
                    <div style="min-width:0">
                      <div style="font-weight:700;font-size:13px">${v.venue_id ? `<a href="/venues/${v.venue_id}" class="link-strong" data-link>${esc(v.name)}</a>` : esc(v.name)}</div>
                      <div style="font-size:11.5px;color:var(--ink-muted)">${esc(v.city)}</div>
                    </div>
                    <div style="text-align:right;flex-shrink:0">
                      <span class="mono badge">${v.total} M</span>
                      <div class="mono" style="font-size:11px;color:var(--ink-soft)">${v.wins}V–${v.losses}D</div>
                    </div>
                  </div>`
                    )
                    .join("")
                : `<p class="empty-state" style="padding:20px">Aucune coordonnée disponible.</p>`
            }
          </div>
        </div>
      </div>
    </div>

    <!-- TAB 5: JERSEYS & CLUBS -->
    <div class="tab-panel" data-tab-panel="jerseys">
      <div class="stack">
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Collection des maillots (${jerseys.length})</h2>
              <p class="card-subtitle">Nom, club, couleurs officielles et numéro portés en compétition</p>
            </div>
          </div>
          <div class="jersey-showcase-grid">
            ${jerseys
              .map(
                (j) => `
              <div class="jersey-card ${j.is_most_recent || j.is_most_used ? "is-featured" : ""}">
                <div style="display:flex;flex-wrap:wrap;gap:4px;justify-content:center">
                  ${j.is_most_recent ? `<span class="badge badge-clay">Plus récent</span>` : ""}
                  ${j.is_most_used ? `<span class="badge badge-navy">Plus utilisé</span>` : ""}
                  ${j.is_libero ? `<span class="badge badge-blue">Libéro</span>` : ""}
                </div>
                <div class="jersey-svg-wrap">
                  ${jerseySvgHtml({
                    number: j.number,
                    playerName: p.full_name,
                    clubName: j.club_name || "",
                    colors: j.club_colors || [],
                    isLibero: j.is_libero,
                  })}
                </div>
                <div style="display:flex;align-items:center;gap:6px;justify-content:center">
                  ${clubAvatarHtml(j.club_name || "", j.club_logo_url, j.club_colors, "sm")}
                  ${j.club_id ? `<a href="/clubs/${j.club_id}" class="link-strong" data-link style="font-size:13px">${esc(j.club_name || "Club")}</a>` : `<strong style="font-size:13px">${esc(j.club_name || "Club")}</strong>`}
                </div>
                <div class="mono" style="font-size:11.5px;color:var(--ink-muted)">${j.matches} match(s) · ${esc((j.seasons || []).join(", "))}</div>
                ${j.last_date ? `<div style="font-size:11px;color:var(--ink-muted)">Dernier : ${fmtDate(j.last_date)}</div>` : ""}
              </div>`
              )
              .join("") || `<p class="empty-state" style="padding:18px">Aucun numéro enregistré.</p>`}
          </div>
        </div>

        <div class="card">
          <div class="card-header"><h2 class="card-title">Clubs fréquentés (${(data.clubs || []).length})</h2></div>
          <div class="grid-3">
            ${(data.clubs || [])
              .map(
                (c) => `
              <a href="/clubs/${c.id}" class="comp-prestige-card" data-link>
                <div style="display:flex;align-items:center;gap:12px">
                  ${clubAvatarHtml(c.name, c.logo_url, c.colors, "md")}
                  <div style="min-width:0">
                    <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                      <strong style="color:var(--navy)">${esc(c.name)}</strong>
                      ${c.is_current ? `<span class="badge badge-mint">Actuel</span>` : ""}
                    </div>
                    <div class="mono" style="font-size:11.5px;color:var(--ink-muted)">${esc(c.code_ffvb)} ${colorSwatches(c.colors)}</div>
                  </div>
                </div>
                <div style="display:flex;justify-content:space-between;font-size:12px;color:var(--ink-soft);border-top:1px solid var(--border);padding-top:8px">
                  <span>${c.matches_played} match(s)</span>
                  <span class="mono">${esc((c.seasons || []).join(", "))}</span>
                </div>
              </a>`
              )
              .join("")}
          </div>
        </div>
      </div>
    </div>
  `;

  document.getElementById("player-filter-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const fd = new FormData(ev.currentTarget);
    const pr = new URLSearchParams();
    if (fd.get("season")) pr.set("season", String(fd.get("season")));
    if (fd.get("team_season_id")) pr.set("team_season_id", String(fd.get("team_season_id")));
    navigate(`/players/${id}${pr.toString() ? `?${pr.toString()}` : ""}`);
  });

  // Render Level Timeline Chart
  renderPlayerLevelTimelineChart(document.getElementById("player-level-timeline"), data.matches || [], lvl.chart_levels || [], {
    onMatchClick: (mid) => navigate(`/matches/${mid}`),
  });

  // Render Detailed Stats charts
  const metricSel = document.getElementById("player-metric-select");
  const drawMatchBars = () => {
    renderPlayerMatchesBarChart(document.getElementById("player-match-bars-box"), data.matches || [], {
      metric: metricSel.value,
      onMatchClick: (mid) => navigate(`/matches/${mid}`),
    });
  };
  drawMatchBars();
  metricSel.addEventListener("change", drawMatchBars);

  renderCourtDiagram(document.getElementById("player-court-box"), {
    mode: "player",
    data: sum.rotation_stats || {},
  });

  if (hasMultiSeason) {
    renderLineChart(
      document.getElementById("player-chart-box"),
      data.season_evolution.map((s) => s.season),
      [
        { name: "BP%", color: "#DC4A23", values: data.season_evolution.map((s) => s.break_point_pct) },
        { name: "Victoires %", color: "#137A3D", values: data.season_evolution.map((s) => s.win_pct) },
      ],
      { ySuffix: "%" }
    );
  } else {
    const dist = sum.service_run_distribution || {};
    const keys = Object.keys(dist).map(Number).filter((k) => k >= 1).sort((a, b) => a - b);
    const items = keys.length
      ? keys.slice(0, 8).map((k) => ({
          label: k === 1 ? "1 service (0 BP)" : `${k} services (+${k - 1} BP)`,
          value: dist[String(k)] || 0,
          color: k === 1 ? "#64748B" : k <= 2 ? "#1E5EB8" : k <= 4 ? "#DC4A23" : "#D48806",
        }))
      : [
          { label: "1 service (0 BP)", value: sum.single_serve_turns ?? sum.zero_point_turns ?? 0, color: "#64748B" },
          { label: "2 services (+1 BP)", value: Math.max(0, (sum.service_turns || 0) - (sum.zero_point_turns || 0) - (sum.runs_3_plus || 0)), color: "#1E5EB8" },
          { label: "3+ services", value: sum.runs_3_plus || 0, color: "#DC4A23" },
        ];
    renderBarChart(document.getElementById("player-chart-box"), items, { suffix: " tours" });
  }

  // Exhaustive match log filterable table
  const mSearchEl = document.getElementById("player-matches-search");
  const mResEl = document.getElementById("player-matches-res");
  const mTbody = document.getElementById("player-matches-tbody");
  const renderMatchRows = () => {
    const qTxt = (mSearchEl.value || "").trim().toLowerCase();
    const rVal = mResEl.value;
    const filtered = (data.matches || []).filter((m) => {
      if (rVal === "V" && m.won !== true) return false;
      if (rVal === "D" && m.won !== false) return false;
      if (qTxt) {
        const hay = `${m.code} ${m.opponent_name || ""} ${m.team_name || ""} ${m.venue_name || ""} ${m.venue_city || ""} ${m.pool_code || ""} ${m.division || ""}`.toLowerCase();
        if (!hay.includes(qTxt)) return false;
      }
      return true;
    });
    mTbody.innerHTML = filtered.length
      ? filtered
          .map(
            (m) => `
          <tr>
            <td class="mono">${fmtDate(m.date)}</td>
            <td class="mono"><a href="/matches/${m.match_id}" class="link-strong" data-link>${esc(m.code)}</a></td>
            <td>${levelBadgeHtml({ label: m.level_short || m.division, tier: m.level_tier })} <a href="/pools/${m.pool_id}" data-link class="badge">${esc(m.pool_code)}</a></td>
            <td>
              <div style="display:flex;align-items:center;gap:7px">
                ${clubAvatarHtml(m.opponent_name || "", m.opponent_logo_url, m.opponent_colors, "sm")}
                <span><span style="font-weight:600">${esc(m.team_name || "")}</span> ${m.is_home ? "vs" : "@"} ${esc(m.opponent_name || "")}</span>
              </div>
            </td>
            <td class="mono"><strong>${esc(m.score || "—")}</strong> ${m.won === true ? `<span class="badge badge-mint">V</span>` : m.won === false ? `<span class="badge badge-red">D</span>` : ""}</td>
            <td class="num mono">${m.jersey ?? "—"}</td>
            <td class="mono">${m.estimated_role ? roleBadgeHtml(m.estimated_role, m.role_confidence, m.secondary_role) : "—"}</td>
            <td class="num mono">${m.is_libero ? "L" : m.court_presence_pct !== null && m.court_presence_pct !== undefined ? fmtPct(m.court_presence_pct) : "—"}</td>
            <td class="num mono">${m.sets_played} (${m.sets_started}/${m.sets_subbed_in})</td>
            <td class="num mono"><strong>${m.points_won_serving}</strong>/${m.serves_attempted}</td>
            <td class="num mono">${fmtPct(m.break_point_pct)}</td>
            <td class="num mono">${m.team_point_diff !== null && m.team_point_diff !== undefined ? (m.team_point_diff > 0 ? `+${m.team_point_diff}` : m.team_point_diff) : "—"}</td>
            ${hasProMatches ? `<td class="mono" style="white-space:nowrap">${m.pro ? `<strong>${m.pro.points_total ?? 0}p</strong>${m.pro.att_pct != null ? ` · ${fmtPct(m.pro.att_pct, 0)} Att` : ""}${m.pro.serve_aces ? ` · ${m.pro.serve_aces}a` : ""}${m.pro.block_points ? ` · ${m.pro.block_points}b` : ""}${m.pro.is_mvp ? ` <span class="badge badge-amber">★</span>` : ""}` : "—"}</td>` : ""}
            <td style="white-space:nowrap">
              ${m.has_detailed_stats ? `<a href="/matches/${m.match_id}/players/${id}" data-link class="btn btn-sm">Stats →</a>` : "—"}
            </td>
          </tr>`
          )
          .join("")
      : `<tr><td colspan="${hasProMatches ? 14 : 13}" class="empty-state">Aucun match ne correspond à ce filtre.</td></tr>`;
  };
  renderMatchRows();
  mSearchEl.addEventListener("input", renderMatchRows);
  mResEl.addEventListener("change", renderMatchRows);

  // Lazy-mount player map when Map tab is activated
  const mapBox = document.getElementById("player-matches-map");
  let mapMounted = false;
  const ensureMapMounted = () => {
    if (mapMounted || !mapBox) return;
    mapMounted = true;
    renderGeoMap(mapBox, {
      entityType: "mixed",
      mixedPoints: mapInfo.points,
      compact: true,
      height: 490,
      legendItems: [
        { color: "#137A3D", label: "Victoire" },
        { color: "#C81E1E", label: "Défaite" },
        { color: "#1E5EB8", label: "À venir / N/D" },
      ],
    });
  };

  const activateTab = bindEntityTabs(root, activeTab, (key) => {
    if (key === "map") ensureMapMounted();
  });
  if (activeTab === "map") ensureMapMounted();

  document.getElementById("player-goto-matches")?.addEventListener("click", () => activateTab("matches"));
  document.getElementById("player-goto-jerseys")?.addEventListener("click", () => activateTab("jerseys"));
  bindPlayerPalmaresEvents(root, data);
  bindFollowButtons(root);

  return () => destroyMap(mapBox);
}

function filterClubCompetitionResults(seasonsList, minMatches) {
  if (!seasonsList || !seasonsList.length || minMatches <= 0) return seasonsList || [];
  const buckets = ["seniors", "cdf_jeunes", "jeunes", "loisir_autres"];
  const genders = ["MASCULIN", "FEMININ", "MIXTE"];
  return seasonsList
    .map((sec) => {
      const nextSec = { season: sec.season, start_year: sec.start_year };
      let anyBucket = false;
      buckets.forEach((b) => {
        const gObj = sec[b] || {};
        const nextG = {};
        let anyG = false;
        genders.forEach((g) => {
          const kept = (gObj[g] || []).filter((t) => Number(t.matches_played || 0) >= minMatches);
          nextG[g] = kept;
          if (kept.length) anyG = true;
        });
        nextSec[b] = nextG;
        if (anyG) anyBucket = true;
      });
      return anyBucket ? nextSec : null;
    })
    .filter(Boolean);
}

/* ── 2. CLUB DETAIL (TABBED + RANKINGS + LOGOS) ───────────────────────────── */
export async function renderClubDetailView(root, id, query) {
  const season = query.get("season") || "";
  const gender = query.get("gender") || "";
  const category = query.get("category") || "";
  const division = query.get("division") || "";
  const minMatchesRaw = query.has("min_matches") ? query.get("min_matches") : "3";
  const minMatches = Math.max(0, Number(minMatchesRaw) || 0);
  const activeTab = query.get("tab") || "overview";

  const data = await apiGet(`/api/clubs/${id}`, { season, gender, category, division });
  const c = data.club;
  const ov = data.overall;
  const hasMultiSeason = (data.seasons || []).length > 1;
  const allTeams = data.teams || [];
  const visibleTeams = minMatches > 0 ? allTeams.filter((t) => Number(t.matches_played || 0) >= minMatches) : allTeams;
  const hiddenTeamsCount = allTeams.length - visibleTeams.length;
  const visibleCompResults = filterClubCompetitionResults(data.competition_results || [], minMatches);
  const clubMinOpts = [
    { value: "0", label: "Toutes (≥ 0 M)" },
    { value: "1", label: "≥ 1 match" },
    { value: "2", label: "≥ 2 matchs" },
    { value: "3", label: "≥ 3 matchs" },
    { value: "5", label: "≥ 5 matchs" },
    { value: "10", label: "≥ 10 matchs" },
  ];
  const clubReportCtx = {
    entityType: "club",
    entityId: id,
    entityLabel: c.name,
    season,
  };
  setReportContext(clubReportCtx);

  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Clubs", href: "/clubs" }, { label: c.name }])}

    <section class="entity-hero">
      <div class="entity-hero-grid">
        <div class="entity-hero-identity">
          ${clubAvatarHtml(c.name, c.logo_url, c.colors, "lg")}
          <div>
            <span class="eyebrow" style="color:#FDE68A">Club FFVB · ${esc(c.code_ffvb)}</span>
            <h1 class="entity-hero-title">${esc(c.name)} ${colorSwatches(c.colors)}</h1>
            <p style="margin:2px 0 0;color:rgba(255,255,255,0.8);font-size:13.5px">
              ${esc(c.city || "")} ${c.department ? `(${esc(c.department)} — ${esc(c.department_name || "")})` : ""}
              ${c.league_id ? `· Ligue <a href="/entities/${c.league_id}" data-link style="text-decoration:underline;color:#fff;font-weight:600">${esc(c.league_name)}</a>` : ""}
            </p>
          </div>
        </div>
        <div class="entity-hero-aside">
          ${
            ov
              ? `<div class="hero-stat-chip"><div class="hero-stat-chip-label">Équipes / Saisons</div><div class="hero-stat-chip-val">${ov.teams_count} / ${ov.seasons_played}</div><div class="hero-stat-chip-sub">Engagements</div></div>
                 <div class="hero-stat-chip"><div class="hero-stat-chip-label">Bilan Global</div><div class="hero-stat-chip-val">${ov.wins}V – ${ov.losses}D</div><div class="hero-stat-chip-sub">${fmtPct(ov.win_pct)} victoires</div></div>`
              : ""
          }
          ${c.website ? `<a href="${esc(c.website.startsWith("http") ? c.website : `https://${c.website}`)}" target="_blank" rel="noopener" class="btn btn-ghost">Site web ↗</a>` : ""}
          ${followButtonHtml("club", id, { label: c.name })}
        </div>
      </div>
      ${heroUtilityBarHtml(c.ffvb_links, clubReportCtx, { ffvbTitle: "Source FFVB" })}
    </section>

    <form class="filter-bar" id="club-filter-form">
      <div class="filter-field"><label>Saison</label><select name="season">${selectOptions(data.filters.available_seasons, season, "Toutes")}</select></div>
      <div class="filter-field"><label>Genre</label><select name="gender">${selectOptions(data.filters.available_genders, gender, "Tous")}</select></div>
      <div class="filter-field"><label>Catégorie</label><select name="category">${selectOptions(data.filters.available_categories, category, "Toutes")}</select></div>
      <div class="filter-field"><label>Division</label><select name="division">${selectOptions(data.filters.available_divisions, division, "Toutes")}</select></div>
      <div class="filter-field">
        <label>Min. matchs / éq.</label>
        <select name="min_matches">
          ${clubMinOpts.map((o) => `<option value="${o.value}" ${Number(o.value) === minMatches ? "selected" : ""}>${esc(o.label)}</option>`).join("")}
        </select>
      </div>
      <button type="submit" class="btn btn-primary">Filtrer</button>
    </form>

    ${renderEntityTabs(
      [
        { key: "overview", label: "Synthèse" },
        { key: "teams", label: "Équipes & Classements", count: visibleTeams.length },
        { key: "people", label: "Joueurs & Staff", count: data.top_players.length },
        { key: "matches", label: "Matchs & Carte", count: data.recent_matches.length },
        { key: "stats", label: "Évolution & Stats" },
      ],
      activeTab
    )}

    <div class="tab-panel" data-tab-panel="overview">
      ${
        ov
          ? `<div class="kpi-strip">
              <div class="kpi-box"><div class="kpi-label">Saisons / Équipes</div><div class="kpi-val">${ov.seasons_played} / ${ov.teams_count}</div><div class="kpi-sub">Total engagements</div></div>
              <div class="kpi-box"><div class="kpi-label">Matchs joués</div><div class="kpi-val">${ov.matches_played}</div><div class="kpi-sub">${ov.wins}V – ${ov.losses}D (${fmtPct(ov.win_pct)})</div></div>
              <div class="kpi-box"><div class="kpi-label">Ratio Sets</div><div class="kpi-val">${ov.sets_won} : ${ov.sets_lost}</div><div class="kpi-sub">Tie-breaks : ${ov.tiebreaks_won ?? 0}/${ov.tiebreaks_played ?? 0}</div></div>
              <div class="kpi-box"><div class="kpi-label">BP% Collectif</div><div class="kpi-val" style="color:var(--clay)">${fmtPct(ov.break_point_pct)}</div><div class="kpi-sub">FBSO% : ${fmtPct(ov.immediate_sideout_pct)}</div></div>
            </div>`
          : ""
      }

      ${
        hiddenTeamsCount > 0
          ? `<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;padding:9px 13px;margin-bottom:14px;border-radius:8px;background:var(--surface);border:1px solid var(--border);font-size:12.5px;color:var(--ink-soft)">
              <span><strong>${hiddenTeamsCount}</strong> équipe(s) masquée(s) dans les classements (&lt; ${minMatches} match(s) joué(s)).</span>
              <button type="button" class="btn btn-sm" id="club-show-all-teams">Tout afficher (${allTeams.length})</button>
            </div>`
          : ""
      }

      <div class="stack">
        ${renderClubCompetitionResultsHtml(visibleCompResults)}

        <div class="grid-2">
          <div class="card">
            <div class="card-header">
              <div>
                <h2 class="card-title">Localisation &amp; Gymnases</h2>
                <p class="card-subtitle">${esc(c.raw_address || `${c.postal_code || ""} ${c.city || ""}`)}</p>
              </div>
            </div>
            <div id="club-mini-map" class="mini-map-box"></div>
            <div style="display:flex;flex-wrap:wrap;gap:12px;margin-top:10px;font-size:12.5px;color:var(--ink-soft)">
              ${c.president ? `<span><strong>Président :</strong> ${esc(c.president)}</span>` : ""}
              ${c.correspondent ? `<span><strong>Correspondant :</strong> ${esc(c.correspondent)}</span>` : ""}
              ${c.email ? `<span><strong>Email :</strong> ${esc(c.email)}</span>` : ""}
              ${c.phone ? `<span><strong>Tél :</strong> ${esc(c.phone)}</span>` : ""}
            </div>
          </div>

          <div class="card">
            <div class="card-header">
              <div>
                <h2 class="card-title">Derniers matchs du club</h2>
                <p class="card-subtitle">Rencontres récentes toutes équipes confondues</p>
              </div>
            </div>
            <div class="table-wrap" style="border:none">
              <table class="data-table">
                <thead><tr><th>Date</th><th>Code</th><th>Affiche</th><th>Score</th></tr></thead>
                <tbody>
                  ${data.recent_matches
                    .slice(0, 8)
                    .map(
                      (m) => `
                    <tr>
                      <td class="mono">${fmtDate(m.date)}</td>
                      <td class="mono"><a href="/matches/${m.id}" class="link-strong" data-link>${esc(m.code)}</a></td>
                      <td style="font-size:12px">
                        <div style="display:flex;align-items:center;gap:4px">${clubAvatarHtml(m.home_name, m.home_logo_url, [], "sm")}<span>${esc(m.home_name)}</span></div>
                        <div style="display:flex;align-items:center;gap:4px;margin-top:2px">${clubAvatarHtml(m.away_name, m.away_logo_url, [], "sm")}<span style="color:var(--ink-soft)">${esc(m.away_name)}</span></div>
                      </td>
                      <td class="mono"><strong>${m.home_sets ?? "—"} - ${m.away_sets ?? "—"}</strong></td>
                    </tr>`
                    )
                    .join("")}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </div>
    </div>

    <div class="tab-panel" data-tab-panel="teams">
      <div class="card">
        <div class="card-header"><h2 class="card-title">Équipes engagées (${visibleTeams.length}${hiddenTeamsCount ? ` / ${allTeams.length}` : ""})</h2></div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Saison</th><th>Équipe / Compétition</th><th>Poule / Format</th><th>Niveau</th><th>Résultat</th><th class="num">MJ</th><th class="num">V-D</th><th class="num">Sets</th><th class="num">BP%</th></tr></thead>
            <tbody>
              ${visibleTeams
                .map(
                  (t) => `
                <tr>
                  <td class="mono">${esc(t.season)}</td>
                  <td>
                    <a href="/teams/${t.id}" class="link-strong" data-link>${esc(t.name)}</a>
                    ${t.is_cdf_consolidated ? ` <span class="badge badge-clay">${t.tours_played} tour(s)</span>` : ""}
                  </td>
                  <td>
                    <a href="/pools/${t.pool_id}" data-link class="badge">${esc(t.pool_code)}</a>
                  </td>
                  <td>${levelBadgeHtml(t.level_meta || t.division, { short: true })} ${genderBadge(t.gender)} <span style="font-size:11px;color:var(--ink-muted)">${esc(t.category)}</span></td>
                  <td>${resultBadgeHtml(t)}</td>
                  <td class="num mono">${t.matches_played}</td>
                  <td class="num mono">${t.wins}-${t.losses}</td>
                  <td class="num mono">${t.sets_won}:${t.sets_lost}</td>
                  <td class="num mono">${fmtPct(t.break_point_pct)}</td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <div class="tab-panel" data-tab-panel="people">
      <div class="grid-2">
        <div class="card">
          <div class="card-header"><h2 class="card-title">Top joueurs du club (${data.top_players.length})</h2></div>
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>Joueur</th><th class="num">MJ</th><th class="num">Sets</th><th class="num">BP</th><th class="num">BP%</th><th class="num">Max</th></tr></thead>
              <tbody>
                ${data.top_players
                  .map(
                    (pl) => `
                  <tr>
                    <td><a href="/players/${pl.person_id}" class="link-strong" data-link>${esc(pl.full_name)}</a><div style="font-size:11px;color:var(--ink-muted)">${esc((pl.teams || []).join(", "))}</div></td>
                    <td class="num mono">${pl.matches_played}</td>
                    <td class="num mono">${pl.sets_played}</td>
                    <td class="num mono"><strong>${pl.points_won_serving}</strong></td>
                    <td class="num mono">${fmtPct(pl.break_point_pct)}</td>
                    <td class="num mono">${pl.max_service_run ? `${pl.max_service_run} srv` : "—"}</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>
        <div class="card">
          <div class="card-header"><h2 class="card-title">Coachs &amp; Encadrement (${(data.coaches || []).length})</h2></div>
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>Coach</th><th class="num">M</th><th class="num">V-D</th><th class="num">Vic.%</th><th class="num">TM Eff.</th></tr></thead>
              <tbody>
                ${(data.coaches || []).length
                  ? data.coaches
                      .map(
                        (co) => `
                      <tr>
                        <td><a href="/coaches/${co.person_id}" class="link-strong" data-link>${esc(co.full_name)}</a><div style="font-size:11px;color:var(--ink-muted)">${esc((co.teams || []).join(", "))}</div></td>
                        <td class="num mono">${co.matches_coached}</td>
                        <td class="num mono">${co.wins}-${co.losses}</td>
                        <td class="num mono">${fmtPct(co.win_pct)}</td>
                        <td class="num mono">${fmtPct(co.timeout_efficiency_pct)}</td>
                      </tr>`
                      )
                      .join("")
                  : `<tr><td colspan="5" class="empty-state">Aucun coach enregistré.</td></tr>`}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>

    <div class="tab-panel" data-tab-panel="matches">
      <div class="card">
        <div class="card-header"><h2 class="card-title">Derniers matchs du club (${data.recent_matches.length})</h2></div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Date</th><th>Code</th><th>Poule / Niveau</th><th>Domicile</th><th>Extérieur</th><th>Score</th><th>Statut</th></tr></thead>
            <tbody>
              ${data.recent_matches
                .map(
                  (m) => `
                <tr>
                  <td class="mono">${fmtDate(m.date)}</td>
                  <td class="mono"><a href="/matches/${m.id}" class="link-strong" data-link>${esc(m.code)}</a></td>
                  <td><a href="/pools/${m.pool_id}" data-link class="badge">${esc(m.pool_code)}</a> ${levelBadgeHtml(m.division, { short: true })}</td>
                  <td><div style="display:flex;align-items:center;gap:6px">${clubAvatarHtml(m.home_name, m.home_logo_url, [], "sm")}<span>${esc(m.home_name)}</span></div></td>
                  <td><div style="display:flex;align-items:center;gap:6px">${clubAvatarHtml(m.away_name, m.away_logo_url, [], "sm")}<span>${esc(m.away_name)}</span></div></td>
                  <td class="mono"><strong>${m.home_sets ?? "—"} - ${m.away_sets ?? "—"}</strong></td>
                  <td>${statusBadge(m.status)}</td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <div class="tab-panel" data-tab-panel="stats">
      <div class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">${hasMultiSeason ? "Évolution multi-saisons" : "Structure des équipes"}</h2>
            <p class="card-subtitle">${hasMultiSeason ? "Victoires %, BP% et FBSO% par saison" : "Répartition par catégorie"}</p>
          </div>
        </div>
        <div id="club-chart-box"></div>
      </div>
    </div>
  `;

  document.getElementById("club-filter-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const fd = new FormData(ev.currentTarget);
    const pr = new URLSearchParams();
    ["season", "gender", "category", "division"].forEach((k) => {
      if (fd.get(k)) pr.set(k, String(fd.get(k)));
    });
    const mm = fd.get("min_matches");
    if (mm !== null && String(mm) !== "3") pr.set("min_matches", String(mm));
    navigate(`/clubs/${id}${pr.toString() ? `?${pr.toString()}` : ""}`);
  });
  document.getElementById("club-show-all-teams")?.addEventListener("click", () => {
    const pr = new URLSearchParams();
    if (season) pr.set("season", season);
    if (gender) pr.set("gender", gender);
    if (category) pr.set("category", category);
    if (division) pr.set("division", division);
    pr.set("min_matches", "0");
    navigate(`/clubs/${id}?${pr.toString()}`);
  });

  const mapBox = document.getElementById("club-mini-map");
  const clubCol = c.colors?.length ? (c.colors[0].hex === "#F8FAFC" && c.colors[1] ? c.colors[1].hex : c.colors[0].hex) : "#DC4A23";
  const clubMixed = [];
  const clubRoutes = [];
  if (c.latitude && c.longitude) {
    clubMixed.push({
      kind: "club",
      color: clubCol,
      strokeColor: "#FFFFFF",
      radius: 10,
      latitude: c.latitude,
      longitude: c.longitude,
      title: c.name,
      subtitle: `Siège club · ${c.city || ""} (${c.department || ""})`,
      popupHtml: `<div class="map-pop-card"><div class="map-pop-kicker">Siège du club</div><div class="map-pop-title">${esc(c.name)}</div><div class="map-pop-muted">${esc(c.raw_address || c.city || "")}</div></div>`,
    });
  }
  (data.venues || []).forEach((v) => {
    if (!v.latitude || !v.longitude) return;
    clubMixed.push({
      kind: "venue",
      color: "#F59E0B",
      strokeColor: "#0B192C",
      radius: 7.5,
      latitude: v.latitude,
      longitude: v.longitude,
      title: v.name,
      subtitle: `Salle · ${v.postal_code || ""} ${v.city || ""}`,
      popupHtml: `<div class="map-pop-card"><div class="map-pop-kicker" style="color:#D97706">Gymnase du club</div><div class="map-pop-title">${esc(v.name)}</div><div class="map-pop-muted" style="margin-bottom:6px">${esc(v.postal_code || "")} ${esc(v.city || "")}</div><div class="map-pop-foot"><span>${v.precision === "exact" ? "Position exacte" : "Centroïde"}</span><a href="/venues/${v.id}" data-link class="map-pop-cta">Voir la salle →</a></div></div>`,
    });
    if (c.latitude && c.longitude) {
      clubRoutes.push({ from: [c.longitude, c.latitude], to: [v.longitude, v.latitude], color: "#F59E0B" });
    }
  });

  renderGeoMap(mapBox, {
    entityType: "mixed",
    mixedPoints: clubMixed,
    routes: clubRoutes,
    compact: true,
    height: 260,
    zoom: 11.5,
    legendItems: [
      { color: clubCol, label: "Club" },
      ...(data.venues?.length ? [{ color: "#F59E0B", label: `Salles (${data.venues.length})` }] : []),
    ],
  });

  if (hasMultiSeason) {
    renderLineChart(
      document.getElementById("club-chart-box"),
      data.seasons.map((s) => s.season),
      [
        { name: "Victoires %", color: "#137A3D", values: data.seasons.map((s) => s.win_pct) },
        { name: "BP%", color: "#DC4A23", values: data.seasons.map((s) => s.break_point_pct) },
        { name: "FBSO%", color: "#1E5EB8", values: data.seasons.map((s) => s.immediate_sideout_pct) },
      ],
      { ySuffix: "%" }
    );
  } else {
    const catEntries = Object.entries(data.breakdowns.by_category || {}).map(([label, value]) => ({ label, value }));
    renderBarChart(document.getElementById("club-chart-box"), catEntries, { color: "#0B192C", suffix: " éq." });
  }

  const activateTab = bindEntityTabs(root, activeTab);
  document.getElementById("club-goto-teams")?.addEventListener("click", () => activateTab("teams"));
  bindFollowButtons(root);

  return () => destroyMap(mapBox);
}

function renderTwoLeggedCardHtml(tl, title = "") {
  if (!tl) return "";
  const t1 = tl.team1 || {};
  const t2 = tl.team2 || {};
  const win1 = tl.winner_team_id && tl.winner_team_id === t1.team_season_id;
  const win2 = tl.winner_team_id && tl.winner_team_id === t2.team_season_id;
  const legs = tl.legs || [];
  return `
    <div class="single-match-hero">
      <div class="single-match-meta">
        <span><strong>${esc(title || "Confrontation Aller-Retour")}</strong> · Score cumulé sur ${legs.length} manches</span>
        <span>${legs.filter((l) => l.winner_team_id).length}/${legs.length} jouées</span>
      </div>
      <div class="single-match-board">
        <div class="single-match-side ${win1 ? "is-winner" : ""}">
          ${clubAvatarHtml(t1.name || "", t1.logo_url, t1.colors || [], "lg")}
          <div style="font-size:15.5px;font-weight:700;margin-top:4px">${t1.team_season_id ? `<a href="/teams/${t1.team_season_id}" data-link style="color:#fff">${esc(t1.name)}</a>` : esc(t1.name)}</div>
          <div class="mono" style="font-size:12px;color:rgba(255,255,255,0.8)">${t1.sets_won ?? 0} sets · ${t1.points_for ?? 0}:${t1.points_against ?? 0} pts</div>
          ${win1 ? `<span class="badge badge-amber">🏆 Qualifié / Vainqueur</span>` : ""}
        </div>
        <div class="single-match-scorebox">
          <div class="single-match-sets-big">${t1.wins ?? 0} – ${t2.wins ?? 0}</div>
          <div class="mono" style="font-size:12px;color:#FDE68A">Manches remportées (${t1.sets_won ?? 0}–${t2.sets_won ?? 0} sets)</div>
        </div>
        <div class="single-match-side ${win2 ? "is-winner" : ""}">
          ${clubAvatarHtml(t2.name || "", t2.logo_url, t2.colors || [], "lg")}
          <div style="font-size:15.5px;font-weight:700;margin-top:4px">${t2.team_season_id ? `<a href="/teams/${t2.team_season_id}" data-link style="color:#fff">${esc(t2.name)}</a>` : esc(t2.name)}</div>
          <div class="mono" style="font-size:12px;color:rgba(255,255,255,0.8)">${t2.sets_won ?? 0} sets · ${t2.points_for ?? 0}:${t2.points_against ?? 0} pts</div>
          ${win2 ? `<span class="badge badge-amber">🏆 Qualifié / Vainqueur</span>` : ""}
        </div>
      </div>
      ${
        legs.length
          ? `<div class="two-leg-grid">
              ${legs
                .map(
                  (lg, idx) => `
                <a href="/matches/${lg.id}" class="two-leg-card" data-link>
                  <div style="min-width:0">
                    <div style="font-size:11px;text-transform:uppercase;letter-spacing:0.05em;color:#FDE68A;font-weight:700">
                      ${idx === 0 ? "Match Aller" : "Match Retour"} · ${fmtDate(lg.date)}
                    </div>
                    <div style="font-size:13px;font-weight:600;margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">
                      ${esc(lg.home_name)} vs ${esc(lg.away_name)}
                    </div>
                    <div style="font-size:11.5px;color:rgba(255,255,255,0.75);margin-top:2px">${(lg.set_scores || []).join(" · ") || "À jouer"}</div>
                  </div>
                  <div class="mono" style="font-size:18px;font-weight:800;flex-shrink:0">${lg.home_sets ?? "—"}–${lg.away_sets ?? "—"}</div>
                </a>`
                )
                .join("")}
            </div>`
          : ""
      }
    </div>
  `;
}

function renderJourneyMatchRowHtml(m, highlightTsIds = new Set()) {
  const isOurs =
    highlightTsIds.has(Number(m.home_team_id)) || highlightTsIds.has(Number(m.away_team_id));
  const setChips = (m.set_scores || [])
    .slice(0, 5)
    .map((sc) => `<span class="bracket-set-chip">${esc(sc)}</span>`)
    .join("");
  const hName = m.home_name || (m.is_home === true ? "Notre équipe" : m.opponent_name || "Domicile");
  const aName = m.away_name || (m.is_home === false ? "Notre équipe" : m.opponent_name || "Extérieur");
  return `
    <a href="/matches/${m.id}" class="journey-match-row ${isOurs ? "is-team-match" : ""}" data-link>
      <div style="min-width:0;flex:1">
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
          <span class="mono" style="font-size:11px;color:var(--ink-muted)">${esc(m.code || "")}${m.date ? ` · ${fmtDate(m.date).slice(0, 5)}` : ""}</span>
          ${m.round_label ? `<span class="badge" style="padding:1px 5px;font-size:10px">${esc(m.round_label)}</span>` : ""}
        </div>
        <div style="font-size:12.5px;margin-top:2px">
          <span style="${m.winner_team_id && m.winner_team_id === m.home_team_id ? "font-weight:700;color:var(--navy)" : ""}">${esc(hName)}</span>
          <span style="color:var(--ink-muted)"> vs </span>
          <span style="${m.winner_team_id && m.winner_team_id === m.away_team_id ? "font-weight:700;color:var(--navy)" : ""}">${esc(aName)}</span>
        </div>
      </div>
      <div style="text-align:right;flex-shrink:0">
        <div class="mono" style="font-weight:700;font-size:13px;color:var(--navy)">
          ${m.home_sets ?? "—"}–${m.away_sets ?? "—"}
          ${m.won === true ? ` <span class="badge badge-mint" style="padding:1px 5px;font-size:10px">V</span>` : m.won === false ? ` <span class="badge badge-red" style="padding:1px 5px;font-size:10px">D</span>` : ""}
        </div>
        ${setChips ? `<div class="bracket-set-chips" style="margin-top:3px;justify-content:flex-end">${setChips}</div>` : ""}
      </div>
    </a>
  `;
}

function renderTeamJourneyCardHtml(data) {
  const cdf = data.cdf_campaign;
  const tj = data.team_journey;
  const t = data.team || {};

  if (cdf && (cdf.tour_results || []).length) {
    const pfJ = cdf.phase_finale_journey || null;
    const hasPf = Boolean(cdf.reached_phase_finale || pfJ);
    const tours = cdf.tour_results || [];
    const initStep = hasPf ? "pf" : `tour:${tours[tours.length - 1].tour}`;
    return `
      <div class="card" style="margin-bottom:16px" id="team-journey-card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Parcours tour par tour — ${esc(cdf.series_title)}</h2>
            <p class="card-subtitle">${hasPf ? "🏆 Qualifié en Phase Finale" : "Tours préliminaires"} · ${cdf.tours_played} tour(s) · Bilan total : ${cdf.wins}V–${cdf.losses}D (${cdf.sets_won}:${cdf.sets_lost} sets)</p>
          </div>
          <a href="/competitions/${t.competition_id}" class="btn btn-sm" data-link>Tableau complet CDF →</a>
        </div>
        <div class="journey-stepper">
          ${tours
            .map(
              (tr) => `
            <button type="button" class="journey-pill ${initStep === `tour:${tr.tour}` ? "active" : ""}" data-journey-step="tour:${tr.tour}">
              <span>Tour ${tr.tour}</span>
              <span style="opacity:0.8;font-size:11px">#${tr.rank}/${tr.teams_count} · ${tr.wins}V-${tr.losses}D</span>
            </button>`
            )
            .join("")}
          ${
            hasPf
              ? `<button type="button" class="journey-pill is-pf ${initStep === "pf" ? "active" : ""}" data-journey-step="pf">
                  <span>🏆 Phase Finale</span>
                  <span style="opacity:0.85;font-size:11px">${esc(cdf.result_label || "")}</span>
                </button>`
              : ""
          }
          <button type="button" class="journey-pill" data-journey-step="all">Vue globale</button>
        </div>
        <div id="team-journey-body"></div>
      </div>
    `;
  }

  if (tj && ((tj.rounds || []).length || (tj.related_phases || []).length > 1)) {
    const rounds = tj.rounds || [];
    const phases = tj.related_phases || [];
    return `
      <div class="card" style="margin-bottom:16px" id="team-journey-card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Parcours de l'équipe${tj.format_label ? ` · ${esc(tj.format_label)}` : ""}</h2>
            <p class="card-subtitle">${rounds.length} tour(s) / étape(s) identifié(s)${phases.length > 1 ? ` · ${phases.length} phases liées dans le club` : ""}</p>
          </div>
          <a href="/pools/${t.pool_id}" class="btn btn-sm" data-link>Voir la poule →</a>
        </div>
        ${
          phases.length > 1
            ? `<div class="pool-switcher-strip" style="margin-bottom:12px">
                <span style="font-size:11.5px;font-weight:700;color:var(--ink-muted);margin-right:4px">Phases :</span>
                ${phases
                  .map(
                    (ph) => `
                  <a href="/teams/${ph.team_season_id}" data-link class="pool-pill ${ph.is_current ? "active" : ""}" title="${esc(ph.pool_name)}">
                    ${esc(ph.pool_code)} <span style="opacity:0.78;font-size:11px">(${ph.wins}V-${ph.losses}D)</span>
                  </a>`
                  )
                  .join("")}
              </div>`
            : ""
        }
        ${
          rounds.length
            ? `<div class="journey-stepper">
                ${rounds
                  .map(
                    (rd, idx) => `
                  <button type="button" class="journey-pill ${idx === rounds.length - 1 ? "active" : ""}" data-journey-step="rd:${idx}">
                    <span>${esc(rd.label)}</span>
                    <span style="opacity:0.8;font-size:11px">${rd.wins}V-${rd.losses}D</span>
                  </button>`
                  )
                  .join("")}
                <button type="button" class="journey-pill" data-journey-step="all">Chronologie complète</button>
              </div>
              <div id="team-journey-body"></div>`
            : ""
        }
      </div>
    `;
  }

  return "";
}

function bindTeamJourneyEvents(root, data) {
  const card = root.querySelector("#team-journey-card");
  const mount = root.querySelector("#team-journey-body");
  if (!card || !mount) return;
  const cdf = data.cdf_campaign;
  const tj = data.team_journey;
  const highlightIds = new Set([Number(data.team?.id)]);

  if (cdf && (cdf.tour_results || []).length) {
    const tours = cdf.tour_results || [];
    tours.forEach((tr) => {
      if (tr.team_season_id) highlightIds.add(Number(tr.team_season_id));
    });
    const pfJ = cdf.phase_finale_journey || null;
    const hasPf = Boolean(cdf.reached_phase_finale || pfJ);

    const renderStep = (step) => {
      card.querySelectorAll("[data-journey-step]").forEach((b) => {
        b.classList.toggle("active", b.getAttribute("data-journey-step") === step);
      });
      if (step === "all") {
        mount.innerHTML = `
          <div>
            ${tours
              .map(
                (tr) => `
              <div class="journey-timeline-item">
                <div class="journey-timeline-dot"></div>
                <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
                  <div>
                    <strong style="color:var(--navy)">Tour ${tr.tour}</strong>
                    <a href="/pools/${tr.pool_id}" data-link class="badge" style="margin-left:6px">${esc(tr.pool_code)}</a>
                    ${tr.date ? `<span class="mono" style="font-size:11.5px;color:var(--ink-muted);margin-left:6px">${fmtDate(tr.date)}</span>` : ""}
                  </div>
                  <div>
                    <span class="badge ${tr.rank === 1 ? "badge-mint" : ""}">#${tr.rank}/${tr.teams_count}</span>
                    <span class="mono" style="margin-left:6px;font-weight:700">${tr.wins}V–${tr.losses}D (${tr.sets_won}:${tr.sets_lost})</span>
                  </div>
                </div>
                ${
                  (tr.matches || []).length
                    ? `<div style="font-size:12px;color:var(--ink-muted);margin-top:4px">${tr.matches.map((m) => `${esc(m.home_name)} ${m.home_sets ?? "—"}–${m.away_sets ?? "—"} ${esc(m.away_name)}`).join(" · ")}</div>`
                    : ""
                }
              </div>`
              )
              .join("")}
            ${
              hasPf
                ? `<div class="journey-timeline-item">
                    <div class="journey-timeline-dot is-pf"></div>
                    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
                      <strong style="color:#92400e">🏆 Phase Finale</strong>
                      <div>${resultBadgeHtml(cdf)}</div>
                    </div>
                  </div>`
                : ""
            }
          </div>
        `;
        return;
      }

      if (step === "pf") {
        const brass = pfJ?.brassage_pools || [];
        const inter = pfJ?.intermediate_pools || [];
        const koMs = pfJ?.knockout_matches || [];
        const plac = pfJ?.placement_pools || [];
        mount.innerHTML = `
          <div class="stack">
            <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
              <div>${resultBadgeHtml(cdf)}</div>
              <a href="/competitions/${data.team?.competition_id}" class="btn btn-sm btn-primary" data-link>Explorer l'arbre de Phase Finale →</a>
            </div>
            ${brass.length ? `<div><div style="font-size:12px;font-weight:700;color:var(--navy);margin-bottom:6px">Poules de brassage</div><div class="cdf-mini-grid">${brass.map(renderCdfMiniPoolHtml).join("")}</div></div>` : ""}
            ${inter.length ? `<div><div style="font-size:12px;font-weight:700;color:var(--navy);margin-bottom:6px">Poules intermédiaires</div><div class="cdf-mini-grid">${inter.map(renderCdfMiniPoolHtml).join("")}</div></div>` : ""}
            ${
              koMs.length
                ? `<div>
                    <div style="font-size:12px;font-weight:700;color:var(--navy);margin-bottom:6px">Matchs à élimination &amp; classement (${koMs.length})</div>
                    <div style="display:flex;flex-direction:column;gap:6px">${koMs.map((m) => renderJourneyMatchRowHtml(m, highlightIds)).join("")}</div>
                  </div>`
                : ""
            }
            ${plac.length ? `<div><div style="font-size:12px;font-weight:700;color:var(--navy);margin-bottom:6px">Poules de classement</div><div class="cdf-mini-grid">${plac.map(renderCdfMiniPoolHtml).join("")}</div></div>` : ""}
          </div>
        `;
        return;
      }

      if (step.startsWith("tour:")) {
        const tNum = Number(step.split(":")[1]);
        const tr = tours.find((x) => x.tour === tNum);
        if (!tr) return;
        const stRows = tr.standings || [];
        const mRows = tr.matches || [];
        mount.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px">
            <div style="font-size:12.5px;color:var(--ink-soft)">
              <strong>Tour ${tr.tour}</strong> · Poule <span class="badge">${esc(tr.pool_code)}</span>
              ${tr.date ? ` · ${fmtDate(tr.date)}` : ""} · Classé <strong>#${tr.rank}/${tr.teams_count}</strong> (${tr.wins}V–${tr.losses}D)
            </div>
            <a href="/pools/${tr.pool_id}" class="btn btn-sm" data-link>Page du Tour ${tr.tour} →</a>
          </div>
          <div class="journey-detail-grid">
            ${
              stRows.length
                ? `<div class="cdf-mini-card">
                    <div class="cdf-mini-head"><span>Classement du plateau</span><span class="badge">${stRows.length} éq.</span></div>
                    <div class="table-wrap" style="border:none">
                      <table class="data-table" style="font-size:12px">
                        <thead><tr><th>#</th><th>Équipe</th><th class="num">Pts</th><th class="num">V-D</th><th class="num">Sets</th></tr></thead>
                        <tbody>
                          ${stRows
                            .map((s) => {
                              const hi = highlightIds.has(Number(s.team_season_id));
                              return `
                                <tr class="${hi ? "row-highlighted" : ""}">
                                  <td class="mono"><strong>${s.rank}</strong></td>
                                  <td>
                                    <div style="display:flex;align-items:center;gap:6px">
                                      ${clubAvatarHtml(s.team_name, s.club_logo_url, s.club_colors || [], "sm")}
                                      <a href="/teams/${s.team_season_id}" class="link-strong" data-link style="font-size:12px">${esc(s.team_name)}</a>
                                    </div>
                                  </td>
                                  <td class="num mono"><strong>${s.ranking_points}</strong></td>
                                  <td class="num mono">${s.wins}-${s.losses}</td>
                                  <td class="num mono">${s.sets_won}:${s.sets_lost}</td>
                                </tr>`;
                            })
                            .join("")}
                        </tbody>
                      </table>
                    </div>
                  </div>`
                : `<div class="empty-state">Classement détaillé indisponible.</div>`
            }
            <div style="display:flex;flex-direction:column;gap:6px">
              <div style="font-size:12px;font-weight:700;color:var(--navy)">Rencontres du plateau (${mRows.length})</div>
              ${
                mRows.length
                  ? mRows.map((m) => renderJourneyMatchRowHtml(m, highlightIds)).join("")
                  : `<div class="empty-state">Aucun match enregistré.</div>`
              }
            </div>
          </div>
        `;
      }
    };

    card.querySelectorAll("[data-journey-step]").forEach((btn) => {
      btn.addEventListener("click", () => renderStep(btn.getAttribute("data-journey-step")));
    });
    renderStep(hasPf ? "pf" : `tour:${tours[tours.length - 1].tour}`);
    return;
  }

  if (tj && (tj.rounds || []).length) {
    const rounds = tj.rounds || [];
    const renderRdStep = (step) => {
      card.querySelectorAll("[data-journey-step]").forEach((b) => {
        b.classList.toggle("active", b.getAttribute("data-journey-step") === step);
      });
      if (step === "all") {
        mount.innerHTML = `
          <div>
            ${rounds
              .map(
                (rd) => `
              <div class="journey-timeline-item">
                <div class="journey-timeline-dot"></div>
                <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:6px">
                  <div>
                    <strong style="color:var(--navy)">${esc(rd.label)}</strong>
                    ${rd.date ? `<span class="mono" style="font-size:11.5px;color:var(--ink-muted);margin-left:6px">${fmtDate(rd.date)}</span>` : ""}
                  </div>
                  <span class="mono" style="font-weight:700">${rd.wins}V–${rd.losses}D (${rd.matches_count} M)</span>
                </div>
                <div style="display:flex;flex-direction:column;gap:5px">
                  ${(rd.matches || []).map((m) => renderJourneyMatchRowHtml(m, highlightIds)).join("")}
                </div>
              </div>`
              )
              .join("")}
          </div>
        `;
        return;
      }
      if (step.startsWith("rd:")) {
        const rd = rounds[Number(step.split(":")[1])];
        if (!rd) return;
        mount.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:8px;font-size:12.5px;color:var(--ink-soft)">
            <span><strong>${esc(rd.label)}</strong>${rd.date ? ` · ${fmtDate(rd.date)}` : ""}</span>
            <span class="mono"><strong>${rd.wins}V–${rd.losses}D</strong> (${rd.matches_count} match(s))</span>
          </div>
          <div style="display:flex;flex-direction:column;gap:6px">
            ${(rd.matches || []).map((m) => renderJourneyMatchRowHtml(m, highlightIds)).join("")}
          </div>
        `;
      }
    };
    card.querySelectorAll("[data-journey-step]").forEach((btn) => {
      btn.addEventListener("click", () => renderRdStep(btn.getAttribute("data-journey-step")));
    });
    renderRdStep(`rd:${rounds.length - 1}`);
  }
}

/* ── 3. TEAM DETAIL (TABBED + POOL STANDINGS + LOGOS) ─────────────────────── */
export async function renderTeamDetailView(root, id, query) {
  const side = query.get("side") || "";
  const status = query.get("status") || "";
  const activeTab = query.get("tab") || "overview";
  const data = await apiGet(`/api/teams/${id}`, { side, status });
  const t = data.team;
  const st = data.season_stats || {};
  const hasHistory = (data.history || []).length > 1;
  const hasProRoster = (data.roster || []).some((r) => r.pro);
  const hasLnvLink = (t.ffvb_links || []).some((lk) => /lnv/i.test(lk.label || ""));
  const teamReportCtx = {
    entityType: "team",
    entityId: id,
    entityLabel: `${t.name} (${t.season})`,
    season: t.season || "",
  };
  setReportContext(teamReportCtx);

  root.innerHTML = `
    ${breadcrumbs([
      { label: "Accueil", href: "/" },
      { label: "Équipes", href: "/teams" },
      ...(t.club_id ? [{ label: t.club_name, href: `/clubs/${t.club_id}` }] : []),
      { label: t.name },
    ])}

    <section class="entity-hero">
      <div class="entity-hero-grid">
        <div class="entity-hero-identity">
          ${clubAvatarHtml(t.club_name || t.name, t.club_logo_url, t.club_colors, "lg")}
          <div>
            <div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:4px">
              <span class="eyebrow" style="color:#FDE68A;margin:0">${esc(t.season)}</span>
              ${levelBadgeHtml(t.level_meta || t.division, { large: true })}
              ${genderBadge(t.gender)}
              ${t.pool_format_label ? `<span class="badge" style="background:rgba(255,255,255,0.14);color:#FDE68A">${esc(t.pool_format_label)}</span>` : ""}
              ${t.match_format_label ? `<span class="badge" style="background:rgba(255,255,255,0.14);color:#fff">${esc(t.match_format_label)}</span>` : ""}
            </div>
            <h1 class="entity-hero-title">${esc(t.name)} ${colorSwatches(t.club_colors)}</h1>
            <p style="margin:2px 0 0;color:rgba(255,255,255,0.8);font-size:13.5px">
              Poule <a href="/pools/${t.pool_id}" data-link style="text-decoration:underline;color:#fff;font-weight:600">${esc(t.pool_code)} — ${esc(t.pool_name)}</a>
              · <a href="/competitions/${t.competition_id}" data-link style="color:rgba(255,255,255,0.9)">${esc(t.competition_name)}</a>
              ${t.home_venue_id ? `· Salle <a href="/venues/${t.home_venue_id}" data-link style="color:#FDE68A">${esc(t.home_venue_name)}</a>` : ""}
            </p>
          </div>
        </div>
        <div class="entity-hero-aside">
          <div class="hero-stat-chip">
            <div class="hero-stat-chip-label">${data.cdf_campaign ? "Parcours CDF" : `Classement ${t.pool_is_provisional ? "(Prov.)" : ""}`}</div>
            <div class="hero-stat-chip-val">${esc(t.tournament_result_label || (t.pool_rank ? `#${t.pool_rank} / ${t.pool_teams_count}` : "—"))}</div>
            <div class="hero-stat-chip-sub">${data.cdf_campaign ? `${data.cdf_campaign.tours_played} tour(s) · ` : `${st.ranking_points ?? 0} pts · `}${st.wins ?? 0}V-${st.losses ?? 0}D</div>
          </div>
          ${t.club_id ? `<a href="/clubs/${t.club_id}" class="btn btn-ghost" data-link>Fiche club →</a>` : ""}
          ${followButtonHtml("team", id, { label: t.name })}
        </div>
      </div>
      ${heroUtilityBarHtml(t.ffvb_links, teamReportCtx, { ffvbTitle: hasLnvLink ? "Sources LNV & FFVB" : "Source FFVB" })}
    </section>

    ${renderEntityTabs(
      [
        { key: "overview", label: "Synthèse & Rotations" },
        { key: "standings", label: "Classement poule", count: (data.pool_standings || []).length },
        { key: "roster", label: "Effectif", count: data.roster.length },
        { key: "matches", label: "Calendrier & Matchs", count: data.matches.length },
        { key: "map", label: "Carte des déplacements" },
      ],
      activeTab
    )}

    <div class="tab-panel" data-tab-panel="overview">
      <div class="kpi-strip">
        <div class="kpi-box"><div class="kpi-label">${data.cdf_campaign ? "Résultat CDF" : "Classement FFVB"}</div><div class="kpi-val">${data.cdf_campaign ? esc(data.cdf_campaign.result_label) : `${st.ranking_points ?? 0} pts`}</div><div class="kpi-sub">${st.wins ?? 0}V – ${st.losses ?? 0}D (${fmtPct(st.win_pct)})</div></div>
        <div class="kpi-box"><div class="kpi-label">Domicile / Extérieur</div><div class="kpi-val">${st.home_wins ?? 0}-${st.home_losses ?? 0} / ${st.away_wins ?? 0}-${st.away_losses ?? 0}</div><div class="kpi-sub">5e sets : ${st.tiebreaks_won ?? 0}/${st.tiebreaks_played ?? 0}</div></div>
        <div class="kpi-box"><div class="kpi-label">BP% / FBSO%</div><div class="kpi-val" style="color:var(--clay)">${fmtPct(st.break_point_pct)}</div><div class="kpi-sub">Side-out immédiat : ${fmtPct(st.immediate_sideout_pct)}</div></div>
        <div class="kpi-box"><div class="kpi-label">Efficacité TM &amp; Clutch</div><div class="kpi-val">${st.avg_timeout_rating !== null && st.avg_timeout_rating !== undefined ? `${Number(st.avg_timeout_rating).toFixed(1)}/10` : fmtPct(st.timeout_efficiency_pct)}</div><div class="kpi-sub">${st.timeouts_effective ?? 0}/${st.timeouts_called ?? 0} TM (${fmtPct(st.timeout_efficiency_pct)}) · BDM ${st.match_points_saved ?? 0}/${st.match_points_faced ?? 0}</div></div>
        <div class="kpi-box"><div class="kpi-label">Sets &amp; Séries</div><div class="kpi-val">${st.sets_won ?? 0}:${st.sets_lost ?? 0}</div><div class="kpi-sub">Points : ${st.points_for ?? 0}:${st.points_against ?? 0} · Max ${st.max_service_run ?? 0} srv</div></div>
      </div>

      ${st.pro ? `<div style="margin-bottom:16px">${renderProScoutingCardHtml(st.pro, { title: "Statistiques DataVolley d'équipe (LNV Pro)", subtitle: `${st.pro.matches ?? 0} match(s) scoutés · ${st.pro.sets ?? 0} sets` })}</div>` : ""}

      ${renderTeamJourneyCardHtml(data)}

      <div class="grid-2">
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Rotations (P1–P6) : Service, Réception &amp; +/-</h2>
              <p class="card-subtitle">BP% au service, Side-Out en réception et bilan net par rotation</p>
            </div>
          </div>
          <div id="team-rot-court"></div>
        </div>
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">${hasHistory ? "Historique multi-saisons de l'équipe" : "Distribution des scores"}</h2>
              <p class="card-subtitle">${hasHistory ? "Évolution sur les saisons précédentes" : "Répartition des résultats 3-0, 3-1, 3-2"}</p>
            </div>
          </div>
          <div id="team-chart-box"></div>
        </div>
      </div>
    </div>

    <div class="tab-panel" data-tab-panel="standings">
      <div class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Classement de la poule ${esc(t.pool_code)}</h2>
            <p class="card-subtitle">${esc(t.pool_name)} · ${esc(t.division)}</p>
          </div>
          <a href="/pools/${t.pool_id}" class="btn btn-sm btn-primary" data-link>Explorer la poule complète →</a>
        </div>
        ${renderStandingsTableHtml(data.pool_standings || [], { isProvisional: t.pool_is_provisional, compact: true })}
      </div>
    </div>

    <div class="tab-panel" data-tab-panel="roster">
      <div class="card">
        <div class="card-header"><h2 class="card-title">Effectif &amp; Statistiques des joueurs (${data.roster.length})</h2></div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Joueur</th><th class="num">MJ/L</th><th class="num">Prés% (min)</th><th class="num">Sets (Tit/Ent)</th><th class="num">BP / Srv</th><th class="num">BP%</th><th class="num">Max Srv</th><th class="num">+/- tit.</th><th>Rôle</th>${hasProRoster ? `<th class="num">Pts (Pts/S)</th><th class="num">Att% / Réc%</th><th class="num">Ace / Blk</th>` : ""}</tr></thead>
            <tbody>
              ${data.roster
                .map(
                  (r) => `
                <tr>
                  <td><a href="/players/${r.person_id}" class="link-strong" data-link>${esc(r.full_name)}</a>${r.libero_matches > 0 ? ` <span class="badge badge-blue">L</span>` : ""}${r.pro?.mvp_count > 0 ? ` <span class="badge badge-amber">★${r.pro.mvp_count > 1 ? r.pro.mvp_count : ""}</span>` : ""}</td>
                  <td class="num mono">${r.matches_played}/${r.matches_listed}</td>
                  <td class="num mono">${r.court_presence_pct !== null && r.court_presence_pct !== undefined ? `${fmtPct(r.court_presence_pct)}${r.court_time_minutes !== null && r.court_time_minutes !== undefined ? ` (${r.court_time_minutes}m)` : ""}` : (r.libero_matches > 0 ? "Inconnu (L)" : "—")}</td>
                  <td class="num mono">${r.sets_played} (${r.sets_started}/${r.sets_subbed_in})</td>
                  <td class="num mono"><strong>${r.points_won_serving}</strong>/${r.serves_attempted}</td>
                  <td class="num mono">${fmtPct(r.break_point_pct)}</td>
                  <td class="num mono">${r.max_service_run ? `${r.max_service_run} srv` : "—"}</td>
                  <td class="num mono">${r.team_point_diff > 0 ? `+${r.team_point_diff}` : r.team_point_diff}</td>
                  <td>${r.estimated_role ? roleBadgeHtml(r.estimated_role, r.role_confidence, r.secondary_role) : "—"}</td>
                  ${hasProRoster ? (r.pro ? `<td class="num mono"><strong>${r.pro.points_total ?? 0}</strong>${r.pro.pts_per_set != null ? ` (${Number(r.pro.pts_per_set).toFixed(1)})` : ""}</td><td class="num mono">${r.pro.att_pct != null ? fmtPct(r.pro.att_pct, 0) : "—"} / ${r.pro.rec_pos_pct != null ? fmtPct(r.pro.rec_pos_pct, 0) : "—"}</td><td class="num mono">${r.pro.serve_aces ?? 0} / ${r.pro.block_points ?? 0}</td>` : `<td class="num mono">—</td><td class="num mono">—</td><td class="num mono">—</td>`) : ""}
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <div class="tab-panel" data-tab-panel="matches">
      <div class="card">
        <div class="card-header">
          <h2 class="card-title">Calendrier &amp; résultats (${data.matches.length})</h2>
          <div style="display:flex;gap:6px">
            <a href="/teams/${id}?tab=matches" class="btn btn-sm ${!side ? "btn-primary" : ""}" data-link>Tous</a>
            <a href="/teams/${id}?tab=matches&side=HOME" class="btn btn-sm ${side === "HOME" ? "btn-primary" : ""}" data-link>Domicile</a>
            <a href="/teams/${id}?tab=matches&side=AWAY" class="btn btn-sm ${side === "AWAY" ? "btn-primary" : ""}" data-link>Extérieur</a>
          </div>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>J.</th><th>Date</th><th>Code</th><th>Lieu</th><th>Adversaire</th><th>Score</th><th>Sets</th><th>Statut</th></tr></thead>
            <tbody>
              ${data.matches
                .map(
                  (m) => `
                <tr>
                  <td class="mono">${m.tour_label ? esc(m.tour_label) : (m.journee ?? "—")}</td>
                  <td class="mono">${fmtDate(m.date)}</td>
                  <td class="mono"><a href="/matches/${m.id}" class="link-strong" data-link>${esc(m.code)}</a></td>
                  <td><span class="badge">${m.is_home ? "DOM" : "EXT"}</span></td>
                  <td>
                    <div style="display:flex;align-items:center;gap:7px">
                      ${clubAvatarHtml(m.opponent_name, m.opponent_logo_url, m.opponent_colors, "sm")}
                      ${m.opponent_id ? `<a href="/teams/${m.opponent_id}" class="link-strong" data-link>${esc(m.opponent_name)}</a>` : esc(m.opponent_name)}
                    </div>
                  </td>
                  <td class="mono"><strong>${m.home_sets ?? "—"} - ${m.away_sets ?? "—"}</strong> ${m.won === true ? `<span class="badge badge-mint">V</span>` : m.won === false ? `<span class="badge badge-red">D</span>` : ""}</td>
                  <td><div class="set-chips">${(m.set_scores || []).map((s) => `<span class="set-chip">${esc(s)}</span>`).join("")}</div></td>
                  <td>${statusBadge(m.status)}</td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <div class="tab-panel" data-tab-panel="map">
      <div class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Carte des rencontres &amp; déplacements</h2>
            <p class="card-subtitle">Terrains des matchs de l'équipe (regroupement automatique des salles partagées)</p>
          </div>
          ${t.pool_id ? `<a href="/pools/${t.pool_id}" class="btn btn-sm" data-link>Voir la poule →</a>` : ""}
        </div>
        <div id="team-mini-map" class="mini-map-box" style="height:420px"></div>
      </div>
    </div>
  `;

  renderCourtDiagram(document.getElementById("team-rot-court"), {
    mode: "rotation",
    data: st.rotation_stats || {},
  });

  if (hasHistory) {
    renderLineChart(
      document.getElementById("team-chart-box"),
      data.history.map((h) => `${h.season} (${h.pool_code})`),
      [
        { name: "Victoires %", color: "#137A3D", values: data.history.map((h) => h.win_pct) },
        { name: "BP%", color: "#DC4A23", values: data.history.map((h) => h.break_point_pct) },
      ],
      { ySuffix: "%" }
    );
  } else {
    const slices = Object.entries(st.score_distribution || {}).map(([label, count]) => ({ label, count }));
    renderDonutChart(document.getElementById("team-chart-box"), slices, "Matchs");
  }

  const teamMapBox = document.getElementById("team-mini-map");
  let mapMounted = false;
  const ensureMap = () => {
    if (mapMounted || !teamMapBox) return;
    mapMounted = true;
    const mc = data.map_context || {};
    const tMixed = [];
    const tRoutes = [];
    const homeAnchor = mc.home_venue || mc.home_club;
    if (homeAnchor?.latitude && homeAnchor?.longitude) {
      tMixed.push({
        kind: "home",
        color: "#0EA5E9",
        strokeColor: "#FFFFFF",
        radius: 10.5,
        latitude: homeAnchor.latitude,
        longitude: homeAnchor.longitude,
        venue_name: `${t.name} (Base)`,
        title: `${t.name} (Base)`,
        subtitle: `${mc.home_venue ? mc.home_venue.name : t.club_name || ""} · ${homeAnchor.city || ""}`,
        popupHtml: `<div class="map-pop-card"><div class="map-pop-kicker" style="color:#0284C7">Base de l'équipe</div><div class="map-pop-title">${esc(t.name)}</div><div class="map-pop-links-col">${t.club_id ? `<a href="/clubs/${t.club_id}" data-link class="map-pop-sublink">🏐 ${esc(t.club_name)}</a>` : ""}${t.home_venue_id ? `<a href="/venues/${t.home_venue_id}" data-link class="map-pop-sublink">🏟️ ${esc(t.home_venue_name)}</a>` : ""}</div></div>`,
      });
    }
    (mc.match_points || []).forEach((mp) => {
      if (mp.is_home && homeAnchor) return;
      const col = mp.won === true ? "#137A3D" : mp.won === false ? "#C81E1E" : "#6D28D9";
      const resLbl = mp.won === true ? "Victoire" : mp.won === false ? "Défaite" : "À venir";
      tMixed.push({
        kind: "match",
        color: col,
        strokeColor: "#FFFFFF",
        radius: 7.5,
        won: mp.won,
        venue_name: mp.venue_name || mp.city || "Salle",
        city: mp.city || "",
        latitude: mp.latitude,
        longitude: mp.longitude,
        title: `${resLbl} vs ${mp.opponent_name}`,
        subtitle: `${fmtDate(mp.date)} · ${mp.city || mp.venue_name || ""}`,
        popupHtml: `<div class="map-pop-card"><div class="map-pop-kicker" style="color:${col}">${resLbl} · ${fmtDate(mp.date)}</div><div class="map-pop-title">vs ${esc(mp.opponent_name)} (${mp.home_sets ?? "—"}–${mp.away_sets ?? "—"})</div><div class="map-pop-links-col">${mp.opponent_id ? `<a href="/teams/${mp.opponent_id}" data-link class="map-pop-sublink">👥 Équipe adverse</a>` : ""}${mp.venue_id ? `<a href="/venues/${mp.venue_id}" data-link class="map-pop-sublink">🏟️ ${esc(mp.venue_name || "Salle")}</a>` : ""}</div><div class="map-pop-foot"><span>${esc(mp.city || "")}</span><a href="/matches/${mp.match_id}" data-link class="map-pop-cta">Voir le match →</a></div></div>`,
        itemHtml: `<div style="padding:5px 0;border-bottom:1px solid var(--border);display:flex;justify-content:space-between;font-size:12px"><span><strong>vs ${esc(mp.opponent_name)}</strong> (${fmtDate(mp.date)})</span><a href="/matches/${mp.match_id}" data-link class="map-pop-cta">${mp.home_sets ?? "—"}-${mp.away_sets ?? "—"} →</a></div>`,
      });
      if (homeAnchor?.latitude && homeAnchor?.longitude) {
        tRoutes.push({ from: [homeAnchor.longitude, homeAnchor.latitude], to: [mp.longitude, mp.latitude], color: col });
      }
    });
    renderGeoMap(teamMapBox, {
      entityType: "mixed",
      mixedPoints: tMixed,
      routes: tRoutes,
      compact: true,
      height: 420,
      legendItems: [
        { color: "#0EA5E9", label: "Domicile" },
        { color: "#137A3D", label: "Victoire ext." },
        { color: "#C81E1E", label: "Défaite ext." },
        { color: "#6D28D9", label: "À venir" },
      ],
    });
  };

  bindEntityTabs(root, activeTab, (key) => {
    if (key === "map") ensureMap();
  });
  if (activeTab === "map") ensureMap();
  bindTeamJourneyEvents(root, data);
  bindFollowButtons(root);
  return () => destroyMap(teamMapBox);
}

/* ── 5. POOL & COMPETITION DETAIL (UNIFIED MULTI-POOL HUB) ────────────────── */
async function renderPoolWorkspace(container, data, { id, journee = "", teamSeasonId = "", embedded = false, onFilterNavigate = null } = {}) {
  const p = data.pool;
  const st = data.stats || {};
  const evo = data.standings_evolution || {};
  const fmt = data.format_analysis || {};
  const sm = data.single_match || null;
  const tl = data.two_legged || null;
  const tb = data.tour_breakdown || null;
  const isDirectPair = Boolean(sm || tl);
  const isPureKnockout = fmt.type === "knockout" && !tb;
  const hasEvo = Boolean((evo.by_journee || evo.by_date) && !isDirectPair && !tb && !isPureKnockout);
  const hasBracketData = Boolean(
    (fmt.bracket_rounds && fmt.bracket_rounds.length > 0) ||
      (fmt.bracket_sections && fmt.bracket_sections.length > 0)
  );
  const hasVisualFormat = Boolean(tb || hasBracketData || fmt.h2h_matrix);
  const formatTabLabel = tb
    ? (tb.is_knockout_pool ? "Phase Finale & Tours" : "Détail par Tour")
    : fmt.type === "knockout"
      ? "Tableau (Bracket)"
      : fmt.type === "tournament"
        ? "Tours & Phase Finale"
        : "Matrice Dom × Ext";

  const tabDefs = [
    ...(!isDirectPair
      ? [
          {
            key: "standings",
            label: tb ? "Bilan cumulé (brut)" : isPureKnockout ? "Bilan des équipes" : "Classement & Forme",
            count: data.standings.length,
          },
        ]
      : []),
    ...(hasEvo ? [{ key: "evolution", label: "Évolution du classement" }] : []),
    ...(hasVisualFormat ? [{ key: "format", label: formatTabLabel }] : []),
    { key: "matches", label: "Matchs", count: data.matches.length },
    { key: "stats", label: "Stats & Carte" },
  ];
  const defaultTab = isDirectPair ? "matches" : (tb || isPureKnockout ? "format" : "standings");

  const h2hSubtitle =
    fmt.type === "round_robin_single"
      ? "Poule simple (1 confrontation par paire) · Vert = victoire domicile · Rouge = victoire visiteur"
      : fmt.type === "round_robin_double"
        ? "Poule aller-retour (matchs domicile & extérieur) · Vert = victoire domicile · Rouge = victoire visiteur"
        : fmt.type === "round_robin_multi"
          ? "Poule multi-tours / plateaux · Vert = victoire domicile · Rouge = victoire visiteur"
          : "Vert = victoire domicile · Rouge = victoire visiteur · Cliquer un score pour analyser le match";

  container.innerHTML = `
    ${sm ? renderSingleMatchCardHtml(sm, p.competition_name || p.name) : ""}
    ${tl ? renderTwoLeggedCardHtml(tl, p.competition_name || p.name) : ""}
    <div class="kpi-strip">
      <div class="kpi-box"><div class="kpi-label">Équipes / Matchs</div><div class="kpi-val">${st.teams_count ?? 0} / ${st.matches_played ?? 0}</div><div class="kpi-sub">${fmt.label ? `${esc(fmt.label)} · ` : ""}${st.matches_total ?? 0} programmés · ${st.fdme_count ?? 0} FDME${p.match_format_label ? ` · ${esc(p.match_format_label)}` : ""}</div></div>
      <div class="kpi-box"><div class="kpi-label">BP% moyen poule</div><div class="kpi-val" style="color:var(--clay)">${fmtPct(st.avg_break_point_pct)}</div><div class="kpi-sub">FBSO% moy : ${fmtPct(st.avg_immediate_sideout_pct)}</div></div>
      <div class="kpi-box"><div class="kpi-label">5 sets / Victoire Dom.</div><div class="kpi-val">${fmtPct(st.tiebreak_pct)} / ${fmtPct(st.home_win_pct)}</div><div class="kpi-sub">Durée moy : ${st.avg_duration_minutes ?? "—"} min</div></div>
      <div class="kpi-box"><div class="kpi-label">Joueurs uniques</div><div class="kpi-val">${fmtNum(st.unique_players)}</div><div class="kpi-sub">Série max poule : ${st.max_service_run ?? 0} srv</div></div>
    </div>

    ${renderEntityTabs(tabDefs, defaultTab)}

    ${
      !isDirectPair
        ? `<div class="tab-panel" data-tab-panel="standings">
            <div class="card">
              <div class="card-header">
                <div>
                  <h2 class="card-title">${isPureKnockout ? `Bilan des équipes — ${esc(p.code)}` : `Classement ${p.is_provisional ? "provisoire" : "officiel"} FFVB — ${esc(p.code)}`}</h2>
                  <p class="card-subtitle">${esc(p.name)}${tb ? " · Note : en CDF Jeunes ce code poule regroupe plusieurs tours, utilisez l'onglet « Détail par Tour » pour voir chaque mini-poule isolément" : isPureKnockout ? " · Compétition à élimination directe (voir l'onglet Tableau pour l'ordre final)" : ""}</p>
                </div>
                ${embedded ? `<a href="/pools/${p.id}" class="btn btn-sm" data-link>Page dédiée poule ↗</a>` : ""}
              </div>
              ${renderStandingsTableHtml(data.standings, { isProvisional: p.is_provisional })}
            </div>
          </div>`
        : ""
    }

    ${
      hasEvo
        ? `<div class="tab-panel" data-tab-panel="evolution">
            <div class="card">
              <div class="card-header">
                <div>
                  <h2 class="card-title">Évolution du classement</h2>
                  <p class="card-subtitle">Trajectoire des équipes journée après journée ou par ordre chronologique</p>
                </div>
                <div style="display:flex;gap:8px;flex-wrap:wrap">
                  ${evo.by_journee && evo.by_date ? `<select id="pool-evo-axis-${id}" style="height:32px;border-radius:6px;border:1px solid var(--border-strong);padding:0 8px"><option value="by_journee">Par journée</option><option value="by_date">Chronologique (dates)</option></select>` : ""}
                  <select id="pool-evo-mode-${id}" style="height:32px;border-radius:6px;border:1px solid var(--border-strong);padding:0 8px">
                    <option value="ranks">Rang au classement (#1..#N)</option>
                    <option value="points">Points FFVB cumulés</option>
                  </select>
                </div>
              </div>
              <div id="pool-evo-chart-${id}"></div>
            </div>
          </div>`
        : ""
    }

    ${
      hasVisualFormat
        ? `<div class="tab-panel" data-tab-panel="format">
            <div class="stack">
              ${
                tb && (tb.knockout_rounds?.length || tb.knockout_sections?.length)
                  ? `<div class="card">
                      <div class="card-header">
                        <div>
                          <h2 class="card-title">Phase Finale — Tableau &amp; Matchs de classement</h2>
                          <p class="card-subtitle">Arbre connecté des tours finaux et tableaux de classement</p>
                        </div>
                      </div>
                      ${renderBracketHtml(tb.knockout_rounds, tb.knockout_sections)}
                    </div>`
                  : ""
              }
              ${
                tb && tb.tours?.length
                  ? `<div class="card">
                      <div class="card-header">
                        <div>
                          <h2 class="card-title">Poules isolées tour par tour (${tb.tours.length} tour(s))</h2>
                          <p class="card-subtitle">Chaque tour réutilise le code ${esc(p.code)} avec de nouvelles équipes : voici chaque tournoi séparément</p>
                        </div>
                      </div>
                      <div class="cdf-mini-grid">${tb.tours.map((tr) => renderCdfMiniPoolHtml(tr)).join("")}</div>
                    </div>`
                  : ""
              }
              ${
                !tb && hasBracketData
                  ? `<div class="card">
                      <div class="card-header">
                        <div>
                          <h2 class="card-title">${fmt.type === "knockout" ? "Tableau à élimination directe" : "Organisation par tours & phases"}</h2>
                          <p class="card-subtitle">Survolez une équipe pour suivre son parcours · Cliquez un match pour ouvrir son analyse détaillée</p>
                        </div>
                      </div>
                      ${renderBracketHtml(fmt.bracket_rounds, fmt.bracket_sections)}
                    </div>`
                  : ""
              }
              ${
                !tb && isPureKnockout && fmt.ko_ranking?.length
                  ? `<div class="card">
                      <div class="card-header">
                        <div>
                          <h2 class="card-title">Classement issu du tableau</h2>
                          <p class="card-subtitle">Ordre déduit des finales et matchs de classement</p>
                        </div>
                      </div>
                      <div class="table-wrap">
                        <table class="data-table">
                          <thead><tr><th class="num">Rang</th><th>Équipe</th><th class="num">MJ</th><th class="num">V-D</th><th class="num">Sets</th></tr></thead>
                          <tbody>
                            ${fmt.ko_ranking
                              .map(
                                (r) => `
                              <tr>
                                <td class="num mono"><strong>${r.rank <= 3 ? (r.rank === 1 ? "🥇 " : r.rank === 2 ? "🥈 " : "🥉 ") : ""}${esc(r.label)}</strong></td>
                                <td>
                                  <div style="display:flex;align-items:center;gap:8px">
                                    ${clubAvatarHtml(r.team_name, r.club_logo_url, r.club_colors || [], "sm")}
                                    <a href="/teams/${r.team_season_id}" class="link-strong" data-link>${esc(r.team_name)}</a>
                                  </div>
                                </td>
                                <td class="num mono">${r.matches_played}</td>
                                <td class="num mono">${r.wins}-${r.losses}</td>
                                <td class="num mono">${r.sets_won}:${r.sets_lost}</td>
                              </tr>`
                              )
                              .join("")}
                          </tbody>
                        </table>
                      </div>
                    </div>`
                  : ""
              }
              ${
                fmt.h2h_matrix
                  ? `<div class="card">
                      <div class="card-header">
                        <div>
                          <h2 class="card-title">Matrice des confrontations (Domicile × Extérieur)</h2>
                          <p class="card-subtitle">${h2hSubtitle}</p>
                        </div>
                      </div>
                      ${renderH2hMatrixHtml(fmt.h2h_matrix)}
                    </div>`
                  : ""
              }
            </div>
          </div>`
        : ""
    }

    <div class="tab-panel" data-tab-panel="matches">
      <div class="card">
        <div class="card-header">
          <h2 class="card-title">Matchs de la poule (${data.matches.length})</h2>
          <form id="pool-match-filter-${id}" style="display:flex;gap:8px;flex-wrap:wrap">
            <select name="journee" style="height:32px;border-radius:6px;border:1px solid var(--border-strong);padding:0 8px">
              ${selectOptions(data.available_journees.map((j) => ({ value: j, label: `Journée ${j}` })), journee, "Toutes journées")}
            </select>
            <select name="team_season_id" style="height:32px;border-radius:6px;border:1px solid var(--border-strong);padding:0 8px">
              ${selectOptions(data.standings.map((s) => ({ value: s.team_season_id, label: s.team_name })), teamSeasonId, "Toutes équipes")}
            </select>
            <button type="submit" class="btn btn-sm btn-primary">Filtrer</button>
          </form>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>J.</th><th>Date</th><th>Code</th><th>Domicile</th><th>Extérieur</th><th>Score</th><th>Sets</th></tr></thead>
            <tbody>
              ${data.matches
                .map(
                  (m) => `
                <tr>
                  <td class="mono">${m.tour_label ? esc(m.tour_label) : (m.journee ?? "—")}</td>
                  <td class="mono">${fmtDate(m.date)}</td>
                  <td class="mono"><a href="/matches/${m.id}" class="link-strong" data-link>${esc(m.code)}</a></td>
                  <td><div style="display:flex;align-items:center;gap:6px">${clubAvatarHtml(m.home_name, m.home_logo_url, m.home_colors, "sm")}<span style="${m.winner_team_id === m.home_team_id ? "font-weight:700" : ""}">${esc(m.home_name)}</span></div></td>
                  <td><div style="display:flex;align-items:center;gap:6px">${clubAvatarHtml(m.away_name, m.away_logo_url, m.away_colors, "sm")}<span style="${m.winner_team_id === m.away_team_id ? "font-weight:700" : ""}">${esc(m.away_name)}</span></div></td>
                  <td class="mono"><strong>${m.home_sets ?? "—"} - ${m.away_sets ?? "—"}</strong></td>
                  <td><div class="set-chips">${(m.set_scores || []).map((s) => `<span class="set-chip">${esc(s)}</span>`).join("")}</div></td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <div class="tab-panel" data-tab-panel="stats">
      <div class="grid-2">
        <div class="card">
          <div class="card-header"><h2 class="card-title">Meilleurs serveurs de la poule</h2></div>
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>Joueur</th><th>Équipe</th><th class="num">BP</th><th class="num">BP%</th><th class="num">Max</th></tr></thead>
              <tbody>
                ${data.top_servers
                  .map(
                    (sv) => `
                  <tr>
                    <td><a href="/players/${sv.person_id}" class="link-strong" data-link>${esc(sv.full_name)}</a></td>
                    <td style="font-size:12px">${esc(sv.team_name)}</td>
                    <td class="num mono"><strong>${sv.points_won_serving}</strong>/${sv.serves_attempted}</td>
                    <td class="num mono">${fmtPct(sv.break_point_pct)}</td>
                    <td class="num mono">${sv.max_service_run} srv</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>
        <div class="card">
          <div class="card-header"><h2 class="card-title">Carte des clubs de la poule</h2></div>
          <div id="pool-mini-map-${id}" class="mini-map-box" style="height:360px"></div>
        </div>
      </div>
    </div>
  `;

  document.getElementById(`pool-match-filter-${id}`)?.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const fd = new FormData(ev.currentTarget);
    if (onFilterNavigate) {
      onFilterNavigate(String(fd.get("journee") || ""), String(fd.get("team_season_id") || ""));
    }
  });

  if (hasEvo) {
    const axisSel = document.getElementById(`pool-evo-axis-${id}`);
    const modeSel = document.getElementById(`pool-evo-mode-${id}`);
    const evoTarget = document.getElementById(`pool-evo-chart-${id}`);
    const drawEvo = () => {
      const axisKey = axisSel ? axisSel.value : (evo.by_journee ? "by_journee" : "by_date");
      renderStandingsEvolutionChart(evoTarget, evo[axisKey], { mode: modeSel.value });
    };
    drawEvo();
    axisSel?.addEventListener("change", drawEvo);
    modeSel?.addEventListener("change", drawEvo);
  }

  const mapBox = document.getElementById(`pool-mini-map-${id}`);
  let mapMounted = false;
  const ensureMap = () => {
    if (mapMounted || !mapBox) return;
    mapMounted = true;
    renderGeoMap(mapBox, {
      entityType: "clubs",
      clubs: (data.club_markers || []).map((cm) => ({
        id: cm.club_id,
        name: cm.name,
        city: cm.city,
        department: cm.department || "",
        colors: cm.colors || [],
        latitude: cm.latitude,
        longitude: cm.longitude,
        precision: cm.precision,
        teams_count: 1,
        matches_played: (cm.wins || 0) + (cm.losses || 0),
        win_pct: cm.win_pct,
        divisions: cm.rank ? [`#${cm.rank} · ${cm.team_name}`] : [],
      })),
      colorMode: "win_pct",
      compact: true,
      height: 360,
    });
  };

  bindEntityTabs(container, defaultTab, (key) => {
    if (key === "stats") ensureMap();
    if (key === "format") bindBracketInteractions(container);
  });
  bindBracketInteractions(container);
  const onResize = () => drawBracketConnectors(container);
  window.addEventListener("resize", onResize);

  return () => {
    window.removeEventListener("resize", onResize);
    destroyMap(mapBox);
  };
}

export async function renderPoolDetailView(root, id, query) {
  const journee = query.get("journee") || "";
  const teamSeasonId = query.get("team_season_id") || "";
  const data = await apiGet(`/api/pools/${id}`, { journee, team_season_id: teamSeasonId });
  const p = data.pool;
  const siblings = data.sibling_pools || [];
  const fmt = data.format_analysis || {};
  const poolReportCtx = {
    entityType: "pool",
    entityId: id,
    entityLabel: `${p.code} — ${p.name}`,
    season: p.season || "",
  };
  setReportContext(poolReportCtx);

  root.innerHTML = `
    ${breadcrumbs([
      { label: "Accueil", href: "/" },
      { label: "Compétitions", href: "/competitions" },
      { label: p.series_title || p.competition_name, href: `/competitions/${p.competition_id}` },
      { label: p.code },
    ])}

    <section class="entity-hero">
      <div class="entity-hero-grid">
        <div>
          <div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:4px">
            <span class="eyebrow" style="color:#FDE68A;margin:0">${esc(p.season)} · ${esc(p.organizer_name)}</span>
            ${levelBadgeHtml(p.level_meta || p.division, { large: true })}
            ${genderBadge(p.gender)}
            ${fmt.label ? `<span class="badge" style="background:rgba(255,255,255,0.14);color:#FDE68A">${esc(fmt.label)}</span>` : ""}
            <span class="badge ${p.is_provisional ? "badge-amber" : "badge-mint"}">${p.is_provisional ? "En cours · Provisoire" : "Terminée"}</span>
          </div>
          <h1 class="entity-hero-title">${esc(p.code)} — ${esc(p.name)}</h1>
          <p style="margin:2px 0 0;color:rgba(255,255,255,0.8);font-size:13.5px">
            Compétition : <a href="/competitions/${p.competition_id}" data-link style="text-decoration:underline;color:#fff;font-weight:600">${esc(p.series_title || p.competition_name)}</a>
            · ${esc(p.category)}${p.match_format_label ? ` · ${esc(p.match_format_label)}` : ""}
          </p>
        </div>
        <div class="entity-hero-aside">
          <a href="/competitions/${p.competition_id}" class="btn btn-ghost" data-link>Toutes les poules de la compétition →</a>
          ${followButtonHtml("pool", id, { label: `${p.code} — ${p.name}` })}
        </div>
      </div>
      ${heroUtilityBarHtml(p.ffvb_links, poolReportCtx, { ffvbTitle: "Source FFVB" })}
    </section>

    ${
      siblings.length > 1
        ? `<div class="pool-switcher-strip">
            <span style="font-size:11.5px;font-weight:700;text-transform:uppercase;letter-spacing:0.06em;color:var(--ink-muted);margin-right:4px">Naviguer entre les poules (${siblings.length}) :</span>
            ${siblings
              .map(
                (sp) => `<a href="/pools/${sp.id}" data-link class="pool-pill ${sp.is_current ? "active" : ""}" title="${esc(sp.name)}">${esc(sp.code)} <span style="opacity:0.75;font-size:11px">(${sp.teams_count})</span></a>`
              )
              .join("")}
          </div>`
        : ""
    }

    <div id="pool-workspace-mount"></div>
  `;

  bindFollowButtons(root);

  return await renderPoolWorkspace(document.getElementById("pool-workspace-mount"), data, {
    id,
    journee,
    teamSeasonId,
    embedded: false,
    onFilterNavigate: (j, ts) => {
      const pr = new URLSearchParams();
      if (j) pr.set("journee", j);
      if (ts) pr.set("team_season_id", ts);
      navigate(`/pools/${id}${pr.toString() ? `?${pr.toString()}` : ""}`);
    },
  });
}

export async function renderCompetitionDetailView(root, id, query) {
  const requestedPoolId = query?.get("pool_id") ? Number(query.get("pool_id")) : null;
  const data = await apiGet(`/api/competitions/${id}`);
  const c = data.competition;
  const st = data.stats || {};
  const pools = data.pools || [];
  const cdf = data.cdf_tournament || null;
  const sm = data.single_match || null;
  const compReportCtx = {
    entityType: "competition",
    entityId: id,
    entityLabel: c.name,
    season: c.season || "",
  };
  setReportContext(compReportCtx);
  let selectedPoolId = requestedPoolId && pools.some((p) => p.id === requestedPoolId) ? requestedPoolId : (pools[0]?.id || null);
  let activePoolCleanup = null;

  const compTabs = [
    ...(cdf ? [{ key: "cdf", label: cdf.has_phase_finale ? "Phase Finale & Tours" : "Tours & Clubs", count: (cdf.preliminary_tours || []).length + (cdf.has_phase_finale ? 1 : 0) }] : []),
    { key: "navigator", label: sm ? "Détails du match" : "Navigation par poule", count: pools.length },
    ...(!sm ? [{ key: "overview", label: "Vue comparative des poules", count: pools.length }] : []),
  ];
  const defaultCompTab = requestedPoolId ? "navigator" : (cdf ? "cdf" : "navigator");

  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Compétitions", href: "/competitions" }, { label: c.name }])}

    <section class="entity-hero">
      <div class="entity-hero-grid">
        <div>
          <div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:4px">
            <span class="eyebrow" style="color:#FDE68A;margin:0">${esc(c.season)} · ${esc(c.echelon)}</span>
            ${levelBadgeHtml(c.level_meta, { large: true })}
            ${c.match_format_label ? `<span class="badge" style="background:rgba(255,255,255,0.14);color:#fff">${esc(c.match_format_label)}</span>` : ""}
          </div>
          <h1 class="entity-hero-title">${esc(c.name)}</h1>
          <p style="margin:2px 0 0;color:rgba(255,255,255,0.8);font-size:13.5px">
            Organisateur : <a href="/entities/${c.organizer_id}" data-link style="text-decoration:underline;color:#fff;font-weight:600">${esc(c.organizer_name)} (${esc(c.organizer_code)})</a>
          </p>
        </div>
        <div class="entity-hero-aside">
          <div class="hero-stat-chip"><div class="hero-stat-chip-label">${sm ? "Match" : "Poules"}</div><div class="hero-stat-chip-val">${sm ? `${st.teams_count ?? 2} éq.` : (st.pools_count ?? pools.length)}</div><div class="hero-stat-chip-sub">${st.teams_count ?? 0} équipes</div></div>
          <div class="hero-stat-chip"><div class="hero-stat-chip-label">Matchs joués</div><div class="hero-stat-chip-val">${st.matches_played ?? 0} / ${st.matches_total ?? 0}</div><div class="hero-stat-chip-sub">${fmtNum(st.unique_players)} joueurs</div></div>
          ${followButtonHtml("competition", id, { label: c.name })}
        </div>
      </div>
      ${heroUtilityBarHtml(c.ffvb_links, compReportCtx, { ffvbTitle: "Source FFVB" })}
    </section>

    ${sm ? renderSingleMatchCardHtml(sm, c.name) : ""}

    ${renderEntityTabs(compTabs, defaultCompTab)}

    ${
      cdf
        ? `<div class="tab-panel" data-tab-panel="cdf">${renderCdfTournamentHtml(cdf)}</div>`
        : ""
    }

    <div class="tab-panel" data-tab-panel="navigator">
      ${
        pools.length
          ? `<div class="pool-switcher-strip" id="comp-pool-pills">
              <span style="font-size:11.5px;font-weight:700;text-transform:uppercase;letter-spacing:0.06em;color:var(--ink-muted);margin-right:4px">Choisir une poule :</span>
              ${pools
                .map(
                  (p) => `<button type="button" class="pool-pill ${p.id === selectedPoolId ? "active" : ""}" data-comp-pool="${p.id}">
                    <span>${esc(p.code)}</span>
                    <span style="opacity:0.75;font-size:11px">(${esc(p.gender === "MASCULIN" ? "M" : p.gender === "FEMININ" ? "F" : "X")} · ${p.teams_count})</span>
                  </button>`
                )
                .join("")}
            </div>
            <div id="comp-embedded-pool"></div>`
          : `<div class="card empty-state">Aucune poule rattachée à cette compétition.</div>`
      }
    </div>

    <div class="tab-panel" data-tab-panel="overview">
      <div class="grid-3">
        ${pools
          .map(
            (p) => `
          <div class="comp-prestige-card">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
              <a href="/pools/${p.id}" data-link class="badge badge-navy">${esc(p.code)}</a>
              ${levelBadgeHtml(p.level_meta || p.division, { short: true })}
            </div>
            <div>
              <a href="/pools/${p.id}" class="link-strong" data-link style="font-size:14.5px">${esc(p.name)}</a>
              <div style="font-size:12px;color:var(--ink-muted)">${esc(p.category)} · ${esc(p.gender)} · ${p.teams_count} éq. · ${p.matches_played}/${p.matches_total} M</div>
            </div>
            ${
              (p.top_standings || []).length
                ? `<div style="border-top:1px solid var(--border);padding-top:8px;display:flex;flex-direction:column;gap:5px">
                    ${p.top_standings
                      .map(
                        (s) => `
                      <div style="display:flex;justify-content:space-between;align-items:center;font-size:12px;gap:6px">
                        <span style="display:flex;align-items:center;gap:5px;min-width:0">
                          <span class="mono" style="color:var(--ink-muted);width:16px">#${s.rank}</span>
                          ${clubAvatarHtml(s.team_name, s.club_logo_url, s.club_colors, "sm")}
                          <span style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(s.team_name)}</span>
                        </span>
                        <span class="mono" style="font-weight:700;flex-shrink:0">${s.ranking_points} pts</span>
                      </div>`
                      )
                      .join("")}
                  </div>`
                : ""
            }
            <div style="display:flex;justify-content:space-between;align-items:center;border-top:1px solid var(--border);padding-top:8px;margin-top:auto">
              <span class="badge ${p.is_provisional ? "badge-amber" : "badge-mint"}">${p.is_provisional ? "Provisoire" : "Complet"}</span>
              <button type="button" class="btn btn-sm" data-open-pool="${p.id}">Explorer →</button>
            </div>
          </div>`
          )
          .join("")}
      </div>
    </div>
  `;

  async function loadEmbeddedPool(pid, j = "", tsId = "") {
    if (!pid) return;
    selectedPoolId = pid;
    root.querySelectorAll("[data-comp-pool]").forEach((btn) => {
      btn.classList.toggle("active", Number(btn.getAttribute("data-comp-pool")) === pid);
    });
    const mount = document.getElementById("comp-embedded-pool");
    if (!mount) return;
    if (typeof activePoolCleanup === "function") {
      activePoolCleanup();
      activePoolCleanup = null;
    }
    mount.innerHTML = volleyLoaderHtml("Chargement de la poule…");
    const poolData = await apiGet(`/api/pools/${pid}`, { journee: j, team_season_id: tsId });
    activePoolCleanup = await renderPoolWorkspace(mount, poolData, {
      id: `emb-${pid}`,
      journee: j,
      teamSeasonId: tsId,
      embedded: true,
      onFilterNavigate: (nj, nts) => loadEmbeddedPool(pid, nj, nts),
    });
  }

  const activateTab = bindEntityTabs(root, defaultCompTab, (key) => {
    if (key === "navigator") bindBracketInteractions(document.getElementById("comp-embedded-pool"));
    if (key === "cdf") bindBracketInteractions(root);
  });
  bindFollowButtons(root);
  if (cdf) bindCdfTournamentEvents(root, cdf);

  root.querySelectorAll("[data-comp-pool]").forEach((btn) => {
    btn.addEventListener("click", () => loadEmbeddedPool(Number(btn.getAttribute("data-comp-pool"))));
  });
  root.querySelectorAll("[data-open-pool]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const pid = Number(btn.getAttribute("data-open-pool"));
      activateTab("navigator");
      loadEmbeddedPool(pid);
    });
  });

  if (selectedPoolId) {
    await loadEmbeddedPool(selectedPoolId);
  }

  return () => {
    if (typeof activePoolCleanup === "function") activePoolCleanup();
  };
}

/* ── 6. COACH, REFEREE, VENUE & ENTITY DETAILS ────────────────────────────── */
export async function renderCoachDetailView(root, id, query) {
  const season = query.get("season") || "";
  const data = await apiGet(`/api/coaches/${id}`, { season });
  const p = data.person;
  const c = data.career || {};
  const sen = data.seniority || {};
  const lvl = data.level_summary || {};
  const currentClub = (data.clubs || []).find((cl) => cl.is_current) || (data.clubs || [])[0] || null;
  const mapInfo = buildMatchMapData(data.matches || [], { roleLabelFn: (m) => m.role });
  const coachReportCtx = {
    entityType: "coach",
    entityId: id,
    entityLabel: p.full_name,
    season,
  };
  setReportContext(coachReportCtx);

  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Coachs", href: "/coaches" }, { label: p.full_name }])}

    <section class="entity-hero">
      <div class="entity-hero-grid">
        <div class="entity-hero-identity">
          ${currentClub ? clubAvatarHtml(currentClub.name, currentClub.logo_url, currentClub.colors, "lg") : ""}
          <div>
            <div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:4px">
              <span class="eyebrow" style="color:#FDE68A;margin:0">Fiche Coach / Officiel</span>
              <span class="mono badge" style="background:rgba(255,255,255,0.14);color:#fff">Licence ${esc(p.licence || "N/A")}</span>
              ${multiRolePills(p, "coach")}
            </div>
            <h1 class="entity-hero-title">${esc(p.full_name)}</h1>
            <div class="entity-hero-meta">
              ${(data.clubs || [])
                .map(
                  (cl) => `<a href="/clubs/${cl.id}" data-link style="display:inline-flex;align-items:center;gap:5px;padding:4px 10px;border-radius:999px;background:rgba(255,255,255,${cl.is_current ? "0.16" : "0.08"});font-size:12px;font-weight:600">
                    ${clubAvatarHtml(cl.name, cl.logo_url, cl.colors, "sm")}
                    <span>${esc(cl.name)}</span>
                  </a>`
                )
                .join("")}
            </div>
          </div>
        </div>
        <div class="entity-hero-aside">
          <div class="hero-stat-chip">
            <div class="hero-stat-chip-label">Matchs &amp; Victoires</div>
            <div class="hero-stat-chip-val">${c.matches_coached ?? 0} MJ · ${fmtPct(c.win_pct)}</div>
            <div class="hero-stat-chip-sub">${c.wins ?? 0}V – ${c.losses ?? 0}D</div>
          </div>
          <div class="hero-stat-chip">
            <div class="hero-stat-chip-label">Niveau Max</div>
            <div class="hero-stat-chip-val" style="margin-top:4px">${lvl.max_level_current_season ? levelBadgeHtml(lvl.max_level_current_season, { large: true }) : "—"}</div>
            <div class="hero-stat-chip-sub">${lvl.is_career_higher && lvl.max_level_career ? `Carrière : ${esc(lvl.max_level_career.label)}` : esc(sen.known_span_label || "")}</div>
          </div>
          ${followButtonHtml("coach", id, { label: p.full_name })}
        </div>
      </div>
      ${heroUtilityBarHtml([], coachReportCtx)}
    </section>

    ${renderEntityTabs(
      [
        { key: "overview", label: "Synthèse & Niveaux" },
        { key: "seasons", label: "Saisons & Équipes", count: data.seasons.length },
        { key: "matches", label: "Matchs & Carte", count: data.matches.length },
      ],
      "overview"
    )}

    <div class="tab-panel" data-tab-panel="overview">
      <div class="kpi-strip">
        <div class="kpi-box"><div class="kpi-label">Matchs dirigés</div><div class="kpi-val">${c.matches_coached ?? 0}</div><div class="kpi-sub">${c.seasons_played ?? 0} saison(s) · ${c.teams_count ?? 0} équipe(s)</div></div>
        <div class="kpi-box"><div class="kpi-label">Bilan V–D</div><div class="kpi-val">${c.wins ?? 0}V – ${c.losses ?? 0}D</div><div class="kpi-sub">${fmtPct(c.win_pct)}</div></div>
        <div class="kpi-box"><div class="kpi-label">Note &amp; Eff. Temps-Morts</div><div class="kpi-val" style="color:var(--clay)">${c.avg_timeout_rating !== null && c.avg_timeout_rating !== undefined ? `${Number(c.avg_timeout_rating).toFixed(2)} /10` : fmtPct(c.timeout_efficiency_pct)}</div><div class="kpi-sub">${c.timeouts_effective ?? 0}/${c.timeouts_called ?? 0} TM eff. (${fmtPct(c.timeout_efficiency_pct)})</div></div>
        <div class="kpi-box"><div class="kpi-label">Tie-breaks</div><div class="kpi-val">${c.tiebreaks_won ?? 0} / ${c.tiebreaks_played ?? 0}</div><div class="kpi-sub">${c.substitutions_made ?? 0} remplacements</div></div>
      </div>
      <div class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Niveaux dirigés par ordre chronologique</h2>
            <p class="card-subtitle">Vert = victoire · Rouge = défaite · Cliquer pour ouvrir le match</p>
          </div>
        </div>
        <div id="coach-level-timeline"></div>
      </div>
    </div>

    <div class="tab-panel" data-tab-panel="seasons">
      <div class="card">
        <div class="card-header"><h2 class="card-title">Saisons &amp; Équipes dirigées</h2></div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Saison</th><th>Équipe</th><th>Poule &amp; Niveau</th><th class="num">M</th><th class="num">V-D</th><th class="num">TB</th><th class="num">TM Eff.</th><th class="num">Rempl.</th></tr></thead>
            <tbody>
              ${data.seasons
                .map(
                  (s) => `
                <tr>
                  <td class="mono">${esc(s.season)}</td>
                  <td>
                    <div style="display:flex;align-items:center;gap:7px">
                      ${clubAvatarHtml(s.club_name || s.team_name, s.club_logo_url, [], "sm")}
                      <a href="/teams/${s.team_season_id}" class="link-strong" data-link>${esc(s.team_name)}</a>
                    </div>
                  </td>
                  <td><a href="/pools/${s.pool_id}" data-link class="badge">${esc(s.pool_code)}</a> ${levelBadgeHtml(s.level_meta || s.division, { short: true })}</td>
                  <td class="num mono">${s.matches_coached}</td>
                  <td class="num mono">${s.wins}-${s.losses}</td>
                  <td class="num mono">${s.tiebreaks_won}/${s.tiebreaks_played}</td>
                  <td class="num mono">${s.timeouts_effective}/${s.timeouts_called} (${fmtPct(s.timeout_efficiency_pct)})</td>
                  <td class="num mono">${s.substitutions_made}</td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <div class="tab-panel" data-tab-panel="matches">
      <div class="stack">
        <div class="card" style="padding:12px">
          <div class="card-header" style="margin-bottom:8px"><h2 class="card-title">Carte des matchs dirigés</h2></div>
          <div id="coach-matches-map" class="mini-map-box" style="height:360px"></div>
        </div>
        <div class="card">
          <div class="card-header"><h2 class="card-title">Matchs récents (${data.matches.length})</h2></div>
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>Date</th><th>Code</th><th>Niveau</th><th>Rôle</th><th>Affiche</th><th>Score</th></tr></thead>
              <tbody>
                ${data.matches
                  .map(
                    (m) => `
                  <tr>
                    <td class="mono">${fmtDate(m.date)}</td>
                    <td class="mono"><a href="/matches/${m.match_id}" class="link-strong" data-link>${esc(m.code)}</a></td>
                    <td>${levelBadgeHtml({ label: m.level_short || m.division, tier: m.level_tier })}</td>
                    <td><span class="badge">${esc(m.role)}</span></td>
                    <td>${esc(m.home_name)} vs ${esc(m.away_name)}</td>
                    <td class="mono"><strong>${esc(m.score || "—")}</strong> ${m.won === true ? `<span class="badge badge-mint">V</span>` : m.won === false ? `<span class="badge badge-red">D</span>` : ""}</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  `;

  renderPlayerLevelTimelineChart(document.getElementById("coach-level-timeline"), data.matches || [], lvl.chart_levels || [], {
    onMatchClick: (mid) => navigate(`/matches/${mid}`),
  });

  const mapBox = document.getElementById("coach-matches-map");
  let mapMounted = false;
  const ensureMap = () => {
    if (mapMounted || !mapBox) return;
    mapMounted = true;
    renderGeoMap(mapBox, {
      entityType: "mixed",
      mixedPoints: mapInfo.points,
      compact: true,
      height: 360,
      legendItems: [
        { color: "#137A3D", label: "Victoire" },
        { color: "#C81E1E", label: "Défaite" },
      ],
    });
  };
  bindEntityTabs(root, "overview", (key) => {
    if (key === "matches") ensureMap();
  });
  bindFollowButtons(root);
  return () => destroyMap(mapBox);
}

export async function renderRefereeDetailView(root, id, query) {
  const season = query.get("season") || "";
  const data = await apiGet(`/api/referees/${id}`, { season });
  const p = data.person;
  const c = data.career || {};
  const sen = data.seniority || {};
  const lvl = data.level_summary || {};
  const mapInfo = buildMatchMapData(data.matches || [], { roleLabelFn: (m) => m.role });
  const refReportCtx = {
    entityType: "referee",
    entityId: id,
    entityLabel: p.full_name,
    season,
  };
  setReportContext(refReportCtx);

  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Arbitres", href: "/referees" }, { label: p.full_name }])}

    <section class="entity-hero">
      <div class="entity-hero-grid">
        <div>
          <div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:4px">
            <span class="eyebrow" style="color:#FDE68A;margin:0">Fiche Arbitre / Officiel</span>
            <span class="mono badge" style="background:rgba(255,255,255,0.14);color:#fff">Licence ${esc(p.licence || "N/A")}</span>
            ${multiRolePills(p, "referee")}
          </div>
          <h1 class="entity-hero-title">${esc(p.full_name)}</h1>
          <p style="margin:2px 0 0;color:rgba(255,255,255,0.78);font-size:13.5px">${p.default_league_code ? `Ligue : ${esc(p.default_league_code)} · ` : ""}${esc(sen.known_span_label || "")}</p>
        </div>
        <div class="entity-hero-aside">
          <div class="hero-stat-chip"><div class="hero-stat-chip-label">Matchs officiés</div><div class="hero-stat-chip-val">${c.matches_officiated ?? 0}</div><div class="hero-stat-chip-sub">${c.five_set_matches ?? 0} matchs en 5 sets</div></div>
          <div class="hero-stat-chip">
            <div class="hero-stat-chip-label">Niveau Max Officié</div>
            <div class="hero-stat-chip-val" style="margin-top:4px">${lvl.max_level_current_season ? levelBadgeHtml(lvl.max_level_current_season, { large: true }) : "—"}</div>
            <div class="hero-stat-chip-sub">${lvl.is_career_higher && lvl.max_level_career ? `Carrière : ${esc(lvl.max_level_career.label)}` : ""}</div>
          </div>
          ${followButtonHtml("referee", id, { label: p.full_name })}
        </div>
      </div>
      ${heroUtilityBarHtml([], refReportCtx)}
    </section>

    ${renderEntityTabs(
      [
        { key: "overview", label: "Synthèse & Rôles" },
        { key: "seasons", label: "Saisons & Niveaux", count: data.seasons.length },
        { key: "matches", label: "Matchs & Carte", count: data.matches.length },
      ],
      "overview"
    )}

    <div class="tab-panel" data-tab-panel="overview">
      <div class="kpi-strip">
        <div class="kpi-box"><div class="kpi-label">Matchs officiés</div><div class="kpi-val">${c.matches_officiated ?? 0}</div><div class="kpi-sub">1er: ${c.matches_first_ref ?? 0} · 2e: ${c.matches_second_ref ?? 0} · Marq: ${c.matches_scorer ?? 0}</div></div>
        <div class="kpi-box"><div class="kpi-label">Matchs en 5 sets</div><div class="kpi-val">${c.five_set_matches ?? 0}</div><div class="kpi-sub">${fmtPct(c.tiebreak_pct)} des matchs</div></div>
        <div class="kpi-box"><div class="kpi-label">Durée moyenne</div><div class="kpi-val">${c.avg_duration_minutes ?? "—"} min</div><div class="kpi-sub">Total : ${fmtNum(c.total_duration_minutes)} min</div></div>
        <div class="kpi-box"><div class="kpi-label">Victoires Domicile</div><div class="kpi-val">${fmtPct(c.home_win_pct)}</div><div class="kpi-sub">Sanctions : ${c.sanctions_issued ?? 0}</div></div>
      </div>
      <div class="grid-2">
        <div class="card">
          <div class="card-header"><h2 class="card-title">Répartition par fonction</h2></div>
          <div id="ref-roles-donut"></div>
        </div>
        <div class="card">
          <div class="card-header"><h2 class="card-title">Niveaux arbitrés (chronologique)</h2></div>
          <div id="ref-level-timeline"></div>
        </div>
      </div>
    </div>

    <div class="tab-panel" data-tab-panel="seasons">
      <div class="card">
        <div class="card-header"><h2 class="card-title">Activité par saison</h2></div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Saison</th><th class="num">Matchs</th><th class="num">1er</th><th class="num">2e</th><th class="num">Marq.</th><th class="num">5 sets</th><th class="num">Durée moy</th></tr></thead>
            <tbody>
              ${data.seasons
                .map(
                  (s) => `
                <tr>
                  <td class="mono">${esc(s.season)}</td>
                  <td class="num mono"><strong>${s.matches_officiated}</strong></td>
                  <td class="num mono">${s.matches_first_ref}</td>
                  <td class="num mono">${s.matches_second_ref}</td>
                  <td class="num mono">${s.matches_scorer}</td>
                  <td class="num mono">${s.five_set_matches}</td>
                  <td class="num mono">${s.avg_duration_minutes ?? "—"}m</td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <div class="tab-panel" data-tab-panel="matches">
      <div class="stack">
        <div class="card" style="padding:12px">
          <div class="card-header" style="margin-bottom:8px"><h2 class="card-title">Carte des salles arbitrées</h2></div>
          <div id="ref-matches-map" class="mini-map-box" style="height:360px"></div>
        </div>
        <div class="card">
          <div class="card-header"><h2 class="card-title">Derniers matchs officiés (${data.matches.length})</h2></div>
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>Date</th><th>Code</th><th>Niveau / Poule</th><th>Fonction</th><th>Affiche</th><th>Score</th><th class="num">Durée</th></tr></thead>
              <tbody>
                ${data.matches
                  .map(
                    (m) => `
                  <tr>
                    <td class="mono">${fmtDate(m.date)}</td>
                    <td class="mono"><a href="/matches/${m.match_id}" class="link-strong" data-link>${esc(m.code)}</a></td>
                    <td>${levelBadgeHtml({ label: m.level_short || m.division, tier: m.level_tier })} <a href="/pools/${m.pool_id}" data-link class="badge">${esc(m.pool_code)}</a></td>
                    <td><span class="badge">${esc(m.role)}</span></td>
                    <td>${esc(m.home_name)} vs ${esc(m.away_name)}</td>
                    <td class="mono"><strong>${esc(m.score || "—")}</strong></td>
                    <td class="num mono">${m.duration_minutes ? `${m.duration_minutes}m` : "—"}</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  `;

  const roleSlices = Object.entries(c.roles || {}).map(([label, count]) => ({ label, count }));
  renderDonutChart(document.getElementById("ref-roles-donut"), roleSlices, "Matchs");
  renderPlayerLevelTimelineChart(document.getElementById("ref-level-timeline"), data.matches || [], lvl.chart_levels || [], {
    onMatchClick: (mid) => navigate(`/matches/${mid}`),
  });

  const mapBox = document.getElementById("ref-matches-map");
  let mapMounted = false;
  const ensureMap = () => {
    if (mapMounted || !mapBox) return;
    mapMounted = true;
    renderGeoMap(mapBox, {
      entityType: "mixed",
      mixedPoints: mapInfo.points,
      compact: true,
      height: 360,
    });
  };
  bindEntityTabs(root, "overview", (key) => {
    if (key === "matches") ensureMap();
  });
  bindFollowButtons(root);
  return () => destroyMap(mapBox);
}

export async function renderVenueDetailView(root, id, query) {
  const season = query.get("season") || "";
  const data = await apiGet(`/api/venues/${id}`, { season });
  const v = data.venue;
  const st = data.stats;
  const venueReportCtx = {
    entityType: "venue",
    entityId: id,
    entityLabel: v.name,
    season,
  };
  setReportContext(venueReportCtx);
  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Salles", href: "/venues" }, { label: v.name }])}
    <section class="entity-hero">
      <div class="entity-hero-grid">
        <div>
          <span class="eyebrow" style="color:#FDE68A">Gymnase / Complexe Sportif</span>
          <h1 class="entity-hero-title">${esc(v.name)}</h1>
          <p style="margin:2px 0 0;color:rgba(255,255,255,0.8)">${esc(v.postal_code || "")} ${esc(v.city || "")} ${v.department ? `(${esc(v.department)})` : ""}</p>
        </div>
        <div class="entity-hero-aside">
          <div class="hero-stat-chip"><div class="hero-stat-chip-label">Matchs accueillis</div><div class="hero-stat-chip-val">${st.matches_total}</div><div class="hero-stat-chip-sub">${st.matches_played} joués</div></div>
          <div class="hero-stat-chip"><div class="hero-stat-chip-label">Victoires Domicile</div><div class="hero-stat-chip-val">${fmtPct(st.home_win_pct)}</div><div class="hero-stat-chip-sub">Moy. ${st.avg_duration_minutes ?? "—"} min</div></div>
          ${followButtonHtml("venue", id, { label: v.name })}
        </div>
      </div>
      ${heroUtilityBarHtml([], venueReportCtx)}
    </section>

    <div class="grid-2" style="margin-bottom:18px">
      <div class="card">
        <div class="card-header"><h2 class="card-title">Localisation</h2></div>
        <div id="venue-mini-map" class="mini-map-box"></div>
        ${v.transport ? `<p style="font-size:12.5px;color:var(--ink-soft);margin-top:8px"><strong>Accès :</strong> ${esc(v.transport)}</p>` : ""}
      </div>
      <div class="card">
        <div class="card-header"><h2 class="card-title">Équipes résidentes (${data.resident_teams.length})</h2></div>
        <div style="max-height:270px;overflow-y:auto">
          ${data.resident_teams
            .map(
              (rt) => `
            <div style="padding:6px 0;border-bottom:1px solid var(--border);display:flex;justify-content:space-between;align-items:center;gap:8px">
              <div style="display:flex;align-items:center;gap:7px">
                ${clubAvatarHtml(rt.club_name || rt.team_name, rt.club_logo_url, [], "sm")}
                <a href="/teams/${rt.team_season_id}" class="link-strong" data-link>${esc(rt.team_name)}</a>
              </div>
              <span class="mono badge">${esc(rt.season)}</span>
            </div>`
            )
            .join("") || `<p class="card-subtitle">Aucune équipe rattachée directement.</p>`}
        </div>
      </div>
    </div>
    <div class="card">
      <div class="card-header"><h2 class="card-title">Rencontres dans cette salle</h2></div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>Date</th><th>Code</th><th>Poule</th><th>Domicile</th><th>Extérieur</th><th>Score</th><th>Statut</th></tr></thead>
          <tbody>
            ${data.matches
              .map(
                (m) => `
              <tr>
                <td class="mono">${fmtDate(m.date)}</td>
                <td class="mono"><a href="/matches/${m.id}" class="link-strong" data-link>${esc(m.code)}</a></td>
                <td><span class="badge">${esc(m.pool_code)}</span></td>
                <td><div style="display:flex;align-items:center;gap:6px">${clubAvatarHtml(m.home_name, m.home_logo_url, [], "sm")}<span>${esc(m.home_name)}</span></div></td>
                <td><div style="display:flex;align-items:center;gap:6px">${clubAvatarHtml(m.away_name, m.away_logo_url, [], "sm")}<span>${esc(m.away_name)}</span></div></td>
                <td class="mono"><strong>${m.home_sets ?? "—"} - ${m.away_sets ?? "—"}</strong></td>
                <td>${statusBadge(m.status)}</td>
              </tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>
    </div>
  `;
  const mapBox = document.getElementById("venue-mini-map");
  const vMixed = [];
  if (v.latitude && v.longitude) {
    vMixed.push({
      kind: "venue",
      color: "#F59E0B",
      strokeColor: "#0B192C",
      radius: 11,
      latitude: v.latitude,
      longitude: v.longitude,
      title: v.name,
      subtitle: `${v.postal_code || ""} ${v.city || ""} · ${st.matches_total} match(s)`,
      popupHtml: `<div class="map-pop-card"><div class="map-pop-kicker" style="color:#D97706">Gymnase</div><div class="map-pop-title">${esc(v.name)}</div><div class="map-pop-muted">${esc(v.postal_code || "")} ${esc(v.city || "")}</div></div>`,
    });
  }
  (data.resident_clubs || []).forEach((rc) => {
    if (!rc.latitude || !rc.longitude) return;
    const col = rc.colors?.length ? (rc.colors[0].hex === "#F8FAFC" && rc.colors[1] ? rc.colors[1].hex : rc.colors[0].hex) : "#0EA5E9";
    vMixed.push({
      kind: "club",
      color: col,
      strokeColor: "#FFFFFF",
      radius: 8,
      latitude: rc.latitude,
      longitude: rc.longitude,
      title: rc.name,
      subtitle: `Club résident · ${rc.city || ""}`,
      popupHtml: `<div class="map-pop-card"><div class="map-pop-kicker">Club résident</div><div class="map-pop-title">${esc(rc.name)}</div><div class="map-pop-foot"><span>${esc(rc.city || "")}</span><a href="/clubs/${rc.id}" data-link class="map-pop-cta">Fiche club →</a></div></div>`,
    });
  });
  renderGeoMap(mapBox, {
    entityType: "mixed",
    mixedPoints: vMixed,
    compact: true,
    height: 260,
    zoom: 12,
    legendItems: [
      { color: "#F59E0B", label: "Gymnase" },
      ...(data.resident_clubs?.length ? [{ color: "#0EA5E9", label: "Clubs résidents" }] : []),
    ],
  });
  bindFollowButtons(root);
  return () => destroyMap(mapBox);
}

export async function renderEntityDetailView(root, id, query) {
  const season = query.get("season") || "";
  const data = await apiGet(`/api/entities/${id}`, { season });
  const e = data.entity;
  const ov = data.overall || {};
  const entReportCtx = {
    entityType: "entity",
    entityId: id,
    entityLabel: `${e.code_ffvb} — ${e.name}`,
    season,
  };
  setReportContext(entReportCtx);
  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Ligues & Comités", href: "/entities" }, { label: e.name }])}
    <section class="entity-hero">
      <div class="entity-hero-grid">
        <div>
          <span class="eyebrow" style="color:#FDE68A">${esc(e.echelon)} · ${esc(e.code_ffvb)}</span>
          <h1 class="entity-hero-title">${esc(e.name)}</h1>
          <p style="margin:2px 0 0;color:rgba(255,255,255,0.8)">${esc(e.region || "")} ${e.president ? `· Président : ${esc(e.president)}` : ""}</p>
        </div>
        <div class="entity-hero-aside">
          <a href="/map?entity_id=${e.id}" class="btn btn-primary" data-link>Explorer sur la grande carte →</a>
          ${followButtonHtml("entity", id, { label: e.name })}
        </div>
      </div>
      ${heroUtilityBarHtml(e.ffvb_links, entReportCtx, { ffvbTitle: "Source FFVB" })}
    </section>
    <div class="kpi-strip">
      <div class="kpi-box"><div class="kpi-label">Clubs / Équipes</div><div class="kpi-val">${fmtNum(ov.clubs_count)} / ${fmtNum(ov.teams_count)}</div></div>
      <div class="kpi-box"><div class="kpi-label">Compétitions / Poules</div><div class="kpi-val">${fmtNum(ov.competitions_count)} / ${fmtNum(ov.pools_count)}</div></div>
      <div class="kpi-box"><div class="kpi-label">Matchs joués</div><div class="kpi-val">${fmtNum(ov.matches_played)}</div><div class="kpi-sub">${fmtNum(ov.fdme_count)} FDME</div></div>
      <div class="kpi-box"><div class="kpi-label">Joueurs uniques</div><div class="kpi-val">${fmtNum(ov.unique_players)}</div></div>
    </div>
    <div class="card" style="margin-bottom:18px">
      <div class="card-header">
        <div>
          <h2 class="card-title">Territoire &amp; Clubs affiliés (${(data.club_markers || []).length})</h2>
          <p class="card-subtitle">Implantation des clubs de l'instance avec délimitation administrative</p>
        </div>
      </div>
      <div id="entity-mini-map" class="mini-map-box" style="height:320px"></div>
    </div>
    <div class="grid-2">
      <div class="card">
        <div class="card-header"><h2 class="card-title">Compétitions par prestige (${data.competitions.length})</h2></div>
        <div class="table-wrap" style="max-height:420px;overflow-y:auto">
          <table class="data-table">
            <thead><tr><th>Saison</th><th>Compétition</th><th>Niveau</th><th class="num">Poules</th><th class="num">Matchs</th></tr></thead>
            <tbody>
              ${data.competitions
                .map(
                  (c) => `
                <tr>
                  <td class="mono">${esc(c.season)}</td>
                  <td><a href="/competitions/${c.id}" class="link-strong" data-link>${esc(c.name)}</a></td>
                  <td>${levelBadgeHtml(c.level_meta, { short: true })}</td>
                  <td class="num mono">${c.pools_count}</td>
                  <td class="num mono">${c.matches_played}</td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
      <div class="card">
        <div class="card-header"><h2 class="card-title">Clubs affiliés (${data.clubs.length})</h2></div>
        <div class="table-wrap" style="max-height:420px;overflow-y:auto">
          <table class="data-table">
            <thead><tr><th>Club</th><th>Ville</th></tr></thead>
            <tbody>
              ${data.clubs
                .map(
                  (c) => `
                <tr>
                  <td>
                    <div style="display:flex;align-items:center;gap:8px">
                      ${clubAvatarHtml(c.name, c.logo_url, c.colors, "sm")}
                      <div>
                        <a href="/clubs/${c.id}" class="link-strong" data-link>${esc(c.name)}</a>
                        <div class="mono" style="font-size:11px;color:var(--ink-muted)">${esc(c.code_ffvb)} ${colorSwatches(c.colors)}</div>
                      </div>
                    </div>
                  </td>
                  <td>${esc(c.city || "—")} <span class="badge">${esc(c.department || "")}</span></td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  `;
  const entityMapBox = document.getElementById("entity-mini-map");
  renderGeoMap(entityMapBox, {
    entityType: "clubs",
    clubs: (data.club_markers || []).map((cm) => ({ ...cm, teams_count: 1 })),
    colorMode: "club_color",
    compact: true,
    height: 320,
  });
  bindFollowButtons(root);
  return () => destroyMap(entityMapBox);
}
