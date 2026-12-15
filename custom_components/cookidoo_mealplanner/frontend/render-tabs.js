/**
 * Tab view rendering helpers for Cookidoo Mealplanner Card.
 */

import {
  COOKIDOO_CATEGORY_OPTIONS,
  PROFILE_WEIGHT_SLIDERS,
  WEEKDAY_PILLS,
  countCheckedShopping,
  esc,
  formatCatalogSyncTime,
  formatEur,
  formatPackQty,
  formatRating,
  formatSubstitutionRuleSummary,
  parseSubstitutionRule,
} from "./constants.js?v=1.7.0";

export function renderWeekNavBar(card) {
  const state = card._state;
  const selectedWs = state?.selected_week_start || "";
  const weeks = state?.available_weeks || [];
  return `
      <div class="week-nav-bar">
        <button class="btn btn-sm" data-action="week-prev" ${card._busy ? "disabled" : ""} title="Eine Woche zurück">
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
                        ${card._busy ? "disabled" : ""}
                        title="${esc(w.week_label)}${w.planned_count ? ` (${w.planned_count} Gerichte)` : ""}">
                  <span>${icon}</span>
                  <span>${esc(w.week_label)}</span>
                </button>
              `;
            })
            .join("")}
        </div>
        <button class="btn btn-sm" data-action="week-next" ${card._busy ? "disabled" : ""} title="Eine Woche weiter (im Voraus planen)">
          Woche vor ▶
        </button>
      </div>
    `;
}

export function renderTabWeek(card) {
  const state = card._state;
  const draft = state?.draft;
  const favCount = state?.pool_stats?.favorites_count ?? 0;
  const cacheCount = state?.pool_stats?.cache_count ?? state?.pool_stats?.total ?? 0;
  const status = state?.status || "empty";
  const slots = draft?.slots || [];
  const weekTitleLabel = draft?.week_label || state?.selected_week_label || "";

  const isRanking = !!state?.is_ranking;
  const statusBadge =
    isRanking
      ? `<span class="status-pill rank-loading"><span class="spinner" aria-hidden="true"></span> KI bewertet Vorschläge…</span>`
      : status === "generating" || status === "syncing"
      ? `<span class="status-pill generating"><span class="spinner" aria-hidden="true"></span> Durchsuche Cookidoo-Katalog…</span>`
      : status === "committed"
      ? `<span class="status-pill committed">✅ Eingeplant auf Thermomix & Flaschenpost</span>`
      : status === "empty"
      ? `<span class="status-pill">➕ Noch nicht geplant</span>`
      : `<span class="status-pill draft">📝 Entwurf</span>`;

  const activeDayKeys = new Set(slots.map((s) => s.day_key));

  const headerHtml = `
      ${renderWeekNavBar(card)}
      <div class="week-header">
        <div class="week-title-group">
          <h2>${esc(card._config.title || "Unser Wochenplan")}${weekTitleLabel ? ` · ${esc(weekTitleLabel)}` : ""}</h2>
          <div class="week-meta">
            ${statusBadge}
            <span class="pool-meta">Cookidoo-Vollkatalog · ${favCount} Favoriten · ${cacheCount} Cache</span>
          </div>
        </div>
        <div class="header-actions">
          <button class="btn" data-action="sync-recipes" ${card._busy ? "disabled" : ""} title="Gespeicherte Cookidoo-Kollektionen & Favoriten neu laden">
            🔄 Favoriten-Sync
          </button>
          <button class="btn btn-primary" data-action="generate-week" ${card._busy ? "disabled" : ""}>
            ${card._busy ? (isRanking ? `<span class="spinner spinner-sm" aria-hidden="true"></span> Bewerte…` : "⏳ Erstelle…") : "🎲 Neue Vorschläge"}
          </button>
        </div>
      </div>
      <div class="day-strip">
        ${WEEKDAY_PILLS.map(
          (d) => `
          <button class="day-chip ${activeDayKeys.has(d.key) ? "active" : ""}"
                  data-action="toggle-day" data-day="${d.key}" ${card._busy ? "disabled" : ""}>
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
          <button class="btn btn-primary" data-action="generate-week" ${card._busy ? "disabled" : ""}>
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
                  slot.pantry_badge
                    ? `<span class="vp-pill">🧊 ${esc(slot.pantry_badge)}</span>`
                    : ""
                }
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
                            data-action="reroll-suggestions" data-day="${esc(slot.day_key)}" ${card._busy ? "disabled" : ""}>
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
                                  ${card._busy ? "disabled" : ""}>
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
                    <button class="btn btn-sm" data-action="swap-slot" data-day="${esc(slot.day_key)}" ${card._busy ? "disabled" : ""}>
                      🔄 Tauschen
                    </button>
                    <button class="btn btn-sm" data-action="open-picker" data-day="${esc(slot.day_key)}" data-label="${esc(slot.day_label)}" ${card._busy ? "disabled" : ""}>
                      🔍 Katalog durchsuchen
                    </button>
                  </div>
                  <div class="stepper">
                    <button data-action="portions-dec" data-day="${esc(slot.day_key)}" data-portions="${portions}" ${card._busy || portions <= 1 ? "disabled" : ""}>−</button>
                    <span>👥 ${portions} Port.</span>
                    <button data-action="portions-inc" data-day="${esc(slot.day_key)}" data-portions="${portions}" ${card._busy || portions >= 12 ? "disabled" : ""}>+</button>
                  </div>
                </div>
                <div class="controls-row">
                  <div class="controls-left">
                    <button class="btn btn-sm btn-icon ${slot.locked ? "locked" : ""}" data-action="toggle-lock" data-day="${esc(slot.day_key)}" ${card._busy ? "disabled" : ""}>
                      📌 ${slot.locked ? "Gepinnt" : "Behalten"}
                    </button>
                  </div>
                  <div class="controls-right">
                    <button class="btn btn-sm btn-icon ${isLoved ? "loved" : ""}" data-action="rate-love" data-recipe="${esc(rec.recipe_id)}" data-loved="${isLoved}" title="Merken / Favorit" ${card._busy ? "disabled" : ""}>
                      ${isLoved ? "❤️" : "🤍"} Merken
                    </button>
                    <button class="btn btn-sm btn-icon" data-action="rate-ban" data-recipe="${esc(rec.recipe_id)}" title="Nicht mehr vorschlagen" ${card._busy ? "disabled" : ""}>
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
  const checkedItems = countCheckedShopping(draft);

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

export function renderStockDot(card, item) {
  if (!card._state?.settings?.verify_warehouse_stock) return "";
  if (item.stock_status === "in_stock") {
    const totalVal = item.stock_line_total_eur ?? item.stock_price_eur;
    const totalStr = formatEur(totalVal);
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

export function renderIngredientRow(card, item) {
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
  const hasVpUsed = Number(item.virtual_pantry_used || 0) > 0 && item.virtual_pantry_used_display;
  const elObj = item.expected_leftover;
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
              ${hasVpUsed ? `<span class="vp-pill">🧊 −${esc(item.virtual_pantry_used_display)} aus Vorrat</span>` : ""}
              ${
                elObj
                  ? `<span class="vp-leftover-badge" title="Nach Kochen & ${esc(elObj.reserve_pct)}% Reserve ab Folgewoche automatisch verfügbar">♻️ +${esc(elObj.display_amount)} Rest (${esc(elObj.reserve_pct)}% Res.)</span>`
                  : ""
              }
            </div>
            ${planLine ? `<div class="sku-plan-line">${esc(planLine)}</div>` : ""}
            <div class="shop-sub">
              <span class="fp-chip">${esc(item.flaschenpost_item)}</span>
              ${(item.source_days || []).length ? `<span>(${esc(item.source_days.join(", "))})</span>` : ""}
              ${renderStockDot(card, item)}
            </div>
          </div>
        </label>
        <div class="shop-row-actions">
          ${
            item.pantry_bucket === "pantry_check"
              ? `<button class="btn btn-sm btn-icon" data-action="move-item-to-buy" data-item-key="${esc(item.item_key)}" title="Direkt auf Einkaufsliste verschieben" ${card._busy ? "disabled" : ""}>🛒</button>`
              : `<button class="btn btn-sm btn-icon" data-action="move-item-pantry-check" data-item-key="${esc(item.item_key)}" title="Direkt in Vorrats-Check verschieben" ${card._busy ? "disabled" : ""}>🏠</button>`
          }
          <button class="btn btn-sm btn-icon" data-action="vp-prefill-item" data-item-key="${esc(item.item_key)}" title="In Virtuelle Pantry übernehmen" ${card._busy ? "disabled" : ""}>
            🧊
          </button>
          <button class="btn btn-sm btn-icon" data-action="edit-item" data-item-key="${esc(item.item_key)}" title="Flaschenpost-SKU, Ersetzung & Zuordnung wählen">
            ✏️
          </button>
        </div>
      </div>
    `;
}

function buildVpUsageById(vpUsage) {
  const map = new Map();
  for (const u of vpUsage || []) {
    if (!u) continue;
    let remaining = Number(u.used_amount || 0);
    if (remaining <= 0) continue;
    const sources = Array.isArray(u.sources) ? u.sources : [];
    if (sources.length) {
      for (const src of sources) {
        if (remaining <= 0) break;
        const srcId = String(src.id || "");
        const cap = Number(src.amount || 0);
        const take = Math.min(remaining, cap > 0 ? cap : remaining);
        if (srcId && take > 0) {
          map.set(srcId, { used: take, unit: u.unit });
          remaining = Math.max(0, remaining - take);
        }
      }
    } else if (u.id) {
      map.set(String(u.id), { used: remaining, unit: u.unit });
    }
  }
  return map;
}

export function renderTabShop(card) {
  const draft = card._state?.draft;
  const listName = card._state?.settings?.target_list_name || "Mealplan";
  if (!draft || !(draft.slots || []).some((s) => s.recipe)) {
    return `
        ${renderWeekNavBar(card)}
        <div class="empty-state">
          <div class="big-emoji">🛒</div>
          <strong>Noch keine Zutaten geplant</strong>
          <button class="btn btn-primary" data-action="goto-week">Zurück zu „Unsere Woche“</button>
        </div>
      `;
  }

  const toBuy = draft.to_buy || [];
  const pantryCheck = draft.pantry_check || [];
  const pantryCovered = draft.pantry_covered || [];
  const ignored = draft.ignored || [];
  const checkedCount = countCheckedShopping(draft);
  const fpCatalog = card._state?.flaschenpost_catalog || {};
  const fpProdCount = Number(fpCatalog.product_count || 0);
  const fpSyncedLabel = formatCatalogSyncTime(fpCatalog.synced_at);
  const fpSyncing = Boolean(fpCatalog.is_syncing);
  const virtualPantry = card._state?.virtual_pantry || [];
  const vpUsageById = buildVpUsageById(draft.virtual_pantry_usage || []);
  const reservePct = Number(card._state?.profile?.virtual_pantry_reserve_pct ?? 20);
  const vpForm = card._vpForm || { name: "", amount: "", unit: "g", deductReserve: true, availableNextWeek: false, sourceItemKey: null };
  const vpVisible = card._vpVisible !== false;

  const checkedTotalEur = [...toBuy, ...pantryCheck, ...ignored].reduce((sum, it) => {
    if (!it.checked) return sum;
    const val = it.stock_line_total_eur ?? it.stock_price_eur;
    const n = Number(val);
    return Number.isFinite(n) ? sum + n : sum;
  }, 0);

  const progressHtml = card._commitProgress
    ? `
        <div class="progress-card">
          ${card._commitProgress.steps
            .map(
              (st) =>
                `<div class="progress-step ${st.status}">${esc(st.label)}</div>`
            )
            .join("")}
          ${
            card._commitProgress.error
              ? `<div style="color:var(--mp-red)">⚠️ ${esc(card._commitProgress.error)}</div>`
              : ""
          }
        </div>
      `
    : "";

  return `
      ${renderWeekNavBar(card)}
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
          <span class="pool-meta">Stand: ${esc(fpSyncedLabel)}${checkedTotalEur > 0 ? ` · Geschätzter Einkauf: ${esc(formatEur(checkedTotalEur))}` : ""}</span>
        </div>
        <div class="header-actions">
          <button class="btn btn-sm" data-action="sync-fp-catalog" ${card._busy || fpSyncing ? "disabled" : ""}>
            📦 Katalog laden
          </button>
          <button class="btn btn-sm" data-action="recheck-stock" ${card._busy ? "disabled" : ""}>
            ${card._stockChecking ? "⏳ SKUs werden geprüft…" : "🔄 SKUs prüfen"}
          </button>
        </div>
      </div>

      <div class="vp-card ${vpVisible ? "" : "vp-card-collapsed"}">
        <div class="vp-card-header">
          <div class="vp-card-title">
            <strong>🧊 Virtuelle Pantry (Resteverwertung · ${virtualPantry.length})</strong>
            ${
              vpVisible
                ? `<span class="pool-meta">Restmengen werden automatisch vom Einkauf abgezogen & bei Rezeptvorschlägen bevorzugt</span>`
                : `<span class="pool-meta">Ausgeblendet – Reste werden weiterhin vom Einkauf abgezogen</span>`
            }
          </div>
          <button class="btn btn-sm" data-action="toggle-vp-visible" aria-expanded="${vpVisible ? "true" : "false"}"
                  title="${vpVisible ? "Virtuelle Pantry ausblenden" : "Virtuelle Pantry einblenden"}">
            ${vpVisible ? "▲ Ausblenden" : "▼ Einblenden"}
          </button>
        </div>
        ${
          vpVisible
            ? `
        <div class="vp-form-row">
          <input type="text" id="vp-add-name" style="flex:1;min-width:155px;"
                 value="${esc(vpForm.name || "")}"
                 placeholder="Zutat / Rest (z. B. Schweinesteak, Sahne…)" />
          <input type="number" step="any" min="0.1" id="vp-add-amount" style="width:95px;"
                 value="${esc(vpForm.amount ?? "")}"
                 placeholder="Menge" />
          <select id="vp-add-unit">
            <option value="g" ${vpForm.unit === "g" ? "selected" : ""}>g</option>
            <option value="ml" ${vpForm.unit === "ml" ? "selected" : ""}>ml</option>
            <option value="stk" ${vpForm.unit === "stk" ? "selected" : ""}>Stück</option>
          </select>
          <label class="toggle-check-row" style="font-size:12px;">
            <input type="checkbox" id="vp-add-deduct-reserve" ${vpForm.deductReserve ? "checked" : ""} />
            <span>−${reservePct}% Reserve abziehen</span>
          </label>
          <label class="toggle-check-row" style="font-size:12px;" title="Erst für spätere Wochen verwenden – aktuelle Woche bleibt unverändert">
            <input type="checkbox" id="vp-add-next-week" ${vpForm.availableNextWeek ? "checked" : ""} />
            <span>⏭️ Erst ab Folgewoche</span>
          </label>
          <button class="btn btn-sm btn-primary" data-action="vp-save" ${card._busy ? "disabled" : ""}>
            + Vorrat speichern
          </button>
        </div>
        ${
          virtualPantry.length
            ? `
          <div style="display:flex;flex-direction:column;gap:6px;">
            ${virtualPantry
              .map((vp) => {
                const plannedUse = vpUsageById.get(String(vp.id || ""));
                const step = vp.unit === "stk" ? 1 : 50;
                const usedStr = plannedUse
                  ? `${formatPackQty(plannedUse.used)} ${plannedUse.unit === "stk" ? "Stk." : plannedUse.unit}`
                  : "";
                return `
                  <div class="vp-row">
                    <div class="shop-main">
                      <div class="shop-title">
                        <span><strong>${esc(vp.display_amount)}</strong> ${esc(vp.canonical_name || vp.name)}</span>
                        ${vp.source === "auto_pack" && !vp.manual_override ? `<span class="sub-rule-badge">🤖 Auto-Rest</span>` : ""}
                        ${vp.source_week_start ? `<span class="vp-pill" title="Erst nach Woche ab ${esc(vp.source_week_start)} nutzbar">⏭️ Nach ${esc(vp.source_week_start)}</span>` : ""}
                        ${vp.reserve_pct > 0 ? `<span class="pool-meta">(inkl. −${esc(vp.reserve_pct)}% Reserve)</span>` : ""}
                        ${usedStr ? `<span class="vp-pill">✓ −${esc(usedStr)} verplant</span>` : ""}
                      </div>
                      ${vp.note ? `<div class="pool-meta">${esc(vp.note)}</div>` : ""}
                    </div>
                    <div class="shop-row-actions">
                      <div class="stepper">
                        <button data-action="vp-dec" data-vp-id="${esc(vp.id)}" data-vp-amount="${esc(vp.amount)}" data-vp-unit="${esc(vp.unit)}" data-vp-step="${step}" ${card._busy ? "disabled" : ""} title="Vorrat verringern">−</button>
                        <span>${esc(vp.display_amount)}</span>
                        <button data-action="vp-inc" data-vp-id="${esc(vp.id)}" data-vp-amount="${esc(vp.amount)}" data-vp-unit="${esc(vp.unit)}" data-vp-step="${step}" ${card._busy ? "disabled" : ""} title="Vorrat erhöhen">+</button>
                      </div>
                      <button class="btn btn-sm btn-icon" data-action="vp-delete" data-vp-id="${esc(vp.id)}" title="Aus Virtueller Pantry entfernen" ${card._busy ? "disabled" : ""}>✕</button>
                    </div>
                  </div>
                `;
              })
              .join("")}
          </div>
        `
            : `<div class="pool-meta">Noch keine Reste gespeichert. Über „🧊“ an einer Zutat oder das Formular oben kannst du Reste für die nächsten Wochen vormerken.</div>`
        }
        `
            : ""
        }
      </div>

      <div class="shop-section">
        <div class="shop-section-header">
          <span>🛒 Kommt auf die Flaschenpost-Liste („${esc(listName)}“)</span>
          <span>${toBuy.filter((i) => i.checked).length} / ${toBuy.length}</span>
        </div>
        <div class="shop-list">
          ${
            toBuy.length
              ? toBuy.map((it) => renderIngredientRow(card, it)).join("")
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
              ? pantryCheck.map((it) => renderIngredientRow(card, it)).join("")
              : `<div class="shop-row"><span class="pool-meta">Keine Vorrats-Prüfartikel in dieser Woche.</span></div>`
          }
        </div>
      </div>

      ${
        pantryCovered.length
          ? `
        <div class="shop-section" style="border-color:rgba(2,132,199,0.35);">
          <button class="accordion-btn" data-action="toggle-vp-covered">
            <span>🧊 Vollständig durch Virtuelle Pantry gedeckt (${pantryCovered.length}: ${esc(
              pantryCovered
                .slice(0, 4)
                .map((i) => i.canonical_name)
                .join(", ")
            )}${pantryCovered.length > 4 ? "…" : ""})</span>
            <span>${card._vpCoveredExpanded ? "▲" : "▼"}</span>
          </button>
          ${
            card._vpCoveredExpanded
              ? `<div class="shop-list">${pantryCovered
                  .map(
                    (it) => `
                  <div class="shop-row">
                    <div class="shop-main">
                      <div class="shop-title">
                        <span>${it.display_amount ? `${esc(it.display_amount)} ` : ""}${esc(it.canonical_name)}</span>
                        <span class="vp-pill">🧊 −${esc(it.virtual_pantry_used_display)} komplett aus Vorrat</span>
                      </div>
                      <div class="shop-sub">
                        ${(it.source_days || []).length ? `<span>(${esc(it.source_days.join(", "))})</span>` : ""}
                      </div>
                    </div>
                  </div>
                `
                  )
                  .join("")}</div>`
              : ""
          }
        </div>
      `
          : ""
      }

      <div class="shop-section">
        <button class="accordion-btn" data-action="toggle-ignored">
          <span>🧂 Ausgeblendete Basis-Gewürze (${ignored.length} Basis-Zutaten: ${esc(
            ignored
              .slice(0, 4)
              .map((i) => i.canonical_name)
              .join(", ")
          )}${ignored.length > 4 ? "…" : ""})</span>
          <span>${card._ignoredExpanded ? "▲" : "▼"}</span>
        </button>
        ${
          card._ignoredExpanded
            ? `<div class="shop-list">${ignored.map((it) => renderIngredientRow(card, it)).join("")}</div>`
            : ""
        }
      </div>

      <div class="commit-box">
        <label class="commit-toggle">
          <input type="checkbox" data-action="toggle-add-to-cart" ${card._addToCartChecked ? "checked" : ""} />
          <span>🛒 Direkt mit „${esc(card._state?.settings?.every_week_list_name || "Every week")}“ in den Flaschenpost-Warenkorb legen</span>
        </label>
        <button class="btn btn-primary commit-cta" data-action="commit-week" ${card._busy || checkedCount === 0 ? "disabled" : ""}>
          ✅ Auf Thermomix planen & an Flaschenpost senden (${checkedCount})
        </button>
        ${progressHtml}
      </div>
    `;
}

export function renderTrainerChipsHtml(card) {
  const ps = card._state?.pool_stats || {};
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
  if (card._trainerQuery.trim() || card._trainerResults.length || card._trainerFilter === "search") {
    filters.push({ id: "search", label: `🔍 Suche (${card._trainerResults.length})` });
  }
  return `
      <div class="filter-chips">
        ${filters
          .map(
            (f) => `
          <button class="filter-chip ${card._trainerFilter === f.id ? "active" : ""}"
                  data-action="trainer-filter" data-filter="${esc(f.id)}">
            ${esc(f.label)}
          </button>
        `
          )
          .join("")}
      </div>
    `;
}

export function renderTrainerResultsHtml(card) {
  if (card._trainerFilter === "search" && card._trainerLoading) {
    return `<div class="pool-meta" style="margin-top:12px;">Durchsuche Cookidoo-Katalog…</div>`;
  }
  const ps = card._state?.pool_stats || {};
  const lovedSet = new Set(card._state?.profile?.loved_recipe_ids || []);
  const bannedSet = new Set(card._state?.profile?.banned_recipe_ids || []);

  let items = [];
  if (card._trainerFilter === "loved") items = ps.loved_recipes || [];
  else if (card._trainerFilter === "favorites") items = ps.favorite_recipes || [];
  else if (card._trainerFilter === "unrated") items = ps.unrated_recipes || [];
  else if (card._trainerFilter === "banned") items = ps.banned_recipes || [];
  else if (card._trainerFilter === "search") items = card._trainerResults || [];

  if (!items.length) {
    const emptyMsg =
      card._trainerFilter === "loved"
        ? "Noch keine ❤️ KI-Lieblinge markiert. Lade unten neue Cookidoo-Vorschläge oder suche oben nach euren Lieblingsgerichten!"
        : card._trainerFilter === "unrated"
        ? "Alle geladenen Entdeckungen sind bereits bewertet. Lade direkt frische Rezepte aus Cookidoo!"
        : card._trainerFilter === "search"
        ? "Keine Treffer gefunden. Versuche einen anderen Suchbegriff."
        : "In dieser Ansicht sind aktuell keine Rezepte vorhanden.";
    return `
        <div class="empty-state" style="margin-top:12px;">
          <div class="big-emoji">🎲</div>
          <div class="pool-meta">${esc(emptyMsg)}</div>
          <button class="btn btn-primary" data-action="trainer-discover" ${card._busy ? "disabled" : ""}>
            🎲 Neue Vorschläge von Cookidoo laden
          </button>
        </div>
      `;
  }

  const discoverStrip =
    card._trainerFilter === "unrated"
      ? `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-top:10px;flex-wrap:wrap;">
          <span class="pool-meta">${items.length} unbewertete Cookidoo-Rezepte zum Trainieren:</span>
          <button class="btn btn-sm" data-action="trainer-discover" ${card._busy ? "disabled" : ""}>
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
                            ${card._busy ? "disabled" : ""}>
                      ${isLoved ? "❤️ Liebling" : "🤍 Merken"}
                    </button>
                    <button class="btn btn-sm ${isBanned ? "active-ban" : ""}"
                            data-action="trainer-rate"
                            data-recipe="${esc(rid)}"
                            data-rating="${isBanned ? "neutral" : "ban"}"
                            ${card._busy ? "disabled" : ""}>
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

export function renderTabTrainer(card) {
  const profile = card._state?.profile || {};
  const lovedCount = (profile.loved_recipe_ids || []).length;
  const learnedHint = card._trainerLastLearned?.ai_hint || profile.ai_hint || "";
  const learnedTags = card._trainerLastLearned?.suggested_liked_tags || [];
  const crawler = card._state?.crawler || {};
  const cProg = crawler.progress || {};
  const cachedTotal = cProg.cached_recipes ?? card._state?.pool_stats?.cache_count ?? 0;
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
          <button class="btn" data-action="trainer-discover" ${card._busy ? "disabled" : ""} title="Frische, noch unbewertete Rezepte aus Cookidoo zum Bewerten laden">
            ${card._busy ? "⏳ Lädt…" : "🎲 Neue laden"}
          </button>
          <button class="btn btn-primary" data-action="learn-favorites" ${card._busy ? "disabled" : ""}>
            🧠 KI-Profil jetzt lernen (${lovedCount})
          </button>
        </div>
      </div>

      ${
        learnedHint || learnedTags.length
          ? `
        <div class="trainer-insight-box">
          <div><strong>🧠 Aktuelles KI-Geschmacksbild${card._trainerLastLearned?.trained_by === "llm" ? " (via KI gelernt)" : ""}:</strong></div>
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
               value="${esc(card._trainerQuery)}"
               placeholder="Cookidoo durchsuchen & sofort bewerten (z. B. Pasta, Suppe, Salat)…" />
        <button class="btn btn-sm btn-primary" data-action="trainer-search" ${card._busy ? "disabled" : ""}>
          🔍 Suchen
        </button>
      </div>

      <div id="trainer-chips-container">
        ${renderTrainerChipsHtml(card)}
      </div>
      <div id="trainer-results-container">
        ${renderTrainerResultsHtml(card)}
      </div>
    `;
}

export function renderTabProfile(card) {
  const profile = card._profileDraft;
  const pantry = card._pantryDraft;
  if (!profile || !pantry) return `<div>Lade Profil…</div>`;

  const activeDays = new Set(profile.active_weekdays || []);
  const prefCategories = new Set(profile.preferred_categories || []);
  const bannedRecipes = card._state?.pool_stats?.banned_recipes || [];
  const substitutions = Object.entries(profile.substitutions || {});
  const discoveryRatio = Number(profile.discovery_ratio ?? 80);
  const minRating = Number(profile.min_rating ?? 4.3);
  const minRatingCount = Number(profile.min_rating_count ?? 10);
  const preferredTm = String(profile.preferred_tm_version ?? "TM7");
  const mainCoursesOnly = profile.main_courses_only !== false;
  const maxSoups = Number(profile.max_soups_per_week ?? 1);
  const weekdayMin = Number(profile.max_active_minutes_weekday ?? 30);
  const weekendMin = Number(profile.max_active_minutes_weekend ?? 60);
  const vpReservePct = Number(profile.virtual_pantry_reserve_pct ?? 20);
  const vpAutoLeftovers = profile.virtual_pantry_auto_leftovers !== false;

  const crawler = card._state?.crawler || {};
  const cCfg = card._crawlerDraft || crawler.config || {};
  const cProg = crawler.progress || {};
  const cachedTotal = Number(cProg.cached_recipes ?? card._state?.pool_stats?.cache_count ?? 0);
  const maxCache = Number(cProg.max_cache_size ?? 200000);
  const estTotal = Number(cProg.estimated_total_hits ?? 0);
  const denom = estTotal > 0 ? Math.min(maxCache, estTotal) : maxCache;
  const pct = denom > 0 ? Math.min(100, Math.round((cachedTotal / denom) * 100)) : 0;
  const cronEnabled = Boolean(cCfg.cron_enabled ?? true);
  const cronInterval = Number(cCfg.cron_interval_minutes ?? 30);
  const cronBatch = Number(cCfg.cron_batch_size ?? 20);
  const crawlPerDay = cronInterval > 0 ? Math.round((1440 / cronInterval) * cronBatch) : 0;
  const crawlTarget = estTotal > 0 ? estTotal : 150000;
  const crawlEstDays = crawlPerDay > 0 ? (crawlTarget / crawlPerDay).toFixed(1) : "—";
  const intervalOptions = Array.from(new Set([1, 2, 5, 10, 15, 30, 60, 120, 360, cronInterval]))
    .filter((v) => Number.isFinite(v) && v >= 1)
    .sort((a, b) => a - b);
  const batchOptions = Array.from(new Set([10, 20, 50, 100, 200, 350, 500, 1000, cronBatch]))
    .filter((v) => Number.isFinite(v) && v >= 5)
    .sort((a, b) => a - b);

  return `
      <div class="week-header">
        <div class="week-title-group">
          <h2>Geschmacksprofil & Vorrat</h2>
          <div class="week-meta">
            <span class="pool-meta">Alle Filter, Biases und Gewichte sind frei konfigurierbar – Änderungen gelten sofort nach dem Speichern.</span>
          </div>
        </div>
        <div class="header-actions">
          <button class="btn" data-action="save-profile" ${card._busy ? "disabled" : ""}>
            💾 Speichern
          </button>
          <button class="btn btn-primary" data-action="save-and-regenerate" ${card._busy ? "disabled" : ""}>
            ${card._busy ? "⏳ Plant neu…" : "💾 Speichern & Woche neu planen"}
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
          <h3>🔁 Automatische Zutaten-Ersetzungen (Name, Einheit &amp; Menge)</h3>
          <div class="pool-meta">Ersetzt automatisch Zutatennamen, Einheiten (z. B. g → ml bei Flüssigkeiten) oder Stückzahlen (z. B. 1 Stück Ingwer → 5 g) für aktuelle und zukünftige Rezepte.</div>
          <div class="sub-table">
            ${substitutions
              .map(([orig, rep]) => {
                const rule = parseSubstitutionRule(orig, rep);
                const { leftSuffix, right } = formatSubstitutionRuleSummary(rule);
                return `
              <div class="sub-row">
                <div>
                  <strong>${esc(rule.orig)}</strong>
                  ${leftSuffix ? `<span class="sub-rule-badge">${esc(leftSuffix)}</span>` : ""}
                </div>
                <span>→</span>
                <span>${esc(right)}</span>
                <button class="btn btn-sm btn-icon" data-action="remove-sub" data-key="${esc(orig)}" title="Regel entfernen">✕</button>
              </div>
            `;
              })
              .join("")}
          </div>
          <div class="sub-form-grid">
            <input type="text" id="input-sub-orig" style="flex:1;min-width:150px;" placeholder="Zutat im Rezept (z. B. Ingwer, Weizenmehl)" />
            <select id="input-sub-from-unit" title="Quell-Einheit">
              <option value="">Alle Einheiten</option>
              <option value="stk">wenn Stück (stk)</option>
              <option value="g">wenn g</option>
              <option value="ml">wenn ml</option>
            </select>
            <span>→</span>
            <input type="number" step="any" min="0.01" id="input-sub-amount" placeholder="Menge (opt.)" style="width:110px;" />
            <select id="input-sub-unit" title="Ziel-Einheit">
              <option value="">Einheit behalten</option>
              <option value="g">g</option>
              <option value="ml">ml</option>
              <option value="stk">Stück (stk)</option>
            </select>
            <input type="text" id="input-sub-rep" style="flex:1;min-width:160px;" placeholder="Ziel-Zutat (leer = gleiche Zutat)" />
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
              ${intervalOptions.map(
                (m) => `<option value="${m}" ${cronInterval === m ? "selected" : ""}>Alle ${m} Min.</option>`
              ).join("")}
            </select>
          </div>
          <div class="field-row">
            <span class="field-label">Rezepte pro Batch</span>
            <select data-action="crawler-batch-size">
              ${batchOptions.map(
                (b) => `<option value="${b}" ${cronBatch === b ? "selected" : ""}>${b} Rezepte</option>`
              ).join("")}
            </select>
          </div>
          <div class="pool-meta">
            Durchsatz: ca. <strong>${crawlPerDay.toLocaleString("de-DE")}</strong> Rezepte/Tag (${crawlTarget.toLocaleString("de-DE")} in ~${crawlEstDays} Tagen). Cookidoo-Favoriten &amp; Profil-Listen werden immer zuerst synchronisiert.
          </div>
          <div class="header-actions">
            <button class="btn btn-primary" data-action="run-crawl-batch" ${card._busy || crawler.is_crawling ? "disabled" : ""}>
              ${crawler.is_crawling || card._busy ? "⏳ Lädt Katalog-Batch…" : "▶ Jetzt Batch laden"}
            </button>
            <button class="btn" data-action="reset-crawl-batch" ${card._busy || crawler.is_crawling ? "disabled" : ""}>
              ↻ Cursor zurücksetzen
            </button>
          </div>
        </div>

        <div class="profile-card">
          <h3>🧊 Virtuelle Pantry & Resteverwertung</h3>
          <div class="field-row">
            <span class="field-label">🧊 Vorrat-Reserve (%): <strong data-slider-label="vp-reserve">${vpReservePct}%</strong></span>
            <input type="range" min="0" max="50" step="5"
                   value="${vpReservePct}"
                   data-action="profile-vp-reserve" />
          </div>
          <div class="pool-meta">Sicherheitsreserve für Verschnitt/Schwund bei Packungsresten (z. B. 500 g − 150 g − 20% = 250 g nutzbar für nächste Woche).</div>
          <label class="toggle-check-row">
            <input type="checkbox" data-action="profile-vp-auto-leftovers" ${vpAutoLeftovers ? "checked" : ""} />
            <span>♻️ Flaschenpost-Packungsreste (&gt; ${vpReservePct}%) automatisch für Folgewoche übernehmen</span>
          </label>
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
          ${card._profileDirty ? "⚠️ Ungespeicherte Änderungen" : "✓ Profil aktuell"}
        </div>
        <div class="header-actions">
          <button class="btn" data-action="save-profile" ${card._busy ? "disabled" : ""}>
            💾 Speichern
          </button>
          <button class="btn btn-primary sticky-cta" data-action="save-and-regenerate" ${card._busy ? "disabled" : ""}>
            ${card._busy ? "⏳ Plant neu…" : "💾 Speichern & neue Vorschläge"}
          </button>
        </div>
      </div>
    `;
}

const AUDIT_PURPOSE_LABELS = {
  translate: "🌐 Übersetzung",
  expand_queries: "🔎 Suchbegriffe",
  rank_week: "🗓️ Wochen-Ranking",
  learn_profile: "✨ Profil lernen",
  normalize_ingredients: "🧂 Zutaten-Mapping",
  select_sku: "🛒 SKU-Auswahl",
  test_connection: "🔌 Verbindungstest",
  unknown: "❔ Sonstiges",
};

const AUDIT_STATUS_LABELS = {
  ok: "OK",
  http_error: "HTTP-Fehler",
  timeout: "Timeout",
  connection_error: "Verbindungsfehler",
  invalid_json: "Ungültiges JSON",
  empty: "Leere Antwort",
};

const AUDIT_STOP_REASONS = {
  user_activity: "pausiert (Planung/Sync aktiv)",
  llm_failing: "abgebrochen (LLM antwortet nicht korrekt)",
};

function auditPurposeLabel(purpose) {
  return AUDIT_PURPOSE_LABELS[purpose] || `❔ ${purpose || "Sonstiges"}`;
}

function formatAuditTime(ts) {
  if (!ts) return "–";
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return String(ts);
  return d.toLocaleString("de-DE", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function formatAuditDuration(ms) {
  const n = Number(ms || 0);
  if (n < 1000) return `${n} ms`;
  return `${(n / 1000).toFixed(1).replace(".", ",")} s`;
}

function prettyAuditText(text) {
  const raw = String(text ?? "");
  const trimmed = raw.trim();
  if (!trimmed || !(trimmed.startsWith("{") || trimmed.startsWith("["))) return raw;
  try {
    return JSON.stringify(JSON.parse(trimmed), null, 2);
  } catch (_err) {
    return raw;
  }
}

function renderSearchTermsStatus(st) {
  if (!st) return "";
  const generatedAt = st.generated_at ? formatAuditTime(st.generated_at) : null;
  const queries = (st.queries || []).filter(Boolean);
  const stale = st.is_stale ? `<span class="status-pill draft">veraltet</span>` : (queries.length ? `<span class="status-pill committed">aktuell</span>` : "");
  return `
      <div class="audit-translation">
        <div class="audit-translation-title">🔎 Suchbegriffe ${stale}</div>
        <div class="audit-translation-meta">
          ${queries.length ? `<span>${queries.map((q) => `<code>${esc(q)}</code>`).join(" · ")}</span>` : `<span>Noch keine Suchbegriffe generiert</span>`}
          <span>Letzte Regeneration: ${generatedAt ? esc(generatedAt) : "noch keiner"}${st.error ? ` · Fehler: ${esc(st.error)}` : ""}</span>
        </div>
      </div>
    `;
}

function renderAuditTranslationStatus(tr) {
  if (!tr) return "";
  const lastRun = tr.last_finished_at || tr.last_started_at;
  const stop = tr.last_stopped_reason ? AUDIT_STOP_REASONS[tr.last_stopped_reason] || tr.last_stopped_reason : "";
  return `
      <div class="audit-translation">
        <div class="audit-translation-title">
          🌐 Hintergrund-Übersetzung ${tr.is_running ? `<span class="status-pill generating">läuft…</span>` : ""}
        </div>
        <div class="audit-translation-meta">
          <span>alle ${esc(tr.interval_minutes)} Min · max. ${esc(tr.batch_size)} Rezepte pro Lauf</span>
          <span>Letzter Lauf: ${lastRun ? esc(formatAuditTime(lastRun)) : "noch keiner"}${
            lastRun
              ? ` · ${esc(tr.last_translated ?? 0)} übersetzt, ${esc(tr.last_failed ?? 0)} fehlgeschlagen`
              : ""
          }${stop ? ` · ${esc(stop)}` : ""}</span>
          <span>Übersetzte Rezepte im Cache: ${esc(tr.translated_count ?? 0)} · Seit Start übersetzt: ${esc(
            tr.total_translated ?? 0
          )}</span>
          <span>In Warteschlange: ${esc(tr.pending_queue ?? 0)} · Fehlgeschlagen (Retry nach ${esc(
            tr.retry_after_hours
          )} h): ${esc(tr.failed_in_cooldown ?? 0)}</span>
          ${tr.last_error ? `<span class="audit-error-text">Fehler: ${esc(tr.last_error)}</span>` : ""}
        </div>
      </div>
    `;
}

function renderAuditEntry(card, entry) {
  const id = String(entry.id);
  const expanded = card._auditExpanded.has(id);
  const ok = entry.status === "ok";
  const statusLabel = AUDIT_STATUS_LABELS[entry.status] || entry.status || "?";
  return `
      <div class="audit-entry ${ok ? "" : "is-error"} ${expanded ? "expanded" : ""}">
        <button class="audit-entry-head" data-action="audit-toggle" data-id="${esc(id)}">
          <span class="audit-time">${esc(formatAuditTime(entry.ts))}</span>
          <span class="audit-purpose">${esc(auditPurposeLabel(entry.purpose))}</span>
          <span class="audit-badge ${ok ? "ok" : "err"}">${esc(statusLabel)}${
            entry.http_status && !ok ? ` ${esc(entry.http_status)}` : ""
          }</span>
          <span class="audit-duration">${esc(formatAuditDuration(entry.duration_ms))}</span>
          <span class="audit-chevron">${expanded ? "▾" : "▸"}</span>
        </button>
        ${
          expanded
            ? `
          <div class="audit-entry-body">
            <div class="audit-kv"><strong>Modell:</strong> ${esc(entry.model || "–")} · <strong>Endpoint:</strong> ${esc(
                entry.endpoint || "–"
              )}${entry.http_status ? ` · <strong>HTTP:</strong> ${esc(entry.http_status)}` : ""}</div>
            ${entry.error ? `<div class="audit-kv audit-error-text"><strong>Fehler:</strong> ${esc(entry.error)}</div>` : ""}
            <div class="audit-block-label">System-Prompt</div>
            <pre class="audit-pre">${esc(entry.system_prompt || "")}</pre>
            <div class="audit-block-label">Anfrage</div>
            <pre class="audit-pre">${esc(prettyAuditText(entry.request))}</pre>
            <div class="audit-block-label">Antwort</div>
            <pre class="audit-pre">${entry.response ? esc(prettyAuditText(entry.response)) : "<em>(keine Antwort)</em>"}</pre>
          </div>
        `
            : ""
        }
      </div>
    `;
}

function renderLlmCronInput(action, current) {
  return `<input type="text" data-action="${action}" value="${esc(current || "")}" placeholder="*/10 * * * *" spellcheck="false" style="width:130px;font-family:monospace" title="Cron: Minute Stunde Tag Monat Wochentag, z.B. 0 3 * * * = täglich 03:00" />`;
}

function renderLlmControls(data, busy) {
  const cfg = data?.llm_config;
  if (!cfg) return "";
  const paused = Boolean(cfg.paused);
  return `
      <div class="audit-stats" style="align-items:center;gap:12px;flex-wrap:wrap">
        <button class="btn btn-sm ${paused ? "btn-primary" : ""}" data-action="audit-llm-toggle-pause" ${
          busy || !cfg.has_endpoint ? "disabled" : ""
        }>${paused ? "▶️ LLM fortsetzen" : "⏸️ LLM pausieren"}</button>
        ${paused ? `<span class="status-pill draft">LLM pausiert – keine neuen Anfragen</span>` : ""}
        <label class="pool-meta">Übersetzungs-Cron ${renderLlmCronInput("audit-llm-translation-cron", cfg.translation_cron)}</label>
        <label class="pool-meta">Suchbegriffe-Cron ${renderLlmCronInput("audit-llm-search-cron", cfg.search_terms_cron)}</label>
      </div>`;
}

export function renderTabAudit(card) {
  const data = card._auditData;
  const entries = data?.entries || [];
  const maxEntries = data?.max_entries ?? 100;
  const errors = entries.filter((e) => e.status !== "ok");
  const avgMs = entries.length
    ? Math.round(entries.reduce((sum, e) => sum + Number(e.duration_ms || 0), 0) / entries.length)
    : 0;
  const purposes = [...new Set(entries.map((e) => e.purpose || "unknown"))];
  const filter = card._auditFilter || "all";
  const visible =
    filter === "all"
      ? entries
      : filter === "errors"
      ? errors
      : entries.filter((e) => (e.purpose || "unknown") === filter);

  const filters = [
    { id: "all", label: `Alle (${entries.length})` },
    { id: "errors", label: `⚠️ Fehler (${errors.length})` },
    ...purposes.map((p) => ({
      id: p,
      label: `${auditPurposeLabel(p)} (${entries.filter((e) => (e.purpose || "unknown") === p).length})`,
    })),
  ];

  const busy = card._auditLoading;
  return `
      <div class="week-header">
        <div class="week-title-group">
          <h2>LLM-Audit</h2>
          <div class="week-meta">
            <span class="pool-meta">Die letzten ${esc(maxEntries)} Anfragen an das lokale LLM, inkl. Prompt, Anfrage und Antwort.</span>
            ${data && !data.llm_enabled && !data.llm_config?.paused ? `<span class="status-pill draft">Kein LLM konfiguriert</span>` : ""}
          </div>
        </div>
        <div class="header-actions">
          <button class="btn btn-sm" data-action="audit-refresh" ${busy ? "disabled" : ""}>🔄 Aktualisieren</button>
          <button class="btn btn-sm" data-action="audit-run-translation" ${
            busy || !data?.llm_enabled ? "disabled" : ""
          } title="Startet sofort einen Hintergrund-Übersetzungslauf">🌐 Jetzt übersetzen</button>
          <button class="btn btn-sm" data-action="audit-refresh-search-terms" ${
            busy || !data?.llm_enabled ? "disabled" : ""
          } title="Erzeugt Suchbegriffe sofort neu (hintergrundbasiert, ~6 Anfragen)">🔎 Suchbegriffe neu</button>
          <button class="btn btn-sm" data-action="audit-clear" ${busy || !entries.length ? "disabled" : ""}>🗑️ Leeren</button>
        </div>
      </div>

      ${renderLlmControls(data, busy)}

      ${renderAuditTranslationStatus(data?.translation)}

      ${renderSearchTermsStatus(data?.search_terms)}

      ${
        !data
          ? `<div class="empty-state"><div class="big-emoji">⏳</div><strong>Lade LLM-Log…</strong></div>`
          : `
        <div class="audit-stats">
          <div class="audit-stat"><span class="audit-stat-value">${esc(entries.length)}</span><span class="audit-stat-label">Anfragen</span></div>
          <div class="audit-stat ${errors.length ? "bad" : ""}"><span class="audit-stat-value">${
            entries.length ? Math.round((errors.length / entries.length) * 100) : 0
          }%</span><span class="audit-stat-label">Fehlerquote</span></div>
          <div class="audit-stat"><span class="audit-stat-value">${esc(formatAuditDuration(avgMs))}</span><span class="audit-stat-label">Ø Dauer</span></div>
        </div>
        <div class="filter-chips">
          ${filters
            .map(
              (f) => `
            <button class="filter-chip ${filter === f.id ? "active" : ""}" data-action="audit-filter" data-filter="${esc(f.id)}">
              ${esc(f.label)}
            </button>`
            )
            .join("")}
        </div>
        <div class="audit-list">
          ${
            visible.length
              ? visible.map((e) => renderAuditEntry(card, e)).join("")
              : `<div class="empty-state"><div class="big-emoji">🧾</div><strong>Keine Einträge</strong><div>Sobald das LLM angefragt wird, erscheinen die Konversationen hier.</div></div>`
          }
        </div>
      `
      }
    `;
}
