/**
 * Shared constants and pure formatting/helper utilities for Cookidoo Mealplanner Card.
 */

export const WEEKDAY_PILLS = [
  { key: "mon", short: "Mo", label: "Montag" },
  { key: "tue", short: "Di", label: "Dienstag" },
  { key: "wed", short: "Mi", label: "Mittwoch" },
  { key: "thu", short: "Do", label: "Donnerstag" },
  { key: "fri", short: "Fr", label: "Freitag" },
  { key: "sat", short: "Sa", label: "Samstag" },
  { key: "sun", short: "So", label: "Sonntag" },
];

export const QUICK_SEARCH_CHIPS = [
  { id: "fast", label: "⏱ Unter 25 Min.", type: "max_time", value: 25 },
  { id: "vegetarisch", label: "🥗 Vegetarisch", type: "category", value: "vegetarisch" },
  { id: "pasta_reis", label: "🍝 Pasta & Reis", type: "category", value: "pasta_reis" },
  { id: "fleisch", label: "🍖 Fleisch", type: "category", value: "fleisch" },
  { id: "fisch", label: "🐟 Fisch", type: "category", value: "fisch" },
  { id: "suppen", label: "🍲 Suppen", type: "category", value: "suppen" },
  { id: "favorites", label: "❤️ Nur Favoriten", type: "favorites", value: true },
];

export const COOKIDOO_CATEGORY_OPTIONS = [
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

export const PROFILE_WEIGHT_SLIDERS = [
  { key: "synergy_weight", label: "♻️ Zutaten-Synergie / Resteverwertung", defaultVal: 50 },
  { key: "diversity_weight", label: "🌈 Abwechslung der Gerichtstypen", defaultVal: 50 },
  { key: "loved_boost", label: "❤️ KI-Lieblinge bevorzugen", defaultVal: 60 },
  { key: "rating_weight", label: "⭐ Cookidoo-Sternebewertung gewichten", defaultVal: 50 },
  { key: "time_fit_weight", label: "⏱ Kochzeit-Budget einhalten", defaultVal: 50 },
  { key: "tag_weight", label: "🏷️ Tags, Kategorien & KI-Hinweis", defaultVal: 60 },
  { key: "out_of_stock_penalty_weight", label: "🛒 Ausverkaufte Flaschenpost-Artikel abwerten", defaultVal: 50 },
];

export function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function cloneObj(obj) {
  return JSON.parse(JSON.stringify(obj));
}

export function formatRating(rating, count) {
  if (rating === null || rating === undefined || Number.isNaN(Number(rating))) return "";
  const r = Number(rating).toFixed(1).replace(".", ",");
  const c = Number(count || 0);
  return c > 0 ? `⭐ ${r} (${c})` : `⭐ ${r}`;
}

export function formatEur(val) {
  if (val === null || val === undefined || val === "") return "";
  const n = Number(val);
  if (!Number.isFinite(n)) return "";
  return `${n.toFixed(2).replace(".", ",")} €`;
}

export function formatPackQty(val) {
  const n = Number(val);
  if (!Number.isFinite(n)) return "";
  if (Math.abs(n - Math.round(n)) < 1e-6) return String(Math.round(n));
  return String(Number(n.toFixed(2))).replace(".", ",");
}

export function formatCatalogSyncTime(isoStr) {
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

export function defaultCustomUnitForItem(item) {
  const u = String(item?.unit || "").trim().toLowerCase();
  if (u === "g" || u === "kg") return "g";
  if (u === "ml" || u === "l") return "ml";
  return "Stück";
}

export function matchCustomUnitEntry(entry, uiUnit) {
  const u = String(uiUnit || "").trim().toLowerCase();
  const norm = String(entry?.unit_normalized || "").trim().toLowerCase();
  const rawU = String(entry?.unit || "").trim().toLowerCase();
  if (u === "g") return norm === "weight_g" || rawU === "g";
  if (u === "ml") return norm === "volume_ml" || rawU === "ml";
  return norm === "unit" || ["stück", "stueck", "stk", "count", "unit"].includes(rawU);
}

export function parseSubstitutionRule(orig, val) {
  const origClean = String(orig || "").trim();
  if (val && typeof val === "object" && !Array.isArray(val)) {
    const target = String(val.target || val.replacement || origClean).trim() || origClean;
    const fromUnit = String(val.from_unit || "").trim().toLowerCase();
    const unit = String(val.unit || "").trim().toLowerCase();
    const rawAmt = val.amount;
    const amountNum =
      rawAmt !== null && rawAmt !== undefined && String(rawAmt).trim() !== ""
        ? Number(String(rawAmt).replace(",", "."))
        : null;
    const amount =
      amountNum !== null && Number.isFinite(amountNum) && amountNum > 0 ? amountNum : null;
    const isRich = Boolean(fromUnit || unit || amount !== null);
    return { orig: origClean, target, fromUnit, unit, amount, isRich };
  }
  const target = String(val || "").trim();
  return { orig: origClean, target, fromUnit: "", unit: "", amount: null, isRich: false };
}

export function findSubstitutionRule(substitutions, canonicalName, substitutionLabel = "") {
  if (!substitutions || typeof substitutions !== "object") return null;
  const candidates = [];
  const needle = String(canonicalName || "").trim().toLowerCase();
  if (needle) candidates.push(needle);
  if (substitutionLabel) {
    const leftRaw = String(substitutionLabel).split("→")[0] || "";
    const leftClean = leftRaw.replace(/\s*\((stk|g|ml)\)\s*$/i, "").trim().toLowerCase();
    if (leftClean && !candidates.includes(leftClean)) {
      candidates.push(leftClean);
    }
  }
  for (const cand of candidates) {
    for (const [orig, val] of Object.entries(substitutions)) {
      if (String(orig).trim().toLowerCase() === cand) {
        return parseSubstitutionRule(orig, val);
      }
    }
  }
  return null;
}

export function formatSubstitutionRuleSummary(rule) {
  const uLabel = (u) => (u === "stk" ? "Stück" : u);
  const leftSuffix = rule.fromUnit ? `wenn ${uLabel(rule.fromUnit)}` : "";
  const rightUnit = rule.unit || rule.fromUnit;
  let right = rule.target;
  if (rule.amount !== null && rightUnit) {
    right = `${formatPackQty(rule.amount)} ${uLabel(rightUnit)} ${rule.target}`;
  } else if (rule.amount !== null) {
    right = `${formatPackQty(rule.amount)} ${rule.target}`;
  } else if (rule.unit) {
    right = `(${uLabel(rule.unit)}) ${rule.target}`;
  }
  return { leftSuffix, right };
}

export function countCheckedShopping(draft) {
  if (!draft) return 0;
  let count = 0;
  for (const bucket of ["to_buy", "pantry_check", "ignored"]) {
    for (const item of draft[bucket] || []) {
      if (item.checked) count += 1;
    }
  }
  return count;
}
