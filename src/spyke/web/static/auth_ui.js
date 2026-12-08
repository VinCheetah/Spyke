// Account authentication state, OAuth/Email Auth Modal, Topbar Menu, and Follow Button Controller
import { apiDelete, apiGet, apiPost, esc, navigate } from "/static/api.js";

let _authState = {
  loaded: false,
  authenticated: false,
  user: null,
  followed_map: {},
  providers: [],
};
let _pendingFollowAction = null;
let _authLoadPromise = null;

export function showToast(message, variant = "info") {
  const host = document.getElementById("toast-container");
  if (!host) return;
  const el = document.createElement("div");
  el.className = `toast-item toast-${variant}`;
  el.textContent = message;
  host.appendChild(el);
  window.setTimeout(() => {
    el.classList.add("toast-leaving");
    window.setTimeout(() => el.remove(), 220);
  }, 3200);
}

export async function refreshAuthState() {
  try {
    const data = await apiGet("/api/auth/me");
    _authState = {
      loaded: true,
      authenticated: Boolean(data.authenticated),
      user: data.user || null,
      followed_map: data.followed_map || {},
      providers: data.providers || [],
    };
  } catch {
    _authState = {
      loaded: true,
      authenticated: false,
      user: null,
      followed_map: {},
      providers: _authState.providers || [],
    };
  }
  renderTopbarAuth();
  updateSidebarFollowBadge();
  window.dispatchEvent(new CustomEvent("spyke:auth-changed", { detail: _authState }));
  return _authState;
}

export async function ensureAuthLoaded() {
  if (_authState.loaded) return _authState;
  if (!_authLoadPromise) {
    _authLoadPromise = refreshAuthState().finally(() => {
      _authLoadPromise = null;
    });
  }
  return _authLoadPromise;
}

export function getAuthState() {
  return _authState;
}

export function isEntityFollowed(entityType, entityId) {
  const list = _authState.followed_map?.[entityType];
  return Array.isArray(list) && list.includes(Number(entityId));
}

function getTotalFollowsCount() {
  const fm = _authState.followed_map || {};
  return Object.values(fm).reduce((acc, arr) => acc + (Array.isArray(arr) ? arr.length : 0), 0);
}

function updateSidebarFollowBadge() {
  const badge = document.getElementById("sidebar-following-badge");
  if (!badge) return;
  const count = getTotalFollowsCount();
  if (_authState.authenticated && count > 0) {
    badge.textContent = String(count);
    badge.classList.remove("hidden");
  } else {
    badge.classList.add("hidden");
  }
}

function userInitials(user) {
  const src = (user?.display_name || user?.email || "SP").trim();
  const words = src.split(/[\s.@_-]+/).filter(Boolean);
  if (words.length >= 2) return `${words[0][0]}${words[1][0]}`.toUpperCase();
  return src.slice(0, 2).toUpperCase();
}

