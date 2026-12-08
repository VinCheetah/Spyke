// Personal Space: Followed Entities, Targeted News Feed, Upcoming Agenda, and Account Settings
import {
  apiDelete,
  apiGet,
  apiPatch,
  apiPost,
  bindEntityTabs,
  breadcrumbs,
  clubAvatarHtml,
  colorSwatches,
  esc,
  fmtDate,
  fmtNum,
  levelBadgeHtml,
  navigate,
  renderEntityTabs,
  volleyLoaderHtml,
} from "/static/api.js";
import {
  bindOAuthSetupHints,
  ensureAuthLoaded,
  getAuthState,
  isEntityFollowed,
  logoutCurrentUser,
  refreshAuthState,
  renderOAuthButtonsHtml,
  showToast,
} from "/static/auth_ui.js";

function renderUnauthenticatedFollowing(root, query, authState) {
  const oauthErr = query.get("oauth_error");
  let mode = query.get("mode") === "register" ? "register" : "login";

  const draw = () => {
    const isReg = mode === "register";
    root.innerHTML = `
      ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Mon Fil & Suivis" }])}

      <section class="hero-editorial" style="margin-bottom:20px">
        <div style="position:relative">
          <span class="eyebrow" style="color:#F59E0B">Espace Personnel · Suivi sur mesure</span>
          <h1>Vos joueurs, clubs et équipes FFVB réunis dans un seul fil.</h1>
          <p>
            Créez un compte gratuit avec votre adresse e-mail ou via Google/Microsoft pour suivre vos entités préférées,
            recevoir leurs actualités ciblées (remontadas, séries, performances clés) et exporter leur calendrier.
          </p>
        </div>
      </section>

      ${
        oauthErr
          ? `<div class="card" style="border-color:var(--red);background:var(--red-soft);margin-bottom:18px;padding:12px 16px;color:var(--red);font-weight:600">
               Erreur lors de la connexion OAuth : ${esc(oauthErr)}
             </div>`
          : ""
      }

      <div class="grid-2" style="align-items:start">
        <div class="card">
          <div class="auth-mode-tabs" style="margin-bottom:14px">
            <button type="button" class="auth-mode-tab ${!isReg ? "active" : ""}" data-page-auth-mode="login">Se connecter</button>
            <button type="button" class="auth-mode-tab ${isReg ? "active" : ""}" data-page-auth-mode="register">Créer un compte</button>
          </div>

          ${renderOAuthButtonsHtml(authState.providers, "/following")}

          <div class="auth-divider"><span>ou avec votre adresse e-mail</span></div>

          <form id="page-auth-form" class="auth-form">
            ${
              isReg
                ? `<div class="auth-field">
                     <label for="page-auth-name">Nom / Pseudo (optionnel)</label>
                     <input type="text" id="page-auth-name" name="display_name" placeholder="Ex. Vincent, Joueur AS Lyon..." maxlength="120" />
                   </div>`
                : ""
            }
            <div class="auth-field">
              <label for="page-auth-email">Adresse e-mail</label>
              <input type="email" id="page-auth-email" name="email" required autocomplete="email" placeholder="vous@exemple.fr" />
            </div>
            <div class="auth-field">
              <label for="page-auth-password">Mot de passe ${isReg ? "(8 caractères min.)" : ""}</label>
              <input type="password" id="page-auth-password" name="password" required minlength="${isReg ? 8 : 1}" autocomplete="${isReg ? "new-password" : "current-password"}" placeholder="••••••••" />
            </div>
            <div class="auth-error hidden" id="page-auth-error"></div>
            <button type="submit" class="btn btn-primary" style="width:100%;justify-content:center;padding:10px 16px" id="page-auth-submit">
              ${isReg ? "Créer mon compte" : "Se connecter"}
            </button>
          </form>
        </div>

        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Ce que permet votre compte</h2>
              <p class="card-subtitle">Simple, rapide et 100 % centré sur le suivi sportif</p>
            </div>
          </div>
          <div class="stack" style="gap:12px">
            <div class="feature-bullet">
              <strong>★ Suivi multi-entités illimité</strong>
              <span>Joueurs, clubs, équipes, coachs, arbitres, poules, compétitions, gymnases et ligues régionales.</span>
            </div>
            <div class="feature-bullet">
              <strong>⚡ Actualités ciblées sur vos favoris</strong>
              <span>Détection dédiée des exploits, tie-breaks, séries de victoires, séries au service et bilans de week-end — même aux échelons départementaux et régionaux.</span>
            </div>
            <div class="feature-bullet">
              <strong>📅 Agenda &amp; export iCalendar (.ics)</strong>
              <span>Retrouvez tous les prochains matchs de vos équipes et clubs suivis et importez-les dans Google Calendar ou Apple Calendar.</span>
            </div>
            <div class="feature-bullet">
              <strong>🔗 Suggestions intelligentes</strong>
              <span>Suivez un joueur pour découvrir automatiquement son club et son équipe de la saison en un clic.</span>
            </div>
          </div>
        </div>
      </div>
    `;

    bindOAuthSetupHints(root);

    root.querySelectorAll("[data-page-auth-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        mode = btn.getAttribute("data-page-auth-mode") || "login";
        draw();
      });
    });

    const form = root.querySelector("#page-auth-form");
    const errBox = root.querySelector("#page-auth-error");
    const submitBtn = root.querySelector("#page-auth-submit");
    form?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      errBox?.classList.add("hidden");
      const fd = new FormData(form);
      const email = String(fd.get("email") || "").trim();
      const password = String(fd.get("password") || "");
      const display_name = fd.get("display_name") ? String(fd.get("display_name")).trim() : null;
      if (submitBtn) submitBtn.disabled = true;
      try {
        const endpoint = isReg ? "/api/auth/register" : "/api/auth/login";
        await apiPost(endpoint, isReg ? { email, password, display_name } : { email, password });
        await refreshAuthState();
        showToast(isReg ? "Compte créé avec succès !" : "Connexion réussie !", "success");
        await renderFollowingView(root, new URLSearchParams());
      } catch (err) {
        if (errBox) {
          errBox.textContent = err.message || "Erreur lors de l'authentification.";
          errBox.classList.remove("hidden");
        }
      } finally {
        if (submitBtn) submitBtn.disabled = false;
      }
    });
  };

  draw();
}

