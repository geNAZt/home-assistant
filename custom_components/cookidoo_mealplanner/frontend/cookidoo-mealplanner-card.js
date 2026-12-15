/**
 * Cookidoo Mealplanner - HelloFresh-style Weekly Meal Planner Card
 * Zero-build Vanilla ES Module Web Component for Home Assistant
 * Version: 1.7.1
 */

import {
  WEEKDAY_PILLS,
  cloneObj,
  countCheckedShopping,
  defaultCustomUnitForItem,
  esc,
  findSubstitutionRule,
  formatPackQty,
  matchCustomUnitEntry,
} from "./constants.js?v=1.7.1";
import { CARD_STYLES } from "./styles.js?v=1.7.1";
import {
  renderTabAudit,
  renderTabProfile,
  renderTabShop,
  renderTabTrainer,
  renderTabWeek,
  renderTrainerChipsHtml,
  renderTrainerResultsHtml,
} from "./render-tabs.js?v=1.7.1";
import {
  renderModals,
  renderPickerChipsHtml,
  renderPickerResultsHtml,
  renderSkuResultsHtml,
} from "./render-modals.js?v=1.7.1";

const VP_VISIBLE_STORAGE_KEY = "cookidoo_mealplanner.vp_visible";

class CookidooMealplannerCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._config = {};
    this._state = null;
    this._loading = true;
    this._busy = false;
    this._activeTab = "week"; // "week" | "shop" | "trainer" | "profile" | "audit"
    this._lastStatusStamp = null;

    // UI transient states
    this._toast = null;
    this._toastTimer = null;
    this._ignoredExpanded = false;
    this._vpCoveredExpanded = false;
    this._vpVisible = CookidooMealplannerCard._loadVpVisible();
    this._vpForm = { name: "", amount: "", unit: "g", deductReserve: true, availableNextWeek: false, sourceItemKey: null };
    this._addToCartChecked = false;
    this._commitProgress = null;
    this._stockChecking = false;
    this._autoStockCheckWeeks = new Set(); // week_start keys already auto-checked this session

    // Favorite Trainer tab state
    this._trainerFilter = "loved"; // "loved" | "favorites" | "unrated" | "banned" | "search"
    this._trainerQuery = "";
    this._trainerResults = [];
    this._trainerLoading = false;
    this._trainerSearchTimer = null;
    this._trainerLastLearned = null;

    // Audit tab state (LLM conversation log)
    this._auditData = null; // { entries, max_entries, llm_enabled, translation }
    this._auditLoading = false;
    this._auditFilter = "all"; // "all" | "errors" | <purpose>
    this._auditExpanded = new Set();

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
      ? `${statusEntity.state}|${statusEntity.last_updated}|${statusEntity.attributes?.is_ranking}|${statusEntity.attributes?.to_buy_count}|${statusEntity.attributes?.recipe_pool_size}|${statusEntity.attributes?.translated_count}|${statusEntity.attributes?.crawl_last_batch_new}|${statusEntity.attributes?.crawl_completed_passes}|${statusEntity.attributes?.cron_enabled}|${statusEntity.attributes?.fp_catalog_product_count}|${statusEntity.attributes?.fp_catalog_syncing}`
      : null;

    if (firstSet) {
      this._fetchState();
    } else if (statusStamp && statusStamp !== this._lastStatusStamp) {
      this._lastStatusStamp = statusStamp;
      if (!this._busy && !this._profileDirty) {
        this._fetchState(true);
      }
      if (this._activeTab === "audit") {
        this._fetchAuditLog(true);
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
    this._syncEditItemModalFromState();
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

  _renderToastHtml() {
    if (!this._toast) return "";
    return `<div class="toast ${this._toast.isError ? "error" : ""}">${esc(this._toast.msg)}</div>`;
  }

  _showToast(msg, isError = false) {
    this._toast = { msg, isError };
    if (this._toastTimer) clearTimeout(this._toastTimer);
    this._toastTimer = setTimeout(() => {
      this._toast = null;
      const host = this.shadowRoot?.getElementById("toast-host");
      if (host) {
        host.innerHTML = "";
      } else {
        this._render();
      }
    }, 3600);
    const host = this.shadowRoot?.getElementById("toast-host");
    if (host) {
      host.innerHTML = this._renderToastHtml();
    } else {
      this._render();
    }
  }

  /** Resolve the ISO week start a select_week payload will switch to. */
  _targetWeekStart(payload) {
    if (payload.target_week_start) return String(payload.target_week_start).slice(0, 10);
    const cur = this._state?.selected_week_start;
    if (!cur) return null;
    const d = new Date(`${cur}T00:00:00Z`);
    d.setUTCDate(d.getUTCDate() + 7 * Number(payload.offset_weeks || 0));
    return d.toISOString().slice(0, 10);
  }

  /** True if the backend will auto-plan the target week when it gets selected. */
  _willAutoPlanWeek(weekStart) {
    if (!weekStart) return false;
    const entry = (this._state?.available_weeks || []).find((w) => w.week_start === weekStart);
    if (entry) return Boolean(entry.auto_plan);
    const from = this._state?.auto_plan_from;
    return Boolean(from) && weekStart >= from;
  }

  /** Switch week; unplanned upcoming weeks are planned automatically by the backend. */
  async _selectWeek(payload) {
    this._commitProgress = null;
    const autoPlan = this._willAutoPlanWeek(this._targetWeekStart(payload));
    if (autoPlan) {
      this._showToast("📅 Woche wird automatisch geplant…");
    }
    await this._callWsAction(
      { type: "cookidoo_mealplanner/select_week", ...payload },
      autoPlan ? "Woche automatisch geplant 🎲" : null,
      autoPlan ? 120000 : 60000
    );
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


  async _recheckStock(successMsg) {
    this._stockChecking = true;
    try {
      return await this._callWsAction(
        { type: "cookidoo_mealplanner/recheck_stock" },
        successMsg,
        90000
      );
    } finally {
      this._stockChecking = false;
      this._render();
    }
  }

  /** True if the week's shopping list has items but no SKU check has ever run for it. */
  static _draftNeedsStockCheck(draft) {
    if (!draft || draft.status === "committed" || draft.stock_checked_at) return false;
    const items = [
      ...(draft.to_buy || []),
      ...(draft.pantry_check || []),
      ...(draft.ignored || []).filter((it) => it.checked),
    ];
    if (!items.length) return false;
    // Drafts from before `stock_checked_at` existed: a resolved price proves an earlier check
    return !items.some((it) => it.stock_price_eur !== null && it.stock_price_eur !== undefined);
  }

  /** Auto-runs the SKU check once per week when the shopping tab shows an unchecked list. */
  _maybeAutoCheckStock() {
    if (this._activeTab !== "shop" || this._busy || this._loading || !this._hass) return;
    const state = this._state;
    if (!state?.settings?.verify_warehouse_stock) return;
    const weekStart = String(state.draft?.week_start || state.selected_week_start || "");
    if (!weekStart || this._autoStockCheckWeeks.has(weekStart)) return;
    if (!CookidooMealplannerCard._draftNeedsStockCheck(state.draft)) return;
    this._autoStockCheckWeeks.add(weekStart);
    // Deferred so we never start a WS call from inside a running render
    setTimeout(() => {
      const stillRelevant =
        this._activeTab === "shop" &&
        !this._busy &&
        String(this._state?.draft?.week_start || this._state?.selected_week_start || "") === weekStart;
      if (!stillRelevant) {
        this._autoStockCheckWeeks.delete(weekStart);
        return;
      }
      this._recheckStock("Flaschenpost-SKUs automatisch geprüft ✓");
    }, 0);
  }

  static _loadVpVisible() {
    try {
      return window.localStorage?.getItem(VP_VISIBLE_STORAGE_KEY) !== "0";
    } catch (_err) {
      return true;
    }
  }

  _setVpVisible(visible) {
    this._vpVisible = Boolean(visible);
    try {
      window.localStorage?.setItem(VP_VISIBLE_STORAGE_KEY, this._vpVisible ? "1" : "0");
    } catch (_err) {
      // localStorage nicht verfügbar (z. B. Privatmodus) – Zustand gilt nur für diese Sitzung
    }
  }

  _findDraftItem(itemKey) {
    const draft = this._state?.draft;
    if (!draft || !itemKey) return null;
    for (const bucket of ["to_buy", "pantry_check", "ignored"]) {
      const hit = (draft[bucket] || []).find((i) => i.item_key === itemKey);
      if (hit) return hit;
    }
    return null;
  }

  _snapshotEditItemForm() {
    const em = this._editItemModal;
    const root = this.shadowRoot;
    if (!em || !root) return;
    const amtEl = root.getElementById("edit-item-amount");
    const unitEl = root.getElementById("edit-item-unit");
    const catEl = root.getElementById("edit-item-category");
    const prodEl = root.getElementById("edit-item-product");
    const skuSearchEl = root.getElementById("sku-search-input");
    const custAmtEl = root.getElementById("sku-custom-amount");
    const custUnitEl = root.getElementById("sku-custom-unit");
    const subFromUnitEl = root.getElementById("item-sub-from-unit");
    const subAmtEl = root.getElementById("item-sub-amount");
    const subUnitEl = root.getElementById("item-sub-unit");
    const subTargetEl = root.getElementById("item-sub-target");
    const vpAmtEl = root.getElementById("modal-vp-amount");
    const vpUnitEl = root.getElementById("modal-vp-unit");
    const vpResEl = root.getElementById("modal-vp-deduct-reserve");
    const vpNextEl = root.getElementById("modal-vp-next-week");
    if (amtEl) em.amount = amtEl.value;
    if (unitEl) em.unit = unitEl.value;
    if (catEl) em.category = catEl.value;
    if (prodEl) em.product = prodEl.value;
    if (skuSearchEl) em.skuQuery = skuSearchEl.value;
    if (custAmtEl) em.customAmountInput = custAmtEl.value;
    if (custUnitEl) em.customUnitInput = custUnitEl.value;
    if (subFromUnitEl) em.subFromUnit = subFromUnitEl.value;
    if (subAmtEl) em.subAmount = subAmtEl.value;
    if (subUnitEl) em.subUnit = subUnitEl.value;
    if (subTargetEl) em.subTarget = subTargetEl.value;
    if (vpAmtEl) em.vpAmountInput = vpAmtEl.value;
    if (vpUnitEl) em.vpUnitInput = vpUnitEl.value;
    if (vpResEl) em.vpDeductReserve = Boolean(vpResEl.checked);
    if (vpNextEl) em.vpAvailableNextWeek = Boolean(vpNextEl.checked);
  }

  _syncEditItemModalFromState() {
    const em = this._editItemModal;
    if (!em) return;
    const fresh = this._findDraftItem(em.item_key);
    if (!fresh) return;
    const stockFields = [
      "flaschenpost_item",
      "display_amount",
      "expected_leftover",
      "stock_status",
      "stock_article_id",
      "stock_product_name",
      "stock_price_eur",
      "stock_package_desc",
      "stock_package_weight_g",
      "stock_package_volume_ml",
      "stock_piece_count",
      "stock_custom_amounts",
      "stock_custom_unit_matched",
      "stock_packs",
      "stock_line_total_eur",
      "stock_delivered_display",
      "stock_image_url",
      "stock_product_url",
      "stock_categories",
      "stock_alternatives",
    ];
    for (const k of stockFields) {
      if (fresh[k] !== undefined) {
        em[k] = cloneObj(fresh[k]);
      }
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

  _renderSkuResultsFragment() {
    const container = this.shadowRoot?.getElementById("sku-results-container");
    if (container) {
      container.innerHTML = renderSkuResultsHtml(this);
    } else if (this._editItemModal) {
      this._render();
    }
  }

  _renderTrainerFragments() {
    const chipsContainer = this.shadowRoot?.getElementById("trainer-chips-container");
    if (chipsContainer) {
      chipsContainer.innerHTML = renderTrainerChipsHtml(this);
    }
    const resultsContainer = this.shadowRoot?.getElementById("trainer-results-container");
    if (resultsContainer) {
      resultsContainer.innerHTML = renderTrainerResultsHtml(this);
    } else {
      this._render();
    }
  }

  _renderPickerFragments() {
    const chipsContainer = this.shadowRoot?.getElementById("picker-chips-container");
    if (chipsContainer) {
      chipsContainer.innerHTML = renderPickerChipsHtml(this);
    }
    const resultsContainer = this.shadowRoot?.getElementById("picker-results-container");
    if (resultsContainer) {
      resultsContainer.innerHTML = renderPickerResultsHtml(this);
    } else {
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
      const vpDed = Number(res.virtual_pantry_deducted || 0);
      const vpAdd = Number(res.virtual_pantry_added || 0);
      const vpParts = [];
      if (vpDed > 0) vpParts.push(`${vpDed} verbraucht`);
      if (vpAdd > 0) vpParts.push(`${vpAdd} Reste vorgemerkt`);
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
          ...(vpParts.length
            ? [{ label: `🧊 Virtuelle Pantry aktualisiert (${vpParts.join(", ")}) ✓`, status: "done" }]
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

  async _fetchAuditLog(silent = false) {
    if (!this._hass || (this._auditLoading && silent)) return;
    this._auditLoading = true;
    if (!silent) this._render();
    try {
      this._auditData = await this._hass.callWS({ type: "cookidoo_mealplanner/get_llm_log" });
    } catch (err) {
      if (!silent) this._showToast(`LLM-Log konnte nicht geladen werden: ${err?.message || err}`, true);
    } finally {
      this._auditLoading = false;
      if (this._activeTab === "audit") this._render();
    }
  }

  async _saveLlmConfig(patch) {
    if (!this._hass) return;
    try {
      this._auditData = await this._hass.callWS({
        type: "cookidoo_mealplanner/update_llm_config",
        ...patch,
      });
      if ("paused" in patch) {
        this._showToast(patch.paused ? "LLM pausiert ⏸️" : "LLM fortgesetzt ▶️");
      } else {
        this._showToast("LLM-Cron aktualisiert ✓");
      }
    } catch (err) {
      this._showToast(`Fehler: ${err?.message || err}`, true);
    }
    this._render();
  }

  async _flushDirtyProfileIfNeeded() {
    if (this._profileDirty && this._profileDraft && this._pantryDraft) {
      await this._saveProfile(false, false);
    }
  }

  _render() {
    if (!this.shadowRoot) return;
    const checkedCount = countCheckedShopping(this._state?.draft);
    const lovedCount = (this._state?.profile?.loved_recipe_ids || []).length;
    const tabHtml =
      this._loading && !this._state
        ? `<div class="empty-state"><div class="big-emoji">⏳</div><strong>Lade Wochenplan…</strong></div>`
        : this._activeTab === "week"
        ? renderTabWeek(this)
        : this._activeTab === "shop"
        ? renderTabShop(this)
        : this._activeTab === "trainer"
        ? renderTabTrainer(this)
        : this._activeTab === "audit"
        ? renderTabAudit(this)
        : renderTabProfile(this);

    this.shadowRoot.innerHTML = `
      <style>${CARD_STYLES}</style>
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
            <button class="tab-btn ${this._activeTab === "audit" ? "active" : ""}" data-action="tab" data-tab="audit">
              🧾 Audit
            </button>
          </div>
          ${tabHtml}
        </div>
      </ha-card>
      ${renderModals(this)}
      <div id="toast-host">${this._renderToastHtml()}</div>
    `;
    this._maybeAutoCheckStock();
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
      } else if (act === "profile-vp-reserve") {
        const rpct = Number(val);
        this._profileDraft.virtual_pantry_reserve_pct = rpct;
        const lbl = root.querySelector('[data-slider-label="vp-reserve"]');
        if (lbl) lbl.textContent = `${rpct}%`;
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

      if (target.id === "vp-add-name") {
        this._vpForm.name = target.value;
        this._vpForm.sourceItemKey = null;
        return;
      }
      if (target.id === "vp-add-amount") {
        this._vpForm.amount = target.value;
        return;
      }

      if (this._editItemModal) {
        if (target.id === "edit-item-amount") { this._editItemModal.amount = target.value; return; }
        if (target.id === "edit-item-category") { this._editItemModal.category = target.value; return; }
        if (target.id === "edit-item-product") { this._editItemModal.product = target.value; return; }
        if (target.id === "sku-custom-amount") { this._editItemModal.customAmountInput = target.value; return; }
        if (target.id === "item-sub-amount") { this._editItemModal.subAmount = target.value; return; }
        if (target.id === "item-sub-target") { this._editItemModal.subTarget = target.value; return; }
        if (target.id === "modal-vp-amount") { this._editItemModal.vpAmountInput = target.value; return; }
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

      if (target.dataset?.action === "audit-llm-translation-cron") {
        this._saveLlmConfig({ translation_cron: target.value.trim() });
        return;
      }
      if (target.dataset?.action === "audit-llm-search-cron") {
        this._saveLlmConfig({ search_terms_cron: target.value.trim() });
        return;
      }

      if (target.id === "picker-rating-select") {
        if (!this._pickerModal) return;
        this._pickerModal.minRating = Number(target.value);
        this._pickerModal.page = 0;
        this._runPickerSearch();
        return;
      }

      if (target.id === "vp-add-unit") {
        this._vpForm.unit = target.value;
        return;
      }
      if (target.id === "vp-add-deduct-reserve") {
        this._vpForm.deductReserve = Boolean(target.checked);
        return;
      }
      if (target.id === "vp-add-next-week") {
        this._vpForm.availableNextWeek = Boolean(target.checked);
        return;
      }

      if (this._editItemModal) {
        if (target.id === "edit-item-unit") {
          this._editItemModal.unit = target.value;
          return;
        }
        if (target.id === "item-sub-from-unit") {
          this._editItemModal.subFromUnit = target.value;
          return;
        }
        if (target.id === "item-sub-unit") {
          this._editItemModal.subUnit = target.value;
          return;
        }
        if (target.id === "modal-vp-unit") {
          this._editItemModal.vpUnitInput = target.value;
          return;
        }
        if (target.id === "modal-vp-deduct-reserve") {
          this._editItemModal.vpDeductReserve = Boolean(target.checked);
          return;
        }
        if (target.id === "modal-vp-next-week") {
          this._snapshotEditItemForm();
          this._editItemModal.vpAvailableNextWeek = Boolean(target.checked);
          this._render();
          return;
        }
        if (target.id === "sku-custom-unit") {
          this._editItemModal.customUnitInput = target.value;
          const custList = Array.isArray(this._editItemModal.stock_custom_amounts)
            ? this._editItemModal.stock_custom_amounts
            : [];
          const hit = custList.find((ca) => matchCustomUnitEntry(ca, target.value));
          this._editItemModal.customAmountInput = hit?.amount !== undefined ? String(hit.amount) : "";
          this._render();
          return;
        }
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
        } else if (act === "profile-vp-auto-leftovers" && this._profileDraft) {
          this._profileDraft.virtual_pantry_auto_leftovers = Boolean(target.checked);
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
      "input-sub-amount": "add-sub",
      "input-sub-rep": "add-sub",
      "input-pantry-ignore": "add-ignore",
      "input-pantry-check": "add-check",
      "vp-add-name": "vp-save",
      "vp-add-amount": "vp-save",
      "modal-vp-amount": "modal-save-vp",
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

      if (target.id === "sku-custom-amount") {
        ev.preventDefault();
        const saveBtn = root.querySelector('[data-action="save-sku-custom-amount"]');
        if (saveBtn) this._handleAction("save-sku-custom-amount", saveBtn);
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
        if (nextTab === "audit") {
          this._fetchAuditLog(Boolean(this._auditData));
        }
        break;
      }
      case "audit-refresh":
        await this._fetchAuditLog();
        break;
      case "audit-filter":
        this._auditFilter = el.dataset.filter || "all";
        this._render();
        break;
      case "audit-toggle": {
        const id = String(el.dataset.id || "");
        if (this._auditExpanded.has(id)) this._auditExpanded.delete(id);
        else this._auditExpanded.add(id);
        this._render();
        break;
      }
      case "audit-clear": {
        if (!window.confirm("LLM-Log wirklich leeren?")) break;
        try {
          this._auditLoading = true;
          this._render();
          this._auditData = await this._hass.callWS({ type: "cookidoo_mealplanner/clear_llm_log" });
          this._auditExpanded.clear();
          this._showToast("LLM-Log geleert ✓");
        } catch (err) {
          this._showToast(`Fehler: ${err?.message || err}`, true);
        } finally {
          this._auditLoading = false;
          this._render();
        }
        break;
      }
      case "audit-refresh-search-terms": {
        try {
          const resp = await this._hass.callWS({ type: "cookidoo_mealplanner/refresh_search_terms" });
          if (resp?.search_terms) {
            if (!this._auditData) this._auditData = {};
            this._auditData.search_terms = resp.search_terms;
          }
          this._showToast(
            resp?.started
              ? "Suchbegriffe werden neu generiert 🔎"
              : "Suchbegriffe: bereits läuft oder LLM beschäftigt"
          );
          // Re-fetch shortly after kickoff so the status section shows fresh data.
          if (resp?.started) {
            setTimeout(() => {
              if (this._activeTab === "audit") this._fetchAuditLog(true);
            }, 6000);
          }
        } catch (err) {
          this._showToast(`Fehler: ${err?.message || err}`, true);
        }
        this._render();
        break;
      }
      case "audit-llm-toggle-pause": {
        await this._saveLlmConfig({ paused: !this._auditData?.llm_config?.paused });
        break;
      }
      case "audit-run-translation": {
        try {
          const resp = await this._hass.callWS({ type: "cookidoo_mealplanner/run_translation_sweep" });
          if (this._auditData && resp?.translation) this._auditData.translation = resp.translation;
          this._showToast(
            resp?.started
              ? "Hintergrund-Übersetzung gestartet 🌐"
              : "Übersetzung läuft bereits oder LLM ist gerade beschäftigt"
          );
        } catch (err) {
          this._showToast(`Fehler: ${err?.message || err}`, true);
        }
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
        await this._selectWeek({ offset_weeks: -1 });
        break;
      case "week-next":
        await this._selectWeek({ offset_weeks: 1 });
        break;
      case "select-week":
        await this._selectWeek({ target_week_start: el.dataset.weekStart });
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
        await this._recheckStock("Flaschenpost-SKUs & Preise aktualisiert ✓");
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
      case "vp-save": {
        const root = this.shadowRoot;
        const name = String(root?.getElementById("vp-add-name")?.value ?? this._vpForm.name ?? "").trim();
        const amtRaw = String(root?.getElementById("vp-add-amount")?.value ?? this._vpForm.amount ?? "")
          .replace(",", ".")
          .trim();
        const unit = root?.getElementById("vp-add-unit")?.value ?? this._vpForm.unit ?? "g";
        const deductReserveEl = root?.getElementById("vp-add-deduct-reserve");
        const deductReserve = deductReserveEl
          ? Boolean(deductReserveEl.checked)
          : Boolean(this._vpForm.deductReserve);
        const nextWeekEl = root?.getElementById("vp-add-next-week");
        const availableNextWeek = nextWeekEl
          ? Boolean(nextWeekEl.checked)
          : Boolean(this._vpForm.availableNextWeek);
        const sourceItemKey = availableNextWeek ? this._vpForm.sourceItemKey || null : null;
        if (!name) {
          this._showToast("Bitte eine Zutat angeben.", true);
          break;
        }
        const amt = Number(amtRaw);
        if (!amtRaw || !Number.isFinite(amt) || amt <= 0) {
          this._showToast("Bitte eine gültige Menge (> 0) eingeben.", true);
          break;
        }
        const resp = await this._callWsAction(
          {
            type: "cookidoo_mealplanner/save_virtual_pantry_item",
            name,
            amount: amt,
            unit,
            deduct_reserve: deductReserve,
            available_next_week: availableNextWeek,
            ...(sourceItemKey ? { source_item_key: sourceItemKey } : {}),
          },
          `„${name}“ in Virtueller Pantry gespeichert 🧊`
        );
        if (resp) {
          this._vpForm = {
            name: "",
            amount: "",
            unit: "g",
            deductReserve: true,
            availableNextWeek: false,
            sourceItemKey: null,
          };
          this._render();
        }
        break;
      }
      case "vp-inc":
      case "vp-dec": {
        const vpId = el.dataset.vpId;
        const curAmt = Number(el.dataset.vpAmount || 0);
        const unit = el.dataset.vpUnit || "g";
        const step = Number(el.dataset.vpStep || (unit === "stk" ? 1 : 50));
        if (!vpId) break;
        const rawNext = action === "vp-inc" ? curAmt + step : curAmt - step;
        const nextAmt = unit === "stk" ? Math.round(rawNext * 100) / 100 : Math.round(rawNext * 10) / 10;
        const minThresh = unit === "stk" ? 1 : 5;
        if (nextAmt < minThresh) {
          await this._callWsAction(
            {
              type: "cookidoo_mealplanner/delete_virtual_pantry_item",
              item_id: vpId,
            },
            "Aus Virtueller Pantry entfernt ✓"
          );
        } else {
          await this._callWsAction({
            type: "cookidoo_mealplanner/save_virtual_pantry_item",
            item_id: vpId,
            amount: nextAmt,
            unit,
            deduct_reserve: false,
          });
        }
        break;
      }
      case "vp-delete": {
        const vpId = el.dataset.vpId;
        if (!vpId) break;
        await this._callWsAction(
          {
            type: "cookidoo_mealplanner/delete_virtual_pantry_item",
            item_id: vpId,
          },
          "Vorratseintrag gelöscht ✓"
        );
        break;
      }
      case "vp-prefill-item": {
        const key = el.dataset.itemKey;
        const found = this._findDraftItem(key);
        if (!found) break;
        const elObj = found.expected_leftover;
        if (elObj) {
          this._vpForm = {
            name: elObj.canonical_name || found.canonical_name || "",
            amount: String(elObj.amount),
            unit: elObj.unit === "g" || elObj.unit === "ml" || elObj.unit === "stk" ? elObj.unit : "g",
            deductReserve: false,
            availableNextWeek: true,
            sourceItemKey: found.item_key || null,
          };
        } else {
          const u = found.unit === "g" || found.unit === "ml" || found.unit === "stk" ? found.unit : "stk";
          const a = Number(found.amount || 0) > 0 ? String(found.amount) : "1";
          this._vpForm = {
            name: found.canonical_name || "",
            amount: a,
            unit: u,
            deductReserve: true,
            availableNextWeek: false,
            sourceItemKey: null,
          };
        }
        // Formular muss sichtbar sein, damit die Menge direkt angepasst werden kann
        if (!this._vpVisible) this._setVpVisible(true);
        this._render();
        this._showToast(`„${this._vpForm.name}“ ins Vorrats-Formular übernommen 🧊`);
        requestAnimationFrame(() => {
          const amtEl = this.shadowRoot?.getElementById("vp-add-amount");
          if (amtEl) {
            amtEl.scrollIntoView({ behavior: "smooth", block: "center" });
            amtEl.focus();
            amtEl.select?.();
          }
        });
        break;
      }
      case "toggle-vp-covered":
        this._vpCoveredExpanded = !this._vpCoveredExpanded;
        this._render();
        break;
      case "toggle-vp-visible":
        this._setVpVisible(!this._vpVisible);
        this._render();
        break;
      case "modal-save-vp": {
        const root = this.shadowRoot;
        const em = this._editItemModal;
        if (!em || !root) break;
        this._snapshotEditItemForm();
        const amtRaw = String(root.getElementById("modal-vp-amount")?.value ?? em.vpAmountInput ?? "")
          .replace(",", ".")
          .trim();
        const unit = root.getElementById("modal-vp-unit")?.value ?? em.vpUnitInput ?? "g";
        const deductResEl = root.getElementById("modal-vp-deduct-reserve");
        const deductReserve = deductResEl ? Boolean(deductResEl.checked) : Boolean(em.vpDeductReserve);
        const nextWeekEl = root.getElementById("modal-vp-next-week");
        const availableNextWeek = nextWeekEl
          ? Boolean(nextWeekEl.checked)
          : Boolean(em.vpAvailableNextWeek);
        const sourceItemKey = availableNextWeek && em.item_key ? em.item_key : null;
        const amt = Number(amtRaw);
        if (!amtRaw || !Number.isFinite(amt) || amt <= 0) {
          this._showToast("Bitte eine gültige Vorrats-Menge (> 0) eingeben.", true);
          break;
        }
        const itemName = em.canonical_name || "";
        this._editItemModal = null;
        await this._callWsAction(
          {
            type: "cookidoo_mealplanner/save_virtual_pantry_item",
            name: itemName,
            amount: amt,
            unit,
            deduct_reserve: deductReserve,
            available_next_week: availableNextWeek,
            ...(sourceItemKey ? { source_item_key: sourceItemKey } : {}),
          },
          `„${itemName}“ in Virtuelle Pantry übernommen 🧊`
        );
        break;
      }
      case "move-item-pantry-check":
      case "move-item-to-buy": {
        const key = el.dataset.itemKey;
        const found = this._findDraftItem(key);
        if (!key) break;
        const nextBucket = action === "move-item-pantry-check" ? "pantry_check" : "to_buy";
        const itemLabel = found?.canonical_name || "Artikel";
        await this._callWsAction(
          {
            type: "cookidoo_mealplanner/update_ingredient_mapping",
            item_key: key,
            pantry_bucket: nextBucket,
          },
          nextBucket === "pantry_check"
            ? `„${itemLabel}“ in den Vorrats-Check verschoben 🏠`
            : `„${itemLabel}“ auf die Einkaufsliste verschoben 🛒`
        );
        break;
      }
      case "move-modal-pantry-check":
      case "move-modal-to-buy": {
        const em = this._editItemModal;
        if (!em) break;
        const nextBucket = action === "move-modal-pantry-check" ? "pantry_check" : "to_buy";
        const itemLabel = em.canonical_name || "Artikel";
        const key = em.item_key;
        this._editItemModal = null;
        await this._callWsAction(
          {
            type: "cookidoo_mealplanner/update_ingredient_mapping",
            item_key: key,
            pantry_bucket: nextBucket,
          },
          nextBucket === "pantry_check"
            ? `„${itemLabel}“ in den Vorrats-Check verschoben 🏠`
            : `„${itemLabel}“ auf die Einkaufsliste verschoben 🛒`
        );
        break;
      }
      case "save-item-replacement": {
        const root = this.shadowRoot;
        const em = this._editItemModal;
        if (!em || !root) break;
        this._snapshotEditItemForm();
        const origName = em.subOrigKey || em.canonical_name || "";
        const fromUnit = root.getElementById("item-sub-from-unit")?.value ?? em.subFromUnit ?? "";
        const unit = root.getElementById("item-sub-unit")?.value ?? em.subUnit ?? "";
        const targetRaw = String(root.getElementById("item-sub-target")?.value ?? em.subTarget ?? "").trim();
        const amtRaw = String(root.getElementById("item-sub-amount")?.value ?? em.subAmount ?? "").replace(",", ".").trim();
        let amount = null;
        if (amtRaw !== "") {
          const parsed = Number(amtRaw);
          if (!Number.isFinite(parsed) || parsed <= 0) {
            this._showToast("Bitte eine gültige Ziel-Menge (> 0) eingeben.", true);
            break;
          }
          amount = parsed;
        }
        const effTarget = targetRaw || origName;
        if (effTarget.toLowerCase() === origName.toLowerCase() && !unit && amount === null) {
          this._showToast("Bitte Ziel-Zutat, Ziel-Einheit oder Ziel-Menge angeben.", true);
          break;
        }
        this._editItemModal = null;
        await this._callWsAction(
          {
            type: "cookidoo_mealplanner/save_ingredient_replacement",
            original_name: origName,
            target_name: effTarget,
            from_unit: fromUnit,
            unit,
            amount,
          },
          `Ersetzung für „${origName}“ gespeichert 🔁`
        );
        break;
      }
      case "delete-item-replacement": {
        const em = this._editItemModal;
        if (!em) break;
        const origName = em.subOrigKey || em.canonical_name || "";
        this._editItemModal = null;
        await this._callWsAction(
          {
            type: "cookidoo_mealplanner/save_ingredient_replacement",
            original_name: origName,
            delete: true,
          },
          `Ersetzung für „${origName}“ entfernt ✓`
        );
        break;
      }
      case "edit-item": {
        const key = el.dataset.itemKey;
        const found = this._findDraftItem(key);
        if (found) {
          const defUnit = defaultCustomUnitForItem(found);
          const customArr = Array.isArray(found.stock_custom_amounts) ? found.stock_custom_amounts : [];
          const matchedCa = customArr.find((ca) => matchCustomUnitEntry(ca, defUnit));
          const initialCustomAmt =
            matchedCa?.amount !== undefined
              ? String(matchedCa.amount)
              : defUnit === "Stück" && Number(found.stock_piece_count || 1) > 1
              ? String(found.stock_piece_count)
              : "";
          const existingRule = findSubstitutionRule(
            this._state?.profile?.substitutions,
            found.canonical_name,
            found.substitution || ""
          );
          const defaultFromUnit =
            found.unit === "g" || found.unit === "ml" || found.unit === "stk" ? found.unit : "";
          const elObj = found.expected_leftover;
          const defaultVpUnit = elObj?.unit
            ? elObj.unit
            : found.unit === "g" || found.unit === "ml" || found.unit === "stk"
            ? found.unit
            : "stk";
          const defaultVpAmount =
            elObj?.amount !== undefined && elObj?.amount !== null
              ? String(elObj.amount)
              : Number(found.amount || 0) > 0
              ? String(found.amount)
              : "1";
          const defaultVpReserve = !Boolean(elObj);
          this._editItemModal = {
            ...cloneObj(found),
            skuQuery: found.stock_product_name || found.product || found.canonical_name || "",
            skuResults: cloneObj(found.stock_alternatives || []),
            skuLoading: true,
            customUnitInput: defUnit,
            customAmountInput: initialCustomAmt,
            subOrigKey: existingRule ? existingRule.orig : found.canonical_name || "",
            subFromUnit: existingRule ? existingRule.fromUnit : defaultFromUnit,
            subTarget: existingRule ? existingRule.target : found.canonical_name || "",
            subAmount: existingRule && existingRule.amount !== null ? String(existingRule.amount) : "",
            subUnit: existingRule ? existingRule.unit : "",
            hasExistingSub: Boolean(existingRule),
            vpAmountInput: defaultVpAmount,
            vpUnitInput: defaultVpUnit,
            vpDeductReserve: defaultVpReserve,
            vpAvailableNextWeek: Boolean(elObj),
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
        const skuName = String(cand.name || cand.stock_product_name || "");
        const payload = {
          type: "cookidoo_mealplanner/update_ingredient_mapping",
          item_key: em.item_key,
          amount: Number.isFinite(amount) ? amount : em.amount,
          unit,
          article_id: Number(cand.article_id),
          not_available: false,
        };
        this._editItemModal = null;
        await this._callWsAction(
          payload,
          `SKU #${payload.article_id}${skuName ? ` (${skuName})` : ""} gemerkt ✓`
        );
        break;
      }
      case "save-sku-custom-amount": {
        const root = this.shadowRoot;
        const em = this._editItemModal;
        const aid = Number(el.dataset.articleId || em?.stock_article_id);
        if (!em || !root || !Number.isFinite(aid) || aid <= 0) break;
        this._snapshotEditItemForm();
        const amtRaw = String(root.getElementById("sku-custom-amount")?.value ?? em.customAmountInput ?? "").replace(",", ".");
        const amt = Number(amtRaw);
        const custUnit = root.getElementById("sku-custom-unit")?.value || em.customUnitInput || "Stück";
        if (!Number.isFinite(amt) || amt <= 0) {
          this._showToast("Bitte eine gültige Menge pro Packung (> 0) eingeben.", true);
          break;
        }
        const resp = await this._callWsAction(
          {
            type: "cookidoo_mealplanner/set_sku_custom_amount",
            article_id: aid,
            amount: amt,
            unit: custUnit,
            product_name: em.stock_product_name || em.product || null,
          },
          `Packungsinhalt für #${aid} (${formatPackQty(amt)} ${custUnit}/Pkg.) gespeichert ✓`
        );
        if (resp?.state && this._editItemModal) {
          this._editItemModal.customUnitInput = custUnit;
          this._editItemModal.customAmountInput = String(amt);
          this._syncEditItemModalFromState();
          this._render();
          await this._runSkuSearch();
        }
        break;
      }
      case "delete-sku-custom-amount": {
        const em = this._editItemModal;
        const aid = Number(el.dataset.articleId || em?.stock_article_id);
        if (!em || !Number.isFinite(aid) || aid <= 0) break;
        this._snapshotEditItemForm();
        const custUnit = el.dataset.customUnit || null;
        const custIdRaw = el.dataset.customId;
        const payload = {
          type: "cookidoo_mealplanner/delete_sku_custom_amount",
          article_id: aid,
        };
        if (custUnit) payload.unit = custUnit;
        if (custIdRaw !== undefined && custIdRaw !== "") payload.id = Number(custIdRaw);
        const resp = await this._callWsAction(
          payload,
          `Packungsinhalt für #${aid} entfernt ✓`
        );
        if (resp?.state && this._editItemModal) {
          this._editItemModal.customAmountInput = "";
          this._syncEditItemModalFromState();
          this._render();
          await this._runSkuSearch();
        }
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
        const root = this.shadowRoot;
        const orig = root?.getElementById("input-sub-orig")?.value?.trim();
        const fromUnit = root?.getElementById("input-sub-from-unit")?.value || "";
        const amtRaw = String(root?.getElementById("input-sub-amount")?.value || "").replace(",", ".").trim();
        const toUnit = root?.getElementById("input-sub-unit")?.value || "";
        const repRaw = root?.getElementById("input-sub-rep")?.value?.trim();
        if (!this._profileDraft) break;
        if (!orig) {
          this._showToast("Bitte Original-Zutat angeben.", true);
          break;
        }
        let amt = null;
        if (amtRaw !== "") {
          const parsedAmt = Number(amtRaw);
          if (!Number.isFinite(parsedAmt) || parsedAmt <= 0) {
            this._showToast("Bitte eine gültige Ziel-Menge (> 0) eingeben.", true);
            break;
          }
          amt = parsedAmt;
        }
        const effTarget = repRaw || orig;
        if (effTarget.toLowerCase() === orig.toLowerCase() && !toUnit && amt === null) {
          this._showToast("Bitte Ziel-Zutat, Ziel-Einheit oder Ziel-Menge angeben.", true);
          break;
        }
        const subsMap = { ...(this._profileDraft.substitutions || {}) };
        const existingKey = Object.keys(subsMap).find(
          (k) => String(k).trim().toLowerCase() === orig.toLowerCase()
        );
        const targetKey = existingKey || orig;
        if (!fromUnit && !toUnit && amt === null) {
          subsMap[targetKey] = effTarget;
        } else {
          const rule = { target: effTarget };
          if (fromUnit) rule.from_unit = fromUnit;
          if (toUnit) rule.unit = toUnit;
          if (amt !== null) rule.amount = amt;
          subsMap[targetKey] = rule;
        }
        this._profileDraft.substitutions = subsMap;
        this._profileDirty = true;
        this._render();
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
