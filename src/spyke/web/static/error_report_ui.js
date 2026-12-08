// Contextual & discreet error reporting modal, custom categories, and hero utility bar
import { apiGet, apiPost, esc } from "/static/api.js";
import { showToast } from "/static/auth_ui.js";

const ENTITY_TYPE_LABELS = {
  club: "Club",
  team: "Équipe",
  match: "Match",
  player: "Joueur",
  coach: "Coach",
  referee: "Arbitre",
  venue: "Salle / Gymnase",
  pool: "Poule",
  competition: "Compétition",
  entity: "Ligue / Comité",
  page: "Page",
};

let _reportContext = {
  entityType: "page",
  entityId: null,
  entityLabel: "",
  season: "",
};

const _categoriesCache = new Map();

export function resetReportContext() {
  _reportContext = {
    entityType: "page",
    entityId: null,
    entityLabel: "",
    season: "",
  };
}

export function setReportContext({ entityType = "page", entityId = null, entityLabel = "", season = "" } = {}) {
  _reportContext = {
    entityType: entityType || "page",
    entityId: entityId ?? null,
    entityLabel: entityLabel || "",
    season: season || "",
  };
}

export function invalidateReportCategoriesCache() {
  _categoriesCache.clear();
}

async function fetchCategoriesForEntity(entityType) {
  const key = entityType || "__all__";
  if (_categoriesCache.has(key)) {
    return _categoriesCache.get(key);
  }
  const res = await apiGet("/api/error-reports/categories", entityType ? { entity_type: entityType } : {});
  const list = res.categories || [];
  _categoriesCache.set(key, list);
  return list;
}

export function flagIconSvg(size = 13) {
  return `<svg viewBox="0 0 16 16" width="${size}" height="${size}" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 14V2.5M3 3h8.5l-1.5 3 1.5 3H3"/></svg>`;
}

/**
 * Render the slim bottom utility strip inside an .entity-hero:
 * - Left: the specific FFVB source link(s) for this page (if any)
 * - Right: a discreet "Signaler une erreur" trigger button
 */
export function heroUtilityBarHtml(ffvbLinks = [], reportCtx = null, { ffvbTitle = "Source FFVB" } = {}) {
  const items = (ffvbLinks || []).filter((l) => l && l.url);
  const extIcon = `<svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6.5 3.5H3.5a1 1 0 00-1 1v8a1 1 0 001 1h8a1 1 0 001-1v-3M9.5 2.5h4v4M13.5 2.5L7.5 8.5"/></svg>`;

  const ffvbHtml = items.length
    ? `<div class="ffvb-verify-bar">
         <span class="ffvb-verify-label">${extIcon} ${esc(ffvbTitle)} :</span>
         ${items
           .map(
             (l) =>
               `<a href="${esc(l.url)}" target="_blank" rel="noopener noreferrer" class="ffvb-pill" title="Ouvrir la source officielle FFVB dans un nouvel onglet">${extIcon}<span>${esc(l.label)}</span></a>`
           )
           .join("")}
       </div>`
    : `<span></span>`;

  const attrs = [
    `data-open-report="1"`,
    reportCtx?.entityType ? `data-report-type="${esc(reportCtx.entityType)}"` : "",
    reportCtx?.entityId ? `data-report-id="${esc(reportCtx.entityId)}"` : "",
    reportCtx?.entityLabel ? `data-report-label="${esc(reportCtx.entityLabel)}"` : "",
    reportCtx?.season ? `data-report-season="${esc(reportCtx.season)}"` : "",
  ]
    .filter(Boolean)
    .join(" ");

  return `
    <div class="hero-utility-bar">
      ${ffvbHtml}
      <button type="button" class="hero-report-btn" ${attrs} title="Signaler une erreur sur cette fiche">
        ${flagIconSvg(12)}
        <span>Signaler une erreur</span>
      </button>
    </div>
  `;
}

export function closeErrorReportModal() {
  const root = document.getElementById("report-modal-root");
  if (root) root.innerHTML = "";
}