export function renderTopbarAuth() {
  const slot = document.getElementById("topbar-auth-slot");
  if (!slot) return;

  if (!_authState.authenticated || !_authState.user) {
    slot.innerHTML = `
      <div class="topbar-auth-actions">
        <button type="button" class="btn btn-sm btn-ghost-dark" id="topbar-login-btn">Connexion</button>
        <button type="button" class="btn btn-sm btn-primary" id="topbar-register-btn">Créer un compte</button>
      </div>
    `;
    document.getElementById("topbar-login-btn")?.addEventListener("click", () => {
      openAuthModal({ mode: "login" });
    });
    document.getElementById("topbar-register-btn")?.addEventListener("click", () => {
      openAuthModal({ mode: "register" });
    });
    return;
  }

  const u = _authState.user;
  const fCount = getTotalFollowsCount();
  const avatarHtml = u.avatar_url
    ? `<img src="${esc(u.avatar_url)}" alt="" class="user-avatar-img" />`
    : `<span class="user-avatar-initials">${esc(userInitials(u))}</span>`;

  slot.innerHTML = `
    <div class="user-menu-wrap" id="user-menu-wrap">
      <button type="button" class="user-pill-btn" id="user-pill-btn" aria-expanded="false">
        ${avatarHtml}
        <span class="user-pill-name">${esc(u.display_name)}</span>
        <span class="user-pill-count" title="Entités suivies">${fCount}</span>
        <svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 6l4 4 4-4"/></svg>
      </button>
      <div class="user-dropdown hidden" id="user-dropdown">
        <div class="user-dropdown-head">
          <strong>${esc(u.display_name)}</strong>
          <small>${esc(u.email)}</small>
        </div>
        <a href="/following" class="user-dropdown-item" data-link>
          <span>Mon Fil &amp; Suivis</span>
          <span class="badge badge-clay">${fCount}</span>
        </a>
        <a href="/following?tab=follows" class="user-dropdown-item" data-link>Gérer mes entités suivies</a>
        <a href="/following?tab=account" class="user-dropdown-item" data-link>Paramètres du compte</a>
        <button type="button" class="user-dropdown-item user-dropdown-logout" id="topbar-logout-btn">Se déconnecter</button>
      </div>
    </div>
  `;

  const wrap = document.getElementById("user-menu-wrap");
  const btn = document.getElementById("user-pill-btn");
  const drop = document.getElementById("user-dropdown");

  btn?.addEventListener("click", (ev) => {
    ev.stopPropagation();
    const isHidden = drop?.classList.toggle("hidden");
    btn.setAttribute("aria-expanded", isHidden ? "false" : "true");
  });

  drop?.querySelectorAll("a[data-link]").forEach((a) => {
    a.addEventListener("click", () => drop.classList.add("hidden"));
  });

  document.getElementById("topbar-logout-btn")?.addEventListener("click", async () => {
    drop?.classList.add("hidden");
    await logoutCurrentUser();
  });

  if (wrap && !wrap.dataset.outsideBound) {
    wrap.dataset.outsideBound = "1";
  }
}

export async function logoutCurrentUser() {
  try {
    await apiPost("/api/auth/logout");
  } catch {
    // ignore
  }
  _authState = {
    loaded: true,
    authenticated: false,
    user: null,
    followed_map: {},
    providers: _authState.providers || [],
  };
  renderTopbarAuth();
  updateSidebarFollowBadge();
  syncAllFollowButtonsOnPage();
  window.dispatchEvent(new CustomEvent("spyke:auth-changed", { detail: _authState }));
  showToast("Vous êtes déconnecté.", "info");
  if (window.location.pathname === "/following" || window.location.pathname === "/account") {
    navigate("/following");
  }
}

export function followButtonHtml(entityType, entityId, { label = "" } = {}) {
  const active = isEntityFollowed(entityType, entityId);
  return `
    <button
      type="button"
      class="btn-follow ${active ? "is-following" : ""}"
      data-follow-type="${esc(entityType)}"
      data-follow-id="${esc(entityId)}"
      data-follow-label="${esc(label)}"
      aria-pressed="${active ? "true" : "false"}"
      title="${active ? "Retirer des suivis" : "Suivre pour recevoir ses actualités"}"
    >
      <span class="follow-icon">${active ? "★" : "☆"}</span>
      <span class="follow-text">${active ? "Suivi" : "Suivre"}</span>
    </button>
  `;
}

export function syncAllFollowButtonsOnPage(scope = document) {
  scope.querySelectorAll(".btn-follow[data-follow-type][data-follow-id]").forEach((btn) => {
    const et = btn.getAttribute("data-follow-type");
    const eid = Number(btn.getAttribute("data-follow-id"));
    const on = Boolean(et && eid && isEntityFollowed(et, eid));
    btn.classList.toggle("is-following", on);
    btn.setAttribute("aria-pressed", on ? "true" : "false");
    const iconEl = btn.querySelector(".follow-icon");
    const textEl = btn.querySelector(".follow-text");
    if (iconEl) iconEl.textContent = on ? "★" : "☆";
    if (textEl) textEl.textContent = on ? "Suivi" : "Suivre";
  });
}

