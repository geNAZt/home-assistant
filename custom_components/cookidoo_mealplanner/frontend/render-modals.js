/**
 * Modal rendering helpers for Cookidoo Mealplanner Card.
 */

import {
  QUICK_SEARCH_CHIPS,
  defaultCustomUnitForItem,
  esc,
  formatEur,
  formatPackQty,
  formatRating,
  matchCustomUnitEntry,
} from "./constants.js?v=1.6.4";

export function renderPickerChipsHtml(card) {
  const pm = card._pickerModal;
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

export function renderPickerResultsHtml(card) {
  const pm = card._pickerModal;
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

export function renderSkuResultsHtml(card) {
  const em = card._editItemModal;
  if (!em) return "";
  if (em.skuLoading) {
    return `<div class="pool-meta" style="padding:10px 0;">⏳ Durchsuche Flaschenpost-Sortiment…</div>`;
  }
  const list = em.skuResults || [];
  if (!list.length) {
    return `<div class="pool-meta" style="padding:10px 0;">Keine passenden Flaschenpost-Artikel gefunden. Suchbegriff anpassen oder als „Nicht bei Flaschenpost“ markieren.</div>`;
  }
  const activeAid =
    em.stock_article_id !== null && em.stock_article_id !== undefined
      ? Number(em.stock_article_id)
      : null;
  return `
      <div class="sku-picker-list">
        ${list
          .map((cand, idx) => {
            const aid = Number(cand.article_id);
            const isSelected = activeAid !== null && Number.isFinite(aid) && aid === activeAid;
            const avail = cand.is_available !== false;
            const totalEur = formatEur(cand.line_total_eur ?? cand.price_eur);
            const unitEur = formatEur(cand.price_eur);
            const cats = Array.isArray(cand.categories) ? cand.categories.filter(Boolean).join(" › ") : "";
            const img = cand.image_url;
            return `
              <button class="sku-option ${isSelected ? "selected" : ""} ${avail ? "" : "unavail"}"
                      data-action="select-sku"
                      data-sku-idx="${idx}"
                      ${card._busy ? "disabled" : ""}>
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
                  ${unitEur && cand.packs > 1 ? `<span class="sku-option-meta">${esc(unitEur)}/Pkg.</span>` : ""}
                  <span class="sku-avail-badge ${avail ? "ok" : "no"}">${avail ? (isSelected ? "✓ Aktiv" : "✓ Wählen") : "Ausverkauft"}</span>
                </div>
              </button>
            `;
          })
          .join("")}
      </div>
    `;
}

export function renderModals(card) {
  if (card._pickerModal) {
    const pm = card._pickerModal;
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
                ${renderPickerChipsHtml(card)}
              </div>
              <div id="picker-results-container">
                ${renderPickerResultsHtml(card)}
              </div>
            </div>
          </div>
        </div>
      `;
  }

  if (card._recipeModal) {
    const { recipe, portions } = card._recipeModal;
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

  if (card._editItemModal) {
    const em = card._editItemModal;
    const activeTotal = formatEur(em.stock_line_total_eur ?? em.stock_price_eur);
    const customList = Array.isArray(em.stock_custom_amounts) ? em.stock_custom_amounts : [];
    const selectedCustomUnit = em.customUnitInput || defaultCustomUnitForItem(em);
    const matchedCustomEntry = customList.find((ca) => matchCustomUnitEntry(ca, selectedCustomUnit));
    const fallbackPiecePrefill =
      selectedCustomUnit === "Stück" && Number(em.stock_piece_count || 1) > 1
        ? String(em.stock_piece_count)
        : "";
    const customAmtPrefill =
      em.customAmountInput !== undefined && em.customAmountInput !== null
        ? String(em.customAmountInput)
        : matchedCustomEntry?.amount !== undefined
        ? String(matchedCustomEntry.amount)
        : fallbackPiecePrefill;
    const customChipsHtml = customList.length
      ? `<div class="chips-wrap">${customList
          .map((ca) => {
            const qtyStr = formatPackQty(ca.amount);
            const uLabel = ca.unit || (ca.unit_normalized === "weight_g" ? "g" : ca.unit_normalized === "volume_ml" ? "ml" : "Stück");
            return `<span class="chip good">📏 ${esc(qtyStr)} ${esc(uLabel)} / Pkg. <button type="button" data-action="delete-sku-custom-amount" data-article-id="${esc(em.stock_article_id)}" data-custom-unit="${esc(ca.unit || "")}" ${ca.id !== undefined && ca.id !== null ? `data-custom-id="${esc(ca.id)}"` : ""} title="Gespeicherten Packungsinhalt löschen" ${card._busy ? "disabled" : ""}>✕</button></span>`;
          })
          .join("")}</div>`
      : Number(em.stock_piece_count || 1) > 1
      ? `<div class="pool-meta">ℹ️ Automatisch erkannt: ${esc(formatPackQty(em.stock_piece_count))} Stück pro Packung</div>`
      : "";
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
                  <button class="btn btn-sm" data-action="clear-sku-pin" ${card._busy ? "disabled" : ""}>🔄 Auto-Zuordnung</button>
                  <button class="btn btn-sm" data-action="mark-not-available" ${card._busy ? "disabled" : ""}>🚫 Nicht bei Flaschenpost</button>
                </div>
              </div>
              <div class="sku-custom-box">
                <div class="pool-meta"><strong>📦 Packungsinhalt für #${esc(em.stock_article_id)} festlegen</strong> (wird in Flaschenpost gespeichert)</div>
                ${customChipsHtml}
                <div class="inline-add">
                  <input type="number" step="any" min="0.01" id="sku-custom-amount"
                         value="${esc(customAmtPrefill)}"
                         placeholder="z. B. 25" style="width:105px" />
                  <select id="sku-custom-unit">
                    <option value="Stück" ${selectedCustomUnit === "Stück" ? "selected" : ""}>Stück / Pkg.</option>
                    <option value="g" ${selectedCustomUnit === "g" ? "selected" : ""}>g / Pkg.</option>
                    <option value="ml" ${selectedCustomUnit === "ml" ? "selected" : ""}>ml / Pkg.</option>
                  </select>
                  <button class="btn btn-sm" data-action="save-sku-custom-amount" data-article-id="${esc(em.stock_article_id)}" ${card._busy ? "disabled" : ""}>💾 Inhalt merken</button>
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
                <button class="btn btn-sm" data-action="clear-sku-pin" ${card._busy ? "disabled" : ""}>🔄 Auto-Zuordnung</button>
              </div>
            </div>
          `
        : `
            <div class="sku-active-box">
              <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
                <span class="pool-meta">🟡 Noch keine SKU fixiert – wähle unten ein Produkt oder markiere als nicht verfügbar.</span>
                <button class="btn btn-sm" data-action="mark-not-available" ${card._busy ? "disabled" : ""}>🚫 Nicht bei Flaschenpost</button>
              </div>
            </div>
          `;
    const isPantryCheck = em.pantry_bucket === "pantry_check";
    const reservePct = Number(card._state?.profile?.virtual_pantry_reserve_pct ?? 20);
    const elObj = em.expected_leftover;
    const vpAmtVal =
      em.vpAmountInput !== undefined && em.vpAmountInput !== null
        ? String(em.vpAmountInput)
        : elObj?.amount !== undefined && elObj?.amount !== null
        ? String(elObj.amount)
        : Number(em.amount || 0) > 0
        ? String(em.amount)
        : "1";
    const vpUnitVal =
      em.vpUnitInput ||
      elObj?.unit ||
      (em.unit === "g" || em.unit === "ml" || em.unit === "stk" ? em.unit : "stk");
    const vpDeductRes =
      em.vpDeductReserve !== undefined ? Boolean(em.vpDeductReserve) : !Boolean(elObj);
    const vpNextWeek =
      em.vpAvailableNextWeek !== undefined ? Boolean(em.vpAvailableNextWeek) : Boolean(elObj);

    return `
        <div class="modal-backdrop" data-action="close-modals">
          <div class="modal" style="max-width:580px" data-stop-prop="1">
            <div class="modal-header">
              <h3>✏️ Flaschenpost-SKU & Artikel anpassen</h3>
              <button class="btn btn-sm" data-action="close-modals">✕</button>
            </div>
            <div class="modal-body">
              <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
                <div class="field-label">Zutat: ${esc(em.canonical_name)}</div>
                ${
                  isPantryCheck
                    ? `<button class="btn btn-sm" data-action="move-modal-to-buy" ${card._busy ? "disabled" : ""}>🛒 Auf Einkaufsliste</button>`
                    : `<button class="btn btn-sm" data-action="move-modal-pantry-check" ${card._busy ? "disabled" : ""}>🏠 In Vorrats-Check</button>`
                }
              </div>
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
              <div class="sku-active-box" style="border-color:rgba(2,132,199,0.35);background:var(--mp-ice-soft);">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
                  <strong>🧊 Rest in Virtuelle Pantry übernehmen</strong>
                  ${elObj ? `<span class="vp-leftover-badge">♻️ Packungsrest: ${esc(elObj.display_amount)}</span>` : ""}
                </div>
                <div class="pool-meta">
                  ${
                    vpNextWeek
                      ? elObj
                        ? `Aus Packungsrest vorbelegt (${esc(elObj.reserve_pct)}% Reserve bereits abgezogen). Wird erst ab der Folgewoche als Vorrat gezählt – aktuelle Einkaufsliste bleibt unverändert.`
                        : `Wird erst ab der Folgewoche als Vorrat gezählt – aktuelle Einkaufsliste bleibt unverändert.`
                      : elObj
                      ? `Aus Packungsrest vorbelegt (${esc(elObj.reserve_pct)}% Reserve bereits abgezogen). Wird sofort als vorhandener Vorrat gezählt und von der aktuellen Einkaufsliste abgezogen.`
                      : `Speichert einen vorhandenen Rest von „${esc(em.canonical_name)}“ als Vorrat und zieht ihn sofort von der aktuellen Einkaufsliste ab.`
                  }
                </div>
                <div class="vp-form-row">
                  <input type="number" step="any" min="0.1" id="modal-vp-amount" value="${esc(vpAmtVal)}" style="width:105px" />
                  <select id="modal-vp-unit">
                    <option value="g" ${vpUnitVal === "g" ? "selected" : ""}>g</option>
                    <option value="ml" ${vpUnitVal === "ml" ? "selected" : ""}>ml</option>
                    <option value="stk" ${vpUnitVal === "stk" ? "selected" : ""}>Stück</option>
                  </select>
                  <label class="toggle-check-row" style="font-size:12px;">
                    <input type="checkbox" id="modal-vp-deduct-reserve" ${vpDeductRes ? "checked" : ""} />
                    <span>−${reservePct}% Reserve abziehen</span>
                  </label>
                  <label class="toggle-check-row" style="font-size:12px;" title="Erst für spätere Wochen verwenden – aktuelle Woche bleibt unverändert">
                    <input type="checkbox" id="modal-vp-next-week" ${vpNextWeek ? "checked" : ""} />
                    <span>⏭️ Erst ab Folgewoche</span>
                  </label>
                  <button class="btn btn-sm btn-primary" style="margin-left:auto;" data-action="modal-save-vp" ${card._busy ? "disabled" : ""}>
                    🧊 In Pantry speichern
                  </button>
                </div>
              </div>
              <div class="sku-active-box">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
                  <strong>🔁 Dauerhafte Ersetzung für „${esc(em.subOrigKey || em.canonical_name)}“</strong>
                  ${em.hasExistingSub ? `<span class="sub-rule-badge">✓ Regel aktiv</span>` : ""}
                </div>
                <div class="pool-meta">Gilt sofort und automatisch für zukünftige Rezepte (z. B. 1 Stück Ingwer → 5 g Ingwer, oder g → ml).</div>
                <div class="sub-form-grid">
                  <select id="item-sub-from-unit" title="Wann anwenden">
                    <option value="" ${em.subFromUnit === "" ? "selected" : ""}>Alle Einheiten</option>
                    <option value="stk" ${em.subFromUnit === "stk" ? "selected" : ""}>wenn Stück (stk)</option>
                    <option value="g" ${em.subFromUnit === "g" ? "selected" : ""}>wenn Gramm (g)</option>
                    <option value="ml" ${em.subFromUnit === "ml" ? "selected" : ""}>wenn Milliliter (ml)</option>
                  </select>
                  <span>→</span>
                  <input type="number" step="any" min="0.01" id="item-sub-amount" value="${esc(em.subAmount ?? "")}" placeholder="Menge (opt.)" style="width:110px" />
                  <select id="item-sub-unit" title="Ziel-Einheit">
                    <option value="" ${em.subUnit === "" ? "selected" : ""}>Einheit behalten</option>
                    <option value="g" ${em.subUnit === "g" ? "selected" : ""}>g</option>
                    <option value="ml" ${em.subUnit === "ml" ? "selected" : ""}>ml</option>
                    <option value="stk" ${em.subUnit === "stk" ? "selected" : ""}>Stück (stk)</option>
                  </select>
                  <input type="text" id="item-sub-target" style="flex:1;min-width:150px;" value="${esc(em.subTarget ?? em.canonical_name ?? "")}" placeholder="Ziel-Zutat (optional)" />
                </div>
                <div class="header-actions" style="justify-content:flex-end;">
                  ${
                    em.hasExistingSub
                      ? `<button class="btn btn-sm" data-action="delete-item-replacement" ${card._busy ? "disabled" : ""}>🗑️ Regel löschen</button>`
                      : ""
                  }
                  <button class="btn btn-sm btn-primary" data-action="save-item-replacement" ${card._busy ? "disabled" : ""}>
                    💾 Ersetzung speichern
                  </button>
                </div>
              </div>
              <label class="field-label">🔍 Exakte Flaschenpost-SKU suchen & dauerhaft verknüpfen</label>
              <div class="inline-add">
                <input type="text" id="sku-search-input" style="flex:1" value="${esc(em.skuQuery || "")}" placeholder="Produkt im Flaschenpost-Katalog suchen…" />
                <button class="btn btn-sm" data-action="sku-search" ${card._busy ? "disabled" : ""}>🔍 Suchen</button>
              </div>
              <div id="sku-results-container">
                ${renderSkuResultsHtml(card)}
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
