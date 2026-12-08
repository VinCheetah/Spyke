// Bespoke SVG Volleyball Charts & Tactical Court Diagrams
import { esc, fmtDate, fmtNum, fmtPct, jerseyMiniSvgHtml, roleLabel } from "/static/api.js";

const tooltipEl = () => document.getElementById("chart-tooltip");

export function showTooltip(ev, html) {
  const el = tooltipEl();
  if (!el) return;
  el.innerHTML = html;
  el.classList.remove("hidden");
  const pad = 14;
  const x = Math.min(window.innerWidth - el.offsetWidth - pad, ev.clientX + pad);
  const y = Math.min(window.innerHeight - el.offsetHeight - pad, ev.clientY + pad);
  el.style.left = `${Math.max(8, x)}px`;
  el.style.top = `${Math.max(8, y)}px`;
}

export function hideTooltip() {
  const el = tooltipEl();
  if (el) el.classList.add("hidden");
}

function bindTooltipHandlers(container) {
  container.querySelectorAll("[data-tip]").forEach((node) => {
    node.addEventListener("mousemove", (ev) => showTooltip(ev, node.getAttribute("data-tip") || ""));
    node.addEventListener("mouseleave", hideTooltip);
  });
}

/**
 * Interactive 6-zone Volleyball Court (I..VI)
 * mode = "formation" | "player" | "rotation" | "player_match"
 */