async function toggleFollowAction(entityType, entityId, label = "") {
  const currentlyFollowed = isEntityFollowed(entityType, entityId);
  if (currentlyFollowed) {
    const res = await apiDelete(`/api/me/follows/${encodeURIComponent(entityType)}/${entityId}`);
    _authState.followed_map = res.followed_map || {};
    showToast(`${label || "Entité"} retiré(e) de vos suivis.`, "info");
  } else {
    const res = await apiPost("/api/me/follows", {
      entity_type: entityType,
      entity_id: Number(entityId),
    });
    _authState.followed_map = res.followed_map || {};
    showToast(`${label || "Entité"} ajouté(e) à vos suivis !`, "success");
  }
  updateSidebarFollowBadge();
  renderTopbarAuth();
  syncAllFollowButtonsOnPage();
  window.dispatchEvent(new CustomEvent("spyke:follows-changed", { detail: _authState.followed_map }));
}

export function bindFollowButtons(root = document) {
  root.querySelectorAll(".btn-follow[data-follow-type][data-follow-id]").forEach((btn) => {
    if (btn.dataset.followBound === "1") return;
    btn.dataset.followBound = "1";
    btn.addEventListener("click", async (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      const entityType = btn.getAttribute("data-follow-type");
      const entityId = Number(btn.getAttribute("data-follow-id"));
      const label = btn.getAttribute("data-follow-label") || "";
      if (!entityType || !entityId) return;

      await ensureAuthLoaded();
      if (!_authState.authenticated) {
        _pendingFollowAction = { entityType, entityId, label };
        openAuthModal({
          mode: "register",
          subtitle: `Connectez-vous ou créez un compte pour suivre ${label || "cette entité"} et accéder à son fil d'actualités.`,
        });
        return;
      }

      btn.disabled = true;
      try {
        await toggleFollowAction(entityType, entityId, label);
      } catch (err) {
        showToast(err.message || "Erreur lors de la mise à jour du suivi.", "error");
      } finally {
        btn.disabled = false;
      }
    });
  });
}

function providerIconSvg(provider) {
  if (provider === "google") {
    return `
      <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true">
        <path fill="#EA4335" d="M12 10.2v3.9h5.4c-.2 1.3-1.5 3.9-5.4 3.9-3.3 0-6-2.7-6-6s2.7-6 6-6c1.9 0 3.1.8 3.8 1.5l2.6-2.5C16.8 3.5 14.6 2.6 12 2.6 6.8 2.6 2.6 6.8 2.6 12s4.2 9.4 9.4 9.4c5.4 0 9-3.8 9-9.1 0-.6-.1-1.1-.2-1.6H12z"/>
        <path fill="#34A853" d="M3.7 7.4l3.2 2.3C7.8 7.5 9.7 6 12 6c1.9 0 3.1.8 3.8 1.5l2.6-2.5C16.8 3.5 14.6 2.6 12 2.6 8.3 2.6 5.1 4.7 3.7 7.4z"/>
        <path fill="#FBBC05" d="M12 21.4c2.5 0 4.7-.8 6.2-2.3l-2.9-2.4c-.8.6-1.9 1-3.3 1-2.5 0-4.6-1.7-5.4-4l-3.2 2.5c1.5 3 4.6 5.2 8.6 5.2z"/>
        <path fill="#4285F4" d="M21 12.3c0-.6-.1-1.2-.2-1.7H12v3.8h5c-.2 1.1-.9 2.1-1.9 2.7l2.9 2.4c1.7-1.6 3-4 3-7.2z"/>
      </svg>
    `;
  }
  return `
    <svg viewBox="0 0 24 24" width="17" height="17" aria-hidden="true">
      <rect x="2" y="2" width="9" height="9" fill="#F25022"/>
      <rect x="13" y="2" width="9" height="9" fill="#7FBA00"/>
      <rect x="2" y="13" width="9" height="9" fill="#00A4EF"/>
      <rect x="13" y="13" width="9" height="9" fill="#FFB900"/>
    </svg>
  `;
}