function feedCardHtml(item) {
  const kindBadge =
    item.kind === "highlight"
      ? `<span class="badge badge-clay">${esc(item.title)}</span>`
      : item.kind === "upcoming"
        ? `<span class="badge badge-blue">${esc(item.title)}</span>`
        : `<span class="badge ${item.metadata?.outcome === "Victoire" ? "badge-mint" : item.metadata?.outcome === "Défaite" ? "badge-red" : ""}">${esc(item.title)}</span>`;

  const matchedPills = (item.matched_entities || [])
    .slice(0, 3)
    .map(
      (me) => `<a href="${esc(me.route)}" data-link class="matched-entity-pill ${me.is_pinned ? "is-pinned" : ""}">
        ${me.is_pinned ? "★ " : ""}${esc(me.label)}
      </a>`
    )
    .join("");

  return `
    <article class="feed-card">
      <div class="feed-card-top">
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
          ${kindBadge}
          ${item.event_date ? `<span class="mono" style="font-size:11.5px;color:var(--ink-muted)">${fmtDate(item.event_date)}</span>` : ""}
        </div>
        <span class="mono badge">${esc(item.highlight_value)}</span>
      </div>
      <a href="${esc(item.route || "/")}" data-link class="feed-card-headline">${esc(item.headline)}</a>
      <p class="feed-card-summary">${esc(item.summary)}</p>
      <div class="feed-card-foot">
        <div class="feed-matched-row">${matchedPills}</div>
        <a href="${esc(item.route || "/")}" data-link class="feed-card-cta">Voir le détail →</a>
      </div>
    </article>
  `;
}