export function renderCourtDiagram(
  container,
  { mode = "formation", title = "", data = {}, colors = [], side = "HOME", onPlayerClick = null } = {}
) {
  if (!container) return;
  // Standard volleyball half-court orientation facing net at top:
  // Front row (top): IV (left), III (center), II (right)
  // Back row (bottom): V (left), VI (center), I (right)
  const zones = [
    { pos: "4", roman: "IV", col: 0, row: 0 },
    { pos: "3", roman: "III", col: 1, row: 0 },
    { pos: "2", roman: "II", col: 2, row: 0 },
    { pos: "5", roman: "V", col: 0, row: 1 },
    { pos: "6", roman: "VI", col: 1, row: 1 },
    { pos: "1", roman: "I", col: 2, row: 1 },
  ];

  const isFormation = mode === "formation";
  const W = isFormation ? 390 : 340;
  const H = isFormation ? 310 : 258;
  const padX = 20;
  const topY = 34;
  const courtW = W - padX * 2;
  const courtH = H - topY - 16;
  const cellW = courtW / 3;
  const cellH = courtH / 2;

  let maxVal = 1;
  if (mode === "player" || mode === "player_match") {
    maxVal = Math.max(1, ...Object.values(data).map((v) => Number(v?.rallies_played) || 0));
  } else if (mode === "rotation") {
    maxVal = Math.max(1, ...Object.values(data).map((v) => Number(v?.break_point_pct) || 0));
  }

  if (isFormation) {
    const cardsHtml = zones
      .map((z) => {
        const slot = data[z.pos] || data[Number(z.pos)];
        const leftPct = ((padX + z.col * cellW) / W) * 100;
        const topPct = ((topY + z.row * cellH) / H) * 100;
        const widthPct = (cellW / W) * 100;
        const heightPct = (cellH / H) * 100;
        if (!slot) {
          return `<div class="court-slot-cell" style="left:${leftPct}%;top:${topPct}%;width:${widthPct}%;height:${heightPct}%">
            <span class="court-zone-tag">P${z.pos} · ${z.roman}</span>
            <span style="font-size:12px;color:rgba(255,255,255,0.65)">—</span>
          </div>`;
        }
        const shortName = slot.full_name ? slot.full_name.split(" ").slice(0, 2).join(" ") : "Joueur";
        const roleShort = slot.estimated_role && slot.estimated_role !== "INDETERMINE" ? roleLabel(slot.estimated_role, true) : "";
        const tip = `<strong>P${z.pos} (${z.roman})</strong><br>${esc(slot.full_name || "Joueur")} ${slot.jersey ? `(#${slot.jersey})` : ""}${roleShort ? `<br>Poste : ${esc(roleLabel(slot.estimated_role, false))}` : ""}`;
        const href = slot.person_id ? `/players/${slot.person_id}` : "";
        return `
          <div class="court-slot-cell ${href ? "is-clickable" : ""} ${z.pos === "1" ? "is-p1" : ""}"
               style="left:${leftPct}%;top:${topPct}%;width:${widthPct}%;height:${heightPct}%"
               data-tip="${esc(tip)}" ${href ? `data-href="${esc(href)}"` : ""}>
            <span class="court-zone-tag">P${z.pos} · ${z.roman}${z.pos === "1" ? " 🏐" : ""}</span>
            <div class="court-slot-jersey">
              ${jerseyMiniSvgHtml({
                number: slot.jersey ?? "?",
                colors,
                isLibero: slot.estimated_role === "LIBERO",
                width: 44,
                height: 46,
              })}
            </div>
            <div class="court-slot-name" title="${esc(slot.full_name || "")}">${esc(shortName)}</div>
            ${roleShort ? `<span class="court-slot-role">${esc(roleShort)}</span>` : ""}
          </div>`;
      })
      .join("");

    const courtFill = side === "AWAY" ? "#1E4B8A" : "#C94D28";
    const courtBg = side === "AWAY" ? "#E8EFF9" : "#FBECE5";
    container.innerHTML = `
      <div class="chart-wrap">
        ${title ? `<div style="font-size:13px;font-weight:700;color:var(--navy);margin-bottom:8px;display:flex;align-items:center;justify-content:space-between"><span>${esc(title)}</span><span style="font-size:11px;font-weight:600;color:var(--ink-muted)">P1 = Serveur initial</span></div>` : ""}
        <div class="taraflex-court-wrap" style="max-width:${W}px">
          <svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" class="taraflex-court-svg">
            <rect x="0" y="0" width="${W}" height="${H}" rx="12" fill="${courtBg}"/>
            <rect x="${padX}" y="${topY}" width="${courtW}" height="${courtH}" rx="3" fill="${courtFill}" opacity="0.13"/>
            <!-- Zone grid -->
            ${zones
              .map(
                (z) =>
                  `<rect x="${padX + z.col * cellW}" y="${topY + z.row * cellH}" width="${cellW}" height="${cellH}" fill="${z.pos === "1" ? "rgba(255,255,255,0.42)" : "rgba(255,255,255,0.22)"}" stroke="rgba(255,255,255,0.85)" stroke-width="1.5"/>`
              )
              .join("")}
            <!-- Outer lines & 3m attack line -->
            <rect x="${padX}" y="${topY}" width="${courtW}" height="${courtH}" fill="none" stroke="#FFFFFF" stroke-width="2.8"/>
            <line x1="${padX}" y1="${topY + cellH}" x2="${W - padX}" y2="${topY + cellH}" stroke="#FFFFFF" stroke-width="2.4" stroke-dasharray="6 4"/>
            <!-- Net with antennas and mesh -->
            <line x1="${padX - 8}" y1="${topY}" x2="${W - padX + 8}" y2="${topY}" stroke="#0B192C" stroke-width="5" stroke-linecap="round"/>
            <line x1="${padX - 6}" y1="${topY}" x2="${W - padX + 6}" y2="${topY}" stroke="#FFFFFF" stroke-width="2" stroke-dasharray="6 4"/>
            <line x1="${padX}" y1="${topY - 12}" x2="${padX}" y2="${topY + 2}" stroke="#DC4A23" stroke-width="2.5"/>
            <line x1="${W - padX}" y1="${topY - 12}" x2="${W - padX}" y2="${topY + 2}" stroke="#DC4A23" stroke-width="2.5"/>
            <rect x="${W / 2 - 28}" y="7" width="56" height="17" rx="8.5" fill="#0B192C"/>
            <text x="${W / 2}" y="19" text-anchor="middle" font-size="9.5" font-weight="700" fill="#FFFFFF" letter-spacing="1.4">FILET</text>
          </svg>
          <div class="taraflex-court-overlay">${cardsHtml}</div>
        </div>
      </div>
    `;
    bindTooltipHandlers(container);
    if (onPlayerClick) {
      container.querySelectorAll("[data-href]").forEach((el) => {
        el.addEventListener("click", () => onPlayerClick(el.getAttribute("data-href")));
      });
    }
    return;
  }

  const cellsSvg = zones
    .map((z) => {
      const x = padX + z.col * cellW;
      const y = topY + z.row * cellH;
      let fill = "#FBF7F0";
      let mainText = "—";
      let subText = "";
      let extraText = "";
      let tip = `Zone ${z.roman} (P${z.pos})`;
      let linkHref = "";

      if (mode === "player" || mode === "player_match") {
        const r = data[z.pos] || data[Number(z.pos)];
        if (r && (r.rallies_played > 0 || r.serves_attempted > 0)) {
          const pw = Number(r.points_won || 0);
          const pl = Number(r.points_lost || 0);
          const diff = r.point_diff ?? (pw - pl);
          const wp = r.win_pct !== null && r.win_pct !== undefined ? Number(r.win_pct) : null;
          const ratioStr =
            r.win_loss_ratio !== null && r.win_loss_ratio !== undefined ? Number(r.win_loss_ratio).toFixed(2) : "—";
          if (wp !== null) {
            const strength = Math.min(1, Math.abs(wp - 50) / 25);
            fill =
              wp >= 50
                ? `rgba(21, 128, 61, ${(0.12 + strength * 0.36).toFixed(2)})`
                : `rgba(220, 74, 35, ${(0.10 + strength * 0.34).toFixed(2)})`;
            mainText = fmtPct(wp, 1);
            subText = `${pw}G-${pl}P (ratio ${ratioStr})`;
          } else {
            fill = "rgba(30, 94, 184, 0.14)";
            mainText = fmtPct(r.break_point_pct, 0);
            subText = `${r.break_points || 0}/${r.serves_attempted || 0} srv`;
          }
          extraText = `+/- ${diff > 0 ? `+${diff}` : diff} · ${r.rallies_played || 0} éch.`;
          const srvLine =
            r.serves_attempted > 0
              ? `<br>Service (P1) : ${r.break_points}/${r.serves_attempted} BP (${fmtPct(r.break_point_pct, 1)})${r.max_service_run ? ` · max ${r.max_service_run} srv` : ""}`
              : "";
          const recLine =
            r.receptions_faced > 0
              ? `<br>Réception : ${r.sideouts_earned}/${r.receptions_faced} SO (${fmtPct(r.sideout_pct, 1)})`
              : "";
          tip = `<strong>Rotation P${z.pos} (${z.roman})</strong><br>Échanges joués : <strong>${r.rallies_played || 0}</strong> (${pw} gagnés / ${pl} perdus)<br>Ratio G/P : <strong>${ratioStr}</strong> (${wp !== null ? fmtPct(wp, 1) : "—"}) · +/- : <strong>${diff > 0 ? `+${diff}` : diff}</strong>${srvLine}${recLine}`;
        }
      } else if (mode === "rotation") {
        const r = data[z.pos];
        if (r && r.serves_attempted > 0) {
          const bp = Number(r.break_point_pct || 0);
          const ratio = Math.min(1, bp / Math.max(55, maxVal));
          fill = `rgba(21, 128, 61, ${(0.08 + ratio * 0.42).toFixed(2)})`;
          mainText = fmtPct(bp, 1);
          const diff = r.point_diff ?? ((r.break_points || 0) + (r.sideouts_earned || 0) - (r.points_lost_serving || 0) - (r.points_lost_receiving || 0));
          const soTxt = r.sideout_pct != null ? ` · SO ${fmtPct(r.sideout_pct, 0)}` : "";
          subText = `${r.break_points}/${r.serves_attempted} · max ${r.max_run} srv${soTxt}`;
          tip = `<strong>Rotation P${z.pos} (${z.roman})</strong><br>Service : BP% ${fmtPct(bp, 1)} (${r.break_points}/${r.serves_attempted} srv · max ${r.max_run} srv)<br>${r.receptions_faced ? `Réception : SO% ${fmtPct(r.sideout_pct, 1)} (${r.sideouts_earned}/${r.receptions_faced})<br>` : ""}Différentiel net : <strong>${diff > 0 ? `+${diff}` : diff}</strong>`;
        }
      }

      return `
        <g class="${linkHref ? "court-zone-link" : ""}" data-tip="${esc(tip)}" ${linkHref ? `data-href="${esc(linkHref)}" style="cursor:pointer"` : ""}>
          <rect x="${x}" y="${y}" width="${cellW}" height="${cellH}" fill="${fill}" stroke="#D8D0C2" stroke-width="1.2" />
          <text x="${x + 7}" y="${y + 15}" font-size="10" font-weight="700" fill="#727E94" font-family="JetBrains Mono, monospace">P${z.pos} · ${z.roman}</text>
          <text x="${x + cellW / 2}" y="${y + cellH * (extraText ? 0.48 : 0.54)}" text-anchor="middle" font-size="17" font-weight="700" fill="#0E1C36" font-family="Space Grotesk, sans-serif">${esc(mainText)}</text>
          <text x="${x + cellW / 2}" y="${y + cellH * (extraText ? 0.7 : 0.76)}" text-anchor="middle" font-size="10.2" fill="#4C5870" font-family="Plus Jakarta Sans, sans-serif">${esc(subText)}</text>
          ${extraText ? `<text x="${x + cellW / 2}" y="${y + cellH * 0.88}" text-anchor="middle" font-size="9.5" font-weight="600" fill="#0E1C36" font-family="JetBrains Mono, monospace">${esc(extraText)}</text>` : ""}
        </g>
      `;
    })
    .join("");

  container.innerHTML = `
    <div class="chart-wrap">
      ${title ? `<div style="font-size:12.5px;font-weight:700;color:var(--navy);margin-bottom:6px">${esc(title)}</div>` : ""}
      <svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">
        <rect x="0" y="0" width="${W}" height="${H}" rx="10" fill="#F6F1E7"/>
        ${cellsSvg}
        <rect x="${padX}" y="${topY}" width="${courtW}" height="${courtH}" fill="none" stroke="#0E1C36" stroke-width="2.2"/>
        <line x1="${padX}" y1="${topY + cellH}" x2="${W - padX}" y2="${topY + cellH}" stroke="#D94E28" stroke-width="2" stroke-dasharray="5 3"/>
        <line x1="${padX - 6}" y1="${topY}" x2="${W - padX + 6}" y2="${topY}" stroke="#0E1C36" stroke-width="4.5" stroke-linecap="round"/>
        <line x1="${padX}" y1="${topY - 10}" x2="${padX}" y2="${topY + 2}" stroke="#D94E28" stroke-width="2.2"/>
        <line x1="${W - padX}" y1="${topY - 10}" x2="${W - padX}" y2="${topY + 2}" stroke="#D94E28" stroke-width="2.2"/>
        <rect x="${W / 2 - 26}" y="7" width="52" height="16" rx="8" fill="#0E1C36"/>
        <text x="${W / 2}" y="18.5" text-anchor="middle" font-size="9" font-weight="700" fill="#FFFFFF" letter-spacing="1.4">FILET</text>
      </svg>
    </div>
  `;
  bindTooltipHandlers(container);
  if (onPlayerClick) {
    container.querySelectorAll("[data-href]").forEach((el) => {
      el.addEventListener("click", () => onPlayerClick(el.getAttribute("data-href")));
    });
  }
}

/**
 * Full Match Momentum Chart across ALL Sets (Set 1 -> Set N)
 */
export function renderMatchOverviewMomentumChart(container, sets, homeName, awayName) {
  if (!container) return;
  const list = sets || [];
  if (!list.length) {
    container.innerHTML = `<p class="empty-state" style="padding:22px">Aucun set enregistré pour cette rencontre.</p>`;
    return;
  }

  const hasAnyTurns = list.some((s) => (s.timeline?.turns || []).length > 0);
  if (!hasAnyTurns) {
    // Fallback visual: set-by-set score & point margin chart
    const W = 760;
    const H = 220;
    const padL = 44;
    const padR = 20;
    const padT = 26;
    const padB = 38;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const midY = padT + plotH / 2;
    const maxMargin = Math.max(5, ...list.map((s) => Math.abs((s.home_score || 0) - (s.away_score || 0))));
    const slotW = plotW / list.length;
    const barW = Math.min(54, slotW * 0.45);
    const bars = list
      .map((s, idx) => {
        const diff = (s.home_score || 0) - (s.away_score || 0);
        const cx = padL + idx * slotW + slotW / 2;
        const barH = (Math.abs(diff) / maxMargin) * (plotH / 2 - 12);
        const y = diff >= 0 ? midY - barH : midY;
        const col = diff >= 0 ? "#DC4A23" : "#1E5EB8";
        const tip = `<strong>Set ${s.set_number}</strong><br>${esc(homeName)} ${s.home_score} - ${s.away_score} ${esc(awayName)}<br>Écart : <strong>${diff > 0 ? `+${diff}` : diff}</strong>`;
        return `
          <g data-tip="${esc(tip)}">
            <rect x="${(cx - barW / 2).toFixed(1)}" y="${y.toFixed(1)}" width="${barW}" height="${Math.max(4, barH).toFixed(1)}" rx="5" fill="${col}"/>
            <text x="${cx.toFixed(1)}" y="${diff >= 0 ? y - 6 : y + barH + 14}" text-anchor="middle" font-size="11" font-weight="700" font-family="JetBrains Mono" fill="${col}">${diff > 0 ? `+${diff}` : diff}</text>
            <text x="${cx.toFixed(1)}" y="${H - 18}" text-anchor="middle" font-size="11.5" font-weight="700" fill="#0B192C">Set ${s.set_number}</text>
            <text x="${cx.toFixed(1)}" y="${H - 4}" text-anchor="middle" font-size="10.5" font-family="JetBrains Mono" fill="#6C788E">${s.home_score}-${s.away_score}</text>
          </g>`;
      })
      .join("");
    container.innerHTML = `
      <div class="chart-wrap">
        <svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">
          <line x1="${padL}" y1="${midY}" x2="${W - padR}" y2="${midY}" stroke="#9BA4B5" stroke-width="1.3" stroke-dasharray="4 3"/>
          <text x="${padL}" y="16" font-size="11" font-weight="700" fill="#DC4A23">▲ ${esc(homeName)}</text>
          <text x="${W - padR}" y="16" text-anchor="end" font-size="11" font-weight="700" fill="#1E5EB8">▼ ${esc(awayName)} (écart par set)</text>
          ${bars}
        </svg>
      </div>
    `;
    bindTooltipHandlers(container);
    return;
  }

  // Build continuous points segmented per set
  const segments = [];
  let maxAbs = 5;
  let totalWeight = 0;
  list.forEach((s) => {
    const turns = s.timeline?.turns || [];
    const pts = [{ rel: 0, h: 0, a: 0, diff: 0, turn: null }];
    if (turns.length) {
      turns.forEach((t, i) => {
        const d = Number(t.end_score_home || 0) - Number(t.end_score_away || 0);
        maxAbs = Math.max(maxAbs, Math.abs(d));
        pts.push({ rel: i + 1, h: t.end_score_home, a: t.end_score_away, diff: d, turn: t });
      });
    } else {
      const d = (s.home_score || 0) - (s.away_score || 0);
      maxAbs = Math.max(maxAbs, Math.abs(d));
      pts.push({ rel: 1, h: s.home_score || 0, a: s.away_score || 0, diff: d, turn: null });
    }
    const w = Math.max(4, pts.length - 1);
    segments.push({ set: s, pts, weight: w });
    totalWeight += w;
  });

  const W = 820;
  const H = 276;
  const padL = 44;
  const padR = 20;
  const padT = 36;
  const padB = 34;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const midY = padT + plotH / 2;
  const yOf = (diff) => midY - (diff / maxAbs) * (plotH / 2 - 10);

  let curX = padL;
  const segSvgParts = [];
  segments.forEach((seg, sIdx) => {
    const segW = (seg.weight / totalWeight) * plotW;
    const xStart = curX;
    const xEnd = curX + segW;
    const s = seg.set;
    const nPts = Math.max(1, seg.pts.length - 1);
    const xOfPt = (rel) => xStart + (rel / nPts) * segW;

    const pathD = seg.pts
      .map((p, i) => `${i === 0 ? "M" : "L"} ${xOfPt(p.rel).toFixed(1)} ${yOf(p.diff).toFixed(1)}`)
      .join(" ");
    const areaD = `${pathD} L ${xEnd.toFixed(1)} ${midY} L ${xStart.toFixed(1)} ${midY} Z`;
    const clipId = `match-mom-seg-${s.set_number}`;
    const winCol = s.winner_side === "HOME" ? "#DC4A23" : "#1E5EB8";
    const bgAlt = sIdx % 2 === 1 ? "rgba(11,25,44,0.025)" : "transparent";

    const dots = seg.pts
      .slice(1)
      .map((p) => {
        const cx = xOfPt(p.rel);
        const cy = yOf(p.diff);
        const t = p.turn;
        if (!t) {
          return `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="4" fill="${winCol}" stroke="#FFF" stroke-width="1.5"/>`;
        }
        const isBig = t.break_points >= 3;
        const fill = t.side === "HOME" ? "#DC4A23" : "#1E5EB8";
        const srv = t.server_name || (t.server_jersey ? `#${t.server_jersey}` : "Serveur");
        const tip = `<strong>Set ${s.set_number} · Tour #${t.turn_index + 1}</strong><br>${esc(t.side === "HOME" ? homeName : awayName)} (${esc(srv)})<br>Score : <strong>${t.end_score_home}-${t.end_score_away}</strong> (${t.break_points > 0 ? `+${t.break_points} BP` : "0 BP"})`;
        return `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${isBig ? 4.4 : 2.5}" fill="${fill}" stroke="#FFF" stroke-width="${isBig ? 1.4 : 0.8}" opacity="${isBig ? 1 : 0.72}" data-tip="${esc(tip)}" style="cursor:pointer"/>`;
      })
      .join("");

    segSvgParts.push(`
      <defs>
        <clipPath id="${clipId}-above"><rect x="${xStart.toFixed(1)}" y="${padT}" width="${segW.toFixed(1)}" height="${plotH / 2}"/></clipPath>
        <clipPath id="${clipId}-below"><rect x="${xStart.toFixed(1)}" y="${midY}" width="${segW.toFixed(1)}" height="${plotH / 2}"/></clipPath>
      </defs>
      <rect x="${xStart.toFixed(1)}" y="${padT}" width="${segW.toFixed(1)}" height="${plotH}" fill="${bgAlt}"/>
      ${sIdx > 0 ? `<line x1="${xStart.toFixed(1)}" y1="${padT - 8}" x2="${xStart.toFixed(1)}" y2="${H - padB + 4}" stroke="#CBD5E1" stroke-width="1.5" stroke-dasharray="3 3"/>` : ""}
      <rect x="${((xStart + xEnd) / 2 - 40).toFixed(1)}" y="7" width="80" height="20" rx="10" fill="${winCol}" opacity="0.14"/>
      <text x="${((xStart + xEnd) / 2).toFixed(1)}" y="20.5" text-anchor="middle" font-size="10.5" font-weight="700" font-family="JetBrains Mono" fill="${winCol}">S${s.set_number} · ${s.home_score}-${s.away_score}</text>
      <path d="${areaD}" fill="rgba(220, 74, 35, 0.22)" clip-path="url(#${clipId}-above)"/>
      <path d="${areaD}" fill="rgba(30, 94, 184, 0.22)" clip-path="url(#${clipId}-below)"/>
      <path d="${pathD}" fill="none" stroke="#0B192C" stroke-width="2.1" stroke-linejoin="round"/>
      ${dots}
    `);
    curX = xEnd;
  });

  container.innerHTML = `
    <div class="chart-wrap">
      <svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">
        <line x1="${padL}" y1="${padT}" x2="${W - padR}" y2="${padT}" stroke="#ECE7DC" stroke-width="1"/>
        <line x1="${padL}" y1="${H - padB}" x2="${W - padR}" y2="${H - padB}" stroke="#ECE7DC" stroke-width="1"/>
        <line x1="${padL}" y1="${midY}" x2="${W - padR}" y2="${midY}" stroke="#94A3B8" stroke-width="1.3" stroke-dasharray="4 3"/>
        <text x="${padL - 8}" y="${padT + 8}" text-anchor="end" font-size="10.5" fill="#DC4A23" font-family="JetBrains Mono">+${maxAbs}</text>
        <text x="${padL - 8}" y="${midY + 4}" text-anchor="end" font-size="10.5" fill="#727E94" font-family="JetBrains Mono">0</text>
        <text x="${padL - 8}" y="${H - padB}" text-anchor="end" font-size="10.5" fill="#1E5EB8" font-family="JetBrains Mono">-${maxAbs}</text>
        ${segSvgParts.join("")}
        <text x="${padL + 4}" y="${H - 10}" font-size="11" font-weight="700" fill="#DC4A23">▲ ${esc(homeName)}</text>
        <text x="${W - padR}" y="${H - 10}" text-anchor="end" font-size="11" font-weight="700" fill="#1E5EB8">▼ ${esc(awayName)}</text>
      </svg>
    </div>
  `;
  bindTooltipHandlers(container);
}

/**
 * Interactive Set Momentum / Score Worm Chart across Service Turns + Events (Timeouts, Subs, Sanctions, Court Switch)
 */
export function renderSetMomentumChart(container, setData, homeName, awayName) {
  if (!container) return;
  const turns = setData?.timeline?.turns || [];
  if (!turns.length) {
    container.innerHTML = `<p class="empty-state" style="padding:24px">Déroulé tour par tour indisponible pour ce set (${esc(
      (setData?.timeline?.warnings || []).join(", ") || "feuille sans séquence complète"
    )}).</p>`;
    return;
  }

  const points = [{ idx: 0, h: 0, a: 0, diff: 0, turn: null }];
  turns.forEach((t, i) => {
    const h = Number(t.end_score_home || 0);
    const a = Number(t.end_score_away || 0);
    points.push({ idx: i + 1, h, a, diff: h - a, turn: t });
  });

  const maxAbs = Math.max(4, ...points.map((p) => Math.abs(p.diff)));
  const W = 780;
  const H = 266;
  const padL = 44;
  const padR = 20;
  const padT = 30;
  const padB = 36;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const midY = padT + plotH / 2;

  const xOf = (i) => padL + (i / Math.max(1, points.length - 1)) * plotW;
  const yOf = (diff) => midY - (diff / maxAbs) * (plotH / 2 - 10);

  const pathD = points.map((p, i) => `${i === 0 ? "M" : "L"} ${xOf(p.idx).toFixed(1)} ${yOf(p.diff).toFixed(1)}`).join(" ");
  const areaD = `${pathD} L ${xOf(points[points.length - 1].idx).toFixed(1)} ${midY} L ${xOf(0).toFixed(1)} ${midY} Z`;

  const nearestPt = (totSum) => {
    let bestPt = points[0];
    let bestDist = Infinity;
    points.forEach((p) => {
      const d = Math.abs(p.h + p.a - totSum);
      if (d < bestDist) {
        bestDist = d;
        bestPt = p;
      }
    });
    return bestPt;
  };

  // Court switch line (deciding set at 8 pts)
  let switchMarker = "";
  if (setData.court_switch_home_score !== null && setData.court_switch_home_score !== undefined && setData.court_switch_away_score !== null) {
    const pt = nearestPt(Number(setData.court_switch_home_score) + Number(setData.court_switch_away_score));
    const sx = xOf(pt.idx);
    switchMarker = `<g data-tip="<strong>Changement de côté</strong><br>Score : ${setData.court_switch_home_score}-${setData.court_switch_away_score}">
      <line x1="${sx}" y1="${padT}" x2="${sx}" y2="${H - padB}" stroke="#D48806" stroke-width="1.5" stroke-dasharray="3 3"/>
      <text x="${sx}" y="${padT - 8}" text-anchor="middle" font-size="9.5" font-weight="700" fill="#B45309">⇅ ${setData.court_switch_home_score}-${setData.court_switch_away_score}</text>
    </g>`;
  }

  // Timeouts markers
  const timeouts = setData?.timeouts || [...(setData?.timeline?.timeouts_home || []), ...(setData?.timeline?.timeouts_away || [])];
  const toMarkers = timeouts
    .map((to) => {
      const hS = to.home_score !== undefined ? to.home_score : (to.side === "HOME" ? to.team_score : to.opponent_score);
      const aS = to.away_score !== undefined ? to.away_score : (to.side === "HOME" ? to.opponent_score : to.team_score);
      const pt = nearestPt(Number(hS || 0) + Number(aS || 0));
      const cx = xOf(pt.idx);
      const cy = yOf(pt.diff);
      const color = to.side === "HOME" ? "#DC4A23" : "#1E5EB8";
      const label = to.side === "HOME" ? homeName : awayName;
      const eff = to.stopped_opponent_run === true ? " · Série stoppée ✓" : to.stopped_opponent_run === false ? " · Série poursuivie" : "";
      const noteHtml =
        to.rating !== null && to.rating !== undefined
          ? `<br>Note : <strong>${Number(to.rating).toFixed(1)}/10</strong>` +
            (to.pre_trend !== null && to.pre_trend !== undefined && to.post_trend !== null && to.post_trend !== undefined
              ? ` (${Number(to.pre_trend).toFixed(0)}% → ${Number(to.post_trend).toFixed(0)}%)`
              : "")
          : "";
      return `<g data-tip="<strong>Temps-mort (${esc(label)})</strong><br>Score : ${to.team_score}-${to.opponent_score}${eff}${noteHtml}">
        <circle cx="${cx}" cy="${cy}" r="6.5" fill="#FFFFFF" stroke="${color}" stroke-width="2.2"/>
        <text x="${cx}" y="${cy - 10}" text-anchor="middle" font-size="9" font-weight="700" fill="${color}">TM</text>
      </g>`;
    })
    .join("");

  // Substitutions markers
  const subs = setData?.substitutions || [];
  const subMarkers = subs
    .filter((sb) => sb.team_score !== null && sb.team_score !== undefined && sb.opponent_score !== null)
    .map((sb) => {
      const pt = nearestPt(Number(sb.team_score) + Number(sb.opponent_score));
      const cx = xOf(pt.idx);
      const cy = yOf(pt.diff);
      const color = sb.side === "HOME" ? "#DC4A23" : "#1E5EB8";
      const lbl = sb.side === "HOME" ? homeName : awayName;
      const inTxt = sb.player_in_name ? `#${sb.player_in_jersey || "?"} ${sb.player_in_name}` : `#${sb.player_in_jersey || "?"}`;
      const outTxt = sb.player_out_name ? `#${sb.player_out_jersey || "?"} ${sb.player_out_name}` : `#${sb.player_out_jersey || "?"}`;
      return `<g data-tip="<strong>Changement (${esc(lbl)})</strong><br>Entrée : ${esc(inTxt)}<br>Sortie : ${esc(outTxt)}<br>Score : ${sb.team_score}-${sb.opponent_score} (P${sb.position})">
        <polygon points="${cx},${cy - 6} ${cx + 6},${cy} ${cx},${cy + 6} ${cx - 6},${cy}" fill="#FEF4DC" stroke="${color}" stroke-width="1.8"/>
        <text x="${cx}" y="${cy + 15}" text-anchor="middle" font-size="9" font-weight="700" fill="${color}">⇄</text>
      </g>`;
    })
    .join("");

  // Sanctions markers
  const sanctions = setData?.sanctions || [];
  const sancMarkers = sanctions
    .filter((sc) => sc.team_score !== null && sc.team_score !== undefined)
    .map((sc) => {
      const pt = nearestPt(Number(sc.team_score) + Number(sc.opponent_score || 0));
      const cx = xOf(pt.idx);
      const cy = yOf(pt.diff);
      return `<g data-tip="<strong>Sanction ${esc(sc.type)}</strong><br>${esc(sc.side === "HOME" ? homeName : awayName)} ${sc.jersey ? `#${sc.jersey}` : ""}<br>Score : ${sc.team_score}-${sc.opponent_score}">
        <rect x="${cx - 4}" y="${cy - 14}" width="8" height="10" rx="1.5" fill="#F59E0B" stroke="#0B192C" stroke-width="1"/>
      </g>`;
    })
    .join("");

  const dots = points
    .slice(1)
    .map((p) => {
      const t = p.turn;
      const cx = xOf(p.idx);
      const cy = yOf(p.diff);
      const isHome = t.side === "HOME";
      const fill = isHome ? "#DC4A23" : "#1E5EB8";
      const r = t.break_points >= 3 ? 5 : 3.2;
      const srv = t.server_name ? `${t.server_name}` : t.server_jersey ? `#${t.server_jersey}` : "Serveur";
      const tip = `
        <strong>Tour #${t.turn_index + 1} · ${esc(isHome ? homeName : awayName)}</strong><br>
        Serveur : ${esc(srv)} (P${t.rotation_pos})<br>
        Score : ${t.start_score_home}-${t.start_score_away} → <strong>${t.end_score_home}-${t.end_score_away}</strong><br>
        Break points : <strong>+${t.break_points}</strong>
      `;
      return `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${r}" fill="${fill}" stroke="#FFFFFF" stroke-width="1.2" data-tip="${esc(tip)}" style="cursor:pointer"/>`;
    })
    .join("");

  container.innerHTML = `
    <div class="chart-wrap">
      <svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">
        <defs>
          <clipPath id="clip-above-${setData.set_number}"><rect x="${padL}" y="${padT}" width="${plotW}" height="${plotH / 2}"/></clipPath>
          <clipPath id="clip-below-${setData.set_number}"><rect x="${padL}" y="${midY}" width="${plotW}" height="${plotH / 2}"/></clipPath>
        </defs>
        <line x1="${padL}" y1="${padT}" x2="${W - padR}" y2="${padT}" stroke="#ECE7DC" stroke-width="1"/>
        <line x1="${padL}" y1="${H - padB}" x2="${W - padR}" y2="${H - padB}" stroke="#ECE7DC" stroke-width="1"/>
        <line x1="${padL}" y1="${midY}" x2="${W - padR}" y2="${midY}" stroke="#9BA4B5" stroke-width="1.2" stroke-dasharray="4 3"/>

        <text x="${padL - 8}" y="${padT + 8}" text-anchor="end" font-size="10.5" fill="#DC4A23" font-family="JetBrains Mono">+${maxAbs}</text>
        <text x="${padL - 8}" y="${midY + 4}" text-anchor="end" font-size="10.5" fill="#727E94" font-family="JetBrains Mono">0</text>
        <text x="${padL - 8}" y="${H - padB}" text-anchor="end" font-size="10.5" fill="#1E5EB8" font-family="JetBrains Mono">-${maxAbs}</text>

        <text x="${padL + 4}" y="${padT - 10}" font-size="11" font-weight="700" fill="#DC4A23">▲ Avantage ${esc(homeName)}</text>
        <text x="${padL + 4}" y="${H - 10}" font-size="11" font-weight="700" fill="#1E5EB8">▼ Avantage ${esc(awayName)}</text>
        <text x="${W - padR}" y="${H - 10}" text-anchor="end" font-size="10.5" fill="#727E94">TM = Temps-mort · ⇄ = Changement · ${turns.length} tours</text>

        <path d="${areaD}" fill="rgba(220, 74, 35, 0.17)" clip-path="url(#clip-above-${setData.set_number})"/>
        <path d="${areaD}" fill="rgba(30, 94, 184, 0.17)" clip-path="url(#clip-below-${setData.set_number})"/>
        <path d="${pathD}" fill="none" stroke="#0B192C" stroke-width="2" stroke-linejoin="round"/>
        ${switchMarker}
        ${subMarkers}
        ${toMarkers}
        ${sancMarkers}
        ${dots}
      </svg>
    </div>
  `;
  bindTooltipHandlers(container);
}

/**
 * Horizontal Bar Chart (great for categories, divisions, departments, rankings)
 */
export function renderBarChart(container, items, { valueKey = "value", labelKey = "label", color = "#D94E28", suffix = "", maxBars = 15, onBarClick = null } = {}) {
  if (!container) return;
  const rows = (items || []).slice(0, maxBars);
  if (!rows.length) {
    container.innerHTML = `<p class="empty-state" style="padding:20px">Aucune donnée disponible.</p>`;
    return;
  }
  const maxVal = Math.max(1, ...rows.map((r) => Number(r[valueKey]) || 0));
  const rowH = 30;
  const W = 560;
  const H = rows.length * rowH + 14;
  const labelW = 165;
  const rightPad = 68;
  const barAreaW = W - labelW - rightPad;

  const bars = rows
    .map((r, idx) => {
      const val = Number(r[valueKey]) || 0;
      const w = Math.max(2, (val / maxVal) * barAreaW);
      const y = 8 + idx * rowH;
      const lbl = String(r[labelKey] || "");
      const shortLbl = lbl.length > 22 ? `${lbl.slice(0, 21)}…` : lbl;
      const tip = `<strong>${esc(lbl)}</strong><br>${val}${esc(suffix)}`;
      return `
        <g data-tip="${esc(tip)}" data-idx="${idx}" style="${onBarClick ? "cursor:pointer" : ""}">
          <text x="${labelW - 10}" y="${y + 16}" text-anchor="end" font-size="12" font-weight="600" fill="#0E1C36">${esc(shortLbl)}</text>
          <rect x="${labelW}" y="${y + 4}" width="${barAreaW}" height="16" rx="4" fill="#F0ECE2"/>
          <rect x="${labelW}" y="${y + 4}" width="${w.toFixed(1)}" height="16" rx="4" fill="${esc(r.color || color)}"/>
          <text x="${labelW + barAreaW + 8}" y="${y + 16}" font-size="12" font-weight="600" fill="#0E1C36" font-family="JetBrains Mono, monospace">${val}${esc(suffix)}</text>
        </g>
      `;
    })
    .join("");

  container.innerHTML = `<div class="chart-wrap"><svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">${bars}</svg></div>`;
  bindTooltipHandlers(container);
  if (onBarClick) {
    container.querySelectorAll("[data-idx]").forEach((el) => {
      el.addEventListener("click", () => onBarClick(rows[Number(el.getAttribute("data-idx"))]));
    });
  }
}

/**
 * Multi-series Line Chart (e.g. seasonal evolution)
 */
export function renderLineChart(container, labels, seriesList, { ySuffix = "", minZero = true } = {}) {
  if (!container) return;
  if (!labels.length || !seriesList.length) {
    container.innerHTML = `<p class="empty-state" style="padding:20px">Données insuffisantes.</p>`;
    return;
  }
  const allVals = seriesList.flatMap((s) => s.values.filter((v) => v !== null && v !== undefined).map(Number));
  if (!allVals.length) {
    container.innerHTML = `<p class="empty-state" style="padding:20px">Aucune mesure numérique.</p>`;
    return;
  }
  const minY = minZero ? 0 : Math.min(...allVals) * 0.9;
  const maxY = Math.max(minY + 1, ...allVals) * 1.08;

  const W = 560;
  const H = 230;
  const padL = 48;
  const padR = 24;
  const padT = 20;
  const padB = 34;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  const xOf = (i) => (labels.length === 1 ? padL + plotW / 2 : padL + (i / (labels.length - 1)) * plotW);
  const yOf = (v) => padT + plotH - ((v - minY) / (maxY - minY)) * plotH;

  const gridLines = [0, 0.25, 0.5, 0.75, 1]
    .map((f) => {
      const y = padT + plotH * (1 - f);
      const val = minY + (maxY - minY) * f;
      return `
        <line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="#ECE7DC" stroke-width="1"/>
        <text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="10.5" fill="#727E94" font-family="JetBrains Mono">${val.toFixed(val >= 100 ? 0 : 1)}${esc(ySuffix)}</text>
      `;
    })
    .join("");

  const xLabelsSvg = labels
    .map((lbl, i) => `<text x="${xOf(i).toFixed(1)}" y="${H - 10}" text-anchor="middle" font-size="11" fill="#4C5870" font-weight="600">${esc(lbl)}</text>`)
    .join("");

  const seriesSvg = seriesList
    .map((s) => {
      const pts = s.values
        .map((v, i) => (v === null || v === undefined ? null : { i, v: Number(v) }))
        .filter(Boolean);
      if (!pts.length) return "";
      const pathD = pts.map((p, idx) => `${idx === 0 ? "M" : "L"} ${xOf(p.i).toFixed(1)} ${yOf(p.v).toFixed(1)}`).join(" ");
      const dots = pts
        .map(
          (p) => `<circle cx="${xOf(p.i).toFixed(1)}" cy="${yOf(p.v).toFixed(1)}" r="4.5" fill="${esc(s.color)}" stroke="#FFF" stroke-width="1.5" data-tip="<strong>${esc(s.name)}</strong> (${esc(labels[p.i])})<br>${p.v.toFixed(1)}${esc(ySuffix)}"/>`
        )
        .join("");
      return `<path d="${pathD}" fill="none" stroke="${esc(s.color)}" stroke-width="2.5"/>${dots}`;
    })
    .join("");

  const legend = seriesList
    .map(
      (s) => `<span style="display:inline-flex;align-items:center;gap:5px;font-size:12px;font-weight:600;color:var(--ink-soft)"><span style="width:10px;height:10px;border-radius:50%;background:${esc(s.color)}"></span>${esc(s.name)}</span>`
    )
    .join("");

  container.innerHTML = `
    <div style="display:flex;flex-wrap:wrap;gap:14px;margin-bottom:8px">${legend}</div>
    <div class="chart-wrap"><svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">${gridLines}${xLabelsSvg}${seriesSvg}</svg></div>
  `;
  bindTooltipHandlers(container);
}

/**
 * Grouped Bar Chart (comparing 2 metrics across categories/genders/divisions)
 */
export function renderGroupedBarChart(container, labels, seriesA, seriesB, { ySuffix = "%", maxValOverride = null } = {}) {
  if (!container || !labels.length) return;
  const maxVal = maxValOverride || Math.max(10, ...seriesA.values.map(Number), ...seriesB.values.map(Number)) * 1.15;
  const W = Math.max(520, labels.length * 76 + 80);
  const H = 240;
  const padL = 44;
  const padR = 16;
  const padT = 18;
  const padB = 46;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const groupW = plotW / labels.length;
  const barW = Math.min(24, groupW * 0.34);

  const barsSvg = labels
    .map((lbl, i) => {
      const gx = padL + i * groupW + groupW / 2;
      const va = Number(seriesA.values[i] || 0);
      const vb = Number(seriesB.values[i] || 0);
      const ha = (va / maxVal) * plotH;
      const hb = (vb / maxVal) * plotH;
      const shortLbl = lbl.length > 12 ? `${lbl.slice(0, 11)}…` : lbl;
      return `
        <rect x="${(gx - barW - 2).toFixed(1)}" y="${(padT + plotH - ha).toFixed(1)}" width="${barW}" height="${ha.toFixed(1)}" rx="3" fill="${esc(seriesA.color)}" data-tip="<strong>${esc(lbl)}</strong><br>${esc(seriesA.name)} : ${va.toFixed(1)}${esc(ySuffix)}"/>
        <rect x="${(gx + 2).toFixed(1)}" y="${(padT + plotH - hb).toFixed(1)}" width="${barW}" height="${hb.toFixed(1)}" rx="3" fill="${esc(seriesB.color)}" data-tip="<strong>${esc(lbl)}</strong><br>${esc(seriesB.name)} : ${vb.toFixed(1)}${esc(ySuffix)}"/>
        <text x="${gx.toFixed(1)}" y="${H - 14}" text-anchor="middle" font-size="11" font-weight="600" fill="#4C5870">${esc(shortLbl)}</text>
      `;
    })
    .join("");

  const grid = [0, 0.5, 1]
    .map((f) => {
      const y = padT + plotH * (1 - f);
      return `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="#ECE7DC"/><text x="${padL - 6}" y="${y + 4}" text-anchor="end" font-size="10.5" fill="#727E94" font-family="JetBrains Mono">${(maxVal * f).toFixed(0)}${esc(ySuffix)}</text>`;
    })
    .join("");

  const legend = [seriesA, seriesB]
    .map(
      (s) => `<span style="display:inline-flex;align-items:center;gap:5px;font-size:12px;font-weight:600"><span style="width:10px;height:10px;border-radius:2px;background:${esc(s.color)}"></span>${esc(s.name)}</span>`
    )
    .join("");

  container.innerHTML = `
    <div style="display:flex;gap:14px;margin-bottom:6px">${legend}</div>
    <div class="chart-wrap"><svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">${grid}${barsSvg}</svg></div>
  `;
  bindTooltipHandlers(container);
}

/**
 * Donut Chart with Legend
 */
export function renderDonutChart(container, slices, centerTitle = "") {
  if (!container) return;
  const total = (slices || []).reduce((acc, s) => acc + (Number(s.count) || 0), 0);
  if (!total) {
    container.innerHTML = `<p class="empty-state" style="padding:20px">Aucune donnée.</p>`;
    return;
  }
  const palette = ["#0E1C36", "#D94E28", "#1E64B7", "#C98611", "#15803D", "#64748B"];
  const cx = 90;
  const cy = 90;
  const r = 68;
  const strokeW = 24;
  const circ = 2 * Math.PI * r;
  let offset = 0;

  const arcs = slices
    .map((s, idx) => {
      const cnt = Number(s.count) || 0;
      const frac = cnt / total;
      const len = frac * circ;
      const col = s.color || palette[idx % palette.length];
      const arc = `<circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${col}" stroke-width="${strokeW}" stroke-dasharray="${len.toFixed(2)} ${(circ - len).toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" transform="rotate(-90 ${cx} ${cy})" data-tip="<strong>${esc(s.label)}</strong><br>${cnt} (${(frac * 100).toFixed(1)}%)"/>`;
      offset += len;
      return arc;
    })
    .join("");

  const legend = slices
    .map((s, idx) => {
      const cnt = Number(s.count) || 0;
      const pct = ((cnt / total) * 100).toFixed(1);
      const col = s.color || palette[idx % palette.length];
      return `<div style="display:flex;justify-content:space-between;align-items:center;gap:10px;font-size:12.5px;padding:3px 0">
        <span style="display:inline-flex;align-items:center;gap:6px"><span style="width:9px;height:9px;border-radius:2px;background:${col}"></span>${esc(s.label)}</span>
        <span class="mono" style="font-weight:600">${cnt} <span style="color:var(--ink-muted);font-weight:400">(${pct}%)</span></span>
      </div>`;
    })
    .join("");

  container.innerHTML = `
    <div style="display:flex;flex-wrap:wrap;align-items:center;gap:18px">
      <svg viewBox="0 0 180 180" width="160" height="160">
        ${arcs}
        <text x="${cx}" y="${cy - 2}" text-anchor="middle" font-size="20" font-weight="700" fill="#0E1C36" font-family="Space Grotesk, sans-serif">${total}</text>
        <text x="${cx}" y="${cy + 14}" text-anchor="middle" font-size="10.5" fill="#727E94">${esc(centerTitle)}</text>
      </svg>
      <div style="flex:1;min-width:170px">${legend}</div>
    </div>
  `;
  bindTooltipHandlers(container);
}


/**
 * Chronological Match Level Timeline Chart (Player / Coach / Referee)
 * Uses smart Y-axis levels between min & max played divisions, color-coded Win/Loss,
 * with direct click navigation to each match.
 */
export function renderPlayerLevelTimelineChart(container, matches, chartLevels, { onMatchClick = null } = {}) {
  if (!container) return;
  const validLevels = (chartLevels || []).filter((l) => l && l.division !== "UNKNOWN");
  // Sort matches chronologically (oldest -> newest)
  const chrono = [...(matches || [])]
    .filter((m) => m.division && m.division !== "UNKNOWN")
    .sort((a, b) => {
      const da = a.date || "";
      const db = b.date || "";
      if (da !== db) return da < db ? -1 : 1;
      return (a.match_id || 0) - (b.match_id || 0);
    });

  if (!chrono.length || !validLevels.length) {
    container.innerHTML = `<p class="empty-state" style="padding:24px">Aucun match avec niveau identifié.</p>`;
    return;
  }

  const levelIdxByDiv = new Map();
  validLevels.forEach((lvl, i) => levelIdxByDiv.set(lvl.division, i));

  const nLevels = validLevels.length;
  const W = Math.max(660, Math.min(1100, chrono.length * 24 + 140));
  const rowStep = nLevels <= 2 ? 54 : nLevels <= 5 ? 38 : 30;
  const padL = 118;
  const padR = 26;
  const padT = 24;
  const padB = 42;
  const plotW = W - padL - padR;
  const plotH = Math.max(120, (nLevels - 1) * rowStep + 28);
  const H = padT + plotH + padB;

  const xOf = (idx) => (chrono.length === 1 ? padL + plotW / 2 : padL + (idx / (chrono.length - 1)) * plotW);
  const yOf = (lvlIdx) => {
    if (nLevels === 1) return padT + plotH / 2;
    return padT + plotH - 14 - (lvlIdx / (nLevels - 1)) * (plotH - 28);
  };

  // Horizontal level guide lanes
  const lanesSvg = validLevels
    .map((lvl, idx) => {
      const y = yOf(idx);
      const isPlayed = (lvl.matches_count || 0) > 0;
      return `
        <line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}"
          stroke="${isPlayed ? "#D8D0C2" : "#EAE4D7"}" stroke-width="${isPlayed ? "1.2" : "1"}"
          stroke-dasharray="${isPlayed ? "" : "4 4"}"/>
        <text x="${padL - 10}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="11.5"
          font-weight="${isPlayed ? "700" : "500"}" fill="${isPlayed ? "#0B192C" : "#6C788E"}"
          font-family="Plus Jakarta Sans, sans-serif">${esc(lvl.short || lvl.label)}</text>
      `;
    })
    .join("");

  // Trajectory path across matches
  const coords = chrono.map((m, i) => {
    const lIdx = levelIdxByDiv.has(m.division) ? levelIdxByDiv.get(m.division) : 0;
    return { x: xOf(i), y: yOf(lIdx), m, i };
  });
  const pathD = coords.map((pt, idx) => `${idx === 0 ? "M" : "L"} ${pt.x.toFixed(1)} ${pt.y.toFixed(1)}`).join(" ");

  // X-axis date ticks (up to ~7 evenly spaced)
  const tickCount = Math.min(7, chrono.length);
  const tickIndices = new Set();
  if (chrono.length === 1) tickIndices.add(0);
  else {
    for (let t = 0; t < tickCount; t++) {
      tickIndices.add(Math.round((t / (tickCount - 1)) * (chrono.length - 1)));
    }
  }
  const xTicksSvg = [...tickIndices]
    .map((idx) => {
      const m = chrono[idx];
      const lbl = m.date ? fmtDate(m.date).slice(0, 5) + "/" + m.date.slice(2, 4) : `#${idx + 1}`;
      return `
        <line x1="${xOf(idx).toFixed(1)}" y1="${padT + plotH}" x2="${xOf(idx).toFixed(1)}" y2="${padT + plotH + 5}" stroke="#C9BFAE"/>
        <text x="${xOf(idx).toFixed(1)}" y="${H - 12}" text-anchor="middle" font-size="10.5" fill="#6C788E" font-family="JetBrains Mono, monospace">${esc(lbl)}</text>
      `;
    })
    .join("");

  // Match nodes
  const dotsSvg = coords
    .map(({ x, y, m }) => {
      const won = m.won === true;
      const lost = m.won === false;
      const fill = won ? "#137A3D" : lost ? "#C81E1E" : "#64748B";
      const isDnp = m.sets_played === 0;
      const r = chrono.length > 45 ? 4.4 : 5.8;
      const resLabel = won ? "Victoire" : lost ? "Défaite" : "Non décidé";
      const opp = m.opponent_name || "Adversaire";
      const tip = `
        <div style="min-width:190px">
          <div style="font-size:11px;color:#93C5FD;font-weight:700">${esc(m.level_label || m.division)} · ${fmtDate(m.date)}</div>
          <div style="font-weight:700;margin:2px 0">${esc(m.team_name || "")} vs ${esc(opp)}</div>
          <div>Score : <strong>${esc(m.score || "—")}</strong> · <span style="color:${won ? "#86EFAC" : lost ? "#FCA5A5" : "#CBD5E1"}">${resLabel}</span></div>
          ${m.sets_played !== undefined ? `<div style="font-size:11.5px;color:#CBD5E1">${isDnp ? "Non entré en jeu (DNP)" : `${m.sets_played} set(s) · BP ${m.points_won_serving ?? 0}/${m.serves_attempted ?? 0}`}</div>` : ""}
          <div style="font-size:11px;color:#FDE68A;margin-top:3px">Cliquer pour ouvrir le match →</div>
        </div>
      `;
      return `
        <circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${r}"
          fill="${isDnp ? "#FFFFFF" : fill}" stroke="${isDnp ? fill : "#FFFFFF"}" stroke-width="${isDnp ? "2.4" : "1.6"}"
          data-tip="${esc(tip)}" data-match-id="${m.match_id}" style="cursor:pointer"/>
      `;
    })
    .join("");

  container.innerHTML = `
    <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px;margin-bottom:8px">
      <div style="display:flex;flex-wrap:wrap;gap:12px;font-size:12px;font-weight:600;color:var(--ink-soft)">
        <span style="display:inline-flex;align-items:center;gap:5px"><span style="width:10px;height:10px;border-radius:50%;background:#137A3D"></span>Victoire</span>
        <span style="display:inline-flex;align-items:center;gap:5px"><span style="width:10px;height:10px;border-radius:50%;background:#C81E1E"></span>Défaite</span>
        <span style="display:inline-flex;align-items:center;gap:5px"><span style="width:10px;height:10px;border-radius:50%;border:2px solid #0B192C;background:#FFF"></span>Sur la feuille (0 set)</span>
      </div>
      <span style="font-size:11.5px;color:var(--ink-muted)">${chrono.length} match(s) · Cliquer un point pour ouvrir la feuille</span>
    </div>
    <div class="chart-wrap">
      <svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">
        ${lanesSvg}
        <line x1="${padL}" y1="${padT}" x2="${padL}" y2="${padT + plotH}" stroke="#C9BFAE" stroke-width="1"/>
        <line x1="${padL}" y1="${padT + plotH}" x2="${W - padR}" y2="${padT + plotH}" stroke="#C9BFAE" stroke-width="1"/>
        <path d="${pathD}" fill="none" stroke="rgba(11, 25, 44, 0.25)" stroke-width="1.8" stroke-linejoin="round"/>
        ${xTicksSvg}
        ${dotsSvg}
      </svg>
    </div>
  `;
  bindTooltipHandlers(container);
  if (onMatchClick) {
    container.querySelectorAll("[data-match-id]").forEach((node) => {
      node.addEventListener("click", () => {
        hideTooltip();
        onMatchClick(Number(node.getAttribute("data-match-id")));
      });
    });
  }
}

/**
 * Match-by-Match Chronological Performance Bar Chart for Player Detailed Stats
 */
export function renderPlayerMatchesBarChart(container, matches, { metric = "points_won_serving", onMatchClick = null } = {}) {
  if (!container) return;
  const chrono = [...(matches || [])]
    .filter((m) => m.sets_played > 0)
    .sort((a, b) => ((a.date || "") < (b.date || "") ? -1 : (a.date || "") > (b.date || "") ? 1 : (a.match_id || 0) - (b.match_id || 0)));

  if (!chrono.length) {
    container.innerHTML = `<p class="empty-state" style="padding:20px">Aucun match joué à afficher.</p>`;
    return;
  }

  const values = chrono.map((m) => {
    const v = Number(m[metric]);
    return Number.isFinite(v) ? v : 0;
  });
  const isSigned = metric === "on_court_point_diff" || metric === "team_point_diff";
  const maxVal = Math.max(1, ...values.map((v) => Math.abs(v)));
  const W = Math.max(580, Math.min(1080, chrono.length * 22 + 80));
  const H = 220;
  const padL = 44;
  const padR = 16;
  const padT = 18;
  const padB = 34;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const baseY = isSigned ? padT + plotH / 2 : padT + plotH;
  const slotW = plotW / chrono.length;
  const barW = Math.max(6, Math.min(20, slotW * 0.68));

  const suffix = metric === "break_point_pct" || metric === "court_presence_pct" ? "%" : metric === "points_won_serving" ? " BP" : "";
  const bars = chrono
    .map((m, i) => {
      const val = values[i];
      const scale = isSigned ? plotH / 2 - 6 : plotH - 6;
      const barH = Math.max(2, (Math.abs(val) / maxVal) * scale);
      const x = padL + i * slotW + (slotW - barW) / 2;
      const y = val >= 0 ? baseY - barH : baseY;
      const fill = m.won === true ? "#137A3D" : m.won === false ? "#C81E1E" : "#1E5EB8";
      const valTxt = `${val > 0 && isSigned ? `+${val}` : val}${suffix}`;
      const tip = `<strong>${esc(m.code)} · ${fmtDate(m.date)}</strong><br>vs ${esc(m.opponent_name || "Adversaire")} (${esc(m.score || "—")})<br>Mesure : <strong>${esc(valTxt)}</strong>`;
      return `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${barH.toFixed(1)}" rx="3" fill="${fill}" opacity="0.88" data-tip="${esc(tip)}" data-match-id="${m.match_id}" style="cursor:pointer"/>`;
    })
    .join("");

  container.innerHTML = `
    <div class="chart-wrap">
      <svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">
        <line x1="${padL}" y1="${padT}" x2="${W - padR}" y2="${padT}" stroke="#EAE4D7"/>
        <line x1="${padL}" y1="${baseY.toFixed(1)}" x2="${W - padR}" y2="${baseY.toFixed(1)}" stroke="#9BA4B5" stroke-width="1.2"/>
        ${isSigned ? `<line x1="${padL}" y1="${padT + plotH}" x2="${W - padR}" y2="${padT + plotH}" stroke="#EAE4D7"/>` : ""}
        <text x="${padL - 8}" y="${padT + 8}" text-anchor="end" font-size="10.5" fill="#6C788E" font-family="JetBrains Mono">${isSigned ? `+${maxVal}` : maxVal}${esc(suffix)}</text>
        <text x="${padL - 8}" y="${baseY + 4}" text-anchor="end" font-size="10.5" fill="#6C788E" font-family="JetBrains Mono">0</text>
        ${isSigned ? `<text x="${padL - 8}" y="${padT + plotH}" text-anchor="end" font-size="10.5" fill="#6C788E" font-family="JetBrains Mono">-${maxVal}</text>` : ""}
        ${bars}
        <text x="${padL}" y="${H - 8}" font-size="10.5" fill="#6C788E">${chrono.length} match(s) joués (ordre chronologique →)</text>
      </svg>
    </div>
  `;
  bindTooltipHandlers(container);
  if (onMatchClick) {
    container.querySelectorAll("[data-match-id]").forEach((node) => {
      node.addEventListener("click", () => {
        hideTooltip();
        onMatchClick(Number(node.getAttribute("data-match-id")));
      });
    });
  }
}

/**
 * Standings Evolution Bump / Points Chart across Journees or Dates
 */
export function renderStandingsEvolutionChart(container, evolutionData, { mode = "ranks" } = {}) {
  if (!container) return;
  const labels = evolutionData?.labels || [];
  const series = evolutionData?.series || [];
  if (!labels.length || !series.length) {
    container.innerHTML = `<p class="empty-state" style="padding:20px">Évolution indisponible (pas assez de journées ou de matchs datés).</p>`;
    return;
  }

  const palette = ["#DC4A23", "#1E5EB8", "#137A3D", "#D48806", "#6D28D9", "#0F766E", "#BE185D", "#0B192C", "#0284C7", "#65A30D", "#EA580C", "#4338CA", "#B91C1C", "#475569"];
  const isRank = mode === "ranks";
  const maxTeams = series.length;
  const allPts = series.flatMap((s) => s.points || []);
  const maxPts = Math.max(3, ...allPts);

  const W = Math.max(660, labels.length * 38 + 200);
  const H = Math.max(260, isRank ? maxTeams * 26 + 70 : 280);
  const padL = 44;
  const padR = 165;
  const padT = 22;
  const padB = 36;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  const xOf = (i) => (labels.length === 1 ? padL + plotW / 2 : padL + (i / (labels.length - 1)) * plotW);
  const yOf = (val) => {
    if (isRank) {
      if (maxTeams <= 1) return padT + plotH / 2;
      return padT + ((val - 1) / (maxTeams - 1)) * plotH;
    }
    return padT + plotH - (val / maxPts) * plotH;
  };

  const gridSvg = isRank
    ? Array.from({ length: maxTeams }, (_, i) => i + 1)
        .map((rk) => {
          const y = yOf(rk);
          return `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="#EAE4D7"/>
                  <text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="10.5" fill="#6C788E" font-family="JetBrains Mono">#${rk}</text>`;
        })
        .join("")
    : [0, 0.25, 0.5, 0.75, 1]
        .map((f) => {
          const y = padT + plotH * (1 - f);
          return `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="#EAE4D7"/>
                  <text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="10.5" fill="#6C788E" font-family="JetBrains Mono">${Math.round(maxPts * f)}</text>`;
        })
        .join("");

  const stepEvery = Math.max(1, Math.ceil(labels.length / 12));
  const xLabelsSvg = labels
    .map((lbl, i) => {
      if (i % stepEvery !== 0 && i !== labels.length - 1) return "";
      const short = lbl.length > 8 ? lbl.slice(5) : lbl;
      return `<text x="${xOf(i).toFixed(1)}" y="${H - 10}" text-anchor="middle" font-size="10.5" fill="#6C788E" font-family="JetBrains Mono">${esc(short)}</text>`;
    })
    .join("");

  const linesSvg = series
    .map((s, idx) => {
      const col = palette[idx % palette.length];
      const vals = isRank ? s.ranks : s.points;
      const pathD = vals.map((v, i) => `${i === 0 ? "M" : "L"} ${xOf(i).toFixed(1)} ${yOf(v).toFixed(1)}`).join(" ");
      const lastVal = vals[vals.length - 1];
      const lastY = yOf(lastVal);
      const shortName = s.team_name.length > 20 ? `${s.team_name.slice(0, 19)}…` : s.team_name;
      const dots = vals
        .map(
          (v, i) => `<circle cx="${xOf(i).toFixed(1)}" cy="${yOf(v).toFixed(1)}" r="3.4" fill="${col}" stroke="#FFF" stroke-width="1.2"
            data-tip="<strong>${esc(s.team_name)}</strong> (${esc(labels[i])})<br>Rang : <strong>#${s.ranks[i]}</strong> · Points : <strong>${s.points[i]} pts</strong>"/>`
        )
        .join("");
      return `
        <g class="evo-series" data-team-id="${s.team_season_id}">
          <path d="${pathD}" fill="none" stroke="${col}" stroke-width="2.2" opacity="0.88"/>
          ${dots}
          <text x="${W - padR + 8}" y="${(lastY + 4).toFixed(1)}" font-size="11" font-weight="700" fill="${col}">${esc(shortName)}</text>
        </g>
      `;
    })
    .join("");

  container.innerHTML = `
    <div class="chart-wrap">
      <svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">
        ${gridSvg}
        ${xLabelsSvg}
        ${linesSvg}
      </svg>
    </div>
  `;
  bindTooltipHandlers(container);
}

/**
 * Clickable Metropolitan France Regions SVG Map for Competition League Filtering
 */
let _regionsGeoCache = null;
export async function renderFranceLeagueMiniMap(container, { activeRegion = "", onSelectRegion = null } = {}) {
  if (!container) return;
  try {
    if (!_regionsGeoCache) {
      const res = await fetch("/static/geo/regions.geojson");
      _regionsGeoCache = await res.json();
    }
  } catch {
    container.innerHTML = "";
    return;
  }

  const geo = _regionsGeoCache;
  const W = 260;
  const H = 240;
  // Metropolitan France bounding box: lon [-5.3, 9.7], lat [41.2, 51.2]
  const minLon = -5.4;
  const maxLon = 9.8;
  const minLat = 41.2;
  const maxLat = 51.3;
  const cosMid = Math.cos((46.4 * Math.PI) / 180);
  const project = ([lon, lat]) => {
    const x = ((lon - minLon) * cosMid / ((maxLon - minLon) * cosMid)) * (W - 20) + 10;
    const y = (1 - (lat - minLat) / (maxLat - minLat)) * (H - 20) + 10;
    return [x, y];
  };

  const ringToPath = (ring) =>
    ring
      .map((pt, i) => {
        const [x, y] = project(pt);
        return `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(" ") + "Z";

  const paths = (geo.features || [])
    .map((f) => {
      const name = f.properties?.nom || "";
      const geom = f.geometry;
      if (!geom) return "";
      const polys = geom.type === "Polygon" ? [geom.coordinates] : geom.type === "MultiPolygon" ? geom.coordinates : [];
      const d = polys.map((poly) => poly.map(ringToPath).join(" ")).join(" ");
      const isAct = activeRegion && name.toLowerCase() === activeRegion.toLowerCase();
      return `<path d="${d}" fill="${isAct ? "#DC4A23" : "#E5DFD2"}" stroke="#FFFFFF" stroke-width="1.2"
        data-reg-name="${esc(name)}" data-tip="<strong>${esc(name)}</strong><br>Cliquer pour filtrer"
        style="cursor:pointer;transition:fill 0.14s"/>`;
    })
    .join("");

  container.innerHTML = `
    <div style="text-align:center">
      <svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" style="max-width:100%;height:auto">
        ${paths}
      </svg>
      <div style="font-size:11px;color:var(--ink-muted);margin-top:2px">Cliquez une région pour filtrer les ligues</div>
    </div>
  `;
  bindTooltipHandlers(container);
  if (onSelectRegion) {
    container.querySelectorAll("[data-reg-name]").forEach((el) => {
      el.addEventListener("click", () => {
        hideTooltip();
        const rName = el.getAttribute("data-reg-name");
        onSelectRegion(activeRegion === rName ? "" : rName);
      });
    });
  }
}

/**
 * Visual set-by-set Presence Timeline Chart for a Player in a Single Match
 */
export function renderPlayerPresenceTimelineChart(container, setPresence, isLibero = false) {
  if (!container) return;
  const sets = setPresence || [];
  if (!sets.length) {
    container.innerHTML = `<p class="empty-state" style="padding:18px">Aucun set enregistré.</p>`;
    return;
  }
  if (isLibero) {
    container.innerHTML = `<div class="card" style="padding:14px 16px;background:var(--blue-soft);border-color:#BFDBFE">
      <strong>Poste Libéro :</strong> Les entrées/sorties libres des libéros ne figurent pas sur les feuilles de match FFVB (FDME). La présence précise par rallye n'est donc pas mesurable automatiquement.
    </div>`;
    return;
  }

  const W = 740;
  const rowH = 44;
  const padL = 94;
  const padR = 135;
  const padT = 16;
  const H = padT + sets.length * rowH + 16;
  const barW = W - padL - padR;

  const rowsSvg = sets
    .map((sp, idx) => {
      const y = padT + idx * rowH;
      const trackY = y + 10;
      const trackH = 18;
      const intervals = sp.intervals || [];
      const hasKnown = sp.lineup_exact && sp.total_rallies > 0;
      let segsSvg = "";
      if (hasKnown) {
        segsSvg = intervals
          .map((iv) => {
            const x = padL + (iv.start_pct / 100) * barW;
            const w = Math.max(3, ((iv.end_pct - iv.start_pct) / 100) * barW);
            const col = sp.won_set ? "#137A3D" : "#DC4A23";
            return `<rect x="${x.toFixed(1)}" y="${trackY}" width="${w.toFixed(1)}" height="${trackH}" rx="4" fill="${col}" opacity="0.86"/>`;
          })
          .join("");
      } else if (sp.played) {
        segsSvg = `<rect x="${padL}" y="${trackY}" width="${barW}" height="${trackH}" rx="4" fill="#94A3B8" opacity="0.38" stroke="#64748B" stroke-dasharray="4 3"/>`;
      }

      const subMarkers = (sp.substitutions || [])
        .map((sub) => {
          if (sub.team_score === null || sub.team_score === undefined || sp.total_rallies <= 0) return "";
          const pct = Math.min(100, Math.max(0, ((sub.team_score + (sub.opponent_score || 0)) / sp.total_rallies) * 100));
          const sx = padL + (pct / 100) * barW;
          const isIn = sub.direction === "IN";
          const col = isIn ? "#137A3D" : "#C81E1E";
          return `<g>
            <line x1="${sx}" y1="${trackY - 4}" x2="${sx}" y2="${trackY + trackH + 4}" stroke="${col}" stroke-width="2"/>
            <circle cx="${sx}" cy="${trackY - 5}" r="3.5" fill="${col}"/>
          </g>`;
        })
        .join("");

      const diff = sp.on_court_point_diff;
      const diffTxt = diff !== null && diff !== undefined ? (diff > 0 ? `+${diff}` : String(diff)) : "—";
      const presLabel = sp.presence_pct !== null && sp.presence_pct !== undefined
        ? `${sp.presence_pct}%${sp.court_time_minutes !== null && sp.court_time_minutes !== undefined ? ` (${sp.court_time_minutes}m)` : ""}`
        : (sp.played ? "A joué" : "Banc");
      const tip = `<strong>Set ${sp.set_number} (${sp.home_score}-${sp.away_score})</strong><br>${
        sp.started ? `Titulaire en P${sp.starting_pos}` : sp.played ? "Entré en jeu" : "Resté sur le banc (DNP)"
      }${sp.presence_pct !== null && sp.presence_pct !== undefined ? `<br>Présence : <strong>${sp.presence_pct}%</strong> (${sp.rallies_played}/${sp.total_rallies} pts)` : ""}${
        diff !== null && diff !== undefined ? `<br>+/- terrain : <strong>${diffTxt}</strong>` : ""
      }`;

      return `
        <g data-tip="${esc(tip)}">
          <text x="8" y="${trackY + 13}" font-size="12" font-weight="700" fill="#0B192C">Set ${sp.set_number}</text>
          <text x="50" y="${trackY + 13}" font-size="11" font-family="JetBrains Mono" fill="#6C788E">${sp.home_score}-${sp.away_score}</text>
          <rect x="${padL}" y="${trackY}" width="${barW}" height="${trackH}" rx="4" fill="#F0ECE2" stroke="#E1DACB"/>
          ${segsSvg}
          ${subMarkers}
          ${sp.started ? `<text x="${padL + 6}" y="${trackY + 12.5}" font-size="10" font-weight="700" font-family="JetBrains Mono" fill="#FFFFFF">P${sp.starting_pos}</text>` : ""}
          <text x="${padL + barW + 10}" y="${trackY + 13}" font-size="11.5" font-weight="700" font-family="JetBrains Mono" fill="#0B192C">${esc(presLabel)}</text>
          ${diff !== null && diff !== undefined ? `<text x="${W - 8}" y="${trackY + 13}" text-anchor="end" font-size="11.5" font-weight="700" font-family="JetBrains Mono" fill="${diff >= 0 ? "#137A3D" : "#C81E1E"}">${esc(diffTxt)}</text>` : ""}
        </g>
      `;
    })
    .join("");

  container.innerHTML = `
    <div class="chart-wrap">
      <svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">
        ${rowsSvg}
      </svg>
    </div>
  `;
  bindTooltipHandlers(container);
}

/**
 * Chronological Service Turns & Break Points Bar Chart for a Player in a Single Match
 */
export function renderPlayerServiceTurnsChart(container, turns) {
  if (!container) return;
  const list = turns || [];
  if (!list.length) {
    container.innerHTML = `<p class="empty-state" style="padding:18px">Aucun tour de service enregistré pour ce joueur sur cette rencontre.</p>`;
    return;
  }

  const maxSrv = Math.max(3, ...list.map((t) => Number(t.serves_attempted || 0)));
  const W = Math.max(540, list.length * 46 + 74);
  const H = 228;
  const padL = 40;
  const padR = 16;
  const padT = 22;
  const padB = 42;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const stepW = plotW / list.length;
  const barW = Math.min(28, stepW * 0.62);

  const gridLines = [0, 0.5, 1]
    .map((f) => {
      const y = padT + plotH * (1 - f);
      const val = Math.round(maxSrv * f);
      return `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="#ECE7DC"/>
        <text x="${padL - 7}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="10.5" fill="#727E94" font-family="JetBrains Mono">${val}</text>`;
    })
    .join("");

  const barsSvg = list
    .map((t, idx) => {
      const gx = padL + idx * stepW + stepW / 2;
      const srv = Number(t.serves_attempted || 0);
      const bp = Number(t.break_points || 0);
      const hSrv = (srv / maxSrv) * plotH;
      const hBp = (bp / maxSrv) * plotH;
      const ySrv = padT + plotH - hSrv;
      const yBp = padT + plotH - hBp;
      const tip = `
        <strong>Set ${t.set_number} · Tour #${t.turn_index + 1} (P${t.rotation_pos})</strong><br>
        Services tentés : <strong>${srv}</strong> · Break points : <strong>+${bp}</strong><br>
        Score : ${t.start_score_home}-${t.start_score_away} → <strong>${t.end_score_home}-${t.end_score_away}</strong>
        ${t.is_money_time ? `<br><span style="color:#FDE047">★ Money Time</span>` : ""}
        ${t.won_set_on_serve ? `<br><span style="color:#86EFAC">✓ Set conclu au service</span>` : ""}
      `;
      return `
        <g data-tip="${esc(tip)}" style="cursor:pointer">
          <rect x="${(gx - barW / 2).toFixed(1)}" y="${ySrv.toFixed(1)}" width="${barW}" height="${Math.max(3, hSrv).toFixed(1)}" rx="4" fill="#CBD5E1"/>
          ${bp > 0 ? `<rect x="${(gx - barW / 2).toFixed(1)}" y="${yBp.toFixed(1)}" width="${barW}" height="${Math.max(3, hBp).toFixed(1)}" rx="4" fill="${bp >= 3 ? "#DC4A23" : "#1E5EB8"}"/>` : ""}
          <text x="${gx.toFixed(1)}" y="${ySrv - 5}" text-anchor="middle" font-size="10.5" font-weight="700" font-family="JetBrains Mono" fill="${bp >= 3 ? "#DC4A23" : "#0B192C"}">${bp > 0 ? `+${bp}` : "0"}</text>
          ${t.is_money_time ? `<text x="${gx.toFixed(1)}" y="${ySrv - 16}" text-anchor="middle" font-size="10" fill="#D48806">★</text>` : ""}
          <text x="${gx.toFixed(1)}" y="${H - 22}" text-anchor="middle" font-size="10.5" font-weight="700" fill="#0B192C">S${t.set_number}</text>
          <text x="${gx.toFixed(1)}" y="${H - 9}" text-anchor="middle" font-size="9.5" font-family="JetBrains Mono" fill="#6C788E">P${t.rotation_pos}</text>
        </g>
      `;
    })
    .join("");

  container.innerHTML = `
    <div style="display:flex;gap:14px;font-size:12px;color:var(--ink-soft);margin-bottom:6px;flex-wrap:wrap">
      <span style="display:inline-flex;align-items:center;gap:5px"><span style="width:10px;height:10px;border-radius:3px;background:#CBD5E1"></span>Services tentés</span>
      <span style="display:inline-flex;align-items:center;gap:5px"><span style="width:10px;height:10px;border-radius:3px;background:#1E5EB8"></span>Break points (+1/+2)</span>
      <span style="display:inline-flex;align-items:center;gap:5px"><span style="width:10px;height:10px;border-radius:3px;background:#DC4A23"></span>Grosse série (≥ 3 BP)</span>
      <span style="display:inline-flex;align-items:center;gap:4px"><span style="color:#D48806">★</span>Money Time</span>
    </div>
    <div class="chart-wrap">
      <svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">
        ${gridLines}
        ${barsSvg}
      </svg>
    </div>
  `;
  bindTooltipHandlers(container);
}

/**
 * Animated Monthly Match Distribution Chart (Bars + Smooth Bezier Area + Peak Beacon)
 */
export function renderHomeMonthlyPulseChart(container, monthlyRows, { seasonLabel = "Toutes saisons" } = {}) {
  if (!container) return;
  const rows = monthlyRows || [];
  const totalMatches = rows.reduce((acc, r) => acc + (Number(r.total) || 0), 0);
  if (!rows.length || !totalMatches) {
    container.innerHTML = `<p class="empty-state" style="padding:26px">Aucune donnée mensuelle disponible pour cette période.</p>`;
    return;
  }

  const W = 680;
  const H = 264;
  const padL = 48;
  const padR = 20;
  const padT = 34;
  const padB = 34;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const maxVal = Math.max(10, ...rows.map((r) => Number(r.total) || 0)) * 1.14;
  const slotW = plotW / rows.length;
  const barW = Math.min(34, slotW * 0.56);

  let peakIdx = 0;
  let peakVal = -1;
  rows.forEach((r, idx) => {
    const t = Number(r.total) || 0;
    if (t > peakVal) {
      peakVal = t;
      peakIdx = idx;
    }
  });

  const xOf = (i) => padL + i * slotW + slotW / 2;
  const yOf = (v) => padT + plotH - (Math.max(0, v) / maxVal) * plotH;
  const baseY = padT + plotH;

  const fmtAxis = (v) => (v >= 1000 ? `${(v / 1000).toFixed(v % 1000 === 0 ? 0 : 1)}k` : String(Math.round(v)));

  const gridLines = [0, 0.25, 0.5, 0.75, 1]
    .map((f) => {
      const y = padT + plotH * (1 - f);
      const val = maxVal * f;
      return `
        <line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="${f === 0 ? "#CBD5E1" : "#ECE7DC"}" stroke-width="${f === 0 ? "1.4" : "1"}" stroke-dasharray="${f === 0 ? "" : "3 3"}"/>
        <text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="10.5" fill="#6C788E" font-family="JetBrains Mono">${fmtAxis(val)}</text>
      `;
    })
    .join("");

  // Smooth Catmull-Rom to Cubic Bezier path for the total line & area
  const pts = rows.map((r, i) => ({ x: xOf(i), y: yOf(Number(r.total) || 0) }));
  let linePath = "";
  if (pts.length > 1) {
    linePath = `M ${pts[0].x.toFixed(1)} ${pts[0].y.toFixed(1)}`;
    for (let i = 0; i < pts.length - 1; i++) {
      const p0 = pts[Math.max(0, i - 1)];
      const p1 = pts[i];
      const p2 = pts[i + 1];
      const p3 = pts[Math.min(pts.length - 1, i + 2)];
      const cp1x = p1.x + (p2.x - p0.x) / 6;
      const cp1y = Math.min(baseY, Math.max(padT - 8, p1.y + (p2.y - p0.y) / 6));
      const cp2x = p2.x - (p3.x - p1.x) / 6;
      const cp2y = Math.min(baseY, Math.max(padT - 8, p2.y - (p3.y - p1.y) / 6));
      linePath += ` C ${cp1x.toFixed(1)} ${cp1y.toFixed(1)}, ${cp2x.toFixed(1)} ${cp2y.toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;
    }
  }
  const areaPath = pts.length > 1
    ? `${linePath} L ${pts[pts.length - 1].x.toFixed(1)} ${baseY.toFixed(1)} L ${pts[0].x.toFixed(1)} ${baseY.toFixed(1)} Z`
    : "";

  const uid = `mp-${Math.random().toString(36).slice(2, 7)}`;
  const hasScheduled = rows.some((r) => (Number(r.scheduled) || 0) > 0);

  const colsSvg = rows
    .map((r, i) => {
      const played = Number(r.played) || 0;
      const scheduled = Number(r.scheduled) || 0;
      const total = Number(r.total) || 0;
      const sharePct = ((total / Math.max(1, totalMatches)) * 100).toFixed(1);
      const cx = xOf(i);
      const isPeak = i === peakIdx;

      const hPlayed = (played / maxVal) * plotH;
      const yPlayed = baseY - hPlayed;
      const hTotal = (total / maxVal) * plotH;
      const yTotal = baseY - hTotal;
      const hSched = Math.max(0, hTotal - hPlayed);

      const tip = `
        <strong>${esc(r.month)} · ${esc(seasonLabel)}</strong><br>
        Total : <strong>${fmtNum(total)}</strong> matchs (${sharePct}%)<br>
        Joués : <strong>${fmtNum(played)}</strong>
        ${scheduled > 0 ? `<br>À venir / programmés : <strong>${fmtNum(scheduled)}</strong>` : ""}
      `;

      return `
        <g class="monthly-col-group" data-tip="${esc(tip)}" style="--bar-delay:${i * 38}ms">
          <rect x="${(cx - slotW / 2 + 2).toFixed(1)}" y="${padT}" width="${(slotW - 4).toFixed(1)}" height="${plotH}" rx="6" class="monthly-col-hover-bg"/>
          <line x1="${cx.toFixed(1)}" y1="${padT}" x2="${cx.toFixed(1)}" y2="${baseY}" class="monthly-col-guide"/>
          <g class="monthly-bar-stack" style="transform-origin:${cx.toFixed(1)}px ${baseY.toFixed(1)}px">
            ${
              played > 0
                ? `<rect x="${(cx - barW / 2).toFixed(1)}" y="${yPlayed.toFixed(1)}" width="${barW}" height="${Math.max(3, hPlayed).toFixed(1)}" rx="5" fill="url(#${isPeak ? `${uid}-bar-peak` : `${uid}-bar`})" class="monthly-bar-rect"/>`
                : ""
            }
            ${
              scheduled > 0
                ? `<rect x="${(cx - barW / 2).toFixed(1)}" y="${yTotal.toFixed(1)}" width="${barW}" height="${Math.max(3, hSched).toFixed(1)}" rx="4" fill="rgba(212, 136, 6, 0.24)" stroke="#D48806" stroke-width="1.2" stroke-dasharray="3 2"/>`
                : ""
            }
          </g>
          <circle cx="${cx.toFixed(1)}" cy="${yTotal.toFixed(1)}" r="${isPeak ? "5.2" : "3.6"}" fill="${isPeak ? "#DC4A23" : "#0B192C"}" stroke="#FFFFFF" stroke-width="1.8" class="monthly-node-dot"/>
          ${
            isPeak
              ? `<circle cx="${cx.toFixed(1)}" cy="${yTotal.toFixed(1)}" r="10" fill="none" stroke="#DC4A23" stroke-width="1.6" class="monthly-peak-pulse"/>
                 <rect x="${(cx - 28).toFixed(1)}" y="${Math.max(4, yTotal - 26).toFixed(1)}" width="56" height="18" rx="9" fill="#DC4A23"/>
                 <text x="${cx.toFixed(1)}" y="${Math.max(16, yTotal - 14).toFixed(1)}" text-anchor="middle" font-size="10" font-weight="700" font-family="JetBrains Mono" fill="#FFFFFF">${fmtAxis(total)}</text>`
              : ""
          }
          <text x="${cx.toFixed(1)}" y="${H - 11}" text-anchor="middle" font-size="11.5" font-weight="${isPeak ? "800" : "600"}" fill="${isPeak ? "#DC4A23" : "#435066"}">${esc(r.month)}</text>
        </g>
      `;
    })
    .join("");

  container.innerHTML = `
    <div class="monthly-legend-row">
      <span class="monthly-legend-item"><span class="monthly-swatch" style="background:linear-gradient(180deg,#1E5EB8,#0B192C)"></span>Matchs joués</span>
      ${hasScheduled ? `<span class="monthly-legend-item"><span class="monthly-swatch is-sched"></span>Programmés / à venir</span>` : ""}
      <span class="monthly-legend-item"><span class="monthly-swatch-dot" style="background:#DC4A23"></span>Pic saisonnier (${esc(rows[peakIdx].month)} · ${fmtNum(peakVal)})</span>
    </div>
    <div class="chart-wrap">
      <svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" class="home-monthly-svg">
        <defs>
          <linearGradient id="${uid}-area" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#1E5EB8" stop-opacity="0.18"/>
            <stop offset="100%" stop-color="#1E5EB8" stop-opacity="0.01"/>
          </linearGradient>
          <linearGradient id="${uid}-bar" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#1E5EB8" stop-opacity="0.88"/>
            <stop offset="100%" stop-color="#0B192C" stop-opacity="0.96"/>
          </linearGradient>
          <linearGradient id="${uid}-bar-peak" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#F0643C"/>
            <stop offset="100%" stop-color="#C43813"/>
          </linearGradient>
        </defs>
        ${gridLines}
        ${areaPath ? `<path d="${areaPath}" fill="url(#${uid}-area)" class="monthly-area-fill"/>` : ""}
        ${linePath ? `<path d="${linePath}" fill="none" stroke="#1E5EB8" stroke-width="2.2" stroke-linecap="round" pathLength="100" class="monthly-spline-path"/>` : ""}
        ${colsSvg}
      </svg>
    </div>
  `;
  bindTooltipHandlers(container);
}

/**
 * Animated Segmented Ring Chart for Home Intensity Breakdown
 */
export function renderHomeSegmentedRing(container, slices, { centerValue = "", centerLabel = "" } = {}) {
  if (!container) return;
  const list = slices || [];
  const total = list.reduce((acc, s) => acc + (Number(s.count) || 0), 0);
  if (!total) {
    container.innerHTML = `<p class="empty-state" style="padding:18px">Aucune donnée disponible.</p>`;
    return;
  }

  const cx = 86;
  const cy = 86;
  const r = 64;
  const strokeW = 19;
  const circ = 2 * Math.PI * r;
  const gapPx = list.length > 1 ? 5.5 : 0;
  let offset = 0;

  const arcs = list
    .map((s, idx) => {
      const cnt = Number(s.count) || 0;
      const frac = cnt / total;
      const rawLen = frac * circ;
      const len = Math.max(2, rawLen - gapPx);
      const col = s.color || "#0B192C";
      const tip = `<strong>${esc(s.label)}</strong><br>${fmtNum(cnt)} matchs (<strong>${s.pct ?? (frac * 100).toFixed(1)}%</strong>)`;
      const arc = `
        <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${esc(col)}"
                stroke-width="${strokeW}" stroke-linecap="round"
                stroke-dasharray="${len.toFixed(2)} ${(circ - len).toFixed(2)}"
                stroke-dashoffset="${(-offset).toFixed(2)}"
                transform="rotate(-90 ${cx} ${cy})"
                class="home-ring-seg"
                style="--seg-delay:${idx * 90}ms"
                data-tip="${esc(tip)}"/>`;
      offset += rawLen;
      return arc;
    })
    .join("");

  const legend = list
    .map((s) => {
      const cnt = Number(s.count) || 0;
      const pct = s.pct ?? ((cnt / total) * 100).toFixed(1);
      return `
        <div class="ring-legend-row" data-tip="<strong>${esc(s.label)}</strong><br>${fmtNum(cnt)} matchs">
          <div class="ring-legend-left">
            <span class="ring-legend-dot" style="background:${esc(s.color || "#0B192C")}"></span>
            <span class="ring-legend-label">${esc(s.short || s.label)}</span>
          </div>
          <div class="ring-legend-right">
            <strong class="mono">${pct}%</strong>
            <span class="mono">${fmtNum(cnt)}</span>
          </div>
        </div>
      `;
    })
    .join("");

  container.innerHTML = `
    <div class="home-ring-layout">
      <svg viewBox="0 0 172 172" width="156" height="156" class="home-ring-svg">
        <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="#F0ECE2" stroke-width="${strokeW}"/>
        ${arcs}
        <text x="${cx}" y="${cy - 2}" text-anchor="middle" font-size="21" font-weight="800" fill="#0B192C" font-family="Space Grotesk, sans-serif">${esc(centerValue)}</text>
        <text x="${cx}" y="${cy + 15}" text-anchor="middle" font-size="10.5" font-weight="600" fill="#6C788E">${esc(centerLabel)}</text>
      </svg>
      <div class="home-ring-legend">${legend}</div>
    </div>
  `;
  bindTooltipHandlers(container);
}