export function renderOAuthButtonsHtml(providers, nextPath = "/following") {
  const list = providers?.length
    ? providers
    : [
        { provider: "google", label: "Google (Gmail)", enabled: false, env_vars: ["SPYKE_GOOGLE_CLIENT_ID", "SPYKE_GOOGLE_CLIENT_SECRET"] },
        { provider: "microsoft", label: "Microsoft (Outlook / Live)", enabled: false, env_vars: ["SPYKE_MICROSOFT_CLIENT_ID", "SPYKE_MICROSOFT_CLIENT_SECRET"] },
      ];

  return `
    <div class="oauth-stack">
      ${list
        .map((p) =>
          p.enabled
            ? `<a href="/api/auth/oauth/${esc(p.provider)}/login?next=${encodeURIComponent(nextPath)}" class="btn-oauth">
                 ${providerIconSvg(p.provider)}
                 <span>Continuer avec ${esc(p.label)}</span>
               </a>`
            : `<button type="button" class="btn-oauth btn-oauth-setup" data-oauth-setup="${esc(p.provider)}" data-oauth-label="${esc(p.label)}" data-oauth-callback="${esc(p.callback_url || `${window.location.origin}/api/auth/oauth/${p.provider}/callback`)}" data-oauth-envs="${esc((p.env_vars || []).join(", "))}">
                 ${providerIconSvg(p.provider)}
                 <span>Continuer avec ${esc(p.label)}</span>
                 <span class="badge" style="margin-left:auto;font-size:10px">Config requise</span>
               </button>`
        )
        .join("")}
      <div class="oauth-setup-hint hidden" id="oauth-setup-hint"></div>
    </div>
  `;
}

export function bindOAuthSetupHints(container) {
  const hint = container.querySelector("#oauth-setup-hint");
  if (!hint) return;
  container.querySelectorAll("[data-oauth-setup]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const lbl = btn.getAttribute("data-oauth-label");
      const cb = btn.getAttribute("data-oauth-callback");
      const envs = btn.getAttribute("data-oauth-envs");
      hint.innerHTML = `
        <strong>Activer ${esc(lbl)} :</strong> définissez <code>${esc(envs)}</code> dans votre environnement et autorisez l'URL de redirection <code>${esc(cb)}</code>.
        En attendant, créez votre compte directement par e-mail ci-dessous !
      `;
      hint.classList.remove("hidden");
    });
  });
}