function renderFollowCardHtml(f) {
  return `
    <div class="follow-entity-card ${f.is_pinned ? "is-pinned" : ""}" data-follow-card="${esc(f.entity_type)}:${esc(f.entity_id)}">
      <div class="follow-card-head">
        <div style="display:flex;align-items:center;gap:10px;min-width:0">
          ${f.logo_url || f.colors?.length ? clubAvatarHtml(f.name, f.logo_url, f.colors, "md") : ""}
          <div style="min-width:0">
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
              <span class="badge">${esc(f.entity_type_label)}</span>
              ${f.level_meta ? levelBadgeHtml(f.level_meta, { short: true }) : ""}
              ${f.colors?.length ? colorSwatches(f.colors) : ""}
            </div>
            <a href="${esc(f.route)}" data-link class="follow-card-title">${esc(f.name)}</a>
            <div class="follow-card-sub">${esc(f.subtitle)}${f.stat_summary ? ` · <strong>${esc(f.stat_summary)}</strong>` : ""}</div>
          </div>
        </div>
        <div class="follow-card-actions">
          <button type="button" class="btn btn-sm ${f.is_pinned ? "btn-primary" : ""}" data-pin-follow="${esc(f.entity_type)}:${esc(f.entity_id)}" data-pinned="${f.is_pinned ? "1" : "0"}" title="Épingler en priorité">
            ${f.is_pinned ? "★ Épinglé" : "☆ Épingler"}
          </button>
          <button type="button" class="btn btn-sm" data-remove-follow="${esc(f.entity_type)}:${esc(f.entity_id)}" title="Ne plus suivre">✕</button>
        </div>
      </div>
      <div class="follow-card-meta">
        <label class="follow-toggle-label">
          <input type="checkbox" data-toggle-notify="${esc(f.entity_type)}:${esc(f.entity_id)}" ${f.notify_news ? "checked" : ""} />
          <span>Inclure dans mon fil d'actualités</span>
        </label>
        <input
          type="text"
          class="follow-note-input"
          value="${esc(f.note || "")}"
          placeholder="Ajouter une note perso (ex. Équipe 1, Adversaire)..."
          maxlength="200"
          data-note-follow="${esc(f.entity_type)}:${esc(f.entity_id)}"
        />
      </div>
    </div>
  `;
}

