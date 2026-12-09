/**
 * Cookidoo Mealplanner - HelloFresh-style Weekly Meal Planner Card
 * Zero-build Vanilla ES Module Web Component for Home Assistant
 * Version: 1.4.0
 */

const WEEKDAY_PILLS = [
  { key: "mon", short: "Mo", label: "Montag" },
  { key: "tue", short: "Di", label: "Dienstag" },
  { key: "wed", short: "Mi", label: "Mittwoch" },
  { key: "thu", short: "Do", label: "Donnerstag" },
  { key: "fri", short: "Fr", label: "Freitag" },
  { key: "sat", short: "Sa", label: "Samstag" },
  { key: "sun", short: "So", label: "Sonntag" },
];

const QUICK_SEARCH_CHIPS = [
  { id: "fast", label: "⏱ Unter 25 Min.", type: "max_time", value: 25 },
  { id: "vegetarisch", label: "🥗 Vegetarisch", type: "category", value: "vegetarisch" },
  { id: "pasta_reis", label: "🍝 Pasta & Reis", type: "category", value: "pasta_reis" },
  { id: "fleisch", label: "🍖 Fleisch", type: "category", value: "fleisch" },
  { id: "fisch", label: "🐟 Fisch", type: "category", value: "fisch" },
  { id: "suppen", label: "🍲 Suppen", type: "category", value: "suppen" },
  { id: "favorites", label: "❤️ Nur Favoriten", type: "favorites", value: true },
];

const COOKIDOO_CATEGORY_OPTIONS = [
  { key: "vegetarisch", label: "🥗 Vegetarisch" },
  { key: "pasta", label: "🍝 Pasta & Reis" },
  { key: "fleisch", label: "🍖 Fleisch" },
  { key: "fisch", label: "🐟 Fisch" },
  { key: "suppen", label: "🍲 Suppen" },
  { key: "herzhaft-backen", label: "🥧 Herzhaft backen" },
  { key: "vorspeisen", label: "🥗 Vorspeisen & Salate" },
  { key: "beilagen", label: "🥔 Beilagen" },
  { key: "snacks", label: "🥪 Snacks" },
  { key: "desserts", label: "🍮 Desserts" },
  { key: "kuchen", label: "🍰 Kuchen" },
  { key: "brot", label: "🍞 Brot & Brötchen" },
];

const PROFILE_WEIGHT_SLIDERS = [
  { key: "synergy_weight", label: "♻️ Zutaten-Synergie / Resteverwertung", defaultVal: 50 },
  { key: "diversity_weight", label: "🌈 Abwechslung der Gerichtstypen", defaultVal: 50 },
  { key: "loved_boost", label: "❤️ KI-Lieblinge bevorzugen", defaultVal: 60 },
  { key: "rating_weight", label: "⭐ Cookidoo-Sternebewertung gewichten", defaultVal: 50 },
  { key: "time_fit_weight", label: "⏱ Kochzeit-Budget einhalten", defaultVal: 50 },
  { key: "tag_weight", label: "🏷️ Tags, Kategorien & KI-Hinweis", defaultVal: 60 },
  { key: "out_of_stock_penalty_weight", label: "🛒 Ausverkaufte Flaschenpost-Artikel abwerten", defaultVal: 50 },
];

function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function cloneObj(obj) {
  return JSON.parse(JSON.stringify(obj));
}

function formatRating(rating, count) {
  if (rating === null || rating === undefined || Number.isNaN(Number(rating))) return "";
  const r = Number(rating).toFixed(1).replace(".", ",");
  const c = Number(count || 0);
  return c > 0 ? `⭐ ${r} (${c})` : `⭐ ${r}`;
}

class CookidooMealplannerCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._config = {};
    this._state = null;
    this._loading = true;
    this._busy = false;
    this._activeTab = "week"; // "week" | "shop" | "trainer" | "profile"
    this._lastStatusStamp = null;

    // UI transient states
    this._toast = null;
    this._toastTimer = null;
    this._ignoredExpanded = false;
    this._addToCartChecked = false;
    this._commitProgress = null;

    // Favorite Trainer tab state
    this._trainerFilter = "loved"; // "loved" | "favorites" | "unrated" | "banned" | "search"
    this._trainerQuery = "";
    this._trainerResults = [];
    this._trainerLoading = false;
    this._trainerSearchTimer = null;
    this._trainerLastLearned = null;

    // Modals
    this._pickerModal = null; // { dayKey, dayLabel, query, category, maxActiveTime, minRating, onlyFavorites, page, totalPages, totalHits, backend, results, loading }
    this._recipeModal = null; // { recipe, portions }
    this._editItemModal = null; // { item_key, canonical_name, amount, unit, category, product, skuQuery, skuResults, skuLoading }
    this._skuSearchTimer = null;

    // Draft profile copy for Tab 3
    this._profileDraft = null;
    this._pantryDraft = null;
    this._crawlerDraft = null;
    this._profileDirty = false;

    this._setupDelegatedEvents();
  }

  static getStubConfig() {
    return { title: "Unser Wochenplan" };
  }

  setConfig(config) {
    this._config = config || {};
    this._render();
  }

  getCardSize() {
    return 8;
  }

  set hass(hass) {
    const firstSet = !this._hass;
    this._hass = hass;

    const statusEntity = hass?.states?.["sensor.cookidoo_mealplanner_status"];
    const statusStamp = statusEntity
      ? `${statusEntity.state}|${statusEntity.last_updated}|${statusEntity.attributes?.to_buy_count}|${statusEntity.attributes?.recipe_pool_size}|${statusEntity.attributes?.translated_count}|${statusEntity.attributes?.crawl_last_batch_new}|${statusEntity.attributes?.crawl_completed_passes}|${statusEntity.attributes?.cron_enabled}|${statusEntity.attributes?.fp_catalog_product_count}|${statusEntity.attributes?.fp_catalog_syncing}`
      : null;

    if (firstSet) {
      this._fetchState();
    } else if (statusStamp && statusStamp !== this._lastStatusStamp) {
      this._lastStatusStamp = statusStamp;
      if (!this._busy && !this._profileDirty) {
        this._fetchState(true);
      }
    }
  }

  async _fetchState(silent = false) {
    if (!this._hass) return;
    if (!silent) {
      this._loading = true;
      this._render();
    }
    try {
      const resp = await this._hass.callWS({
        type: "cookidoo_mealplanner/get_state",
      });
      this._applyState(resp);
    } catch (err) {
      this._showToast(`Fehler beim Laden: ${err?.message || err}`, true);
    } finally {
      this._loading = false;
      this._render();
    }
  }

  _applyState(resp) {
    this._state = resp;
    if (resp?.settings && !this._commitProgress) {
      this._addToCartChecked = Boolean(resp.settings.default_auto_add_to_cart);
    }
    if (!this._profileDirty && resp?.profile && resp?.pantry) {
      this._profileDraft = cloneObj(resp.profile);
      this._pantryDraft = cloneObj(resp.pantry);
      if (resp?.crawler?.config) {
        this._crawlerDraft = cloneObj(resp.crawler.config);
      }
    }
    if (this._trainerResults.length && resp?.profile) {
      const lovedSet = new Set(resp.profile.loved_recipe_ids || []);
      const bannedSet = new Set(resp.profile.banned_recipe_ids || []);
      this._trainerResults = this._trainerResults.map((item) => ({
        ...item,
        is_loved: lovedSet.has(item.recipe_id),
        is_banned: bannedSet.has(item.recipe_id),
      }));
    }
  }

  async _runTrainerSearch() {
    if (!this._hass) return;
    const q = (this._trainerQuery || "").trim();
    if (!q) {
      this._trainerResults = [];
      this._trainerLoading = false;
      this._renderTrainerFragments();
      return;
    }
    this._trainerFilter = "search";
    this._trainerLoading = true;
    this._renderTrainerFragments();
    try {
      const resp = await this._hass.callWS({
        type: "cookidoo_mealplanner/search_catalog",
        query: q,
        hits_per_page: 24,
      });
      const lovedSet = new Set(this._state?.profile?.loved_recipe_ids || []);
      const bannedSet = new Set(this._state?.profile?.banned_recipe_ids || []);
      this._trainerResults = (resp?.hits || resp?.results || []).map((r) => ({
        ...r,
        is_loved: lovedSet.has(r.recipe_id),
        is_banned: bannedSet.has(r.recipe_id),
      }));
    } catch (err) {
      this._showToast(`Suche fehlgeschlagen: ${err?.message || err}`, true);
    } finally {
      this._trainerLoading = false;
      this._renderTrainerFragments();
    }
  }

  _showToast(msg, isError = false) {
    this._toast = { msg, isError };
    if (this._toastTimer) clearTimeout(this._toastTimer);
    this._toastTimer = setTimeout(() => {
      this._toast = null;
      this._render();
    }, 3600);
    this._render();
  }

  async _callWsAction(wsPayload, successMsg = null, timeoutMs = 60000) {
    if (!this._hass) return null;
    this._busy = true;
    this._render();
    let timerId = null;
    try {
      const wsPromise = this._hass.callWS(wsPayload);
      const timeoutPromise = new Promise((_, reject) => {
        timerId = setTimeout(
          () => reject(new Error("Zeitüberschreitung bei Server-Antwort (bitte erneut prüfen)")),
          timeoutMs
        );
      });
      const resp = await Promise.race([wsPromise, timeoutPromise]);
      if (resp && resp.draft !== undefined) {
        this._applyState(resp);
      } else if (resp && resp.state) {
        this._applyState(resp.state);
      }
      if (successMsg) {
        this._showToast(successMsg);
      }
      return resp;
    } catch (err) {
      this._showToast(`Aktion fehlgeschlagen: ${err?.message || err}`, true);
      return null;
    } finally {
      if (timerId) clearTimeout(timerId);
      this._busy = false;
      this._render();
    }
  }

  async _openPicker(dayKey, dayLabel) {
    const rawMr = this._state?.profile?.min_rating;
    const defaultMinRating = rawMr !== undefined && rawMr !== null ? Number(rawMr) : 4.3;
    const mappedPickerMr =
      defaultMinRating >= 4.5
        ? 4.5
        : defaultMinRating >= 4.3
        ? 4.3
        : defaultMinRating >= 4.0
        ? 4.0
        : 0;
    this._pickerModal = {
      dayKey,
      dayLabel,
      query: "",
      category: "",
      maxActiveTime: null,
      minRating: mappedPickerMr,
      onlyFavorites: false,
      page: 0,
      totalPages: 1,
      totalHits: 0,
      backend: "algolia",
      results: [],
      loading: true,
    };
    this._render();
    await this._runPickerSearch();
  }

  async _runPickerSearch() {
    if (!this._hass || !this._pickerModal) return;
    const pm = this._pickerModal;
    pm.loading = true;
    this._renderPickerFragments();
    try {
      const payload = {
        type: "cookidoo_mealplanner/search_catalog",
        query: pm.query || "",
        only_favorites: Boolean(pm.onlyFavorites),
        page: Number(pm.page || 0),
        hits_per_page: 18,
      };
      if (pm.category) {
        payload.category = pm.category;
      }
      if (pm.maxActiveTime) {
        payload.max_active_time = Number(pm.maxActiveTime);
      }
      if (pm.minRating !== null && pm.minRating !== undefined && Number(pm.minRating) > 0) {
        payload.min_rating = Number(pm.minRating);
      }

      const resp = await this._hass.callWS(payload);
      if (this._pickerModal) {
        this._pickerModal.results = resp?.hits || resp?.results || [];
        this._pickerModal.totalPages = Math.max(1, Number(resp?.total_pages || 1));
        this._pickerModal.totalHits = Number(resp?.total_hits || this._pickerModal.results.length);
        this._pickerModal.page = Number(resp?.page || 0);
        this._pickerModal.backend = resp?.backend || "algolia";
      }
    } catch (err) {
      this._showToast(`Katalogsuche fehlgeschlagen: ${err?.message || err}`, true);
    } finally {
      if (this._pickerModal) {
        this._pickerModal.loading = false;
        this._renderPickerFragments();
      }
    }
  }

  _formatEur(val) {
    if (val === null || val === undefined || val === "") return "";
    const n = Number(val);
    if (!Number.isFinite(n)) return "";
    return `${n.toFixed(2).replace(".", ",")} €`;
  }

  _formatCatalogSyncTime(isoStr) {
    if (!isoStr) return "Noch nicht synchronisiert";
    try {
      const dt = new Date(isoStr);
      if (Number.isNaN(dt.getTime())) return String(isoStr);
      return dt.toLocaleString("de-DE", {
        day: "2-digit",
        month: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
      });
    } catch {
      return String(isoStr);
    }
  }

  async _runSkuSearch() {
    if (!this._hass || !this._editItemModal) return;
    const em = this._editItemModal;
    const root = this.shadowRoot;
    const inputEl = root?.getElementById("sku-search-input");
    const q = (inputEl ? inputEl.value : em.skuQuery) || "";
    em.skuQuery = q;
    em.skuLoading = true;
    this._renderSkuResultsFragment();
    try {
      const amountVal = Number(root?.getElementById("edit-item-amount")?.value ?? em.amount ?? 1);
      const unitVal = root?.getElementById("edit-item-unit")?.value ?? em.unit ?? "";
      const catVal = root?.getElementById("edit-item-category")?.value ?? em.category ?? "";
      const resp = await this._hass.callWS({
        type: "cookidoo_mealplanner/search_flaschenpost_skus",
        query: q,
        item_key: em.item_key,
        amount: Number.isFinite(amountVal) ? amountVal : 1,
        unit: unitVal,
        category: catVal || null,
        limit: 20,
      });
      if (this._editItemModal && this._editItemModal.item_key === em.item_key) {
        this._editItemModal.skuResults = Array.isArray(resp?.results) ? resp.results : [];
      }
    } catch (err) {
      this._showToast(`Flaschenpost-Suche fehlgeschlagen: ${err?.message || err}`, true);
    } finally {
      if (this._editItemModal && this._editItemModal.item_key === em.item_key) {
        this._editItemModal.skuLoading = false;
        this._renderSkuResultsFragment();
      }
    }
  }

  _renderSkuResultsHtml() {
    const em = this._editItemModal;
    if (!em) return "";
    if (em.skuLoading) {
      return `<div class="pool-meta" style="padding:10px 0;">⏳ Durchsuche Flaschenpost-Sortiment…</div>`;
    }
    const list = em.skuResults || [];
    if (!list.length) {
      return `<div class="pool-meta" style="padding:10px 0;">Keine passenden Flaschenpost-Artikel gefunden. Suchbegriff anpassen oder als „Nicht bei Flaschenpost“ markieren.</div>`;
    }
    const activeAid = em.stock_article_id !== null && em.stock_article_id !== undefined
      ? Number(em.stock_article_id)
      : null;
    return `
      <div class="sku-picker-list">
        ${list
          .map((cand, idx) => {
            const aid = Number(cand.article_id);
            const isSelected = activeAid !== null && Number.isFinite(aid) && aid === activeAid;
            const avail = cand.is_available !== false;
            const totalEur = this._formatEur(cand.line_total_eur ?? cand.price_eur);
            const unitEur = this._formatEur(cand.price_eur);
            const cats = Array.isArray(cand.categories) ? cand.categories.filter(Boolean).join(" › ") : "";
            const img = cand.image_url;
            return `
              <button class="sku-option ${isSelected ? "selected" : ""} ${avail ? "" : "unavail"}"
                      data-action="select-sku"
                      data-sku-idx="${idx}"
                      ${this._busy ? "disabled" : ""}>
                ${
                  img
                    ? `<img class="sku-thumb" src="${esc(img)}" alt="" loading="lazy" />`
                    : `<span class="sku-thumb" style="display:flex;align-items:center;justify-content:center;font-size:18px;">🛒</span>`
                }
                <div class="sku-option-main">
                  <div class="sku-option-title">
                    ${esc(cand.name || cand.stock_product_name || "Artikel")}
                    ${Number.isFinite(aid) ? `<span class="fp-chip">#${aid}</span>` : ""}
                  </div>
                  <div class="sku-option-meta">
                    ${cand.delivered_display ? `<span>${esc(cand.delivered_display)}</span>` : cand.description ? `<span>${esc(cand.description)}</span>` : ""}
                    ${cats ? `<span>· ${esc(cats)}</span>` : ""}
                  </div>
                </div>
                <div class="sku-option-right">
                  ${totalEur ? `<span class="sku-price">${esc(totalEur)}</span>` : ""}
                  ${unitEur && cand.packs > 1 ? `<span class="sku-option-meta">${esc(unitEur)}/Stk.</span>` : ""}
                  <span class="sku-avail-badge ${avail ? "ok" : "no"}">${avail ? (isSelected ? "✓ Aktiv" : "✓ Wählen") : "Ausverkauft"}</span>
                </div>
              </button>
            `;
          })
          .join("")}
      </div>
    `;
  }

  _renderSkuResultsFragment() {
    const container = this.shadowRoot?.getElementById("sku-results-container");
    if (container) {
      container.innerHTML = this._renderSkuResultsHtml();
    } else if (this._editItemModal) {
      this._render();
    }
  }

  async _commitWeek() {
    if (!this._hass || !this._state?.draft) return;
    const draft = this._state.draft;
    const checkedItems = [];
    for (const bucket of ["to_buy", "pantry_check", "ignored"]) {
      for (const item of draft[bucket] || []) {
        if (item.checked && item.flaschenpost_item) {
          checkedItems.push(item.flaschenpost_item);
        }
      }
    }

    const listName = this._state?.settings?.target_list_name || "Mealplan";
    const includeCart = Boolean(this._addToCartChecked);

    this._commitProgress = {
      steps: [
        { label: "1/2 Cookidoo-Kalender (Meine Woche) aktualisieren…", status: "running" },
        { label: `2/2 Flaschenpost-Liste „${listName}“ speichern…`, status: "pending" },
        ...(includeCart
          ? [{ label: "3/3 Mit „Every week“ in den Flaschenpost-Warenkorb legen…", status: "pending" }]
          : []),
      ],
      done: false,
      error: null,
    };
    this._busy = true;
    this._render();

    const timer = setTimeout(() => {
      if (this._commitProgress && !this._commitProgress.done) {
        this._commitProgress.steps[0] = {
          label: "1/2 Cookidoo-Kalender aktualisiert ✓",
          status: "done",
        };
        this._commitProgress.steps[1].status = "running";
        this._render();
      }
    }, 900);

    try {
      const resp = await this._hass.callWS({
        type: "cookidoo_mealplanner/commit_week",
        shopping_items: checkedItems,
        add_to_cart: includeCart,
      });
      clearTimeout(timer);
      if (resp?.state) {
        this._applyState(resp.state);
      }
      const res = resp?.commit_result || {};
      this._commitProgress = {
        steps: [
          {
            label: `1/2 Cookidoo-Kalender aktualisiert (${res.pushed_calendar_count || 0} Rezepte) ✓`,
            status: "done",
          },
          {
            label: `2/2 Flaschenpost-Liste „${res.flaschenpost_list || listName}“ gespeichert (${res.flaschenpost_item_count || checkedItems.length} Artikel) ✓`,
            status: "done",
          },
          ...(res.added_to_cart
            ? [{ label: "3/3 Direkt in den Flaschenpost-Warenkorb gelegt ✓", status: "done" }]
            : []),
        ],
        done: true,
        error: null,
      };
      this._showToast("Wochenplan auf Thermomix & Flaschenpost gespeichert! 🎉");
    } catch (err) {
      clearTimeout(timer);
      if (this._commitProgress) {
        this._commitProgress.error = err?.message || String(err);
      }
      this._showToast(`Fehler beim Senden: ${err?.message || err}`, true);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _saveProfile(showConfirmation = true, regenerate = false) {
    if (!this._profileDraft || !this._pantryDraft) return null;
    const prevDirty = this._profileDirty;
    this._profileDirty = false;
    const resp = await this._callWsAction(
      {
        type: "cookidoo_mealplanner/update_profile",
        taste_profile: this._profileDraft,
        pantry_config: this._pantryDraft,
        ...(this._crawlerDraft ? { crawler_config: this._crawlerDraft } : {}),
        regenerate: Boolean(regenerate),
      },
      regenerate
        ? "Profil gespeichert & neue Vorschläge erstellt 🎲"
        : showConfirmation
        ? "Geschmacksprofil gespeichert ✓"
        : null,
      regenerate ? 90000 : 60000
    );
    if (!resp) {
      this._profileDirty = prevDirty;
    }
    return resp;
  }

  async _flushDirtyProfileIfNeeded() {
    if (this._profileDirty && this._profileDraft && this._pantryDraft) {
      await this._saveProfile(false, false);
    }
  }

  _countCheckedShopping() {
    const draft = this._state?.draft;
    if (!draft) return 0;
    let count = 0;
    for (const bucket of ["to_buy", "pantry_check", "ignored"]) {
      for (const item of draft[bucket] || []) {
        if (item.checked) count += 1;
      }
    }
    return count;
  }

  _renderStyles() {
    return `
      :host {
        display: block;
        --mp-green: #067a46;
        --mp-green-hover: #056539;
        --mp-green-soft: rgba(6, 122, 70, 0.12);
        --mp-lime: #91c11e;
        --mp-amber: #d97706;
        --mp-amber-soft: rgba(217, 119, 6, 0.14);
        --mp-red: #dc2626;
        --mp-red-soft: rgba(220, 38, 38, 0.13);
        --mp-indigo: #4f46e5;
        --mp-indigo-soft: rgba(79, 70, 229, 0.12);
        --mp-radius: 16px;
        --mp-card-bg: var(--ha-card-background, var(--card-background-color, #ffffff));
        --mp-bg-subtle: var(--secondary-background-color, rgba(127, 127, 127, 0.08));
        --mp-text: var(--primary-text-color, #1f2937);
        --mp-muted: var(--secondary-text-color, #6b7280);
        --mp-border: var(--divider-color, rgba(127, 127, 127, 0.2));
      }

      * { box-sizing: border-box; }

      ha-card {
        background: var(--mp-card-bg);
        color: var(--mp-text);
        border-radius: var(--ha-card-border-radius, 18px);
        overflow: hidden;
        position: relative;
        font-family: var(--paper-font-body1_-_font-family, system-ui, -apple-system, sans-serif);
      }

      .shell {
        padding: 16px 18px 20px;
      }

      /* Top Tabs */
      .tabs-bar {
        display: grid;
        grid-template-columns: repeat(4, 1fr);
        gap: 6px;
        background: var(--mp-bg-subtle);
        padding: 5px;
        border-radius: 14px;
        margin-bottom: 16px;
      }

      /* Multi-Week Switcher */
      .week-nav-bar {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
        background: var(--mp-bg-subtle);
        border: 1px solid var(--mp-border);
        border-radius: 14px;
        padding: 8px 10px;
        margin-bottom: 14px;
      }

      .week-pills {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: center;
        gap: 6px;
        flex: 1;
      }

      .week-pill {
        appearance: none;
        border: 1px solid var(--mp-border);
        background: var(--mp-card-bg);
        color: var(--mp-text);
        border-radius: 999px;
        padding: 6px 11px;
        font-size: 12px;
        font-weight: 600;
        cursor: pointer;
        display: inline-flex;
        align-items: center;
        gap: 5px;
        transition: all 0.15s ease;
      }

      .week-pill:hover:not(:disabled) {
        border-color: var(--mp-green);
      }

      .week-pill.active {
        background: var(--mp-green);
        border-color: var(--mp-green);
        color: #fff;
        box-shadow: 0 2px 6px rgba(6, 122, 70, 0.25);
      }

      .tab-btn {
        appearance: none;
        border: none;
        background: transparent;
        color: var(--mp-muted);
        font-size: 14px;
        font-weight: 600;
        padding: 10px 8px;
        border-radius: 10px;
        cursor: pointer;
        display: flex;
        align-items: center;
        justify-content: center;
        gap: 6px;
        transition: all 0.18s ease;
        min-height: 42px;
      }

      .tab-btn.active {
        background: var(--mp-card-bg);
        color: var(--mp-green);
        box-shadow: 0 2px 8px rgba(0, 0, 0, 0.08);
      }

      .tab-badge {
        background: var(--mp-green);
        color: #fff;
        font-size: 11px;
        font-weight: 700;
        padding: 2px 7px;
        border-radius: 999px;
      }

      /* Header Bar */
      .week-header {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 12px;
        margin-bottom: 14px;
      }

      .week-title-group h2 {
        margin: 0;
        font-size: 20px;
        font-weight: 700;
        letter-spacing: -0.01em;
      }

      .week-meta {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 8px;
        margin-top: 5px;
      }

      .status-pill {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        font-size: 12px;
        font-weight: 700;
        padding: 4px 10px;
        border-radius: 999px;
      }

      .status-pill.draft {
        background: var(--mp-amber-soft);
        color: var(--mp-amber);
      }

      .status-pill.committed {
        background: var(--mp-green-soft);
        color: var(--mp-green);
      }

      .status-pill.generating {
        background: rgba(59, 130, 246, 0.14);
        color: #2563eb;
      }

      .pool-meta {
        font-size: 12px;
        color: var(--mp-muted);
      }

      .header-actions {
        display: flex;
        flex-wrap: wrap;
        gap: 8px;
      }

      .btn {
        appearance: none;
        border: 1px solid var(--mp-border);
        background: var(--mp-card-bg);
        color: var(--mp-text);
        font-size: 13px;
        font-weight: 600;
        padding: 9px 14px;
        border-radius: 11px;
        cursor: pointer;
        display: inline-flex;
        align-items: center;
        justify-content: center;
        gap: 6px;
        min-height: 38px;
        transition: transform 0.12s ease, background 0.15s ease, border-color 0.15s ease;
      }

      .btn:hover:not(:disabled) {
        background: var(--mp-bg-subtle);
      }

      .btn:active:not(:disabled) {
        transform: scale(0.98);
      }

      .btn:disabled {
        opacity: 0.55;
        cursor: not-allowed;
      }

      .btn-primary {
        background: var(--mp-green);
        border-color: var(--mp-green);
        color: #ffffff;
      }

      .btn-primary:hover:not(:disabled) {
        background: var(--mp-green-hover);
      }

      .btn-sm {
        padding: 6px 10px;
        font-size: 12px;
        min-height: 34px;
        border-radius: 9px;
      }

      .btn-icon {
        padding: 6px 9px;
        min-width: 36px;
      }

      .btn-icon.loved {
        color: #e11d48;
        border-color: rgba(225, 29, 72, 0.35);
        background: rgba(225, 29, 72, 0.08);
      }

      .btn-icon.locked {
        color: var(--mp-green);
        border-color: rgba(6, 122, 70, 0.45);
        background: var(--mp-green-soft);
      }

      /* Weekday quick toggles */
      .day-strip {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
        margin-bottom: 16px;
      }

      .day-chip {
        appearance: none;
        border: 1px solid var(--mp-border);
        background: transparent;
        color: var(--mp-muted);
        border-radius: 999px;
        padding: 5px 12px;
        font-size: 12px;
        font-weight: 700;
        cursor: pointer;
        transition: all 0.15s ease;
      }

      .day-chip.active {
        background: var(--mp-green);
        border-color: var(--mp-green);
        color: #fff;
      }

      /* HelloFresh Recipe Card Grid */
      .cards-grid {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(295px, 1fr));
        gap: 16px;
      }

      .recipe-card {
        border: 1px solid var(--mp-border);
        border-radius: var(--mp-radius);
        overflow: hidden;
        background: var(--mp-card-bg);
        display: flex;
        flex-direction: column;
        transition: box-shadow 0.2s ease, transform 0.18s ease, border-color 0.2s ease;
      }

      .recipe-card.is-locked {
        border-color: rgba(6, 122, 70, 0.5);
        box-shadow: 0 0 0 1px rgba(6, 122, 70, 0.25);
      }

      .photo-wrap {
        position: relative;
        width: 100%;
        aspect-ratio: 16 / 9;
        background: linear-gradient(135deg, #1f4037, #99f2c8);
        overflow: hidden;
        cursor: pointer;
      }

      .photo-wrap img {
        width: 100%;
        height: 100%;
        object-fit: cover;
        display: block;
        transition: transform 0.35s ease;
      }

      .recipe-card:hover .photo-wrap img {
        transform: scale(1.03);
      }

      .photo-placeholder {
        width: 100%;
        height: 100%;
        display: flex;
        align-items: center;
        justify-content: center;
        font-size: 42px;
        background: linear-gradient(135deg, rgba(6, 122, 70, 0.22), rgba(145, 193, 30, 0.22));
      }

      .photo-gradient {
        position: absolute;
        inset: 0;
        background: linear-gradient(
          180deg,
          rgba(0, 0, 0, 0.45) 0%,
          rgba(0, 0, 0, 0.0) 45%,
          rgba(0, 0, 0, 0.62) 100%
        );
        pointer-events: none;
      }

      .photo-top {
        position: absolute;
        top: 10px;
        left: 10px;
        right: 10px;
        display: flex;
        justify-content: space-between;
        align-items: flex-start;
        gap: 6px;
      }

      .photo-pills-right {
        display: flex;
        flex-wrap: wrap;
        justify-content: flex-end;
        gap: 5px;
      }

      .weekday-badge {
        background: rgba(17, 24, 39, 0.8);
        backdrop-filter: blur(6px);
        color: #fff;
        font-size: 12px;
        font-weight: 700;
        padding: 5px 10px;
        border-radius: 999px;
        white-space: nowrap;
      }

      .rating-pill {
        background: rgba(254, 243, 199, 0.96);
        color: #92400e;
        font-size: 11px;
        font-weight: 800;
        padding: 4px 8px;
        border-radius: 999px;
        white-space: nowrap;
      }

      .time-pill {
        background: rgba(255, 255, 255, 0.93);
        color: #111827;
        font-size: 11px;
        font-weight: 700;
        padding: 4px 9px;
        border-radius: 999px;
        white-space: nowrap;
      }

      .photo-bottom-left {
        position: absolute;
        bottom: 10px;
        left: 10px;
        background: rgba(17, 24, 39, 0.78);
        backdrop-filter: blur(4px);
        color: #fff;
        font-size: 11px;
        font-weight: 700;
        padding: 4px 9px;
        border-radius: 999px;
      }

      .photo-bottom-left.is-fav {
        background: rgba(190, 18, 60, 0.88);
      }

      .photo-bottom-lock {
        position: absolute;
        bottom: 10px;
        right: 10px;
        background: var(--mp-green);
        color: #fff;
        font-size: 11px;
        font-weight: 700;
        padding: 4px 9px;
        border-radius: 999px;
      }

      .card-body {
        padding: 13px 14px 14px;
        display: flex;
        flex-direction: column;
        gap: 10px;
        flex: 1;
      }

      .recipe-title {
        margin: 0;
        font-size: 16px;
        font-weight: 700;
        line-height: 1.3;
        cursor: pointer;
      }

      .recipe-title:hover {
        color: var(--mp-green);
      }

      .badges-col {
        display: flex;
        flex-direction: column;
        gap: 5px;
      }

      .synergy-badge {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        font-size: 12px;
        font-weight: 600;
        color: var(--mp-green);
        background: var(--mp-green-soft);
        padding: 5px 9px;
        border-radius: 8px;
        line-height: 1.3;
      }

      .sub-pill {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        font-size: 11.5px;
        font-weight: 600;
        color: var(--mp-amber);
        background: var(--mp-amber-soft);
        padding: 4px 8px;
        border-radius: 8px;
      }

      .unavail-pill {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        font-size: 11.5px;
        font-weight: 600;
        color: var(--mp-red);
        background: var(--mp-red-soft);
        padding: 4px 8px;
        border-radius: 8px;
        line-height: 1.3;
      }

      .fp-catalog-bar {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
        background: var(--mp-bg-subtle);
        border: 1px solid var(--mp-border);
        border-radius: 14px;
        padding: 10px 14px;
        margin-bottom: 14px;
      }

      .fp-catalog-info {
        display: flex;
        flex-direction: column;
        gap: 2px;
        font-size: 12.5px;
      }

      .sku-thumb {
        width: 36px;
        height: 36px;
        border-radius: 8px;
        object-fit: cover;
        flex-shrink: 0;
        border: 1px solid var(--mp-border);
        background: var(--mp-bg-subtle);
      }

      .sku-plan-line {
        font-size: 12px;
        font-weight: 500;
        color: var(--mp-text);
      }

      .sku-active-box {
        background: var(--mp-bg-subtle);
        border: 1px solid var(--mp-border);
        border-radius: 12px;
        padding: 10px 12px;
        display: flex;
        flex-direction: column;
        gap: 8px;
      }

      .sku-picker-list {
        max-height: 280px;
        overflow-y: auto;
        display: flex;
        flex-direction: column;
        gap: 6px;
        margin-top: 4px;
      }

      .sku-option {
        appearance: none;
        width: 100%;
        text-align: left;
        border: 1px solid var(--mp-border);
        background: var(--mp-bg-subtle);
        color: var(--mp-text);
        border-radius: 11px;
        padding: 8px 10px;
        display: flex;
        align-items: center;
        gap: 10px;
        cursor: pointer;
        transition: border-color 0.14s ease, background 0.14s ease;
      }

      .sku-option:hover:not(:disabled) {
        border-color: var(--mp-green);
        background: var(--mp-card-bg);
      }

      .sku-option.selected {
        border-color: var(--mp-green);
        background: var(--mp-green-soft);
      }

      .sku-option.unavail {
        opacity: 0.65;
      }

      .sku-option-main {
        flex: 1;
        min-width: 0;
        display: flex;
        flex-direction: column;
        gap: 2px;
      }

      .sku-option-title {
        font-size: 13px;
        font-weight: 600;
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 6px;
      }

      .sku-option-meta {
        font-size: 11px;
        color: var(--mp-muted);
        display: flex;
        flex-wrap: wrap;
        gap: 4px;
      }

      .sku-option-right {
        display: flex;
        flex-direction: column;
        align-items: flex-end;
        gap: 2px;
        flex-shrink: 0;
      }

      .sku-price {
        font-size: 13px;
        font-weight: 700;
        color: var(--mp-text);
      }

      .sku-avail-badge {
        font-size: 11px;
        font-weight: 700;
        padding: 2px 7px;
        border-radius: 999px;
      }

      .sku-avail-badge.ok {
        background: var(--mp-green-soft);
        color: var(--mp-green);
      }

      .sku-avail-badge.no {
        background: var(--mp-red-soft);
        color: var(--mp-red);
      }

      /* 5-Suggestions Picker inside each Day Card */
      .suggestions-wrap {
        margin-top: 2px;
        padding-top: 8px;
        border-top: 1px dashed var(--mp-border);
        display: flex;
        flex-direction: column;
        gap: 6px;
      }

      .suggestions-header {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
        font-size: 11.5px;
        font-weight: 700;
        color: var(--mp-muted);
      }

      .suggestions-list {
        display: flex;
        flex-direction: column;
        gap: 5px;
      }

      .suggestion-item {
        appearance: none;
        width: 100%;
        text-align: left;
        border: 1px solid var(--mp-border);
        background: var(--mp-bg-subtle);
        color: var(--mp-text);
        border-radius: 10px;
        padding: 5px 8px;
        display: flex;
        align-items: center;
        gap: 8px;
        cursor: pointer;
        transition: all 0.14s ease;
      }

      .suggestion-item:hover:not(:disabled) {
        border-color: var(--mp-green);
        background: var(--mp-card-bg);
      }

      .suggestion-item.active {
        border-color: var(--mp-green);
        background: var(--mp-green-soft);
      }

      .suggestion-thumb {
        width: 34px;
        height: 34px;
        border-radius: 7px;
        object-fit: cover;
        flex-shrink: 0;
        background: var(--mp-card-bg);
        display: flex;
        align-items: center;
        justify-content: center;
        font-size: 16px;
      }

      .suggestion-info {
        flex: 1;
        min-width: 0;
        display: flex;
        flex-direction: column;
        gap: 1px;
      }

      .suggestion-title {
        font-size: 12px;
        font-weight: 600;
        line-height: 1.25;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
      }

      .suggestion-meta {
        font-size: 10.5px;
        color: var(--mp-muted);
      }

      .suggestion-check {
        font-size: 12px;
        font-weight: 800;
        color: var(--mp-green);
        flex-shrink: 0;
      }

      .card-controls {
        margin-top: auto;
        padding-top: 8px;
        border-top: 1px solid var(--mp-border);
        display: flex;
        flex-direction: column;
        gap: 8px;
      }

      .controls-row {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 6px;
        flex-wrap: wrap;
      }

      .controls-left {
        display: flex;
        gap: 6px;
        flex-wrap: wrap;
      }

      .controls-right {
        display: flex;
        gap: 5px;
      }

      .stepper {
        display: inline-flex;
        align-items: center;
        border: 1px solid var(--mp-border);
        border-radius: 9px;
        overflow: hidden;
        background: var(--mp-bg-subtle);
      }

      .stepper button {
        appearance: none;
        border: none;
        background: transparent;
        color: var(--mp-text);
        font-weight: 700;
        font-size: 15px;
        width: 30px;
        height: 30px;
        cursor: pointer;
      }

      .stepper span {
        font-size: 12px;
        font-weight: 700;
        padding: 0 6px;
        white-space: nowrap;
      }

      /* Sticky Bottom Bar */
      .sticky-bar {
        position: sticky;
        bottom: 8px;
        margin-top: 18px;
        background: var(--mp-card-bg);
        border: 1px solid var(--mp-border);
        box-shadow: 0 8px 24px rgba(0, 0, 0, 0.14);
        border-radius: 16px;
        padding: 12px 16px;
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 12px;
        z-index: 5;
      }

      .sticky-summary {
        font-size: 14px;
        font-weight: 600;
      }

      .sticky-cta {
        font-size: 15px;
        padding: 11px 18px;
        border-radius: 12px;
        font-weight: 700;
      }

      /* Tab 2: Einkauf & Vorrat */
      .shop-section {
        margin-bottom: 18px;
        border: 1px solid var(--mp-border);
        border-radius: 14px;
        overflow: hidden;
      }

      .shop-section-header {
        padding: 12px 14px;
        background: var(--mp-bg-subtle);
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
        font-weight: 700;
        font-size: 14px;
      }

      .shop-list {
        display: flex;
        flex-direction: column;
      }

      .shop-row {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
        padding: 10px 14px;
        border-top: 1px solid var(--mp-border);
      }

      .shop-row-left {
        display: flex;
        align-items: center;
        gap: 12px;
        flex: 1;
        min-width: 0;
        cursor: pointer;
      }

      .shop-check {
        width: 22px;
        height: 22px;
        accent-color: var(--mp-green);
        cursor: pointer;
        flex-shrink: 0;
      }

      .shop-main {
        display: flex;
        flex-direction: column;
        gap: 3px;
        min-width: 0;
      }

      .shop-title {
        font-size: 14px;
        font-weight: 600;
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 6px;
      }

      .shop-title.unchecked {
        text-decoration: line-through;
        color: var(--mp-muted);
      }

      .shop-sub {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 6px;
        font-size: 11.5px;
        color: var(--mp-muted);
      }

      .fp-chip {
        background: var(--mp-bg-subtle);
        border: 1px solid var(--mp-border);
        padding: 2px 7px;
        border-radius: 6px;
        font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
        font-size: 11px;
      }

      .stock-dot {
        display: inline-flex;
        align-items: center;
        gap: 4px;
        font-size: 11.5px;
        font-weight: 600;
        padding: 2px 7px;
        border-radius: 999px;
      }

      .stock-dot.in_stock {
        background: var(--mp-green-soft);
        color: var(--mp-green);
      }

      .stock-dot.not_found {
        background: var(--mp-red-soft);
        color: var(--mp-red);
      }

      .stock-dot.unchecked {
        background: var(--mp-amber-soft);
        color: var(--mp-amber);
      }

      .accordion-btn {
        appearance: none;
        border: none;
        width: 100%;
        text-align: left;
        background: var(--mp-bg-subtle);
        color: var(--mp-text);
        padding: 12px 14px;
        font-size: 13.5px;
        font-weight: 600;
        cursor: pointer;
        display: flex;
        align-items: center;
        justify-content: space-between;
      }

      .commit-box {
        border: 1px solid rgba(6, 122, 70, 0.35);
        background: var(--mp-green-soft);
        border-radius: 16px;
        padding: 16px;
        display: flex;
        flex-direction: column;
        gap: 12px;
      }

      .commit-toggle {
        display: flex;
        align-items: center;
        gap: 10px;
        font-size: 13.5px;
        font-weight: 600;
        cursor: pointer;
      }

      .commit-cta {
        width: 100%;
        padding: 14px 18px;
        font-size: 16px;
        font-weight: 700;
        border-radius: 12px;
      }

      .progress-card {
        background: var(--mp-card-bg);
        border: 1px solid var(--mp-border);
        border-radius: 12px;
        padding: 12px 14px;
        display: flex;
        flex-direction: column;
        gap: 6px;
        font-size: 13.5px;
        font-weight: 600;
      }

      .progress-step.done { color: var(--mp-green); }
      .progress-step.running { color: var(--mp-amber); }
      .progress-step.pending { color: var(--mp-muted); }

      /* Tab 3: Geschmacksprofil */
      .profile-grid {
        display: flex;
        flex-direction: column;
        gap: 16px;
      }

      .profile-card {
        border: 1px solid var(--mp-border);
        border-radius: 14px;
        padding: 14px 16px;
        display: flex;
        flex-direction: column;
        gap: 12px;
      }

      .profile-card h3 {
        margin: 0;
        font-size: 15px;
        font-weight: 700;
      }

      .field-row {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
      }

      .field-label {
        font-size: 13px;
        font-weight: 600;
      }

      .chips-wrap {
        display: flex;
        flex-wrap: wrap;
        gap: 7px;
      }

      .chip {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        padding: 6px 11px;
        border-radius: 999px;
        font-size: 12.5px;
        font-weight: 600;
        background: var(--mp-bg-subtle);
        border: 1px solid var(--mp-border);
      }

      .chip.good {
        background: var(--mp-green-soft);
        border-color: rgba(6, 122, 70, 0.3);
        color: var(--mp-green);
      }

      .chip.bad {
        background: var(--mp-red-soft);
        border-color: rgba(220, 38, 38, 0.25);
        color: var(--mp-red);
      }

      .chip button {
        appearance: none;
        border: none;
        background: transparent;
        color: inherit;
        font-weight: 700;
        cursor: pointer;
        padding: 0 2px;
        font-size: 13px;
      }

      .inline-add {
        display: flex;
        gap: 8px;
        flex-wrap: wrap;
      }

      input[type="text"],
      input[type="number"],
      select,
      textarea {
        background: var(--mp-card-bg);
        color: var(--mp-text);
        border: 1px solid var(--mp-border);
        border-radius: 10px;
        padding: 8px 11px;
        font-size: 13.5px;
        font-family: inherit;
      }

      input[type="text"]:focus,
      input[type="number"]:focus,
      textarea:focus {
        outline: 2px solid var(--mp-green);
        border-color: transparent;
      }

      textarea {
        width: 100%;
        min-height: 68px;
        resize: vertical;
      }

      input[type="range"] {
        accent-color: var(--mp-green);
        width: 190px;
      }

      .sub-table {
        display: flex;
        flex-direction: column;
        gap: 8px;
      }

      .sub-row {
        display: grid;
        grid-template-columns: 1fr auto 1fr auto;
        align-items: center;
        gap: 8px;
        font-size: 13px;
        background: var(--mp-bg-subtle);
        padding: 7px 10px;
        border-radius: 10px;
      }

      .banned-list {
        display: flex;
        flex-direction: column;
        gap: 8px;
      }

      .banned-item {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
        padding: 7px 10px;
        border-radius: 10px;
        background: var(--mp-bg-subtle);
      }

      .banned-item-left {
        display: flex;
        align-items: center;
        gap: 10px;
        font-size: 13px;
        font-weight: 600;
      }

      .banned-item img {
        width: 44px;
        height: 30px;
        border-radius: 6px;
        object-fit: cover;
      }

      /* Empty state */
      .empty-state {
        text-align: center;
        padding: 36px 20px;
        border: 2px dashed var(--mp-border);
        border-radius: 16px;
        display: flex;
        flex-direction: column;
        align-items: center;
        gap: 12px;
      }

      .empty-state .big-emoji {
        font-size: 46px;
      }

      /* Modal */
      .modal-backdrop {
        position: fixed;
        inset: 0;
        background: rgba(0, 0, 0, 0.56);
        backdrop-filter: blur(3px);
        z-index: 999;
        display: flex;
        align-items: center;
        justify-content: center;
        padding: 16px;
      }

      .modal {
        background: var(--mp-card-bg);
        color: var(--mp-text);
        border-radius: 18px;
        width: 100%;
        max-width: 780px;
        max-height: 88vh;
        display: flex;
        flex-direction: column;
        overflow: hidden;
        box-shadow: 0 20px 50px rgba(0, 0, 0, 0.35);
      }

      .modal-header {
        padding: 14px 18px;
        border-bottom: 1px solid var(--mp-border);
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
      }

      .modal-header h3 {
        margin: 0;
        font-size: 17px;
        font-weight: 700;
      }

      .modal-body {
        padding: 16px 18px;
        overflow-y: auto;
        display: flex;
        flex-direction: column;
        gap: 12px;
      }

      .filter-chips {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
      }

      .filter-chip {
        appearance: none;
        border: 1px solid var(--mp-border);
        background: var(--mp-bg-subtle);
        color: var(--mp-text);
        border-radius: 999px;
        padding: 6px 12px;
        font-size: 12.5px;
        font-weight: 600;
        cursor: pointer;
        transition: all 0.15s ease;
      }

      .filter-chip.active {
        background: var(--mp-green);
        border-color: var(--mp-green);
        color: #fff;
      }

      .picker-results {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
        gap: 12px;
      }

      .picker-card {
        border: 1px solid var(--mp-border);
        border-radius: 13px;
        overflow: hidden;
        background: var(--mp-card-bg);
        display: flex;
        flex-direction: column;
        transition: border-color 0.15s ease, transform 0.12s ease;
      }

      .picker-card:hover {
        border-color: var(--mp-green);
        transform: translateY(-1px);
      }

      .picker-card-photo {
        position: relative;
        height: 120px;
        background: var(--mp-bg-subtle);
      }

      .picker-card-photo img {
        width: 100%;
        height: 100%;
        object-fit: cover;
        display: block;
      }

      .picker-card-badge {
        position: absolute;
        top: 7px;
        right: 7px;
        background: rgba(254, 243, 199, 0.96);
        color: #92400e;
        font-size: 11px;
        font-weight: 800;
        padding: 3px 7px;
        border-radius: 999px;
      }

      .picker-card-fav {
        position: absolute;
        top: 7px;
        left: 7px;
        background: rgba(190, 18, 60, 0.9);
        color: #fff;
        font-size: 10.5px;
        font-weight: 700;
        padding: 3px 7px;
        border-radius: 999px;
      }

      .picker-card-body {
        padding: 10px;
        display: flex;
        flex-direction: column;
        gap: 6px;
        flex: 1;
      }

      .picker-card-title {
        font-size: 13.5px;
        font-weight: 700;
        line-height: 1.25;
      }

      .picker-card-meta {
        font-size: 11.5px;
        color: var(--mp-muted);
      }

      .picker-card-cta {
        margin-top: auto;
        width: 100%;
      }

      .pagination-bar {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
        padding-top: 8px;
        border-top: 1px solid var(--mp-border);
        font-size: 12.5px;
        color: var(--mp-muted);
      }

      .nutrition-pills {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
      }

      .nutrition-pill {
        font-size: 11.5px;
        font-weight: 600;
        background: var(--mp-bg-subtle);
        border: 1px solid var(--mp-border);
        border-radius: 8px;
        padding: 4px 8px;
      }

      /* Toast */
      .toast {
        position: fixed;
        bottom: 20px;
        left: 50%;
        transform: translateX(-50%);
        background: #111827;
        color: #ffffff;
        padding: 10px 18px;
        border-radius: 999px;
        font-size: 13.5px;
        font-weight: 600;
        box-shadow: 0 8px 24px rgba(0, 0, 0, 0.25);
        z-index: 1200;
      }

      .toast.error {
        background: var(--mp-red);
      }

      /* Favorite Trainer Tab */
      .trainer-insight-box {
        border: 1px solid rgba(79, 70, 229, 0.3);
        background: var(--mp-indigo-soft);
        border-radius: 14px;
        padding: 12px 14px;
        margin-bottom: 14px;
        display: flex;
        flex-direction: column;
        gap: 8px;
        font-size: 13px;
      }

      .trainer-grid {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(225px, 1fr));
        gap: 12px;
        margin-top: 12px;
      }

      .trainer-actions {
        display: flex;
        gap: 6px;
        margin-top: auto;
      }

      .trainer-actions .btn {
        flex: 1;
      }

      .btn.active-love {
        background: rgba(225, 29, 72, 0.14);
        border-color: rgba(225, 29, 72, 0.5);
        color: #be123c;
      }

      .btn.active-ban {
        background: var(--mp-red-soft);
        border-color: rgba(220, 38, 38, 0.5);
        color: var(--mp-red);
      }

      .crawl-progress-track {
        width: 100%;
        height: 10px;
        border-radius: 999px;
        background: var(--mp-bg-subtle);
        border: 1px solid var(--mp-border);
        overflow: hidden;
      }

      .crawl-progress-fill {
        height: 100%;
        background: linear-gradient(90deg, var(--mp-green), var(--mp-lime));
        border-radius: 999px;
        transition: width 0.3s ease;
      }

      .crawl-stats-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
        gap: 8px;
      }

      .crawl-stat-box {
        background: var(--mp-bg-subtle);
        border: 1px solid var(--mp-border);
        border-radius: 10px;
        padding: 8px 10px;
        display: flex;
        flex-direction: column;
        gap: 2px;
      }

      .crawl-stat-val {
        font-size: 14px;
        font-weight: 700;
      }

      .crawl-stat-lbl {
        font-size: 11px;
        color: var(--mp-muted);
      }

      .toggle-check-row {
        display: flex;
        align-items: center;
        gap: 10px;
        font-size: 13px;
        font-weight: 600;
        cursor: pointer;
      }

      .toggle-check-row input[type="checkbox"] {
        width: 18px;
        height: 18px;
        accent-color: var(--mp-green);
        cursor: pointer;
      }

      @media (max-width: 600px) {
        .shell { padding: 12px; }
        .tabs-bar { grid-template-columns: repeat(2, 1fr); }
        .tab-btn { font-size: 12.5px; padding: 8px 4px; }
        .cards-grid { grid-template-columns: 1fr; }
        .sub-row { grid-template-columns: 1fr; }
      }
    `;
  }

  _renderWeekNavBar() {
    const state = this._state;
    const selectedWs = state?.selected_week_start || "";
    const weeks = state?.available_weeks || [];
    return `
      <div class="week-nav-bar">
        <button class="btn btn-sm" data-action="week-prev" ${this._busy ? "disabled" : ""} title="Eine Woche zurück">
          ◀ Woche zurück
        </button>
        <div class="week-pills">
          ${weeks
            .map((w) => {
              const icon = w.status === "committed" ? "✅" : w.status === "draft" ? "📝" : "➕";
              const isAct = w.week_start === selectedWs;
              return `
                <button class="week-pill ${isAct ? "active" : ""}"
                        data-action="select-week"
                        data-week-start="${esc(w.week_start)}"
                        ${this._busy ? "disabled" : ""}
                        title="${esc(w.week_label)}${w.planned_count ? ` (${w.planned_count} Gerichte)` : ""}">
                  <span>${icon}</span>
                  <span>${esc(w.week_label)}</span>
                </button>
              `;
            })
            .join("")}
        </div>
        <button class="btn btn-sm" data-action="week-next" ${this._busy ? "disabled" : ""} title="Eine Woche weiter (im Voraus planen)">
          Woche vor ▶
        </button>
      </div>
    `;
  }

  _renderTabWeek() {
    const state = this._state;
    const draft = state?.draft;
    const favCount = state?.pool_stats?.favorites_count ?? 0;
    const cacheCount = state?.pool_stats?.cache_count ?? state?.pool_stats?.total ?? 0;
    const status = state?.status || "empty";
    const slots = draft?.slots || [];
    const weekTitleLabel = draft?.week_label || state?.selected_week_label || "";

    const statusBadge =
      status === "generating" || status === "syncing"
        ? `<span class="status-pill generating">⏳ Durchsuche Cookidoo-Katalog…</span>`
        : status === "committed"
        ? `<span class="status-pill committed">✅ Eingeplant auf Thermomix & Flaschenpost</span>`
        : status === "empty"
        ? `<span class="status-pill">➕ Noch nicht geplant</span>`
        : `<span class="status-pill draft">📝 Entwurf</span>`;

    const activeDayKeys = new Set(slots.map((s) => s.day_key));

    const headerHtml = `
      ${this._renderWeekNavBar()}
      <div class="week-header">
        <div class="week-title-group">
          <h2>${esc(this._config.title || "Unser Wochenplan")}${weekTitleLabel ? ` · ${esc(weekTitleLabel)}` : ""}</h2>
          <div class="week-meta">
            ${statusBadge}
            <span class="pool-meta">Cookidoo-Vollkatalog · ${favCount} Favoriten · ${cacheCount} Cache</span>
          </div>
        </div>
        <div class="header-actions">
          <button class="btn" data-action="sync-recipes" ${this._busy ? "disabled" : ""} title="Gespeicherte Cookidoo-Kollektionen & Favoriten neu laden">
            🔄 Favoriten-Sync
          </button>
          <button class="btn btn-primary" data-action="generate-week" ${this._busy ? "disabled" : ""}>
            ${this._busy ? "⏳ Erstelle…" : "🎲 Neue Vorschläge"}
          </button>
        </div>
      </div>
      <div class="day-strip">
        ${WEEKDAY_PILLS.map(
          (d) => `
          <button class="day-chip ${activeDayKeys.has(d.key) ? "active" : ""}"
                  data-action="toggle-day" data-day="${d.key}" ${this._busy ? "disabled" : ""}>
            ${d.short}
          </button>
        `
        ).join("")}
      </div>
    `;

    if (!draft || slots.length === 0) {
      return `
        ${headerHtml}
        <div class="empty-state">
          <div class="big-emoji">📅</div>
          <strong>Noch kein Plan für ${esc(weekTitleLabel || "diese Woche")}</strong>
          <div class="pool-meta">
            Erstelle direkt 5 passende Rezeptvorschläge pro Tag – Gerichte aus anderen geplanten Wochen werden automatisch nicht doppelt gewählt.
          </div>
          <button class="btn btn-primary" data-action="generate-week" ${this._busy ? "disabled" : ""}>
            🎲 Vorschläge für diese Woche erstellen
          </button>
        </div>
      `;
    }

    const lovedSet = new Set(state?.profile?.loved_recipe_ids || []);
    const cardsHtml = slots
      .map((slot) => {
        const rec = slot.recipe;
        const dateObj = slot.date ? new Date(slot.date + "T12:00:00") : null;
        const dateShort = dateObj
          ? `${dateObj.getDate()}.${dateObj.getMonth() + 1}.`
          : "";
        if (!rec) {
          return `
            <div class="recipe-card">
              <div class="card-body">
                <span class="weekday-badge">${esc(slot.day_label)} ${esc(dateShort)}</span>
                <p>Kein passendes Rezept gefunden.</p>
                <button class="btn btn-sm" data-action="open-picker" data-day="${esc(slot.day_key)}" data-label="${esc(slot.day_label)}">
                  🔍 Katalog durchsuchen
                </button>
              </div>
            </div>
          `;
        }

        const isLoved = lovedSet.has(rec.recipe_id);
        const isFavorite = Boolean(rec.is_favorite || isLoved);
        const discoveryText = isFavorite ? "❤️ Euer Favorit" : "✨ Neu entdeckt";
        const ratingBadge = formatRating(rec.rating, rec.rating_count);
        const portions = slot.portions_override || rec.portions || 2;
        const subs = slot.substitutions || [];

        return `
          <div class="recipe-card ${slot.locked ? "is-locked" : ""}">
            <div class="photo-wrap" data-action="open-recipe" data-day="${esc(slot.day_key)}">
              ${
                rec.image_url
                  ? `<img src="${esc(rec.image_url)}" alt="${esc(rec.title)}" loading="lazy" />`
                  : `<div class="photo-placeholder">🥘</div>`
              }
              <div class="photo-gradient"></div>
              <div class="photo-top">
                <span class="weekday-badge">${esc(slot.day_label)}${dateShort ? ` · ${esc(dateShort)}` : ""}</span>
                <div class="photo-pills-right">
                  ${ratingBadge ? `<span class="rating-pill">${esc(ratingBadge)}</span>` : ""}
                  <span class="time-pill">⏱ ${rec.active_time_min || "?"} Min. aktiv · ${rec.total_time_min || "?"} Min. gesamt</span>
                </div>
              </div>
              <span class="photo-bottom-left ${isFavorite ? "is-fav" : ""}">${discoveryText}</span>
              ${slot.locked ? `<span class="photo-bottom-lock">📌 Behalten</span>` : ""}
            </div>
            <div class="card-body">
              <h3 class="recipe-title" data-action="open-recipe" data-day="${esc(slot.day_key)}">${esc(rec.title)}</h3>
              <div class="badges-col">
                ${
                  slot.synergy_badge
                    ? `<span class="synergy-badge">♻️ ${esc(slot.synergy_badge)}</span>`
                    : ""
                }
                ${subs
                  .map((s) => `<span class="sub-pill">🌾 ${esc(s)}</span>`)
                  .join("")}
                ${
                  (slot.unavailable_ingredients || []).length
                    ? `<span class="unavail-pill">⚠️ Nicht bei Flaschenpost: ${esc(slot.unavailable_ingredients.join(", "))}</span>`
                    : ""
                }
              </div>
              ${
                (slot.suggestions || []).length > 1
                  ? `
                <div class="suggestions-wrap">
                  <div class="suggestions-header">
                    <span>✨ ${slot.suggestions.length} Vorschläge für ${esc(slot.day_label)}:</span>
                    <button class="btn btn-sm" style="padding:2px 8px;min-height:24px;font-size:11px;"
                            data-action="reroll-suggestions" data-day="${esc(slot.day_key)}" ${this._busy ? "disabled" : ""}>
                      🎲 Andere 5
                    </button>
                  </div>
                  <div class="suggestions-list">
                    ${(slot.suggestions || [])
                      .map((sug) => {
                        const isActiveSug = sug.recipe_id === rec.recipe_id;
                        const sugImg = sug.thumbnail_url || sug.image_url;
                        return `
                          <button class="suggestion-item ${isActiveSug ? "active" : ""}"
                                  data-action="pick-suggestion"
                                  data-day="${esc(slot.day_key)}"
                                  data-recipe="${esc(sug.recipe_id)}"
                                  ${this._busy ? "disabled" : ""}>
                            ${
                              sugImg
                                ? `<img class="suggestion-thumb" src="${esc(sugImg)}" alt="" loading="lazy" />`
                                : `<span class="suggestion-thumb">🍲</span>`
                            }
                            <div class="suggestion-info">
                              <span class="suggestion-title">${esc(sug.title)}</span>
                              <span class="suggestion-meta">⏱ ${sug.active_time_min || "?"} Min.${sug.is_favorite ? " · ❤️ Favorit" : ""}${sug.rating ? ` · ★ ${Number(sug.rating).toFixed(1).replace(".", ",")}` : ""}</span>
                            </div>
                            <span class="suggestion-check">${isActiveSug ? "✓" : "→"}</span>
                          </button>
                        `;
                      })
                      .join("")}
                  </div>
                </div>
              `
                  : ""
              }
              <div class="card-controls">
                <div class="controls-row">
                  <div class="controls-left">
                    <button class="btn btn-sm" data-action="swap-slot" data-day="${esc(slot.day_key)}" ${this._busy ? "disabled" : ""}>
                      🔄 Tauschen
                    </button>
                    <button class="btn btn-sm" data-action="open-picker" data-day="${esc(slot.day_key)}" data-label="${esc(slot.day_label)}" ${this._busy ? "disabled" : ""}>
                      🔍 Katalog durchsuchen
                    </button>
                  </div>
                  <div class="stepper">
                    <button data-action="portions-dec" data-day="${esc(slot.day_key)}" data-portions="${portions}" ${this._busy || portions <= 1 ? "disabled" : ""}>−</button>
                    <span>👥 ${portions} Port.</span>
                    <button data-action="portions-inc" data-day="${esc(slot.day_key)}" data-portions="${portions}" ${this._busy || portions >= 12 ? "disabled" : ""}>+</button>
                  </div>
                </div>
                <div class="controls-row">
                  <div class="controls-left">
                    <button class="btn btn-sm btn-icon ${slot.locked ? "locked" : ""}" data-action="toggle-lock" data-day="${esc(slot.day_key)}" ${this._busy ? "disabled" : ""}>
                      📌 ${slot.locked ? "Gepinnt" : "Behalten"}
                    </button>
                  </div>
                  <div class="controls-right">
                    <button class="btn btn-sm btn-icon ${isLoved ? "loved" : ""}" data-action="rate-love" data-recipe="${esc(rec.recipe_id)}" data-loved="${isLoved}" title="Merken / Favorit" ${this._busy ? "disabled" : ""}>
                      ${isLoved ? "❤️" : "🤍"} Merken
                    </button>
                    <button class="btn btn-sm btn-icon" data-action="rate-ban" data-recipe="${esc(rec.recipe_id)}" title="Nicht mehr vorschlagen" ${this._busy ? "disabled" : ""}>
                      🚫 Nicht mehr vorschlagen
                    </button>
                  </div>
                </div>
              </div>
            </div>
          </div>
        `;
      })
      .join("");

    const plannedMeals = slots.filter((s) => s.recipe).length;
    const checkedItems = this._countCheckedShopping();

    return `
      ${headerHtml}
      <div class="cards-grid">${cardsHtml}</div>
      <div class="sticky-bar">
        <div class="sticky-summary">
          🍽️ ${plannedMeals} Gerichte · 🛒 ${checkedItems} Einkaufs-Zutaten
        </div>
        <button class="btn btn-primary sticky-cta" data-action="goto-shop">
          Weiter zur Einkaufsliste →
        </button>
      </div>
    `;
  }

  _renderStockDot(item) {
    if (!this._state?.settings?.verify_warehouse_stock) return "";
    if (item.stock_status === "in_stock") {
      const totalVal = item.stock_line_total_eur ?? item.stock_price_eur;
      const totalStr = this._formatEur(totalVal);
      const packs = Number(item.stock_packs || 1);
      const aidLabel = item.stock_article_id ? `SKU #${item.stock_article_id}` : "Lieferbar";
      const packsLabel = packs > 1 ? ` · ${packs}×` : "";
      const priceLabel = totalStr ? ` · ${totalStr}` : "";
      return `<span class="stock-dot in_stock" title="${esc(item.stock_product_name || "Verfügbar")}">🟢 ${esc(aidLabel)}${esc(packsLabel)}${esc(priceLabel)}</span>`;
    }
    if (item.stock_status === "not_found") {
      const suffix = !item.checked ? " (abgewählt)" : "";
      return `<span class="stock-dot not_found" title="Im lokalen Flaschenpost-Lager nicht verfügbar – über ✏️ prüfen oder ersetzen">🔴 Nicht bei Flaschenpost${suffix}</span>`;
    }
    return `<span class="stock-dot unchecked">🟡 Noch nicht geprüft</span>`;
  }

  _renderIngredientRow(item) {
    const planParts = [];
    if (item.stock_delivered_display) planParts.push(item.stock_delivered_display);
    if (item.stock_product_name) {
      planParts.push(
        item.stock_article_id
          ? `${item.stock_product_name} (#${item.stock_article_id})`
          : item.stock_product_name
      );
    }
    const planLine = planParts.join(" · ");
    return `
      <div class="shop-row">
        <label class="shop-row-left">
          <input class="shop-check" type="checkbox"
                 data-action="toggle-item" data-item-key="${esc(item.item_key)}"
                 ${item.checked ? "checked" : ""} />
          ${
            item.stock_image_url
              ? `<img class="sku-thumb" src="${esc(item.stock_image_url)}" alt="" loading="lazy" />`
              : ""
          }
          <div class="shop-main">
            <div class="shop-title ${item.checked ? "" : "unchecked"}">
              <span>${item.display_amount ? `${esc(item.display_amount)} ` : ""}${esc(item.canonical_name)}</span>
              ${item.substitution ? `<span class="sub-pill">🌾 ${esc(item.substitution)}</span>` : ""}
            </div>
            ${planLine ? `<div class="sku-plan-line">${esc(planLine)}</div>` : ""}
            <div class="shop-sub">
              <span class="fp-chip">${esc(item.flaschenpost_item)}</span>
              ${(item.source_days || []).length ? `<span>(${esc(item.source_days.join(", "))})</span>` : ""}
              ${this._renderStockDot(item)}
            </div>
          </div>
        </label>
        <button class="btn btn-sm btn-icon" data-action="edit-item" data-item-key="${esc(item.item_key)}" title="Flaschenpost-SKU & Zuordnung wählen">
          ✏️
        </button>
      </div>
    `;
  }

  _renderTabShop() {
    const draft = this._state?.draft;
    const listName = this._state?.settings?.target_list_name || "Mealplan";
    if (!draft || !(draft.slots || []).some((s) => s.recipe)) {
      return `
        ${this._renderWeekNavBar()}
        <div class="empty-state">
          <div class="big-emoji">🛒</div>
          <strong>Noch keine Zutaten geplant</strong>
          <button class="btn btn-primary" data-action="goto-week">Zurück zu „Unsere Woche“</button>
        </div>
      `;
    }

    const toBuy = draft.to_buy || [];
    const pantryCheck = draft.pantry_check || [];
    const ignored = draft.ignored || [];
    const checkedCount = this._countCheckedShopping();
    const fpCatalog = this._state?.flaschenpost_catalog || {};
    const fpProdCount = Number(fpCatalog.product_count || 0);
    const fpSyncedLabel = this._formatCatalogSyncTime(fpCatalog.synced_at);
    const fpSyncing = Boolean(fpCatalog.is_syncing);
    const checkedTotalEur = [...toBuy, ...pantryCheck, ...ignored].reduce((sum, it) => {
      if (!it.checked) return sum;
      const val = it.stock_line_total_eur ?? it.stock_price_eur;
      const n = Number(val);
      return Number.isFinite(n) ? sum + n : sum;
    }, 0);

    const progressHtml = this._commitProgress
      ? `
        <div class="progress-card">
          ${this._commitProgress.steps
            .map(
              (st) =>
                `<div class="progress-step ${st.status}">${esc(st.label)}</div>`
            )
            .join("")}
          ${
            this._commitProgress.error
              ? `<div style="color:var(--mp-red)">⚠️ ${esc(this._commitProgress.error)}</div>`
              : ""
          }
        </div>
      `
      : "";

    return `
      ${this._renderWeekNavBar()}
      <div class="week-header">
        <div class="week-title-group">
          <h2>Einkauf & Vorrat · ${esc(draft.week_label || "")}</h2>
          <div class="week-meta">
            <span class="pool-meta">${checkedCount} Artikel werden auf „${esc(listName)}“ gespeichert</span>
          </div>
        </div>
        <button class="btn" data-action="goto-week">← Zurück zur Woche</button>
      </div>

      <div class="fp-catalog-bar">
        <div class="fp-catalog-info">
          <strong>🏪 Flaschenpost-Katalog: ${fpProdCount} Artikel ${fpSyncing ? "· ⏳ Synchronisiert…" : ""}</strong>
          <span class="pool-meta">Stand: ${esc(fpSyncedLabel)}${checkedTotalEur > 0 ? ` · Geschätzter Einkauf: ${esc(this._formatEur(checkedTotalEur))}` : ""}</span>
        </div>
        <div class="header-actions">
          <button class="btn btn-sm" data-action="sync-fp-catalog" ${this._busy || fpSyncing ? "disabled" : ""}>
            📦 Katalog laden
          </button>
          <button class="btn btn-sm" data-action="recheck-stock" ${this._busy ? "disabled" : ""}>
            🔄 SKUs prüfen
          </button>
        </div>
      </div>

      <div class="shop-section">
        <div class="shop-section-header">
          <span>🛒 Kommt auf die Flaschenpost-Liste („${esc(listName)}“)</span>
          <span>${toBuy.filter((i) => i.checked).length} / ${toBuy.length}</span>
        </div>
        <div class="shop-list">
          ${
            toBuy.length
              ? toBuy.map((it) => this._renderIngredientRow(it)).join("")
              : `<div class="shop-row"><span class="pool-meta">Keine frischen Zutaten nötig.</span></div>`
          }
        </div>
      </div>

      <div class="shop-section">
        <div class="shop-section-header">
          <span>🏠 Vorrats-Check („Haben wir meistens da – mitbestellen?“)</span>
          <span>${pantryCheck.filter((i) => i.checked).length} gewählt</span>
        </div>
        <div class="shop-list">
          ${
            pantryCheck.length
              ? pantryCheck.map((it) => this._renderIngredientRow(it)).join("")
              : `<div class="shop-row"><span class="pool-meta">Keine Vorrats-Prüfartikel in dieser Woche.</span></div>`
          }
        </div>
      </div>

      <div class="shop-section">
        <button class="accordion-btn" data-action="toggle-ignored">
          <span>🧂 Ausgeblendete Basis-Gewürze (${ignored.length} Basis-Zutaten: ${esc(
            ignored
              .slice(0, 4)
              .map((i) => i.canonical_name)
              .join(", ")
          )}${ignored.length > 4 ? "…" : ""})</span>
          <span>${this._ignoredExpanded ? "▲" : "▼"}</span>
        </button>
        ${
          this._ignoredExpanded
            ? `<div class="shop-list">${ignored.map((it) => this._renderIngredientRow(it)).join("")}</div>`
            : ""
        }
      </div>

      <div class="commit-box">
        <label class="commit-toggle">
          <input type="checkbox" data-action="toggle-add-to-cart" ${this._addToCartChecked ? "checked" : ""} />
          <span>🛒 Direkt mit „${esc(this._state?.settings?.every_week_list_name || "Every week")}“ in den Flaschenpost-Warenkorb legen</span>
        </label>
        <button class="btn btn-primary commit-cta" data-action="commit-week" ${this._busy || checkedCount === 0 ? "disabled" : ""}>
          ✅ Auf Thermomix planen & an Flaschenpost senden (${checkedCount})
        </button>
        ${progressHtml}
      </div>
    `;
  }

  _renderTrainerChipsHtml() {
    const ps = this._state?.pool_stats || {};
    const lovedCount = (ps.loved_recipes || []).length;
    const favCount = (ps.favorite_recipes || []).length;
    const unratedCount = (ps.unrated_recipes || []).length;
    const bannedCount = (ps.banned_recipes || []).length;
    const filters = [
      { id: "loved", label: `❤️ KI-Lieblinge (${lovedCount})` },
      { id: "favorites", label: `⭐ Cookidoo-Favoriten (${favCount})` },
      { id: "unrated", label: `🎲 Entdeckungen (${unratedCount})` },
      { id: "banned", label: `🚫 Ausgeschlossen (${bannedCount})` },
    ];
    if (this._trainerQuery.trim() || this._trainerResults.length || this._trainerFilter === "search") {
      filters.push({ id: "search", label: `🔍 Suche (${this._trainerResults.length})` });
    }
    return `
      <div class="filter-chips">
        ${filters
          .map(
            (f) => `
          <button class="filter-chip ${this._trainerFilter === f.id ? "active" : ""}"
                  data-action="trainer-filter" data-filter="${esc(f.id)}">
            ${esc(f.label)}
          </button>
        `
          )
          .join("")}
      </div>
    `;
  }

  _renderTrainerResultsHtml() {
    if (this._trainerFilter === "search" && this._trainerLoading) {
      return `<div class="pool-meta" style="margin-top:12px;">Durchsuche Cookidoo-Katalog…</div>`;
    }
    const ps = this._state?.pool_stats || {};
    const lovedSet = new Set(this._state?.profile?.loved_recipe_ids || []);
    const bannedSet = new Set(this._state?.profile?.banned_recipe_ids || []);

    let items = [];
    if (this._trainerFilter === "loved") items = ps.loved_recipes || [];
    else if (this._trainerFilter === "favorites") items = ps.favorite_recipes || [];
    else if (this._trainerFilter === "unrated") items = ps.unrated_recipes || [];
    else if (this._trainerFilter === "banned") items = ps.banned_recipes || [];
    else if (this._trainerFilter === "search") items = this._trainerResults || [];

    if (!items.length) {
      const emptyMsg =
        this._trainerFilter === "loved"
          ? "Noch keine ❤️ KI-Lieblinge markiert. Lade unten neue Cookidoo-Vorschläge oder suche oben nach euren Lieblingsgerichten!"
          : this._trainerFilter === "unrated"
          ? "Alle geladenen Entdeckungen sind bereits bewertet. Lade direkt frische Rezepte aus Cookidoo!"
          : this._trainerFilter === "search"
          ? "Keine Treffer gefunden. Versuche einen anderen Suchbegriff."
          : "In dieser Ansicht sind aktuell keine Rezepte vorhanden.";
      return `
        <div class="empty-state" style="margin-top:12px;">
          <div class="big-emoji">🎲</div>
          <div class="pool-meta">${esc(emptyMsg)}</div>
          <button class="btn btn-primary" data-action="trainer-discover" ${this._busy ? "disabled" : ""}>
            🎲 Neue Vorschläge von Cookidoo laden
          </button>
        </div>
      `;
    }

    const discoverStrip =
      this._trainerFilter === "unrated"
        ? `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-top:10px;flex-wrap:wrap;">
          <span class="pool-meta">${items.length} unbewertete Cookidoo-Rezepte zum Trainieren:</span>
          <button class="btn btn-sm" data-action="trainer-discover" ${this._busy ? "disabled" : ""}>
            🎲 Weitere 16 von Cookidoo laden
          </button>
        </div>
      `
        : "";

    return `
      ${discoverStrip}
      <div class="trainer-grid">
        ${items
          .map((r) => {
            const rid = String(r.recipe_id || "");
            const isLoved = lovedSet.has(rid) || Boolean(r.is_loved);
            const isBanned = bannedSet.has(rid) || Boolean(r.is_banned);
            const ratingBadge = formatRating(r.rating, r.rating_count);
            const img = r.thumbnail_url || r.image_url;
            return `
              <div class="picker-card">
                <div class="picker-card-photo">
                  ${
                    img
                      ? `<img src="${esc(img)}" alt="${esc(r.title)}" loading="lazy" />`
                      : `<div style="height:100%;display:flex;align-items:center;justify-content:center;font-size:32px;">🍲</div>`
                  }
                  ${
                    isLoved
                      ? `<span class="picker-card-fav">❤️ KI-Liebling</span>`
                      : isBanned
                      ? `<span class="picker-card-fav" style="background:rgba(220,38,38,0.9);">🚫 Nie</span>`
                      : r.is_favorite
                      ? `<span class="picker-card-fav" style="background:rgba(17,24,39,0.8);">⭐ Favorit</span>`
                      : ""
                  }
                  ${ratingBadge ? `<span class="picker-card-badge">${esc(ratingBadge)}</span>` : ""}
                </div>
                <div class="picker-card-body">
                  <div class="picker-card-title">${esc(r.title)}</div>
                  <div class="picker-card-meta">
                    ⏱ ${r.active_time_min || "?"} Min. aktiv${(r.categories || []).length ? ` · ${esc(r.categories.slice(0, 2).join(", "))}` : ""}
                  </div>
                  <div class="trainer-actions">
                    <button class="btn btn-sm ${isLoved ? "active-love" : ""}"
                            data-action="trainer-rate"
                            data-recipe="${esc(rid)}"
                            data-rating="${isLoved ? "neutral" : "love"}"
                            ${this._busy ? "disabled" : ""}>
                      ${isLoved ? "❤️ Liebling" : "🤍 Merken"}
                    </button>
                    <button class="btn btn-sm ${isBanned ? "active-ban" : ""}"
                            data-action="trainer-rate"
                            data-recipe="${esc(rid)}"
                            data-rating="${isBanned ? "neutral" : "ban"}"
                            ${this._busy ? "disabled" : ""}>
                      ${isBanned ? "✓ Erlauben" : "🚫 Nie"}
                    </button>
                  </div>
                </div>
              </div>
            `;
          })
          .join("")}
      </div>
    `;
  }

  _renderTrainerFragments() {
    const chipsContainer = this.shadowRoot?.getElementById("trainer-chips-container");
    if (chipsContainer) {
      chipsContainer.innerHTML = this._renderTrainerChipsHtml();
    }
    const resultsContainer = this.shadowRoot?.getElementById("trainer-results-container");
    if (resultsContainer) {
      resultsContainer.innerHTML = this._renderTrainerResultsHtml();
    } else {
      this._render();
    }
  }

  _renderTabTrainer() {
    const profile = this._state?.profile || {};
    const lovedCount = (profile.loved_recipe_ids || []).length;
    const learnedHint = this._trainerLastLearned?.ai_hint || profile.ai_hint || "";
    const learnedTags = this._trainerLastLearned?.suggested_liked_tags || [];
    const crawler = this._state?.crawler || {};
    const cProg = crawler.progress || {};
    const cachedTotal = cProg.cached_recipes ?? this._state?.pool_stats?.cache_count ?? 0;
    const maxCache = cProg.max_cache_size ?? 25000;
    const cronOn = Boolean(crawler.config?.cron_enabled ?? true);

    return `
      <div class="week-header">
        <div class="week-title-group">
          <h2>❤️ Favoriten-Trainer (KI sofort trainieren)</h2>
          <div class="week-meta">
            <span class="status-pill ${cronOn ? "committed" : ""}">🗄️ Katalog-Cache: ${cachedTotal} / ${maxCache}${crawler.is_crawling ? " · ⏳ Lädt…" : cronOn ? " · Auto-Cron aktiv" : ""}</span>
            <span class="pool-meta">Markiere eure Lieblingsgerichte mit ❤️ oder schließe Rezepte mit 🚫 aus – die KI übernimmt euren Geschmack sofort.</span>
          </div>
        </div>
        <div class="header-actions">
          <button class="btn" data-action="trainer-discover" ${this._busy ? "disabled" : ""} title="Frische, noch unbewertete Rezepte aus Cookidoo zum Bewerten laden">
            ${this._busy ? "⏳ Lädt…" : "🎲 Neue laden"}
          </button>
          <button class="btn btn-primary" data-action="learn-favorites" ${this._busy ? "disabled" : ""}>
            🧠 KI-Profil jetzt lernen (${lovedCount})
          </button>
        </div>
      </div>

      ${
        learnedHint || learnedTags.length
          ? `
        <div class="trainer-insight-box">
          <div><strong>🧠 Aktuelles KI-Geschmacksbild${this._trainerLastLearned?.trained_by === "llm" ? " (via KI gelernt)" : ""}:</strong></div>
          ${learnedHint ? `<div>${esc(learnedHint)}</div>` : ""}
          ${
            learnedTags.length
              ? `<div class="chips-wrap">${learnedTags.map((t) => `<span class="chip good">+ ${esc(t)}</span>`).join("")}</div>`
              : ""
          }
        </div>
      `
          : ""
      }

      <div class="inline-add" style="margin-bottom:12px;">
        <input type="text" id="trainer-search-input" style="flex:1;"
               value="${esc(this._trainerQuery)}"
               placeholder="Cookidoo durchsuchen & sofort bewerten (z. B. Pasta, Suppe, Salat)…" />
        <button class="btn btn-sm btn-primary" data-action="trainer-search" ${this._busy ? "disabled" : ""}>
          🔍 Suchen
        </button>
      </div>

      <div id="trainer-chips-container">
        ${this._renderTrainerChipsHtml()}
      </div>
      <div id="trainer-results-container">
        ${this._renderTrainerResultsHtml()}
      </div>
    `;
  }

  _renderTabProfile() {
    const profile = this._profileDraft;
    const pantry = this._pantryDraft;
    if (!profile || !pantry) return `<div>Lade Profil…</div>`;

    const activeDays = new Set(profile.active_weekdays || []);
    const prefCategories = new Set(profile.preferred_categories || []);
    const bannedRecipes = this._state?.pool_stats?.banned_recipes || [];
    const substitutions = Object.entries(profile.substitutions || {});
    const discoveryRatio = Number(profile.discovery_ratio ?? 80);
    const minRating = Number(profile.min_rating ?? 4.3);
    const minRatingCount = Number(profile.min_rating_count ?? 10);
    const preferredTm = String(profile.preferred_tm_version ?? "TM7");
    const mainCoursesOnly = profile.main_courses_only !== false;
    const maxSoups = Number(profile.max_soups_per_week ?? 1);
    const weekdayMin = Number(profile.max_active_minutes_weekday ?? 30);
    const weekendMin = Number(profile.max_active_minutes_weekend ?? 60);

    const crawler = this._state?.crawler || {};
    const cCfg = this._crawlerDraft || crawler.config || {};
    const cProg = crawler.progress || {};
    const cachedTotal = Number(cProg.cached_recipes ?? this._state?.pool_stats?.cache_count ?? 0);
    const maxCache = Number(cProg.max_cache_size ?? 25000);
    const estTotal = Number(cProg.estimated_total_hits ?? 0);
    const denom = estTotal > 0 ? Math.min(maxCache, estTotal) : maxCache;
    const pct = denom > 0 ? Math.min(100, Math.round((cachedTotal / denom) * 100)) : 0;
    const cronEnabled = Boolean(cCfg.cron_enabled ?? true);
    const cronInterval = Number(cCfg.cron_interval_minutes ?? 30);
    const cronBatch = Number(cCfg.cron_batch_size ?? 20);

    return `
      <div class="week-header">
        <div class="week-title-group">
          <h2>Geschmacksprofil & Vorrat</h2>
          <div class="week-meta">
            <span class="pool-meta">Alle Filter, Biases und Gewichte sind frei konfigurierbar – Änderungen gelten sofort nach dem Speichern.</span>
          </div>
        </div>
        <div class="header-actions">
          <button class="btn" data-action="save-profile" ${this._busy ? "disabled" : ""}>
            💾 Speichern
          </button>
          <button class="btn btn-primary" data-action="save-and-regenerate" ${this._busy ? "disabled" : ""}>
            ${this._busy ? "⏳ Plant neu…" : "💾 Speichern & Woche neu planen"}
          </button>
        </div>
      </div>

      <div class="profile-grid">
        <div class="profile-card">
          <h3>📅 Kochtage, Zeiten, Filter & Regeln</h3>
          <div class="chips-wrap">
            ${WEEKDAY_PILLS.map(
              (d) => `
              <button class="day-chip ${activeDays.has(d.key) ? "active" : ""}"
                      data-action="profile-toggle-day" data-day="${d.key}">
                ${d.label}
              </button>
            `
            ).join("")}
          </div>
          <div class="field-row">
            <span class="field-label">Max. aktive Kochzeit (Wochentags): <strong data-slider-label="weekday-time">${weekdayMin} Min.</strong></span>
            <input type="range" min="15" max="90" step="5"
                   value="${weekdayMin}"
                   data-action="profile-weekday-time" />
          </div>
          <div class="field-row">
            <span class="field-label">Max. aktive Kochzeit (Wochenende): <strong data-slider-label="weekend-time">${weekendMin} Min.</strong></span>
            <input type="range" min="20" max="120" step="5"
                   value="${weekendMin}"
                   data-action="profile-weekend-time" />
          </div>
          <div class="field-row">
            <span class="field-label">Mindestbewertung auf Cookidoo: <strong data-slider-label="min-rating">${minRating <= 0 ? "Alle ★" : `${minRating.toFixed(1).replace(".", ",")} ★`}</strong></span>
            <input type="range" min="0" max="4.8" step="0.1"
                   value="${minRating.toFixed(1)}"
                   data-action="profile-min-rating" />
          </div>
          <div class="field-row">
            <span class="field-label">Mindestanzahl Bewertungen: <strong data-slider-label="min-rating-count">${minRatingCount <= 0 ? "Alle" : `≥ ${minRatingCount}`}</strong></span>
            <input type="range" min="0" max="100" step="5"
                   value="${minRatingCount}"
                   data-action="profile-min-rating-count" />
          </div>
          <div class="field-row">
            <span class="field-label">Neues aus ganz Cookidoo vs. Unsere Favoriten: <strong data-slider-label="discovery-ratio">${discoveryRatio}% Neu entdeckt · ${100 - discoveryRatio}% Favoriten</strong></span>
            <input type="range" min="0" max="100" step="10"
                   value="${discoveryRatio}"
                   data-action="profile-discovery-ratio" />
          </div>
          <div class="field-row">
            <span class="field-label">Thermomix-Modell</span>
            <select data-action="profile-tm-version">
              <option value="" ${preferredTm === "" ? "selected" : ""}>Alle Modelle</option>
              <option value="TM7" ${preferredTm === "TM7" ? "selected" : ""}>TM7</option>
              <option value="TM6" ${preferredTm === "TM6" ? "selected" : ""}>TM6</option>
              <option value="TM5" ${preferredTm === "TM5" ? "selected" : ""}>TM5</option>
            </select>
          </div>
          <div class="field-row">
            <span class="field-label">Max. Suppen pro Woche</span>
            <select data-action="profile-max-soups">
              <option value="0" ${maxSoups === 0 ? "selected" : ""}>Unbegrenzt</option>
              <option value="1" ${maxSoups === 1 ? "selected" : ""}>Max. 1 Suppe</option>
              <option value="2" ${maxSoups === 2 ? "selected" : ""}>Max. 2 Suppen</option>
              <option value="3" ${maxSoups === 3 ? "selected" : ""}>Max. 3 Suppen</option>
              <option value="4" ${maxSoups === 4 ? "selected" : ""}>Max. 4 Suppen</option>
              <option value="5" ${maxSoups === 5 ? "selected" : ""}>Max. 5 Suppen</option>
            </select>
          </div>
          <label class="toggle-check-row">
            <input type="checkbox" data-action="profile-main-courses-only" ${mainCoursesOnly ? "checked" : ""} />
            <span>Nur Hauptgerichte planen (Desserts, Kuchen & Getränke automatisch ausfiltern)</span>
          </label>
          <div class="field-row">
            <span class="field-label">Standard-Portionen</span>
            <div class="stepper">
              <button data-action="profile-portions-dec">−</button>
              <span>${profile.default_portions ?? 2} Port.</span>
              <button data-action="profile-portions-inc">+</button>
            </div>
          </div>
          <div class="field-row">
            <span class="field-label">Wiederholungs-Sperre (Cooldown)</span>
            <div class="stepper">
              <button data-action="profile-cooldown-dec">−</button>
              <span>${profile.cooldown_weeks ?? 6} Wochen</span>
              <button data-action="profile-cooldown-inc">+</button>
            </div>
          </div>
        </div>

        <div class="profile-card">
          <h3>🍽️ Bevorzugte Cookidoo-Kategorien (optional)</h3>
          <div class="pool-meta">Ohne aktive Auswahl werden automatisch alle passenden Kategorien gleichberechtigt berücksichtigt.</div>
          <div class="chips-wrap">
            ${COOKIDOO_CATEGORY_OPTIONS.map(
              (c) => `
              <button class="day-chip ${prefCategories.has(c.key) ? "active" : ""}"
                      data-action="profile-toggle-category" data-category="${esc(c.key)}">
                ${esc(c.label)}
              </button>
            `
            ).join("")}
          </div>
        </div>

        <div class="profile-card">
          <h3>⚖️ Planungs-Gewichte & Biases (0–100%)</h3>
          <div class="pool-meta">Steuert alle automatischen Bewertungseinflüsse von Planner & KI (0% = vollständig deaktiviert).</div>
          ${PROFILE_WEIGHT_SLIDERS.map((w) => {
            const val = Number(profile[w.key] ?? w.defaultVal);
            return `
            <div class="field-row">
              <span class="field-label">${esc(w.label)}: <strong data-slider-label="weight-${esc(w.key)}">${val}%</strong></span>
              <input type="range" min="0" max="100" step="5"
                     value="${val}"
                     data-action="profile-weight"
                     data-weight-key="${esc(w.key)}" />
            </div>
          `;
          }).join("")}
        </div>

        <div class="profile-card">
          <h3>💚 Was wir mögen (Tags & Such-Impulse)</h3>
          <div class="chips-wrap">
            ${(profile.liked_tags || [])
              .map(
                (tag, idx) => `
              <span class="chip good">
                ${esc(tag)}
                <button data-action="remove-liked-tag" data-idx="${idx}" title="Entfernen">✕</button>
              </span>
            `
              )
              .join("")}
          </div>
          <div class="inline-add">
            <input type="text" id="input-liked-tag" placeholder="z. B. Schnell, Vegetarisch, Pasta…" />
            <button class="btn btn-sm" data-action="add-liked-tag">+ Hinzufügen</button>
          </div>
          <div class="field-label">Freitext-Hinweis für die KI-Menüauswahl (optional):</div>
          <textarea id="input-ai-hint" placeholder="Optionaler Freitext-Hinweis für die KI-Menüauswahl (z. B. gewünschte Küchenstile, Zubereitungsart, Vorlieben)…">${esc(profile.ai_hint || "")}</textarea>
        </div>

        <div class="profile-card">
          <h3>🚫 No-Go-Zutaten & ausgeblendete Rezepte</h3>
          <div class="chips-wrap">
            ${(profile.disliked_ingredients || [])
              .map(
                (ing, idx) => `
              <span class="chip bad">
                ${esc(ing)}
                <button data-action="remove-disliked" data-idx="${idx}" title="Entfernen">✕</button>
              </span>
            `
              )
              .join("")}
          </div>
          <div class="inline-add">
            <input type="text" id="input-disliked" placeholder="Zutat ausschließen (z. B. Sellerie, Pilze…)" />
            <button class="btn btn-sm" data-action="add-disliked">+ Ausschließen</button>
          </div>
          ${
            bannedRecipes.length
              ? `
            <div class="field-label">Ausgeblendete Rezepte:</div>
            <div class="banned-list">
              ${bannedRecipes
                .map(
                  (br) => `
                <div class="banned-item">
                  <div class="banned-item-left">
                    ${br.image_url ? `<img src="${esc(br.image_url)}" alt="" />` : "<span>🍲</span>"}
                    <span>${esc(br.title)}</span>
                  </div>
                  <button class="btn btn-sm" data-action="unban-recipe" data-recipe="${esc(br.recipe_id)}">Wieder erlauben</button>
                </div>
              `
                )
                .join("")}
            </div>
          `
              : ""
          }
        </div>

        <div class="profile-card">
          <h3>🌾 Automatische Ersetzungen (nur für Flaschenpost)</h3>
          <div class="sub-table">
            ${substitutions
              .map(
                ([orig, rep]) => `
              <div class="sub-row">
                <strong>${esc(orig)}</strong>
                <span>→</span>
                <span>${esc(rep)}</span>
                <button class="btn btn-sm btn-icon" data-action="remove-sub" data-key="${esc(orig)}">✕</button>
              </div>
            `
              )
              .join("")}
          </div>
          <div class="inline-add">
            <input type="text" id="input-sub-orig" placeholder="Original im Rezept (z. B. Weizenmehl)" />
            <input type="text" id="input-sub-rep" placeholder="Einkauf bei Flaschenpost (z. B. Dinkelmehl)" />
            <button class="btn btn-sm" data-action="add-sub">+ Regel hinzufügen</button>
          </div>
        </div>

        <div class="profile-card">
          <h3>🗄️ Katalog-Crawler & Hintergrund-Cron</h3>
          <div class="pool-meta">Lädt über die Zeit den gesamten Cookidoo-Katalog in den lokalen Cache – neue Entdeckungen fließen direkt in den Wochenplan ein.</div>
          <div class="crawl-progress-track">
            <div class="crawl-progress-fill" style="width:${pct}%"></div>
          </div>
          <div class="crawl-stats-grid">
            <div class="crawl-stat-box">
              <span class="crawl-stat-val">${cachedTotal} / ${maxCache}</span>
              <span class="crawl-stat-lbl">Gecachte Rezepte (${pct}%)</span>
            </div>
            <div class="crawl-stat-box">
              <span class="crawl-stat-val">${estTotal > 0 ? estTotal.toLocaleString("de-DE") : "—"}</span>
              <span class="crawl-stat-lbl">Gefundene Katalog-Treffer</span>
            </div>
            <div class="crawl-stat-box">
              <span class="crawl-stat-val">${esc(cProg.last_slice_label || "Bereit")}</span>
              <span class="crawl-stat-lbl">Aktiver Such-Slice (${cProg.completed_passes ?? 0} Durchläufe)</span>
            </div>
            <div class="crawl-stat-box">
              <span class="crawl-stat-val">+${cProg.last_batch_new ?? 0} neu</span>
              <span class="crawl-stat-lbl">${cProg.last_run_at ? `Letzter Lauf: ${esc(String(cProg.last_run_at).slice(0, 16).replace("T", " "))}` : "Noch nicht gelaufen"}</span>
            </div>
          </div>
          ${cProg.last_error ? `<div style="color:var(--mp-red);font-size:12px;">⚠️ Letzter Fehler: ${esc(cProg.last_error)}</div>` : ""}
          <label class="toggle-check-row">
            <input type="checkbox" data-action="crawler-cron-enabled" ${cronEnabled ? "checked" : ""} />
            <span>Hintergrund-Cron aktiv (entdeckt automatisch neue Cookidoo-Rezepte)</span>
          </label>
          <div class="field-row">
            <span class="field-label">Cron-Intervall</span>
            <select data-action="crawler-interval">
              ${[10, 15, 30, 60, 120, 360].map(
                (m) => `<option value="${m}" ${cronInterval === m ? "selected" : ""}>Alle ${m} Min.</option>`
              ).join("")}
            </select>
          </div>
          <div class="field-row">
            <span class="field-label">Rezepte pro Batch</span>
            <select data-action="crawler-batch-size">
              ${[10, 20, 30, 50].map(
                (b) => `<option value="${b}" ${cronBatch === b ? "selected" : ""}>${b} Rezepte</option>`
              ).join("")}
            </select>
          </div>
          <div class="header-actions">
            <button class="btn btn-primary" data-action="run-crawl-batch" ${this._busy || crawler.is_crawling ? "disabled" : ""}>
              ${crawler.is_crawling || this._busy ? "⏳ Lädt Katalog-Batch…" : "▶ Jetzt Batch laden"}
            </button>
            <button class="btn" data-action="reset-crawl-batch" ${this._busy || crawler.is_crawling ? "disabled" : ""}>
              ↻ Cursor zurücksetzen
            </button>
          </div>
        </div>

        <div class="profile-card">
          <h3>🧂 Vorrat: Immer ignorieren vs. Vorrats-Check</h3>
          <div class="field-label">Immer da (nie bestellen – Tippen auf ⇄ verschiebt in Vorrats-Check):</div>
          <div class="chips-wrap">
            ${(pantry.always_ignore || [])
              .map(
                (item, idx) => `
              <span class="chip">
                ${esc(item)}
                <button data-action="move-to-check" data-idx="${idx}" title="In Vorrats-Check verschieben">⇄</button>
                <button data-action="remove-ignore" data-idx="${idx}" title="Löschen">✕</button>
              </span>
            `
              )
              .join("")}
          </div>
          <div class="inline-add">
            <input type="text" id="input-pantry-ignore" placeholder="Immer da hinzufügen…" />
            <button class="btn btn-sm" data-action="add-ignore">+ Immer da</button>
          </div>

          <div class="field-label">Vorrats-Check („Haben wir das noch da?“ – Tippen auf ⇄ verschiebt in Immer da):</div>
          <div class="chips-wrap">
            ${(pantry.check_at_home || [])
              .map(
                (item, idx) => `
              <span class="chip good">
                ${esc(item)}
                <button data-action="move-to-ignore" data-idx="${idx}" title="In Immer da verschieben">⇄</button>
                <button data-action="remove-check" data-idx="${idx}" title="Löschen">✕</button>
              </span>
            `
              )
              .join("")}
          </div>
          <div class="inline-add">
            <input type="text" id="input-pantry-check" placeholder="Vorrats-Check hinzufügen…" />
            <button class="btn btn-sm" data-action="add-check">+ Nachfragen</button>
          </div>
        </div>
      </div>

      <div class="sticky-bar">
        <div class="sticky-summary">
          ${this._profileDirty ? "⚠️ Ungespeicherte Änderungen" : "✓ Profil aktuell"}
        </div>
        <div class="header-actions">
          <button class="btn" data-action="save-profile" ${this._busy ? "disabled" : ""}>
            💾 Speichern
          </button>
          <button class="btn btn-primary sticky-cta" data-action="save-and-regenerate" ${this._busy ? "disabled" : ""}>
            ${this._busy ? "⏳ Plant neu…" : "💾 Speichern & neue Vorschläge"}
          </button>
        </div>
      </div>
    `;
  }

  _renderPickerChipsHtml() {
    const pm = this._pickerModal;
    if (!pm) return "";
    return `
      <div class="filter-chips">
        ${QUICK_SEARCH_CHIPS.map((chip) => {
          const active =
            (chip.type === "max_time" && Number(pm.maxActiveTime) === chip.value) ||
            (chip.type === "category" && pm.category === chip.value) ||
            (chip.type === "favorites" && Boolean(pm.onlyFavorites));
          return `
            <button class="filter-chip ${active ? "active" : ""}"
                    data-action="picker-chip"
                    data-chip-type="${esc(chip.type)}"
                    data-chip-value="${esc(chip.value)}">
              ${esc(chip.label)}
            </button>
          `;
        }).join("")}
      </div>
    `;
  }

  _renderPickerResultsHtml() {
    const pm = this._pickerModal;
    if (!pm) return "";
    if (pm.loading) return `<div class="pool-meta">Durchsuche Cookidoo-Katalog…</div>`;
    if (!pm.results.length) {
      return `<div class="pool-meta">Keine passenden Cookidoo-Rezepte gefunden. Versuche einen anderen Suchbegriff oder Filter.</div>`;
    }

    const paginationHtml =
      pm.totalPages > 1 || pm.page > 0
        ? `
        <div class="pagination-bar">
          <button class="btn btn-sm" data-action="picker-prev-page" ${pm.page <= 0 ? "disabled" : ""}>← Vorherige</button>
          <span>Seite ${pm.page + 1} von ${pm.totalPages} · ${pm.totalHits} Treffer</span>
          <button class="btn btn-sm" data-action="picker-next-page" ${pm.page + 1 >= pm.totalPages ? "disabled" : ""}>Nächste →</button>
        </div>
      `
        : `<div class="pool-meta">${pm.results.length} Rezepte angezeigt${pm.backend === "favorites" ? " (Nur Favoriten)" : " (Cookidoo-Katalog)"}</div>`;

    return `
      <div class="picker-results">
        ${pm.results
          .map((r) => {
            const ratingBadge = formatRating(r.rating, r.rating_count);
            return `
            <div class="picker-card">
              <div class="picker-card-photo">
                ${
                  r.image_url
                    ? `<img src="${esc(r.image_url)}" alt="${esc(r.title)}" loading="lazy" />`
                    : `<div style="height:100%;display:flex;align-items:center;justify-content:center;font-size:32px;">🍲</div>`
                }
                ${r.is_favorite || r.is_loved ? `<span class="picker-card-fav">❤️ Favorit</span>` : ""}
                ${ratingBadge ? `<span class="picker-card-badge">${esc(ratingBadge)}</span>` : ""}
              </div>
              <div class="picker-card-body">
                <div class="picker-card-title">${esc(r.title)}</div>
                <div class="picker-card-meta">
                  ⏱ ${r.active_time_min || "?"} Min. aktiv${r.total_time_min ? ` · ${r.total_time_min} Min. gesamt` : ""}
                </div>
                <button class="btn btn-sm btn-primary picker-card-cta" data-action="pick-recipe" data-recipe="${esc(r.recipe_id)}">
                  ✓ Für ${esc(pm.dayLabel)} wählen
                </button>
              </div>
            </div>
          `;
          })
          .join("")}
      </div>
      ${paginationHtml}
    `;
  }

  _renderPickerFragments() {
    const chipsContainer = this.shadowRoot?.getElementById("picker-chips-container");
    if (chipsContainer) {
      chipsContainer.innerHTML = this._renderPickerChipsHtml();
    }
    const resultsContainer = this.shadowRoot?.getElementById("picker-results-container");
    if (resultsContainer) {
      resultsContainer.innerHTML = this._renderPickerResultsHtml();
    } else {
      this._render();
    }
  }

  _renderModals() {
    if (this._pickerModal) {
      const pm = this._pickerModal;
      return `
        <div class="modal-backdrop" data-action="close-modals">
          <div class="modal" data-stop-prop="1">
            <div class="modal-header">
              <h3>🔍 Cookidoo-Katalog durchsuchen · ${esc(pm.dayLabel)}</h3>
              <button class="btn btn-sm" data-action="close-modals">✕</button>
            </div>
            <div class="modal-body">
              <div class="inline-add">
                <input type="text" id="picker-search-input" style="flex:1" value="${esc(pm.query)}" placeholder="Gericht oder Zutat auf Cookidoo suchen…" />
                <select id="picker-rating-select" title="Mindestbewertung">
                  <option value="0" ${Number(pm.minRating) === 0 ? "selected" : ""}>Alle ★</option>
                  <option value="4.0" ${Number(pm.minRating) === 4.0 ? "selected" : ""}>≥ 4,0 ★</option>
                  <option value="4.3" ${Number(pm.minRating) === 4.3 ? "selected" : ""}>≥ 4,3 ★</option>
                  <option value="4.5" ${Number(pm.minRating) === 4.5 ? "selected" : ""}>≥ 4,5 ★</option>
                </select>
              </div>
              <div id="picker-chips-container">
                ${this._renderPickerChipsHtml()}
              </div>
              <div id="picker-results-container">
                ${this._renderPickerResultsHtml()}
              </div>
            </div>
          </div>
        </div>
      `;
    }

    if (this._recipeModal) {
      const { recipe, portions } = this._recipeModal;
      const scale = recipe.portions > 0 ? portions / recipe.portions : 1;
      const ratingBadge = formatRating(recipe.rating, recipe.rating_count);
      const isFav = Boolean(recipe.is_favorite);
      const nutrition = Array.isArray(recipe.nutrition) ? recipe.nutrition : [];
      return `
        <div class="modal-backdrop" data-action="close-modals">
          <div class="modal" data-stop-prop="1">
            <div class="modal-header">
              <div>
                <h3>${esc(recipe.title)}</h3>
                ${recipe.original_title && recipe.original_title !== recipe.title ? `<div class="pool-meta" style="margin-top:2px;">🌐 Übersetzt (Original: ${esc(recipe.original_title)})</div>` : ""}
              </div>
              <button class="btn btn-sm" data-action="close-modals">✕</button>
            </div>
            <div class="modal-body">
              ${
                recipe.image_url
                  ? `<img src="${esc(recipe.image_url)}" style="width:100%;max-height:240px;object-fit:cover;border-radius:12px;" />`
                  : ""
              }
              <div class="week-meta">
                ${ratingBadge ? `<span class="rating-pill">${esc(ratingBadge)}</span>` : ""}
                <span class="status-pill draft">⏱ ${recipe.active_time_min || "?"} Min. aktiv · ${recipe.total_time_min || "?"} Min. gesamt</span>
                <span class="status-pill committed">👥 ${portions} Portionen (Original: ${recipe.portions || 2})</span>
                <span class="status-pill">${isFav ? "❤️ Euer Favorit" : "✨ Neu entdeckt"}</span>
              </div>
              ${
                nutrition.length
                  ? `
                <div>
                  <strong>Nährwerte (pro Portion):</strong>
                  <div class="nutrition-pills" style="margin-top:6px;">
                    ${nutrition
                      .map(
                        (n) =>
                          `<span class="nutrition-pill">${esc(n.name)}: ${esc(n.value)}${n.unit ? ` ${esc(n.unit)}` : ""}</span>`
                      )
                      .join("")}
                  </div>
                </div>
              `
                  : ""
              }
              <div>
                <strong>Zutaten${scale !== 1 ? ` (skaliert ×${scale.toFixed(2).replace(".", ",")})` : ""}:</strong>
                <ul style="margin:8px 0 0;padding-left:20px;line-height:1.6;">
                  ${(recipe.ingredients || [])
                    .map((ing) =>
                      typeof ing === "string"
                        ? `<li>${esc(ing)}</li>`
                        : `<li>${esc([ing.description, ing.name, ing.preparation].filter(Boolean).join(" "))}</li>`
                    )
                    .join("")}
                </ul>
              </div>
              ${
                recipe.cookidoo_url
                  ? `<a class="btn btn-primary" href="${esc(recipe.cookidoo_url)}" target="_blank" rel="noopener">Auf Cookidoo öffnen ↗</a>`
                  : ""
              }
            </div>
          </div>
        </div>
      `;
    }

    if (this._editItemModal) {
      const em = this._editItemModal;
      const activeTotal = this._formatEur(em.stock_line_total_eur ?? em.stock_price_eur);
      const activeBoxHtml =
        em.stock_status === "in_stock" && em.stock_article_id
          ? `
            <div class="sku-active-box">
              <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
                <div>
                  <strong>🟢 Aktive SKU #${esc(em.stock_article_id)}: ${esc(em.stock_product_name || em.product || em.canonical_name)}</strong>
                  <div class="pool-meta">${em.stock_delivered_display ? `${esc(em.stock_delivered_display)}` : ""}${activeTotal ? ` · ${esc(activeTotal)}` : ""}</div>
                </div>
                <div class="header-actions">
                  <button class="btn btn-sm" data-action="clear-sku-pin" ${this._busy ? "disabled" : ""}>🔄 Auto-Zuordnung</button>
                  <button class="btn btn-sm" data-action="mark-not-available" ${this._busy ? "disabled" : ""}>🚫 Nicht bei Flaschenpost</button>
                </div>
              </div>
            </div>
          `
          : em.stock_status === "not_found"
          ? `
            <div class="sku-active-box" style="border-color:rgba(220,38,38,0.35);background:var(--mp-red-soft);">
              <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
                <div>
                  <strong style="color:var(--mp-red);">🔴 Aktuell nicht bei Flaschenpost gefunden / ausgeschlossen</strong>
                  <div class="pool-meta">Wähle unten eine passende SKU aus oder aktiviere wieder die automatische Suche.</div>
                </div>
                <button class="btn btn-sm" data-action="clear-sku-pin" ${this._busy ? "disabled" : ""}>🔄 Auto-Zuordnung</button>
              </div>
            </div>
          `
          : `
            <div class="sku-active-box">
              <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
                <span class="pool-meta">🟡 Noch keine SKU fixiert – wähle unten ein Produkt oder markiere als nicht verfügbar.</span>
                <button class="btn btn-sm" data-action="mark-not-available" ${this._busy ? "disabled" : ""}>🚫 Nicht bei Flaschenpost</button>
              </div>
            </div>
          `;
      return `
        <div class="modal-backdrop" data-action="close-modals">
          <div class="modal" style="max-width:580px" data-stop-prop="1">
            <div class="modal-header">
              <h3>✏️ Flaschenpost-SKU & Artikel anpassen</h3>
              <button class="btn btn-sm" data-action="close-modals">✕</button>
            </div>
            <div class="modal-body">
              <div class="field-label">Zutat: ${esc(em.canonical_name)}</div>
              ${activeBoxHtml}
              <label class="field-label">Menge & Einheit</label>
              <div class="inline-add">
                <input type="number" step="any" id="edit-item-amount" value="${esc(em.amount)}" style="width:110px" />
                <select id="edit-item-unit">
                  <option value="g" ${em.unit === "g" ? "selected" : ""}>g</option>
                  <option value="ml" ${em.unit === "ml" ? "selected" : ""}>ml</option>
                  <option value="stk" ${em.unit === "stk" ? "selected" : ""}>Stück (count)</option>
                </select>
              </div>
              <label class="field-label">🔍 Exakte Flaschenpost-SKU suchen & dauerhaft verknüpfen</label>
              <div class="inline-add">
                <input type="text" id="sku-search-input" style="flex:1" value="${esc(em.skuQuery || "")}" placeholder="Produkt im Flaschenpost-Katalog suchen…" />
                <button class="btn btn-sm" data-action="sku-search" ${this._busy ? "disabled" : ""}>🔍 Suchen</button>
              </div>
              <div id="sku-results-container">
                ${this._renderSkuResultsHtml()}
              </div>
              <label class="field-label">Flaschenpost Kategorie (optional)</label>
              <input type="text" id="edit-item-category" value="${esc(em.category || "")}" placeholder="z. B. Kochen & Vorrat" />
              <label class="field-label">Flaschenpost Suchbegriff / Produktname (Fallback, wird gemerkt)</label>
              <input type="text" id="edit-item-product" value="${esc(em.product || "")}" placeholder="Produktname bei Flaschenpost" />
              <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:6px;">
                <button class="btn" data-action="close-modals">Abbrechen</button>
                <button class="btn btn-primary" data-action="save-edit-item">Suchbegriff speichern</button>
              </div>
            </div>
          </div>
        </div>
      `;
    }

    return "";
  }

  _render() {
    if (!this.shadowRoot) return;
    const checkedCount = this._countCheckedShopping();
    const lovedCount = (this._state?.profile?.loved_recipe_ids || []).length;
    const tabHtml =
      this._loading && !this._state
        ? `<div class="empty-state"><div class="big-emoji">⏳</div><strong>Lade Wochenplan…</strong></div>`
        : this._activeTab === "week"
        ? this._renderTabWeek()
        : this._activeTab === "shop"
        ? this._renderTabShop()
        : this._activeTab === "trainer"
        ? this._renderTabTrainer()
        : this._renderTabProfile();

    this.shadowRoot.innerHTML = `
      <style>${this._renderStyles()}</style>
      <ha-card>
        <div class="shell">
          <div class="tabs-bar">
            <button class="tab-btn ${this._activeTab === "week" ? "active" : ""}" data-action="tab" data-tab="week">
              🍽️ Woche
            </button>
            <button class="tab-btn ${this._activeTab === "shop" ? "active" : ""}" data-action="tab" data-tab="shop">
              🛒 Einkauf ${checkedCount ? `<span class="tab-badge">${checkedCount}</span>` : ""}
            </button>
            <button class="tab-btn ${this._activeTab === "trainer" ? "active" : ""}" data-action="tab" data-tab="trainer">
              ❤️ Trainer ${lovedCount ? `<span class="tab-badge">${lovedCount}</span>` : ""}
            </button>
            <button class="tab-btn ${this._activeTab === "profile" ? "active" : ""}" data-action="tab" data-tab="profile">
              ✨ Profil
            </button>
          </div>
          ${tabHtml}
        </div>
      </ha-card>
      ${this._renderModals()}
      ${this._toast ? `<div class="toast ${this._toast.isError ? "error" : ""}">${esc(this._toast.msg)}</div>` : ""}
    `;

  }

  _setupDelegatedEvents() {
    const root = this.shadowRoot;
    if (!root || this._eventsDelegated) return;
    this._eventsDelegated = true;

    const resolveElement = (target) =>
      target instanceof Element ? target : target?.parentElement || null;

    const applySlider = (val, act, doRender, targetEl = null) => {
      if (!this._profileDraft) return;
      if (act === "profile-weekday-time") {
        this._profileDraft.max_active_minutes_weekday = Number(val);
        const lbl = root.querySelector('[data-slider-label="weekday-time"]');
        if (lbl) lbl.textContent = `${val} Min.`;
      } else if (act === "profile-weekend-time") {
        this._profileDraft.max_active_minutes_weekend = Number(val);
        const lbl = root.querySelector('[data-slider-label="weekend-time"]');
        if (lbl) lbl.textContent = `${val} Min.`;
      } else if (act === "profile-min-rating") {
        const mr = Number(val);
        this._profileDraft.min_rating = mr;
        const lbl = root.querySelector('[data-slider-label="min-rating"]');
        if (lbl) lbl.textContent = mr <= 0 ? "Alle ★" : `${mr.toFixed(1).replace(".", ",")} ★`;
      } else if (act === "profile-min-rating-count") {
        const mrc = Number(val);
        this._profileDraft.min_rating_count = mrc;
        const lbl = root.querySelector('[data-slider-label="min-rating-count"]');
        if (lbl) lbl.textContent = mrc <= 0 ? "Alle" : `≥ ${mrc}`;
      } else if (act === "profile-discovery-ratio") {
        const ratio = Number(val);
        this._profileDraft.discovery_ratio = ratio;
        const lbl = root.querySelector('[data-slider-label="discovery-ratio"]');
        if (lbl) lbl.textContent = `${ratio}% Neu entdeckt · ${100 - ratio}% Favoriten`;
      } else if (act === "profile-weight") {
        const wKey = targetEl?.dataset?.weightKey;
        if (wKey) {
          this._profileDraft[wKey] = Number(val);
          const lbl = root.querySelector(`[data-slider-label="weight-${wKey}"]`);
          if (lbl) lbl.textContent = `${val}%`;
        }
      }
      this._profileDirty = true;
      if (doRender) this._render();
    };

    root.addEventListener("click", (ev) => {
      const target = resolveElement(ev.target);
      if (!target) return;
      const stopEl = target.closest("[data-stop-prop]");
      const actionEl = target.closest("[data-action]");
      if (!actionEl) return;
      if (actionEl.disabled || actionEl.hasAttribute("disabled")) return;
      const action = actionEl.dataset.action;

      if (action === "close-modals" && stopEl && actionEl.classList.contains("modal-backdrop")) {
        return;
      }
      this._handleAction(action, actionEl);
    });

    root.addEventListener("input", (ev) => {
      const target = resolveElement(ev.target);
      if (!target) return;

      if (target.id === "picker-search-input") {
        if (!this._pickerModal) return;
        this._pickerModal.query = target.value;
        this._pickerModal.page = 0;
        clearTimeout(this._pickerTimer);
        this._pickerTimer = setTimeout(() => this._runPickerSearch(), 280);
        return;
      }

      if (target.id === "trainer-search-input") {
        this._trainerQuery = target.value;
        clearTimeout(this._trainerSearchTimer);
        this._trainerSearchTimer = setTimeout(() => this._runTrainerSearch(), 320);
        return;
      }

      if (target.id === "sku-search-input") {
        if (!this._editItemModal) return;
        this._editItemModal.skuQuery = target.value;
        clearTimeout(this._skuSearchTimer);
        this._skuSearchTimer = setTimeout(() => this._runSkuSearch(), 280);
        return;
      }

      if (target.id === "input-ai-hint") {
        if (this._profileDraft) {
          this._profileDraft.ai_hint = target.value;
          this._profileDirty = true;
        }
        return;
      }

      if (target.matches('input[type="range"]')) {
        applySlider(target.value, target.dataset.action, false, target);
      }
    });

    root.addEventListener("change", (ev) => {
      const target = resolveElement(ev.target);
      if (!target) return;

      if (target.id === "picker-rating-select") {
        if (!this._pickerModal) return;
        this._pickerModal.minRating = Number(target.value);
        this._pickerModal.page = 0;
        this._runPickerSearch();
        return;
      }

      if (target.matches("select")) {
        const act = target.dataset.action;
        if (act === "profile-tm-version" && this._profileDraft) {
          this._profileDraft.preferred_tm_version = target.value;
          this._profileDirty = true;
          this._render();
        } else if (act === "profile-max-soups" && this._profileDraft) {
          this._profileDraft.max_soups_per_week = Number(target.value);
          this._profileDirty = true;
          this._render();
        } else if (act === "crawler-interval" && this._crawlerDraft) {
          this._crawlerDraft.cron_interval_minutes = Number(target.value);
          this._profileDirty = true;
          this._render();
        } else if (act === "crawler-batch-size" && this._crawlerDraft) {
          this._crawlerDraft.cron_batch_size = Number(target.value);
          this._profileDirty = true;
          this._render();
        }
        return;
      }

      if (target.matches('input[type="range"]')) {
        applySlider(target.value, target.dataset.action, true, target);
        return;
      }

      if (target.matches('input[type="checkbox"]')) {
        const act = target.dataset.action;
        if (act === "toggle-item") {
          const itemKey = target.dataset.itemKey;
          const checked = Boolean(target.checked);
          this._toggleLocalItemChecked(itemKey, checked);
          this._hass?.callWS({
            type: "cookidoo_mealplanner/update_ingredient_mapping",
            item_key: itemKey,
            checked,
          }).then((resp) => {
            if (resp) this._applyState(resp);
            this._render();
          });
        } else if (act === "toggle-add-to-cart") {
          this._addToCartChecked = Boolean(target.checked);
        } else if (act === "profile-main-courses-only" && this._profileDraft) {
          this._profileDraft.main_courses_only = Boolean(target.checked);
          this._profileDirty = true;
          this._render();
        } else if (act === "crawler-cron-enabled" && this._crawlerDraft) {
          this._crawlerDraft.cron_enabled = Boolean(target.checked);
          this._profileDirty = true;
          this._render();
        }
      }
    });

    const enterActionMap = {
      "input-liked-tag": "add-liked-tag",
      "input-disliked": "add-disliked",
      "input-sub-rep": "add-sub",
      "input-pantry-ignore": "add-ignore",
      "input-pantry-check": "add-check",
    };

    root.addEventListener("keydown", (ev) => {
      if (ev.key !== "Enter") return;
      const target = resolveElement(ev.target);
      if (!target) return;

      if (target.id === "picker-search-input") {
        ev.preventDefault();
        clearTimeout(this._pickerTimer);
        if (this._pickerModal) this._pickerModal.page = 0;
        this._runPickerSearch();
        return;
      }

      if (target.id === "trainer-search-input") {
        ev.preventDefault();
        clearTimeout(this._trainerSearchTimer);
        this._runTrainerSearch();
        return;
      }

      if (target.id === "sku-search-input") {
        ev.preventDefault();
        clearTimeout(this._skuSearchTimer);
        this._runSkuSearch();
        return;
      }

      const act = enterActionMap[target.id];
      if (act) {
        ev.preventDefault();
        this._handleAction(act, target);
      }
    });
  }

  _toggleLocalItemChecked(itemKey, checked) {
    const draft = this._state?.draft;
    if (!draft) return;
    for (const bucket of ["to_buy", "pantry_check", "ignored"]) {
      for (const item of draft[bucket] || []) {
        if (item.item_key === itemKey) {
          item.checked = checked;
        }
      }
    }
    this._render();
  }

  async _handleAction(action, el) {
    switch (action) {
      case "tab": {
        const nextTab = el.dataset.tab;
        if (this._activeTab === "profile" && nextTab !== "profile" && this._profileDirty) {
          await this._flushDirtyProfileIfNeeded();
        }
        this._activeTab = nextTab;
        this._render();
        break;
      }
      case "goto-shop":
        this._activeTab = "shop";
        this._render();
        break;
      case "goto-week":
        this._activeTab = "week";
        this._render();
        break;
      case "week-prev":
        this._commitProgress = null;
        await this._callWsAction({
          type: "cookidoo_mealplanner/select_week",
          offset_weeks: -1,
        });
        break;
      case "week-next":
        this._commitProgress = null;
        await this._callWsAction({
          type: "cookidoo_mealplanner/select_week",
          offset_weeks: 1,
        });
        break;
      case "select-week":
        this._commitProgress = null;
        await this._callWsAction({
          type: "cookidoo_mealplanner/select_week",
          target_week_start: el.dataset.weekStart,
        });
        break;
      case "generate-week":
        await this._flushDirtyProfileIfNeeded();
        await this._callWsAction(
          {
            type: "cookidoo_mealplanner/generate_week",
            ...(this._state?.selected_week_start
              ? { target_week_start: this._state.selected_week_start }
              : {}),
          },
          "Neue Cookidoo-Vorschläge erstellt 🎲",
          90000
        );
        break;
      case "sync-recipes":
        await this._callWsAction(
          { type: "cookidoo_mealplanner/sync_recipes" },
          "Cookidoo-Favoriten synchronisiert ✓"
        );
        break;
      case "sync-fp-catalog": {
        const resp = await this._callWsAction(
          {
            type: "cookidoo_mealplanner/sync_flaschenpost_catalog",
            force: true,
          },
          null,
          120000
        );
        if (resp?.catalog) {
          this._showToast(
            `Flaschenpost-Katalog geladen: ${resp.catalog.product_count || 0} Artikel ✓`
          );
        }
        break;
      }
      case "recheck-stock":
        await this._callWsAction(
          { type: "cookidoo_mealplanner/recheck_stock" },
          "Flaschenpost-SKUs & Preise aktualisiert ✓",
          90000
        );
        break;
      case "toggle-day":
        await this._callWsAction({
          type: "cookidoo_mealplanner/toggle_day_slot",
          day_key: el.dataset.day,
        });
        break;
      case "swap-slot":
      case "reroll-suggestions":
        await this._flushDirtyProfileIfNeeded();
        await this._callWsAction({
          type: "cookidoo_mealplanner/swap_slot",
          day_key: el.dataset.day,
          mode: "smart",
          keep_suggestions: false,
        });
        break;
      case "pick-suggestion": {
        const dayKey = el.dataset.day;
        const recipeId = el.dataset.recipe;
        const slot = (this._state?.draft?.slots || []).find((s) => s.day_key === dayKey);
        if (slot?.recipe?.recipe_id === recipeId) {
          this._recipeModal = {
            recipe: slot.recipe,
            portions: slot.portions_override || slot.recipe.portions || 2,
          };
          this._render();
        } else if (dayKey && recipeId) {
          await this._callWsAction({
            type: "cookidoo_mealplanner/swap_slot",
            day_key: dayKey,
            mode: "search",
            recipe_id: recipeId,
            keep_suggestions: true,
          });
        }
        break;
      }
      case "trainer-filter":
        this._trainerFilter = el.dataset.filter || "loved";
        this._renderTrainerFragments();
        break;
      case "trainer-search":
        await this._runTrainerSearch();
        break;
      case "trainer-discover": {
        await this._flushDirtyProfileIfNeeded();
        this._trainerFilter = "unrated";
        const resp = await this._callWsAction({
          type: "cookidoo_mealplanner/discover_recipes",
          query: (this._trainerQuery || "").trim(),
          count: 16,
        });
        if (!resp) break;
        const cnt = resp?.discovered_count ?? 0;
        this._showToast(
          cnt > 0
            ? `${cnt} neue Cookidoo-Rezepte zum Bewerten geladen 🎲`
            : "Keine weiteren neuen Rezepte gefunden – versuche einen anderen Suchbegriff."
        );
        this._render();
        break;
      }
      case "trainer-rate": {
        const rid = el.dataset.recipe;
        const rating = el.dataset.rating || "love";
        const msg =
          rating === "love"
            ? "Als KI-Liebling gemerkt ❤️"
            : rating === "ban"
            ? "Rezept ausgeschlossen 🚫"
            : "Bewertung zurückgesetzt ✓";
        await this._callWsAction(
          {
            type: "cookidoo_mealplanner/rate_recipe",
            recipe_id: rid,
            rating,
          },
          msg
        );
        break;
      }
      case "learn-favorites": {
        const resp = await this._callWsAction(
          {
            type: "cookidoo_mealplanner/learn_profile_from_favorites",
            apply_changes: true,
          },
          "KI-Geschmacksprofil aus Favoriten trainiert 🧠"
        );
        if (resp?.insights) {
          this._trainerLastLearned = resp.insights;
          if (resp?.state?.profile) {
            this._profileDraft = cloneObj(resp.state.profile);
            this._profileDirty = false;
          }
          this._render();
        }
        break;
      }
      case "toggle-lock":
        await this._callWsAction({
          type: "cookidoo_mealplanner/toggle_lock_slot",
          day_key: el.dataset.day,
        });
        break;
      case "portions-dec":
      case "portions-inc": {
        const cur = Number(el.dataset.portions || 2);
        const next = action === "portions-inc" ? cur + 1 : cur - 1;
        await this._callWsAction({
          type: "cookidoo_mealplanner/set_slot_portions",
          day_key: el.dataset.day,
          portions: next,
        });
        break;
      }
      case "rate-love": {
        const isLoved = el.dataset.loved === "true";
        await this._callWsAction({
          type: "cookidoo_mealplanner/rate_recipe",
          recipe_id: el.dataset.recipe,
          rating: isLoved ? "neutral" : "love",
        });
        break;
      }
      case "rate-ban":
        await this._callWsAction(
          {
            type: "cookidoo_mealplanner/rate_recipe",
            recipe_id: el.dataset.recipe,
            rating: "ban",
          },
          "Rezept ausgeblendet & neues Gericht gewählt ✓"
        );
        break;
      case "unban-recipe":
        await this._callWsAction(
          {
            type: "cookidoo_mealplanner/rate_recipe",
            recipe_id: el.dataset.recipe,
            rating: "neutral",
          },
          "Rezept wieder erlaubt ✓"
        );
        break;
      case "open-picker":
        await this._openPicker(el.dataset.day, el.dataset.label);
        break;
      case "picker-chip": {
        if (!this._pickerModal) break;
        const ctype = el.dataset.chipType;
        const cval = el.dataset.chipValue;
        if (ctype === "max_time") {
          const num = Number(cval);
          this._pickerModal.maxActiveTime =
            Number(this._pickerModal.maxActiveTime) === num ? null : num;
        } else if (ctype === "category") {
          this._pickerModal.category =
            this._pickerModal.category === cval ? "" : cval;
        } else if (ctype === "favorites") {
          this._pickerModal.onlyFavorites = !this._pickerModal.onlyFavorites;
        }
        this._pickerModal.page = 0;
        await this._runPickerSearch();
        break;
      }
      case "picker-prev-page":
        if (this._pickerModal && this._pickerModal.page > 0) {
          this._pickerModal.page -= 1;
          await this._runPickerSearch();
        }
        break;
      case "picker-next-page":
        if (this._pickerModal && this._pickerModal.page + 1 < this._pickerModal.totalPages) {
          this._pickerModal.page += 1;
          await this._runPickerSearch();
        }
        break;
      case "pick-recipe": {
        const dayKey = this._pickerModal?.dayKey;
        const recipeId = el.dataset.recipe;
        this._pickerModal = null;
        if (dayKey && recipeId) {
          await this._callWsAction({
            type: "cookidoo_mealplanner/swap_slot",
            day_key: dayKey,
            mode: "search",
            recipe_id: recipeId,
            keep_suggestions: false,
          });
        }
        break;
      }
      case "open-recipe": {
        const slot = (this._state?.draft?.slots || []).find(
          (s) => s.day_key === el.dataset.day
        );
        if (slot?.recipe) {
          this._recipeModal = {
            recipe: slot.recipe,
            portions: slot.portions_override || slot.recipe.portions || 2,
          };
          this._render();
        }
        break;
      }
      case "edit-item": {
        const key = el.dataset.itemKey;
        const draft = this._state?.draft;
        let found = null;
        for (const bucket of ["to_buy", "pantry_check", "ignored"]) {
          found = (draft?.[bucket] || []).find((i) => i.item_key === key);
          if (found) break;
        }
        if (found) {
          this._editItemModal = {
            ...cloneObj(found),
            skuQuery: found.stock_product_name || found.product || found.canonical_name || "",
            skuResults: cloneObj(found.stock_alternatives || []),
            skuLoading: true,
          };
          this._render();
          await this._runSkuSearch();
        }
        break;
      }
      case "sku-search":
        await this._runSkuSearch();
        break;
      case "select-sku": {
        const root = this.shadowRoot;
        const em = this._editItemModal;
        const idx = Number(el.dataset.skuIdx);
        const cand = em?.skuResults?.[idx];
        if (!em || !cand || !root) break;
        const amount = Number(root.getElementById("edit-item-amount")?.value || em.amount);
        const unit = root.getElementById("edit-item-unit")?.value || em.unit;
        const payload = {
          type: "cookidoo_mealplanner/update_ingredient_mapping",
          item_key: em.item_key,
          amount: Number.isFinite(amount) ? amount : em.amount,
          unit,
          article_id: Number(cand.article_id),
          stock_product_name: String(cand.name || cand.stock_product_name || ""),
          not_available: false,
        };
        if (cand.price_eur !== null && cand.price_eur !== undefined) {
          payload.price_eur = Number(cand.price_eur);
        }
        if (cand.description) {
          payload.package_desc = String(cand.description);
        }
        if (Array.isArray(cand.categories) && cand.categories.length) {
          payload.categories = cand.categories.map((c) => String(c)).filter(Boolean);
        }
        this._editItemModal = null;
        await this._callWsAction(
          payload,
          `SKU #${payload.article_id} (${payload.stock_product_name}) gemerkt ✓`
        );
        break;
      }
      case "clear-sku-pin": {
        const em = this._editItemModal;
        if (!em) break;
        this._editItemModal = null;
        await this._callWsAction(
          {
            type: "cookidoo_mealplanner/update_ingredient_mapping",
            item_key: em.item_key,
            clear_sku: true,
          },
          "Automatische SKU-Zuordnung aktiviert 🔄"
        );
        break;
      }
      case "mark-not-available": {
        const em = this._editItemModal;
        if (!em) break;
        this._editItemModal = null;
        await this._callWsAction(
          {
            type: "cookidoo_mealplanner/update_ingredient_mapping",
            item_key: em.item_key,
            not_available: true,
          },
          "Als „Nicht bei Flaschenpost“ markiert 🚫"
        );
        break;
      }
      case "save-edit-item": {
        const root = this.shadowRoot;
        const em = this._editItemModal;
        if (!em || !root) break;
        const amount = Number(root.getElementById("edit-item-amount")?.value || em.amount);
        const unit = root.getElementById("edit-item-unit")?.value || em.unit;
        const category = root.getElementById("edit-item-category")?.value || "";
        const product = root.getElementById("edit-item-product")?.value || em.product;
        this._editItemModal = null;
        await this._callWsAction(
          {
            type: "cookidoo_mealplanner/update_ingredient_mapping",
            item_key: em.item_key,
            amount,
            unit,
            category,
            product,
          },
          "Flaschenpost-Zuordnung gespeichert ✓"
        );
        break;
      }
      case "close-modals":
        this._pickerModal = null;
        this._recipeModal = null;
        this._editItemModal = null;
        this._render();
        break;
      case "toggle-ignored":
        this._ignoredExpanded = !this._ignoredExpanded;
        this._render();
        break;
      case "commit-week":
        await this._commitWeek();
        break;
      // Profile Tab actions
      case "profile-toggle-day": {
        if (!this._profileDraft) break;
        const dk = el.dataset.day;
        const cur = new Set(this._profileDraft.active_weekdays || []);
        if (cur.has(dk) && cur.size > 1) cur.delete(dk);
        else cur.add(dk);
        this._profileDraft.active_weekdays = WEEKDAY_PILLS.map((d) => d.key).filter((k) =>
          cur.has(k)
        );
        this._profileDirty = true;
        this._render();
        break;
      }
      case "profile-toggle-category": {
        if (!this._profileDraft) break;
        const cat = el.dataset.category;
        if (!cat) break;
        const cur = new Set(this._profileDraft.preferred_categories || []);
        if (cur.has(cat)) cur.delete(cat);
        else cur.add(cat);
        this._profileDraft.preferred_categories = Array.from(cur);
        this._profileDirty = true;
        this._render();
        break;
      }
      case "run-crawl-batch":
      case "reset-crawl-batch": {
        await this._flushDirtyProfileIfNeeded();
        const isReset = action === "reset-crawl-batch";
        const batchSize = Number(
          this._crawlerDraft?.cron_batch_size ??
            this._state?.crawler?.config?.cron_batch_size ??
            20
        );
        const resp = await this._callWsAction(
          {
            type: "cookidoo_mealplanner/run_catalog_crawl",
            batch_size: batchSize,
            reset: isReset,
          },
          null,
          120000
        );
        if (resp) {
          const added = Number(resp.added_count ?? 0);
          const total = Number(resp.cache_count ?? 0);
          this._showToast(
            isReset
              ? `Katalog-Cursor zurückgesetzt · ${added} neue Rezepte geladen (${total} im Cache)`
              : `${added} neue Cookidoo-Rezepte geladen (${total} im Cache) 🗄️`
          );
        }
        break;
      }
      case "profile-portions-dec":
        if (this._profileDraft) {
          this._profileDraft.default_portions = Math.max(
            1,
            Number(this._profileDraft.default_portions || 2) - 1
          );
          this._profileDirty = true;
          this._render();
        }
        break;
      case "profile-portions-inc":
        if (this._profileDraft) {
          this._profileDraft.default_portions = Math.min(
            12,
            Number(this._profileDraft.default_portions || 2) + 1
          );
          this._profileDirty = true;
          this._render();
        }
        break;
      case "profile-cooldown-dec":
        if (this._profileDraft) {
          this._profileDraft.cooldown_weeks = Math.max(
            0,
            Number(this._profileDraft.cooldown_weeks ?? 6) - 1
          );
          this._profileDirty = true;
          this._render();
        }
        break;
      case "profile-cooldown-inc":
        if (this._profileDraft) {
          this._profileDraft.cooldown_weeks = Math.min(
            12,
            Number(this._profileDraft.cooldown_weeks ?? 6) + 1
          );
          this._profileDirty = true;
          this._render();
        }
        break;
      case "add-liked-tag": {
        const val = this.shadowRoot?.getElementById("input-liked-tag")?.value?.trim();
        if (val && this._profileDraft) {
          this._profileDraft.liked_tags = [...(this._profileDraft.liked_tags || []), val];
          this._profileDirty = true;
          this._render();
        }
        break;
      }
      case "remove-liked-tag":
        if (this._profileDraft) {
          this._profileDraft.liked_tags.splice(Number(el.dataset.idx), 1);
          this._profileDirty = true;
          this._render();
        }
        break;
      case "add-disliked": {
        const val = this.shadowRoot?.getElementById("input-disliked")?.value?.trim();
        if (val && this._profileDraft) {
          this._profileDraft.disliked_ingredients = [
            ...(this._profileDraft.disliked_ingredients || []),
            val,
          ];
          this._profileDirty = true;
          this._render();
        }
        break;
      }
      case "remove-disliked":
        if (this._profileDraft) {
          this._profileDraft.disliked_ingredients.splice(Number(el.dataset.idx), 1);
          this._profileDirty = true;
          this._render();
        }
        break;
      case "add-sub": {
        const orig = this.shadowRoot?.getElementById("input-sub-orig")?.value?.trim();
        const rep = this.shadowRoot?.getElementById("input-sub-rep")?.value?.trim();
        if (orig && rep && this._profileDraft) {
          this._profileDraft.substitutions = {
            ...(this._profileDraft.substitutions || {}),
            [orig]: rep,
          };
          this._profileDirty = true;
          this._render();
        }
        break;
      }
      case "remove-sub":
        if (this._profileDraft?.substitutions) {
          delete this._profileDraft.substitutions[el.dataset.key];
          this._profileDirty = true;
          this._render();
        }
        break;
      case "add-ignore": {
        const val = this.shadowRoot?.getElementById("input-pantry-ignore")?.value?.trim();
        if (val && this._pantryDraft) {
          this._pantryDraft.always_ignore = [...(this._pantryDraft.always_ignore || []), val];
          this._profileDirty = true;
          this._render();
        }
        break;
      }
      case "remove-ignore":
        if (this._pantryDraft) {
          this._pantryDraft.always_ignore.splice(Number(el.dataset.idx), 1);
          this._profileDirty = true;
          this._render();
        }
        break;
      case "move-to-check":
        if (this._pantryDraft) {
          const [moved] = this._pantryDraft.always_ignore.splice(Number(el.dataset.idx), 1);
          if (moved) this._pantryDraft.check_at_home.push(moved);
          this._profileDirty = true;
          this._render();
        }
        break;
      case "add-check": {
        const val = this.shadowRoot?.getElementById("input-pantry-check")?.value?.trim();
        if (val && this._pantryDraft) {
          this._pantryDraft.check_at_home = [...(this._pantryDraft.check_at_home || []), val];
          this._profileDirty = true;
          this._render();
        }
        break;
      }
      case "remove-check":
        if (this._pantryDraft) {
          this._pantryDraft.check_at_home.splice(Number(el.dataset.idx), 1);
          this._profileDirty = true;
          this._render();
        }
        break;
      case "move-to-ignore":
        if (this._pantryDraft) {
          const [moved] = this._pantryDraft.check_at_home.splice(Number(el.dataset.idx), 1);
          if (moved) this._pantryDraft.always_ignore.push(moved);
          this._profileDirty = true;
          this._render();
        }
        break;
      case "save-profile":
        await this._saveProfile(true, false);
        break;
      case "save-and-regenerate": {
        const resp = await this._saveProfile(false, true);
        if (resp) {
          this._activeTab = "week";
          this._render();
        }
        break;
      }
    }
  }
}

if (!customElements.get("cookidoo-mealplanner-card")) {
  customElements.define("cookidoo-mealplanner-card", CookidooMealplannerCard);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === "cookidoo-mealplanner-card")) {
  window.customCards.push({
    type: "cookidoo-mealplanner-card",
    name: "Cookidoo Mealplanner",
    description:
      "HelloFresh-style full-catalog meal planner for Cookidoo (Thermomix) with Flaschenpost shopping list integration",
    preview: true,
  });
}