export function openAuthModal({ mode = "login", subtitle = null, onSuccess = null } = {}) {
  const modalRoot = document.getElementById("auth-modal-root");
  if (!modalRoot) return;

  let activeMode = mode === "register" ? "register" : "login";

  const draw = () => {
    const isReg = activeMode === "register";
    modalRoot.innerHTML = `
      <div class="modal-backdrop" id="auth-modal-backdrop">
        <div class="modal-card" role="dialog" aria-modal="true" aria-labelledby="auth-modal-title">
          <div class="modal-head">
            <div>
              <span class="eyebrow" style="color:var(--clay)">Espace Personnel Spyke</span>
              <h2 id="auth-modal-title" style="margin:2px 0 0;font-family:var(--font-display);font-size:21px;color:var(--navy)">
                ${isReg ? "Créer un compte" : "Se connecter"}
              </h2>
            </div>
            <button type="button" class="modal-close-btn" id="auth-modal-close" aria-label="Fermer">✕</button>
          </div>

          ${subtitle ? `<p class="modal-subtitle">${esc(subtitle)}</p>` : `<p class="modal-subtitle">Suivez vos joueurs, clubs, équipes ou poules et retrouvez leurs résultats et actualités ciblées.</p>`}

          <div class="auth-mode-tabs">
            <button type="button" class="auth-mode-tab ${!isReg ? "active" : ""}" data-auth-mode="login">Connexion</button>
            <button type="button" class="auth-mode-tab ${isReg ? "active" : ""}" data-auth-mode="register">Créer un compte</button>
          </div>

          ${renderOAuthButtonsHtml(_authState.providers, window.location.pathname + window.location.search)}

          <div class="auth-divider"><span>ou avec votre adresse e-mail</span></div>

          <form id="auth-modal-form" class="auth-form">
            ${
              isReg
                ? `<div class="auth-field">
                     <label for="auth-name-input">Nom / Pseudo (optionnel)</label>
                     <input type="text" id="auth-name-input" name="display_name" placeholder="Ex. Vincent, Coach AS Lyon..." maxlength="120" />
                   </div>`
                : ""
            }
            <div class="auth-field">
              <label for="auth-email-input">Adresse e-mail</label>
              <input type="email" id="auth-email-input" name="email" required autocomplete="email" placeholder="vous@exemple.fr" />
            </div>
            <div class="auth-field">
              <label for="auth-password-input">Mot de passe ${isReg ? "(8 caractères min.)" : ""}</label>
              <input type="password" id="auth-password-input" name="password" required minlength="${isReg ? 8 : 1}" autocomplete="${isReg ? "new-password" : "current-password"}" placeholder="••••••••" />
            </div>
            <div class="auth-error hidden" id="auth-modal-error"></div>
            <button type="submit" class="btn btn-primary" style="width:100%;justify-content:center;padding:10px 16px" id="auth-submit-btn">
              ${isReg ? "Créer mon compte" : "Se connecter"}
            </button>
          </form>
        </div>
      </div>
    `;

    bindOAuthSetupHints(modalRoot);

    modalRoot.querySelector("#auth-modal-close")?.addEventListener("click", closeAuthModal);
    modalRoot.querySelector("#auth-modal-backdrop")?.addEventListener("click", (ev) => {
      if (ev.target === ev.currentTarget) closeAuthModal();
    });
    modalRoot.querySelectorAll("[data-auth-mode]").forEach((b) => {
      b.addEventListener("click", () => {
        activeMode = b.getAttribute("data-auth-mode") || "login";
        draw();
      });
    });

    const form = modalRoot.querySelector("#auth-modal-form");
    const errBox = modalRoot.querySelector("#auth-modal-error");
    const submitBtn = modalRoot.querySelector("#auth-submit-btn");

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
        const body = isReg ? { email, password, display_name: display_name || null } : { email, password };
        await apiPost(endpoint, body);
        await refreshAuthState();
        closeAuthModal();
        showToast(isReg ? "Compte créé et connecté !" : "Bon retour sur Spyke !", "success");

        if (_pendingFollowAction) {
          const pending = _pendingFollowAction;
          _pendingFollowAction = null;
          await toggleFollowAction(pending.entityType, pending.entityId, pending.label);
        } else {
          syncAllFollowButtonsOnPage();
        }
        if (typeof onSuccess === "function") onSuccess(_authState);
      } catch (err) {
        if (errBox) {
          errBox.textContent = err.message || "Erreur d'authentification.";
          errBox.classList.remove("hidden");
        }
      } finally {
        if (submitBtn) submitBtn.disabled = false;
      }
    });

    modalRoot.querySelector("#auth-email-input")?.focus();
  };

  draw();
}

export function closeAuthModal() {
  const modalRoot = document.getElementById("auth-modal-root");
  if (modalRoot) modalRoot.innerHTML = "";
}

export function initAuthUI() {
  document.addEventListener("click", (ev) => {
    const wrap = document.getElementById("user-menu-wrap");
    const drop = document.getElementById("user-dropdown");
    if (wrap && drop && !wrap.contains(ev.target)) {
      drop.classList.add("hidden");
    }
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") closeAuthModal();
  });
  return ensureAuthLoaded();
}