export async function openErrorReportModal(overrideCtx = null) {
  const modalRoot = document.getElementById("report-modal-root");
  if (!modalRoot) return;

  const ctx = {
    entityType: overrideCtx?.entityType || _reportContext.entityType || "page",
    entityId: overrideCtx?.entityId ?? _reportContext.entityId ?? null,
    entityLabel: overrideCtx?.entityLabel || _reportContext.entityLabel || "",
    season: overrideCtx?.season || _reportContext.season || "",
    pageUrl: overrideCtx?.pageUrl || window.location.pathname + window.location.search,
  };

  const typeLabel = ENTITY_TYPE_LABELS[ctx.entityType] || "Page";
  const targetDisplay = ctx.entityLabel
    ? `${typeLabel} · ${ctx.entityLabel}`
    : `${typeLabel} · ${ctx.pageUrl}`;

  modalRoot.innerHTML = `
    <div class="modal-backdrop" id="report-modal-backdrop">
      <div class="modal-card report-modal-card" role="dialog" aria-modal="true" aria-labelledby="report-modal-title">
        <div class="modal-head">
          <div>
            <span class="eyebrow" style="color:var(--clay)">Qualité des données</span>
            <h2 id="report-modal-title" style="margin:2px 0 0;font-family:var(--font-display);font-size:20px;color:var(--navy)">
              Signaler une erreur
            </h2>
          </div>
          <button type="button" class="modal-close-btn" id="report-modal-close" aria-label="Fermer">✕</button>
        </div>

        <div class="report-context-pill" title="${esc(ctx.pageUrl)}">
          ${flagIconSvg(12)}
          <span>${esc(targetDisplay)}</span>
        </div>

        <form id="report-modal-form" class="report-form">
          <div class="auth-field">
            <div class="report-label-row">
              <label for="report-category-select">Catégorie d'erreur</label>
              <button type="button" class="report-new-cat-toggle" id="report-toggle-new-cat">
                + Nouvelle catégorie
              </button>
            </div>
            <div class="report-quick-chips" id="report-quick-chips"></div>
            <select id="report-category-select" name="category_id" class="report-select">
              <option value="">Chargement des catégories…</option>
            </select>
          </div>

          <div class="auth-field hidden" id="report-new-cat-wrap">
            <label for="report-new-cat-input">Nom de la nouvelle catégorie</label>
            <div style="display:flex;gap:8px;align-items:center">
              <input
                type="text"
                id="report-new-cat-input"
                name="new_category_label"
                maxlength="120"
                placeholder="Ex. Horaire erroné, Mauvais gymnase..."
                style="flex:1"
              />
              <button type="button" class="btn btn-sm" id="report-cancel-new-cat">Annuler</button>
            </div>
            <span class="report-hint">Cette catégorie sera enregistrée et réutilisable pour les prochains signalements.</span>
          </div>

          <div class="auth-field">
            <label for="report-message-input">Ce qui ne va pas</label>
            <textarea
              id="report-message-input"
              name="message"
              rows="3"
              required
              minlength="3"
              maxlength="4000"
              placeholder="Décrivez brièvement l'erreur constatée…"
            ></textarea>
          </div>

          <div class="auth-field">
            <label for="report-expected-input">Valeur attendue / suggestion <span style="font-weight:500;color:var(--ink-muted)">(optionnel)</span></label>
            <input
              type="text"
              id="report-expected-input"
              name="expected_value"
              maxlength="1000"
              placeholder="Ex. Régionale 1, ou URL du bon logo…"
            />
          </div>

          <div class="auth-error hidden" id="report-modal-error"></div>

          <div class="report-modal-actions">
            <button type="button" class="btn" id="report-cancel-btn">Annuler</button>
            <button type="submit" class="btn btn-primary" id="report-submit-btn">Envoyer le signalement</button>
          </div>
        </form>
      </div>
    </div>
  `;

  modalRoot.querySelector("#report-modal-close")?.addEventListener("click", closeErrorReportModal);
  modalRoot.querySelector("#report-cancel-btn")?.addEventListener("click", closeErrorReportModal);
  modalRoot.querySelector("#report-modal-backdrop")?.addEventListener("click", (ev) => {
    if (ev.target === ev.currentTarget) closeErrorReportModal();
  });

  const selectEl = modalRoot.querySelector("#report-category-select");
  const chipsEl = modalRoot.querySelector("#report-quick-chips");
  const newCatWrap = modalRoot.querySelector("#report-new-cat-wrap");
  const newCatInput = modalRoot.querySelector("#report-new-cat-input");
  const toggleNewBtn = modalRoot.querySelector("#report-toggle-new-cat");
  const cancelNewBtn = modalRoot.querySelector("#report-cancel-new-cat");
  const form = modalRoot.querySelector("#report-modal-form");
  const errBox = modalRoot.querySelector("#report-modal-error");
  const submitBtn = modalRoot.querySelector("#report-submit-btn");

  let creatingNewCategory = false;

  const setNewCatMode = (active) => {
    creatingNewCategory = active;
    if (active) {
      newCatWrap?.classList.remove("hidden");
      if (selectEl) {
        selectEl.disabled = true;
        selectEl.value = "";
      }
      chipsEl?.querySelectorAll(".report-chip").forEach((c) => c.classList.remove("active"));
      toggleNewBtn?.classList.add("hidden");
      newCatInput?.focus();
    } else {
      newCatWrap?.classList.add("hidden");
      if (newCatInput) newCatInput.value = "";
      if (selectEl) selectEl.disabled = false;
      toggleNewBtn?.classList.remove("hidden");
    }
  };

  toggleNewBtn?.addEventListener("click", () => setNewCatMode(true));
  cancelNewBtn?.addEventListener("click", () => setNewCatMode(false));

  const syncChipStates = () => {
    const val = selectEl?.value || "";
    chipsEl?.querySelectorAll(".report-chip[data-cat-id]").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-cat-id") === val);
    });
  };

  selectEl?.addEventListener("change", () => {
    if (creatingNewCategory && selectEl.value) setNewCatMode(false);
    syncChipStates();
  });

  try {
    const cats = await fetchCategoriesForEntity(ctx.entityType);
    const recommended = cats.filter((c) => c.recommended);
    const custom = cats.filter((c) => !c.is_predefined);
    const others = cats.filter((c) => !c.recommended && c.is_predefined);

    const buildGroup = (label, list) =>
      list.length
        ? `<optgroup label="${esc(label)}">${list
            .map((c) => `<option value="${c.id}">${esc(c.label)}</option>`)
            .join("")}</optgroup>`
        : "";

    if (selectEl) {
      selectEl.innerHTML = [
        `<option value="">— Choisir une catégorie —</option>`,
        buildGroup("Suggérées pour cette page", recommended),
        buildGroup("Catégories générales", others),
        buildGroup("Catégories personnalisées", custom),
      ].join("");

      if (recommended.length) {
        selectEl.value = String(recommended[0].id);
      }
    }

    const chipPool = (recommended.length ? recommended : cats.filter((c) => c.slug !== "OTHER")).slice(0, 4);
    if (chipsEl) {
      chipsEl.innerHTML = chipPool
        .map(
          (c) =>
            `<button type="button" class="report-chip ${selectEl?.value === String(c.id) ? "active" : ""}" data-cat-id="${c.id}" title="${esc(c.description || c.label)}">${esc(c.label)}</button>`
        )
        .join("");

      chipsEl.querySelectorAll(".report-chip[data-cat-id]").forEach((btn) => {
        btn.addEventListener("click", () => {
          if (creatingNewCategory) setNewCatMode(false);
          if (selectEl) selectEl.value = btn.getAttribute("data-cat-id") || "";
          syncChipStates();
        });
      });
    }
  } catch (err) {
    if (errBox) {
      errBox.textContent = err.message || "Impossible de charger les catégories.";
      errBox.classList.remove("hidden");
    }
  }

  form?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    errBox?.classList.add("hidden");

    const message = String(modalRoot.querySelector("#report-message-input")?.value || "").trim();
    const expected = String(modalRoot.querySelector("#report-expected-input")?.value || "").trim();
    const newCatLabel = creatingNewCategory ? String(newCatInput?.value || "").trim() : "";
    const catId = !creatingNewCategory && selectEl?.value ? Number(selectEl.value) : null;

    if (!creatingNewCategory && !catId) {
      if (errBox) {
        errBox.textContent = "Veuillez choisir une catégorie ou en créer une nouvelle.";
        errBox.classList.remove("hidden");
      }
      return;
    }
    if (creatingNewCategory && newCatLabel.length < 2) {
      if (errBox) {
        errBox.textContent = "Veuillez saisir le nom de la nouvelle catégorie (2 caractères min.).";
        errBox.classList.remove("hidden");
      }
      newCatInput?.focus();
      return;
    }
    if (message.length < 3) {
      if (errBox) {
        errBox.textContent = "Veuillez décrire l'erreur (3 caractères min.).";
        errBox.classList.remove("hidden");
      }
      return;
    }

    if (submitBtn) submitBtn.disabled = true;
    try {
      const payload = {
        category_id: catId,
        new_category_label: newCatLabel || null,
        entity_type: ctx.entityType || "page",
        entity_id: ctx.entityId ? Number(ctx.entityId) : null,
        entity_label: ctx.entityLabel || null,
        page_url: ctx.pageUrl || window.location.pathname,
        season_code: ctx.season || null,
        message,
        expected_value: expected || null,
      };
      const res = await apiPost("/api/error-reports", payload);
      if (res.created_category) {
        invalidateReportCategoriesCache();
      }
      closeErrorReportModal();
      showToast(
        res.created_category
          ? `Signalement envoyé (catégorie « ${res.category?.label} » créée).`
          : "Signalement envoyé — merci !",
        "success"
      );
      window.dispatchEvent(new CustomEvent("spyke:error-reported", { detail: res }));
    } catch (err) {
      if (errBox) {
        errBox.textContent = err.message || "Échec de l'envoi du signalement.";
        errBox.classList.remove("hidden");
      }
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  });

  modalRoot.querySelector("#report-message-input")?.focus();
}

export function initErrorReportUI() {
  document.getElementById("topbar-report-btn")?.addEventListener("click", () => {
    openErrorReportModal();
  });

  document.addEventListener("click", (ev) => {
    const trigger = ev.target.closest("[data-open-report]");
    if (!trigger) return;
    ev.preventDefault();
    const override = {
      entityType: trigger.getAttribute("data-report-type") || undefined,
      entityId: trigger.getAttribute("data-report-id") ? Number(trigger.getAttribute("data-report-id")) : undefined,
      entityLabel: trigger.getAttribute("data-report-label") || undefined,
      season: trigger.getAttribute("data-report-season") || undefined,
    };
    openErrorReportModal(override);
  });

  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") closeErrorReportModal();
  });
}