export async function renderFollowingView(root, query) {
  const authState = await ensureAuthLoaded();
  if (!authState.authenticated || !authState.user) {
    renderUnauthenticatedFollowing(root, query, authState);
    return undefined;
  }

  const user = authState.user;
  const activeTab = query.get("tab") || (window.location.pathname === "/account" ? "account" : "feed");
  let selectedEntityFilter = query.get("entity") || "";
  let selectedKind = query.get("kind") || "all";
  let selectedWindow = Number(query.get("window_days") || user.preferences?.news_window_days || 14);

  const [followsData, feedData] = await Promise.all([
    apiGet("/api/me/follows"),
    apiGet("/api/me/feed", {
      window_days: selectedWindow,
      kind: selectedKind,
      ...(selectedEntityFilter.includes(":")
        ? {
            entity_type: selectedEntityFilter.split(":")[0],
            entity_id: selectedEntityFilter.split(":")[1],
          }
        : {}),
      limit: 50,
    }),
  ]);

  const follows = followsData.items || [];
  const suggestions = followsData.suggestions || [];

  root.innerHTML = `
    ${breadcrumbs([{ label: "Accueil", href: "/" }, { label: "Mon Fil & Suivis" }])}

    <section class="entity-hero">
      <div class="entity-hero-grid">
        <div>
          <span class="eyebrow" style="color:#FDE68A">Mon Espace · ${esc(user.email)}</span>
          <h1 class="entity-hero-title">Bonjour, ${esc(user.display_name)}</h1>
          <p style="margin:4px 0 0;color:rgba(255,255,255,0.82);font-size:13.5px">
            Retrouvez les faits marquants, derniers résultats et prochains matchs de vos entités suivies.
          </p>
        </div>
        <div class="entity-hero-aside">
          <div class="hero-stat-chip">
            <div class="hero-stat-chip-label">Entités suivies</div>
            <div class="hero-stat-chip-val">${follows.length}</div>
            <div class="hero-stat-chip-sub">${follows.filter((f) => f.is_pinned).length} épinglée(s)</div>
          </div>
          <div class="hero-stat-chip">
            <div class="hero-stat-chip-label">Actualités ciblées</div>
            <div class="hero-stat-chip-val">${feedData.summary?.highlights ?? 0}</div>
            <div class="hero-stat-chip-sub">${feedData.summary?.upcoming ?? 0} match(s) à venir</div>
          </div>
          <a href="/api/me/calendar.ics" class="btn btn-ghost" download="spyke-suivis.ics">Agenda (.ics) ↓</a>
        </div>
      </div>
    </section>

    ${renderEntityTabs(
      [
        { key: "feed", label: "Actualités ciblées", count: feedData.summary?.total ?? 0 },
        { key: "agenda", label: "Prochains matchs", count: feedData.summary?.upcoming ?? 0 },
        { key: "follows", label: "Entités suivies", count: follows.length },
        { key: "account", label: "Mon compte" },
      ],
      activeTab
    )}

    <div class="tab-panel" data-tab-panel="feed">
      ${
        follows.length === 0
          ? `<div class="card empty-state" style="padding:28px">
               <h2>Aucune entité suivie pour le moment</h2>
               <p>Recherchez un joueur, un club, une équipe ou une poule ci-dessous (ou cliquez sur « ☆ Suivre » depuis n'importe quelle fiche) pour activer votre fil personnalisé.</p>
               <button type="button" class="btn btn-primary" id="empty-goto-follows">Ajouter mes premières entités →</button>
             </div>`
          : `<div class="card" style="margin-bottom:16px">
               <div class="feed-filters-wrap">
                 <div class="feed-entity-pills" id="feed-entity-pills">
                   <button type="button" class="pool-pill ${!selectedEntityFilter ? "active" : ""}" data-feed-entity="">Toutes (${follows.length})</button>
                   ${follows
                     .map(
                       (f) => `<button type="button" class="pool-pill ${selectedEntityFilter === `${f.entity_type}:${f.entity_id}` ? "active" : ""}" data-feed-entity="${esc(f.entity_type)}:${esc(f.entity_id)}">
                         ${f.is_pinned ? "★ " : ""}${esc(f.name)}
                       </button>`
                     )
                     .join("")}
                 </div>
                 <div class="feed-controls-row">
                   <select id="feed-kind-select" aria-label="Type d'actualité">
                     <option value="all" ${selectedKind === "all" ? "selected" : ""}>Tout le fil (${feedData.summary?.total ?? 0})</option>
                     <option value="highlight" ${selectedKind === "highlight" ? "selected" : ""}>Faits remarquables (${feedData.summary?.highlights ?? 0})</option>
                     <option value="result" ${selectedKind === "result" ? "selected" : ""}>Derniers résultats (${feedData.summary?.results ?? 0})</option>
                     <option value="upcoming" ${selectedKind === "upcoming" ? "selected" : ""}>À venir (${feedData.summary?.upcoming ?? 0})</option>
                   </select>
                   <select id="feed-window-select" aria-label="Fenêtre temporelle">
                     ${[7, 14, 30, 60]
                       .map((d) => `<option value="${d}" ${selectedWindow === d ? "selected" : ""}>Fenêtre : ${d} jours</option>`)
                       .join("")}
                   </select>
                 </div>
               </div>
             </div>
             <div id="personalized-feed-mount">
               ${
                 (feedData.items || []).length
                   ? `<div class="feed-grid">${feedData.items.map(feedCardHtml).join("")}</div>`
                   : `<div class="card empty-state" style="padding:26px">
                        <p>Aucune actualité détectée sur cette sélection. Essayez d'élargir la fenêtre à 30 ou 60 jours.</p>
                      </div>`
               }
             </div>`
      }
    </div>

    <div class="tab-panel" data-tab-panel="agenda">
      <div class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Prochains matchs de vos entités suivies</h2>
            <p class="card-subtitle">Rencontres programmées à venir (${(feedData.upcoming || []).length})</p>
          </div>
          <a href="/api/me/calendar.ics" class="btn btn-sm btn-primary" download="spyke-suivis.ics">Exporter au format .ics ↓</a>
        </div>
        ${
          (feedData.upcoming || []).length
            ? `<div class="feed-grid">${feedData.upcoming.map(feedCardHtml).join("")}</div>`
            : `<p class="empty-state" style="padding:22px">Aucun match programmé trouvé pour vos entités suivies.</p>`
        }
      </div>
    </div>

    <div class="tab-panel" data-tab-panel="follows">
      <div class="stack">
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Ajouter une entité à suivre</h2>
              <p class="card-subtitle">Recherchez un joueur, club, équipe, coach, arbitre, poule, compétition, salle ou ligue</p>
            </div>
          </div>
          <div class="follow-add-search-wrap">
            <input type="search" id="follow-quick-search-input" placeholder="Tapez un nom de club, joueur, équipe, poule (min. 2 caractères)..." autocomplete="off" />
            <div id="follow-quick-search-results" class="follow-quick-results"></div>
          </div>
        </div>

        ${
          suggestions.length
            ? `<div class="card">
                 <div class="card-header">
                   <div>
                     <h2 class="card-title">Suggestions basées sur vos suivis</h2>
                     <p class="card-subtitle">Clubs, équipes, poules ou ligues liés à vos favoris actuels</p>
                   </div>
                 </div>
                 <div class="grid-2">
                   ${suggestions
                     .map(
                       (s) => `<div class="suggestion-row">
                         <div style="display:flex;align-items:center;gap:9px;min-width:0">
                           ${s.logo_url || s.colors?.length ? clubAvatarHtml(s.name, s.logo_url, s.colors, "sm") : ""}
                           <div style="min-width:0">
                             <div style="display:flex;align-items:center;gap:6px">
                               <span class="badge">${esc(s.entity_type_label)}</span>
                               <span style="font-size:11px;color:var(--ink-muted)">${esc(s.reason)}</span>
                             </div>
                             <a href="${esc(s.route)}" data-link style="font-weight:700;color:var(--navy);display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(s.name)}</a>
                           </div>
                         </div>
                         <button type="button" class="btn btn-sm btn-primary" data-quick-add="${esc(s.entity_type)}:${esc(s.entity_id)}" data-quick-label="${esc(s.name)}">+ Suivre</button>
                       </div>`
                     )
                     .join("")}
                 </div>
               </div>`
            : ""
        }

        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Mes entités suivies (${follows.length})</h2>
              <p class="card-subtitle">Les entités épinglées (★) remontent en priorité dans votre fil et sur l'accueil</p>
            </div>
          </div>
          ${
            follows.length
              ? `<div class="grid-2" id="followed-entities-grid">${follows.map(renderFollowCardHtml).join("")}</div>`
              : `<p class="empty-state" style="padding:20px">Vous ne suivez encore aucune entité.</p>`
          }
        </div>
      </div>
    </div>

    <div class="tab-panel" data-tab-panel="account">
      <div class="grid-2" style="align-items:start">
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Profil &amp; Préférences du fil</h2>
              <p class="card-subtitle">Adresse e-mail : <strong>${esc(user.email)}</strong></p>
            </div>
          </div>
          <form id="account-profile-form" class="auth-form">
            <div class="auth-field">
              <label for="acc-display-name">Nom affiché</label>
              <input type="text" id="acc-display-name" name="display_name" value="${esc(user.display_name)}" required maxlength="120" />
            </div>
            <div class="auth-field">
              <label for="acc-window-days">Fenêtre par défaut des actualités</label>
              <select id="acc-window-days" name="news_window_days">
                ${[7, 14, 30, 60]
                  .map(
                    (d) =>
                      `<option value="${d}" ${Number(user.preferences?.news_window_days || 14) === d ? "selected" : ""}>${d} derniers jours</option>`
                  )
                  .join("")}
              </select>
            </div>
            <label class="follow-toggle-label">
              <input type="checkbox" name="include_results" ${user.preferences?.include_results !== false ? "checked" : ""} />
              <span>Afficher les derniers résultats de mes entités</span>
            </label>
            <label class="follow-toggle-label">
              <input type="checkbox" name="include_upcoming" ${user.preferences?.include_upcoming !== false ? "checked" : ""} />
              <span>Afficher les prochains matchs programmés</span>
            </label>
            <button type="submit" class="btn btn-primary">Enregistrer les préférences</button>
          </form>
        </div>

        <div class="stack">
          <div class="card">
            <div class="card-header">
              <div>
                <h2 class="card-title">Sécurité &amp; Connexions</h2>
                <p class="card-subtitle">
                  Méthodes actives :
                  ${user.has_password ? `<span class="badge badge-mint">Mot de passe</span>` : `<span class="badge">Aucun mot de passe</span>`}
                  ${(user.oauth_providers || []).map((p) => `<span class="badge badge-blue">${esc(p.toUpperCase())}</span>`).join(" ")}
                </p>
              </div>
            </div>
            <form id="account-password-form" class="auth-form">
              ${
                user.has_password
                  ? `<div class="auth-field">
                       <label for="acc-cur-pw">Mot de passe actuel</label>
                       <input type="password" id="acc-cur-pw" name="current_password" required autocomplete="current-password" />
                     </div>`
                  : ""
              }
              <div class="auth-field">
                <label for="acc-new-pw">${user.has_password ? "Nouveau mot de passe" : "Définir un mot de passe"} (8 car. min.)</label>
                <input type="password" id="acc-new-pw" name="new_password" required minlength="8" autocomplete="new-password" />
              </div>
              <button type="submit" class="btn btn-sm btn-primary">${user.has_password ? "Mettre à jour le mot de passe" : "Définir un mot de passe"}</button>
            </form>
          </div>

          <div class="card">
            <div class="card-header"><h2 class="card-title">Session &amp; Compte</h2></div>
            <div style="display:flex;gap:10px;flex-wrap:wrap">
              <button type="button" class="btn btn-sm" id="acc-logout-btn">Se déconnecter</button>
              <button type="button" class="btn btn-sm" style="border-color:var(--red);color:var(--red)" id="acc-delete-btn">Supprimer mon compte</button>
            </div>
          </div>
        </div>
      </div>
    </div>
  `;

  const activateTab = bindEntityTabs(root, activeTab);
  document.getElementById("empty-goto-follows")?.addEventListener("click", () => activateTab("follows"));

  // Feed filters
  const reloadFeed = async () => {
    const mount = document.getElementById("personalized-feed-mount");
    if (!mount) return;
    mount.innerHTML = volleyLoaderHtml("Actualisation de votre fil…");
    const params = { window_days: selectedWindow, kind: selectedKind, limit: 50 };
    if (selectedEntityFilter.includes(":")) {
      const [et, eid] = selectedEntityFilter.split(":");
      params.entity_type = et;
      params.entity_id = eid;
    }
    const fresh = await apiGet("/api/me/feed", params);
    mount.innerHTML = (fresh.items || []).length
      ? `<div class="feed-grid">${fresh.items.map(feedCardHtml).join("")}</div>`
      : `<div class="card empty-state" style="padding:26px"><p>Aucune actualité détectée sur cette sélection.</p></div>`;
  };

  root.querySelectorAll("[data-feed-entity]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      selectedEntityFilter = btn.getAttribute("data-feed-entity") || "";
      root.querySelectorAll("[data-feed-entity]").forEach((b) => b.classList.toggle("active", b === btn));
      await reloadFeed();
    });
  });

  document.getElementById("feed-kind-select")?.addEventListener("change", async (ev) => {
    selectedKind = ev.target.value;
    await reloadFeed();
  });

  document.getElementById("feed-window-select")?.addEventListener("change", async (ev) => {
    selectedWindow = Number(ev.target.value);
    await reloadFeed();
  });

  // Quick search inside Follows tab
  const qsInput = document.getElementById("follow-quick-search-input");
  const qsResults = document.getElementById("follow-quick-search-results");
  let qsTimer = null;

  const renderQuickAddResults = (data) => {
    const g = data.groups || {};
    const rows = [];
    const pushItem = (type, id, title, sub) => {
      const on = isEntityFollowed(type, id);
      rows.push(`
        <div class="follow-search-row">
          <div style="min-width:0">
            <span class="badge">${esc(type)}</span>
            <strong>${esc(title)}</strong>
            ${sub ? `<span style="font-size:12px;color:var(--ink-muted)"> · ${esc(sub)}</span>` : ""}
          </div>
          <button type="button" class="btn btn-sm ${on ? "" : "btn-primary"}" data-quick-add="${esc(type)}:${esc(id)}" data-quick-label="${esc(title)}" ${on ? "disabled" : ""}>
            ${on ? "Déjà suivi ✓" : "+ Suivre"}
          </button>
        </div>
      `);
    };

    (g.players || g.persons || []).forEach((p) => {
      const rType = p.is_player ? "player" : p.is_coach ? "coach" : p.is_referee ? "referee" : "player";
      pushItem(rType, p.id, p.full_name, (p.roles || []).join(" · "));
    });
    (g.clubs || []).forEach((c) => pushItem("club", c.id, c.name, c.city || c.code_ffvb));
    (g.teams || []).forEach((t) => pushItem("team", t.id, t.name, `${t.season} · ${t.pool_code}`));
    (g.pools || []).forEach((p) => pushItem("pool", p.id, `${p.code} — ${p.name}`, p.season));
    (g.competitions || []).forEach((c) => pushItem("competition", c.id, c.name, c.season));
    (g.venues || []).forEach((v) => pushItem("venue", v.id, v.name, v.city));
    (g.entities || []).forEach((e) => pushItem("entity", e.id, e.name, e.code_ffvb));

    qsResults.innerHTML = rows.length
      ? rows.join("")
      : `<div style="padding:10px;color:var(--ink-muted);font-size:13px">Aucun résultat trouvé.</div>`;
    bindQuickAddButtons(qsResults);
  };

  qsInput?.addEventListener("input", () => {
    window.clearTimeout(qsTimer);
    const q = qsInput.value.trim();
    if (q.length < 2) {
      qsResults.innerHTML = "";
      return;
    }
    qsTimer = window.setTimeout(async () => {
      try {
        const data = await apiGet("/api/search", { q, limit: 5 });
        if (qsInput.value.trim() === q) renderQuickAddResults(data);
      } catch {
        // ignore
      }
    }, 200);
  });

  const bindQuickAddButtons = (scope) => {
    scope.querySelectorAll("[data-quick-add]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const [et, eidStr] = (btn.getAttribute("data-quick-add") || "").split(":");
        const lbl = btn.getAttribute("data-quick-label") || "";
        if (!et || !eidStr) return;
        btn.disabled = true;
        try {
          await apiPost("/api/me/follows", { entity_type: et, entity_id: Number(eidStr) });
          await refreshAuthState();
          showToast(`${lbl} ajouté à vos suivis !`, "success");
          navigate("/following?tab=follows");
        } catch (err) {
          showToast(err.message || "Impossible d'ajouter ce suivi.", "error");
          btn.disabled = false;
        }
      });
    });
  };
  bindQuickAddButtons(root);

  // Follow card actions (pin, notify toggle, note save, remove)
  root.querySelectorAll("[data-pin-follow]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const [et, eidStr] = (btn.getAttribute("data-pin-follow") || "").split(":");
      const currentlyPinned = btn.getAttribute("data-pinned") === "1";
      try {
        await apiPatch(`/api/me/follows/${encodeURIComponent(et)}/${eidStr}`, { is_pinned: !currentlyPinned });
        showToast(!currentlyPinned ? "Entité épinglée en priorité." : "Épingle retirée.", "info");
        navigate("/following?tab=follows");
      } catch (err) {
        showToast(err.message || "Erreur.", "error");
      }
    });
  });

  root.querySelectorAll("[data-remove-follow]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const [et, eidStr] = (btn.getAttribute("data-remove-follow") || "").split(":");
      try {
        await apiDelete(`/api/me/follows/${encodeURIComponent(et)}/${eidStr}`);
        await refreshAuthState();
        showToast("Entité retirée de vos suivis.", "info");
        navigate("/following?tab=follows");
      } catch (err) {
        showToast(err.message || "Erreur.", "error");
      }
    });
  });

  root.querySelectorAll("[data-toggle-notify]").forEach((cb) => {
    cb.addEventListener("change", async () => {
      const [et, eidStr] = (cb.getAttribute("data-toggle-notify") || "").split(":");
      try {
        await apiPatch(`/api/me/follows/${encodeURIComponent(et)}/${eidStr}`, { notify_news: cb.checked });
        showToast(cb.checked ? "Inclus dans le fil d'actualités." : "Masqué du fil d'actualités.", "info");
      } catch (err) {
        showToast(err.message || "Erreur.", "error");
      }
    });
  });

  root.querySelectorAll("[data-note-follow]").forEach((inp) => {
    inp.addEventListener("change", async () => {
      const [et, eidStr] = (inp.getAttribute("data-note-follow") || "").split(":");
      try {
        await apiPatch(`/api/me/follows/${encodeURIComponent(et)}/${eidStr}`, { note: inp.value });
        showToast("Note enregistrée.", "success");
      } catch (err) {
        showToast(err.message || "Erreur.", "error");
      }
    });
  });

  // Account profile & password forms
  document.getElementById("account-profile-form")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const form = ev.currentTarget;
    const fd = new FormData(form);
    try {
      await apiPatch("/api/auth/me", {
        display_name: String(fd.get("display_name") || "").trim(),
        preferences: {
          news_window_days: Number(fd.get("news_window_days") || 14),
          include_results: form.querySelector('[name="include_results"]')?.checked ?? true,
          include_upcoming: form.querySelector('[name="include_upcoming"]')?.checked ?? true,
        },
      });
      await refreshAuthState();
      showToast("Préférences enregistrées !", "success");
    } catch (err) {
      showToast(err.message || "Erreur lors de la mise à jour.", "error");
    }
  });

  document.getElementById("account-password-form")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const form = ev.currentTarget;
    const fd = new FormData(form);
    try {
      await apiPost("/api/auth/change-password", {
        current_password: fd.get("current_password") ? String(fd.get("current_password")) : null,
        new_password: String(fd.get("new_password") || ""),
      });
      await refreshAuthState();
      form.reset();
      showToast("Mot de passe enregistré !", "success");
      navigate("/following?tab=account");
    } catch (err) {
      showToast(err.message || "Impossible de modifier le mot de passe.", "error");
    }
  });

  document.getElementById("acc-logout-btn")?.addEventListener("click", logoutCurrentUser);
  document.getElementById("acc-delete-btn")?.addEventListener("click", async () => {
    if (!window.confirm("Supprimer définitivement votre compte et tous vos suivis ?")) return;
    try {
      await apiDelete("/api/auth/me");
      await refreshAuthState();
      showToast("Compte supprimé.", "info");
      navigate("/");
    } catch (err) {
      showToast(err.message || "Erreur lors de la suppression.", "error");
    }
  });

  return undefined;
}
