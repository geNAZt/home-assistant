"""Flaschenpost warehouse catalog sync, strict culinary SKU matching, and pack planning."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from functools import lru_cache
import logging
import math
import re
from typing import Any

from .normalizer import (
    format_amount_display,
    parse_ingredient_entry,
    resolve_flaschenpost_category,
)

_LOGGER = logging.getLogger(__name__)

# Top-level Flaschenpost categories relevant for home cooking & mealplanning
FOOD_TOP_CATEGORIES: set[str] = {
    "obst & gemüse",
    "frisch & fertig",
    "eier & molkerei",
    "käse",
    "fleisch & fisch",
    "backwaren",
    "kaffee & tee",
    "snacks & süßes",
    "kochen & vorrat",
    "tiefkühl",
    "limo & saft",
    "weine",
}

# Leaf subcategories to skip inside mixed top-level categories (e.g. Limo & Saft -> keep only Saft)
_SKIP_LEAF_SUBCATEGORIES: set[str] = {
    "cola & limo",
    "eistee & mate",
    "energy & sport",
    "schorlen & spritz",
    "cocktailzutaten & sirupe",
    "prickelnd",
    "kaffeevollautomat",
    "kaffeepads & kapseln",
}

# Non-food / wrong-aisle categories that must never match culinary ingredients
# unless explicitly requested by the ingredient text.
_HARD_REJECT_CATEGORIES: tuple[str, ...] = (
    "tierbedarf",
    "hund",
    "katze",
    "drogerie",
    "haushalt",
    "kosmetik",
    "hygiene",
    "reinigung",
    "tabak",
    "baby & kind",
    "babynahrung",
    "bier",
    "spirituosen",
)

_SWEET_SNACK_CATEGORIES: tuple[str, ...] = (
    "pudding, grieß & milchreis",
    "dessert",
    "desserts",
    "schokolade",
    "süßwaren",
    "süsswaren",
    "chips & tortilla",
    "knabbergebäck",
    "eiscreme",
    "stieleis",
    "waffeln & hörnchen",
    "kekse & gebäck",
    "kuchen & torten",
    "müsli & cerealien",
    "aufstrich süß",
)

_PROCESSED_DELI_CATEGORIES: tuple[str, ...] = (
    "wurst & aufschnitt",
    "geflügelaufschnitt",
    "fertiggerichte",
    "fleischsnacks",
    "feinkostsalate",
    "fischsalate",
    "salami",
)

_BAKERY_CATEGORIES: tuple[str, ...] = (
    "backwaren",
    "brötchen",
    "brot & brötchen",
    "croissants & plundern",
    "tiefkühlbackwaren",
)

_BEVERAGE_CATEGORIES: tuple[str, ...] = (
    "limo & saft",
    "cola & limo",
    "eistee & mate",
    "energy & sport",
    "schorlen & spritz",
    "wasser",
    "kaffee & tee",
    "tee",
    "kaffee",
    "bier",
    "spirituosen",
    "weine",
)

# Words in an ingredient that legitimately allow sweet/bakery/deli/drink/veggie aisles
_SWEET_TRIGGERS = (
    "pudding",
    "milchreis",
    "schokolade",
    "kuvertüre",
    "keks",
    "kekse",
    "löffelbiskuit",
    "eis",
    "spekulatius",
    "nutella",
    "konfitüre",
    "marmelade",
    "honig",
    "ahornsirup",
    "zucker",
    "kakaopulver",
    "kakao",
    "müsli",
    "haferflocken",
    "cornflakes",
    "tortilla",
    "chips",
    "nachos",
)

_DELI_TRIGGERS = (
    "aufschnitt",
    "wurst",
    "schinken",
    "kochschinken",
    "serranoschinken",
    "parmaschinken",
    "speck",
    "bacon",
    "salami",
    "bratwurst",
    "wiener",
    "bockwurst",
    "fleischwurst",
    "mortadella",
    "lyoner",
    "leberkäse",
    "chorizo",
    "fertig",
)

_BAKERY_TRIGGERS = (
    "brot",
    "broetchen",
    "brötchen",
    "toast",
    "baguette",
    "ciabatta",
    "focaccia",
    "tortilla",
    "wrap",
    "wraps",
    "pita",
    "naan",
    "bun",
    "buns",
    "semmel",
    "semmeln",
    "paniermehl",
    "semmelbrösel",
    "croissant",
    "brezel",
    "laugen",
    "teig",
    "blätterteig",
    "pizzateig",
    "hefeteig",
    "knäckebrot",
)

_BEVERAGE_TRIGGERS = (
    "saft",
    "orangensaft",
    "apfelsaft",
    "limettensaft",
    "zitronensaft",
    "traubensaft",
    "wein",
    "weisswein",
    "weißwein",
    "rotwein",
    "prosecco",
    "sekt",
    "bier",
    "malzbier",
    "espresso",
    "kaffee",
    "tee",
    "brühe",
    "bruehe",
    "fond",
)

_SOY_PROCESSED_WORDS = (
    "pudding",
    "tofu",
    "schnitzel",
    "nuggets",
    "burger",
    "bratling",
    "drink",
    "milch",
    "joghurt",
    "dessert",
    "sahne",
    "cuisine",
    "flock",
    "geschnetzeltes",
)

_SYNONYM_GROUPS: list[tuple[str, ...]] = [
    ("sojasprossen", "mungobohnensprossen", "sojabohnenkeimlinge", "bohnensprossen"),
    ("fruehlingszwiebeln", "fruehlingszwiebel", "lauchzwiebeln", "lauchzwiebel", "bundzwiebeln"),
    ("karotten", "karotte", "moehren", "moehre", "mohrrueben", "mohrruebe"),
    ("kartoffeln", "kartoffel", "speisekartoffeln"),
    ("suesskartoffeln", "suesskartoffel", "batate"),
    ("schlagsahne", "sahne", "rahm"),
    ("speisequark", "quark", "magerquark"),
    ("creme fraiche", "crème fraîche", "creme fraiche"),
    ("haehnchenbrustfilet", "haehnchenbrust filet", "haehnchenbrust", "haehnchenfilet", "haehnchen brustfilet", "haehnchen innenfilet"),
    ("putenbrust", "putenschnitzel", "putenbrustfilet", "puten schnitzel"),
    ("rinderhackfleisch", "rinderhack", "hackfleisch rind"),
    ("hackfleisch", "rinderhackfleisch", "schweinehackfleisch", "hackfleisch gemischt"),
    ("stueckige tomaten", "gehackte tomaten", "tomaten stueckig", "tomaten gehackt", "polpa"),
    ("passierte tomaten", "passata"),
    ("champignons", "champignon"),
    ("salatgurke", "gurke", "schlangengurke"),
    ("lauch", "porree"),
    ("weisskohl", "weißkohl"),
    ("spitzkohl", "spitzkohl"),
    ("rotkohl", "rotkraut", "blaukraut"),
    ("kichererbsen", "kichererbse"),
    ("kidneybohnen", "kidney bohnen"),
    ("hirtenkaese", "feta", "schafskaese"),
    ("feta", "hirtenkaese", "schafskaese"),
    ("paprika", "spitzpaprika", "paprikamix", "paprika rot", "paprika gelb"),
    ("nudeln", "pasta", "spaghetti", "penne", "fusilli", "tagliatelle", "farfalle"),
    ("lachsfilet", "lachs", "wildlachsfilet"),
    ("garnelen", "shrimps", "king prawns", "riesengarnelen"),
    ("olivenoel", "olivenöl", "oliven oel"),
    ("rapsoel", "rapsöl", "raps oel"),
    ("sonnenblumenoel", "sonnenblumenöl"),
    ("sesamoel", "sesamöl"),
    ("gemuesebruehe", "gemüsebrühe"),
    ("huehnerbruehe", "hühnerbrühe", "gefluegelbruehe"),
    ("rinderbruehe", "rinderfond"),
    ("sojasauce", "sojasosse", "soy sauce", "tamari"),
    ("suesskartoffel", "süßkartoffel"),
    ("chili", "chilischote", "peperoni", "chili schote"),
    ("limetten", "limette"),
    ("zitronen", "zitrone"),
]

# German compound suffixes that change the culinary identity if mismatched
# e.g. "Zimt" != "Zimtschnecke", "Limette" != "Limettenlimonade" / "Limettenkeks"
_BAKERY_DISH_MARKERS = (
    "schnecke",
    "schnecken",
    "kuchen",
    "torte",
    "muffin",
    "cookie",
    "keks",
    "kekse",
    "gebäck",
    "gebaeck",
    "waffel",
    "crepe",
    "pfannkuchen",
    "milchreis",
    "grießbrei",
    "griessbrei",
    "pudding",
    "eis",
    "sorbet",
    "riegel",
    "bonbon",
    "knusperkeks",
    "limonade",
    "limo",
    "brause",
    "chips",
    "aufschnitt",
    "fertiggericht",
    "snackbox",
    "knuspersnack",
)

_PREPARED_MEAT_MARKERS = (
    "aufschnitt",
    "in streifen",
    "gegart",
    "paniert",
    "cordon bleu",
    "nuggets",
    "salat",
    "snack",
    "würstchen",
    "wuerstchen",
    "wurst",
)

_FRESH_PRODUCE_AND_SPICE_MODIFIERS = (
    "blätter",
    "blaetter",
    "pfeffer",
    "sprossen",
    "keimlinge",
    "gras",
    "pasten",
    "paste",
    "sauce",
    "sosse",
    "essig",
    "öl",
    "oel",
    "saft",
    "schale",
    "pulver",
    "stange",
    "stangen",
    "mehl",
    "stärke",
    "staerke",
    "flocken",
    "kerne",
    "samen",
    "nüsse",
    "nuesse",
    "nuss",
    "beeren",
    "pilze",
    "bohnen",
    "linsen",
    "erbsen",
    "kohl",
    "filet",
    "brust",
    "schnitzel",
    "steak",
    "keule",
    "hack",
    "fleisch",
    "mark",
    "käse",
    "kaese",
    "zucker",
    "salz",
    "schote",
    "schoten",
    "zwiebel",
    "zwiebeln",
    "milch",
    "creme",
    "joghurt",
    "rahm",
    "reis",
    "nudel",
    "nudeln",
)

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_COMPACT_SEP_RE = re.compile(r"[\s\-]+")

_STOP_QUERY_TOKENS: frozenset[str] = frozenset(
    {"fuer", "mit", "und", "ohne", "frisch", "frische", "frischer", "bio", "natur", "fein", "feine", "klein", "gross"}
)

_RAW_FRESH_AISLE_NAMES: frozenset[str] = frozenset(
    {
        "obst & gemüse",
        "gemüse",
        "salat",
        "kräuter",
        "sprossen",
        "fleisch & fisch",
        "fleisch",
        "geflügel",
        "fisch & meeresfrüchte",
        "gewürze",
        "eier & molkerei",
        "käse",
        "reis & getreide",
        "nudeln & kartoffelprodukte",
        "obst- & gemüsekonserven",
    }
)


@lru_cache(maxsize=8192)
def _norm_de(text: str) -> str:
    """Lowercase and normalize German umlauts/punctuation for matching."""
    out = str(text or "").strip().lower()
    return (
        out.replace("ä", "ae")
        .replace("ö", "oe")
        .replace("ü", "ue")
        .replace("ß", "ss")
        .replace("é", "e")
        .replace("è", "e")
        .replace("à", "a")
    )


@lru_cache(maxsize=8192)
def _tokenize_tuple(text: str) -> tuple[str, ...]:
    """Extract normalized alphanumeric word tokens as an immutable cached tuple."""
    norm = _norm_de(text)
    return tuple(t for t in _TOKEN_RE.findall(norm) if len(t) >= 2)


def _tokenize(text: str) -> list[str]:
    """Extract normalized alphanumeric word tokens."""
    return list(_tokenize_tuple(text))


# Pre-normalized lookup tuples (computed once at module import time)
_SWEET_TRIGGERS_NORM: tuple[str, ...] = tuple(_norm_de(t) for t in _SWEET_TRIGGERS)
_DELI_TRIGGERS_NORM: tuple[str, ...] = tuple(_norm_de(t) for t in _DELI_TRIGGERS)
_BAKERY_TRIGGERS_NORM: tuple[str, ...] = tuple(_norm_de(t) for t in _BAKERY_TRIGGERS)
_BEVERAGE_TRIGGERS_NORM: tuple[str, ...] = tuple(_norm_de(t) for t in _BEVERAGE_TRIGGERS)

_SWEET_SNACK_CATS_PAIR: tuple[tuple[str, str], ...] = tuple(
    (bad, _norm_de(bad)) for bad in _SWEET_SNACK_CATEGORIES
)
_PROCESSED_DELI_CATS_PAIR: tuple[tuple[str, str], ...] = tuple(
    (bad, _norm_de(bad)) for bad in _PROCESSED_DELI_CATEGORIES
)
_BAKERY_CATS_PAIR: tuple[tuple[str, str], ...] = tuple(
    (bad, _norm_de(bad)) for bad in _BAKERY_CATEGORIES
)
_BEVERAGE_CATS_PAIR: tuple[tuple[str, str], ...] = tuple(
    (bad, _norm_de(bad)) for bad in _BEVERAGE_CATEGORIES
)
_BAKERY_DISH_MARKERS_PAIR: tuple[tuple[str, str], ...] = tuple(
    (m, _norm_de(m)) for m in _BAKERY_DISH_MARKERS
)
_PREPARED_MEAT_MARKERS_PAIR: tuple[tuple[str, str], ...] = tuple(
    (m, _norm_de(m)) for m in _PREPARED_MEAT_MARKERS
)
_FRESH_PRODUCE_MODS_NORM: tuple[str, ...] = tuple(
    _norm_de(mod) for mod in _FRESH_PRODUCE_AND_SPICE_MODIFIERS
)
_SYNONYM_GROUPS_NORM: tuple[tuple[str, ...], ...] = tuple(
    tuple(_norm_de(g) for g in group if _norm_de(g)) for group in _SYNONYM_GROUPS
)


def compact_catalog_product(prod: dict[str, Any]) -> dict[str, Any]:
    """Return lean serializable catalog summary dict stored in .storage."""
    aid = prod.get("article_id")
    return {
        "article_id": int(aid) if aid is not None else None,
        "name": str(prod.get("name") or "").strip(),
        "brand": prod.get("brand"),
        "categories": [str(c) for c in (prod.get("categories") or []) if c],
        "description": prod.get("description"),
        "is_available": bool(prod.get("is_available", True)),
        "price_eur": float(prod["price_eur"]) if prod.get("price_eur") is not None else None,
        "regular_price_eur": (
            float(prod["regular_price_eur"])
            if prod.get("regular_price_eur") is not None
            else None
        ),
        "price_tiers": list(prod.get("price_tiers") or []),
        "package_weight_g": (
            float(prod["package_weight_g"])
            if prod.get("package_weight_g") is not None
            else None
        ),
        "package_volume_ml": (
            float(prod["package_volume_ml"])
            if prod.get("package_volume_ml") is not None
            else None
        ),
        "piece_count": int(prod.get("piece_count") or 1),
        "items_in_frame": int(prod.get("items_in_frame") or 1),
        "is_crate": bool(prod.get("is_crate", False)),
        "price_per_kg_eur": prod.get("price_per_kg_eur"),
        "price_per_liter_eur": prod.get("price_per_liter_eur"),
        "price_per_unit_eur": prod.get("price_per_unit_eur"),
        "image_url": prod.get("image_url"),
        "product_url": prod.get("product_url"),
        "slug": prod.get("slug"),
    }


def compute_pack_plan(
    product: dict[str, Any],
    *,
    amount: float | None = None,
    unit: str | None = None,
) -> dict[str, Any]:
    """Compute required packs, optimal quantity discount tiers, line total, and delivery string."""
    u = str(unit or "").lower().strip()
    amt = float(amount) if amount is not None else 1.0
    pkg_w = product.get("package_weight_g")
    pkg_v = product.get("package_volume_ml")

    if u == "g" and pkg_w and float(pkg_w) > 0:
        min_packs = max(1, math.ceil(amt / float(pkg_w) - 1e-9))
    elif u == "ml" and pkg_v and float(pkg_v) > 0:
        min_packs = max(1, math.ceil(amt / float(pkg_v) - 1e-9))
    elif u in ("stk", "count", "") and amt > 0:
        min_packs = max(1, math.ceil(amt - 1e-9))
    else:
        min_packs = 1

    regular_price = float(product.get("price_eur") or 0.0)
    tiers = product.get("price_tiers") or []

    def _unit_price(q: int) -> float:
        price = regular_price
        for t in tiers:
            if not isinstance(t, dict):
                continue
            min_q = int(t.get("min_quantity") or 0)
            t_price = float(t.get("unit_price_eur") or 0.0)
            if q >= min_q and 0 < t_price < price:
                price = t_price
        return price

    best_packs = max(1, min_packs)
    best_unit_price = _unit_price(best_packs)
    best_total = round(best_packs * best_unit_price, 2)
    tier_applied = best_unit_price < regular_price

    for t in tiers:
        if not isinstance(t, dict):
            continue
        t_min_q = int(t.get("min_quantity") or 0)
        if t_min_q > min_packs:
            t_unit_price = _unit_price(t_min_q)
            t_total = round(t_min_q * t_unit_price, 2)
            if t_total < best_total:
                best_packs = t_min_q
                best_unit_price = t_unit_price
                best_total = t_total
                tier_applied = True

    desc = str(product.get("description") or "").strip()
    if u == "g" and pkg_w and float(pkg_w) > 0:
        deliv_g = round(best_packs * float(pkg_w), 1)
        pkg_str = desc or format_amount_display(float(pkg_w), "g")
        if best_packs > 1:
            delivered_display = f"{best_packs} × {pkg_str} ({format_amount_display(deliv_g, 'g')})"
        else:
            delivered_display = f"1 × {pkg_str}"
        overage_ratio = deliv_g / max(amt, 1.0)
    elif u == "ml" and pkg_v and float(pkg_v) > 0:
        deliv_ml = round(best_packs * float(pkg_v), 1)
        pkg_str = desc or format_amount_display(float(pkg_v), "ml")
        if best_packs > 1:
            delivered_display = f"{best_packs} × {pkg_str} ({format_amount_display(deliv_ml, 'ml')})"
        else:
            delivered_display = f"1 × {pkg_str}"
        overage_ratio = deliv_ml / max(amt, 1.0)
    else:
        pkg_str = desc or "1 Stk."
        delivered_display = f"{best_packs} × {pkg_str}"
        overage_ratio = 1.0

    return {
        "packs": best_packs,
        "unit_price_eur": round(best_unit_price, 2),
        "line_total_eur": best_total,
        "tier_applied": tier_applied,
        "delivered_display": delivered_display,
        "overage_ratio": overage_ratio,
    }


@lru_cache(maxsize=4096)
def _synonym_variants_tuple(query: str) -> tuple[str, ...]:
    """Return cached tuple of normalized query phrases + known culinary synonyms."""
    q_norm = _norm_de(query)
    variants: list[str] = [q_norm] if q_norm else []
    for group_norm in _SYNONYM_GROUPS_NORM:
        if any(g == q_norm or (len(g) >= 5 and g in q_norm) for g in group_norm):
            for g in group_norm:
                if g and g not in variants:
                    variants.append(g)
    return tuple(variants)


def _synonym_variants(query: str) -> list[str]:
    """Return normalized query phrases + known culinary synonyms."""
    return list(_synonym_variants_tuple(query))


def expand_search_queries(ingredient_name: str, product_query: str | None = None) -> list[str]:
    """Return ordered list of German search queries to try on Flaschenpost."""
    seeds = []
    for s in (product_query, ingredient_name):
        s_clean = str(s or "").strip()
        if s_clean and s_clean not in seeds:
            seeds.append(s_clean)

    out: list[str] = []
    seen_low: set[str] = set()

    def _add(val: str) -> None:
        v = val.strip()
        if v and v.lower() not in seen_low:
            seen_low.add(v.lower())
            out.append(v)

    for seed in seeds:
        _add(seed)
        low = _norm_de(seed)
        if "sojaspross" in low or "bohnenspross" in low:
            _add("Mungobohnensprossen")
            _add("Sojabohnenkeimlinge")
        elif "mungobohnenspross" in low:
            _add("Sojabohnenkeimlinge")
            _add("Sojasprossen")
        elif "fruehlingszwiebel" in low or "lauchzwiebel" in low:
            _add("Frühlingszwiebeln")
            _add("Lauchzwiebeln")
        elif "karotte" in low or "moehre" in low:
            _add("Karotten")
            _add("Möhren")
        elif "feta" in low or "hirtenkaese" in low:
            _add("Hirtenkäse")
            _add("Feta")
        elif "stueckige tomaten" in low or "gehackte tomaten" in low:
            _add("Tomaten gehackt")
            _add("Polpa")
        elif "speisequark" in low or low == "quark":
            _add("Speisequark")
            _add("Magerquark")
        elif "lauch" == low or "porree" in low:
            _add("Porree")
            _add("Lauch")
        elif "creme fraiche" in low:
            _add("Crème fraîche")

    return out


@lru_cache(maxsize=4096)
def _build_query_spec(ingredient_name: str, product_query: str) -> dict[str, Any]:
    """Precompute normalized query flags and synonym token specs once per unique query pair."""
    q_primary = (product_query or ingredient_name or "").strip()
    q_combined = f"{ingredient_name} {product_query}".strip()
    q_norm = _norm_de(q_combined)

    variants_list: list[str] = []
    for source_phrase in (q_primary, ingredient_name):
        for v in _synonym_variants_tuple(source_phrase):
            if v not in variants_list:
                variants_list.append(v)

    variant_items: list[tuple[str, str, tuple[str, ...]]] = []
    for var in variants_list:
        v_tokens = tuple(t for t in _tokenize_tuple(var) if t not in _STOP_QUERY_TOKENS)
        if v_tokens:
            var_compact = _COMPACT_SEP_RE.sub("", var)
            variant_items.append((var, var_compact, v_tokens))

    ing_norm = _norm_de(ingredient_name)
    has_hyphen_ing = "-" in ing_norm
    raw_hyphen_parts = (
        tuple(p for p in _tokenize_tuple(ingredient_name) if len(p) >= 3)
        if has_hyphen_ing
        else ()
    )

    return {
        "q_norm": q_norm,
        "ing_norm": ing_norm,
        "has_hyphen_ing": has_hyphen_ing,
        "raw_hyphen_parts": raw_hyphen_parts,
        "variant_items": tuple(variant_items),
        "allow_sweet": any(trig in q_norm for trig in _SWEET_TRIGGERS_NORM),
        "allow_deli": any(trig in q_norm for trig in _DELI_TRIGGERS_NORM),
        "allow_bakery": any(trig in q_norm for trig in _BAKERY_TRIGGERS_NORM),
        "allow_beverage": any(trig in q_norm for trig in _BEVERAGE_TRIGGERS_NORM),
        "want_raw_meat": any(
            m in q_norm for m in ("haehnchen", "pute", "rind", "schwein", "fleisch", "filet", "schnitzel")
        ),
        "want_soy_guard": any(
            sw in q_norm for sw in ("spross", "keimling", "edamame", "sojasauce", "sojasosse")
        ),
    }


def _category_rejection_reason_fast(
    cats_low: str,
    cats_norm: str,
    p_name_norm: str,
    q_spec: dict[str, Any],
) -> str | None:
    """Fast category/aisle rejection using precomputed query flags and pre-normalized constants."""
    q_norm = q_spec["q_norm"]

    for bad in _HARD_REJECT_CATEGORIES:
        if bad in cats_low and bad not in q_norm:
            return f"incompatible_category:{bad}"

    if not q_spec["allow_sweet"]:
        for bad, bad_norm in _SWEET_SNACK_CATS_PAIR:
            if bad in cats_low or bad_norm in cats_norm:
                return f"sweet_snack_aisle:{bad}"

    if not q_spec["allow_deli"]:
        for bad, bad_norm in _PROCESSED_DELI_CATS_PAIR:
            if bad in cats_low or bad_norm in cats_norm:
                return f"deli_readymeal_aisle:{bad}"

    if not q_spec["allow_bakery"]:
        for bad, bad_norm in _BAKERY_CATS_PAIR:
            if bad in cats_low or bad_norm in cats_norm:
                return f"bakery_aisle:{bad}"

    if not q_spec["allow_beverage"] and "kochen & vorrat" not in cats_low:
        for bad, bad_norm in _BEVERAGE_CATS_PAIR:
            if bad in cats_low or bad_norm in cats_norm:
                return f"beverage_aisle:{bad}"

    for marker, m_norm in _BAKERY_DISH_MARKERS_PAIR:
        if m_norm in p_name_norm and m_norm not in q_norm:
            return f"processed_dish_marker:{marker}"

    if q_spec["want_raw_meat"] and not q_spec["allow_deli"]:
        for pm, pm_norm in _PREPARED_MEAT_MARKERS_PAIR:
            if pm_norm in p_name_norm and pm_norm not in q_norm:
                return f"prepared_meat_marker:{pm}"

    if q_spec["want_soy_guard"]:
        for sp in _SOY_PROCESSED_WORDS:
            if sp in p_name_norm and sp not in q_norm:
                return f"soy_derivative_mismatch:{sp}"

    return None


def _category_rejection_reason(
    item_cats: list[str],
    q_norm: str,
    p_name_norm: str,
    *,
    cats_low: str | None = None,
    cats_norm: str | None = None,
) -> str | None:
    """Return rejection reason if product belongs to an incompatible supermarket aisle."""
    if cats_low is None:
        cats_low = " | ".join(str(c).lower() for c in item_cats)
    if cats_norm is None:
        cats_norm = _norm_de(cats_low)

    for bad in _HARD_REJECT_CATEGORIES:
        if bad in cats_low and bad not in q_norm:
            return f"incompatible_category:{bad}"

    if not any(trig in q_norm for trig in _SWEET_TRIGGERS_NORM):
        for bad, bad_norm in _SWEET_SNACK_CATS_PAIR:
            if bad in cats_low or bad_norm in cats_norm:
                return f"sweet_snack_aisle:{bad}"

    if not any(trig in q_norm for trig in _DELI_TRIGGERS_NORM):
        for bad, bad_norm in _PROCESSED_DELI_CATS_PAIR:
            if bad in cats_low or bad_norm in cats_norm:
                return f"deli_readymeal_aisle:{bad}"

    if not any(trig in q_norm for trig in _BAKERY_TRIGGERS_NORM):
        for bad, bad_norm in _BAKERY_CATS_PAIR:
            if bad in cats_low or bad_norm in cats_norm:
                return f"bakery_aisle:{bad}"

    # Beverage aisle rejection unless recipe asks for juice/wine/tea/coffee/broth
    if not any(trig in q_norm for trig in _BEVERAGE_TRIGGERS_NORM):
        if "kochen & vorrat" not in cats_low:
            for bad, bad_norm in _BEVERAGE_CATS_PAIR:
                if bad in cats_low or bad_norm in cats_norm:
                    return f"beverage_aisle:{bad}"

    # Reject bakery/confectionery/deli product names when asking for raw ingredients
    for marker, m_norm in _BAKERY_DISH_MARKERS_PAIR:
        if m_norm in p_name_norm and m_norm not in q_norm:
            return f"processed_dish_marker:{marker}"

    # Reject deli cold-cuts / pre-cooked strips / nuggets when asking for raw meat/poultry
    if any(m in q_norm for m in ("haehnchen", "pute", "rind", "schwein", "fleisch", "filet", "schnitzel")):
        if not any(trig in q_norm for trig in _DELI_TRIGGERS_NORM):
            for pm, pm_norm in _PREPARED_MEAT_MARKERS_PAIR:
                if pm_norm in p_name_norm and pm_norm not in q_norm:
                    return f"prepared_meat_marker:{pm}"

    # Guard Sojasprossen / Edamame / Sojasauce against Tofu & soy desserts/drinks
    if any(sw in q_norm for sw in ("spross", "keimling", "edamame", "sojasauce", "sojasosse")):
        for sp in _SOY_PROCESSED_WORDS:
            if sp in p_name_norm and sp not in q_norm:
                return f"soy_derivative_mismatch:{sp}"

    return None


@lru_cache(maxsize=8192)
def _split_compound_parts_tuple(token: str) -> tuple[str, ...]:
    """Split long German culinary compounds cleanly into qualifier + head when known."""
    for m_norm in _FRESH_PRODUCE_MODS_NORM:
        if len(token) > len(m_norm) + 2 and token.endswith(m_norm):
            return (token[: -len(m_norm)], m_norm)
        if len(token) > len(m_norm) + 2 and token.startswith(m_norm):
            return (m_norm, token[len(m_norm) :])
    return (token,)


def _split_compound_parts(token: str) -> list[str]:
    """Split long German culinary compounds cleanly into qualifier + head when known."""
    return list(_split_compound_parts_tuple(token))


def _token_matches_product(
    tok: str, p_text_norm: str, p_name_compact: str, p_tokens: set[str] | frozenset[str]
) -> bool:
    """Strict German grocery token match preventing partial false positives."""
    if len(tok) <= 2:
        return tok in p_tokens

    # Direct word start match in normalized tokens or space-collapsed product name
    # (e.g. "Hähnchenbrust Filet" -> "haehnchenbrustfilet")
    if tok in p_tokens or any(pt.startswith(tok) for pt in p_tokens):
        return True
    if len(tok) >= 5 and tok in p_name_compact:
        return True

    # For compound nouns (e.g. "kaffirlimettenblaetter", "szechuanpfeffer",
    # "haehnchenbrustfilet"), require ALL decomposed meaningful stems to match if not exact.
    parts = _split_compound_parts_tuple(tok)
    if len(parts) >= 2:
        return all(
            any(pt.startswith(part[: min(len(part), 5)]) or part in pt for pt in p_tokens)
            for part in parts
            if len(part) >= 3
        )

    # Allow plural/singular German stem overlap for words >= 4 chars (e.g. karotte <-> karotten)
    stem = tok.rstrip("enrs") if len(tok) > 5 else tok
    if len(stem) >= 4 and any(pt.startswith(stem) for pt in p_tokens):
        return True

    return False


def _precompute_product(product: dict[str, Any]) -> dict[str, Any]:
    """Precompute normalized strings and token sets for fast repeated catalog scoring."""
    p_name = str(product.get("name") or "").strip()
    p_desc = str(product.get("description") or "").strip()
    p_brand = str(product.get("brand") or "").strip()
    item_cats = [str(c) for c in (product.get("categories") or []) if c]
    p_name_norm = _norm_de(p_name)
    p_name_compact = _COMPACT_SEP_RE.sub("", p_name_norm)
    p_text_norm = _norm_de(f"{p_name} {p_desc} {p_brand}")
    p_tokens = frozenset(_tokenize_tuple(p_text_norm))
    p_name_tokens = frozenset(_tokenize_tuple(p_name_norm))
    cats_lower = [c.lower() for c in item_cats]
    cats_low = " | ".join(cats_lower)
    cats_norm = _norm_de(cats_low)
    hay_norm = _norm_de(f"{p_name} {p_brand} {p_desc} {' '.join(item_cats)}")
    has_raw_aisle = any(c in _RAW_FRESH_AISLE_NAMES for c in cats_lower)
    return {
        "item_cats": item_cats,
        "p_name_norm": p_name_norm,
        "p_name_compact": p_name_compact,
        "p_text_norm": p_text_norm,
        "p_tokens": p_tokens,
        "p_name_tokens": p_name_tokens,
        "cats_lower": cats_lower,
        "cats_low": cats_low,
        "cats_norm": cats_norm,
        "hay_norm": hay_norm,
        "has_raw_aisle": has_raw_aisle,
    }


def _match_variants_fast(
    prep: dict[str, Any],
    q_spec: dict[str, Any],
    *,
    score_mode: bool = True,
) -> tuple[bool, float]:
    """Match precomputed query variants against precomputed product; optionally return best variant score."""
    p_name_norm = prep["p_name_norm"]
    p_name_compact = prep["p_name_compact"]
    p_text_norm = prep["p_text_norm"]
    p_tokens = prep["p_tokens"]
    p_name_tokens = prep["p_name_tokens"]
    has_hyphen_ing = q_spec["has_hyphen_ing"]
    ing_norm = q_spec["ing_norm"]
    raw_hyphen_parts = q_spec["raw_hyphen_parts"]

    best_variant_score = -1.0
    matched_any = False

    for var, var_compact, v_tokens in q_spec["variant_items"]:
        if not all(
            _token_matches_product(tok, p_text_norm, p_name_compact, p_tokens)
            for tok in v_tokens
        ):
            continue

        if has_hyphen_ing and var == ing_norm:
            if not all(
                _token_matches_product(p, p_text_norm, p_name_compact, p_tokens)
                for p in raw_hyphen_parts
            ):
                continue

        if not score_mode:
            return True, 100.0

        matched_any = True
        v_score = 100.0
        if p_name_norm == var or p_name_compact == var_compact:
            v_score += 180.0
        elif var in p_name_norm or (len(var_compact) >= 5 and var_compact in p_name_compact):
            v_score += 120.0
        elif all(
            any(pt.startswith(tok[: min(len(tok), 5)]) for pt in p_name_tokens)
            for tok in v_tokens
        ):
            v_score += 90.0

        extra_tokens = len(p_name_tokens) - len(v_tokens)
        v_score -= max(0, extra_tokens) * 4.0

        if v_score > best_variant_score:
            best_variant_score = v_score

    return matched_any, best_variant_score


def evaluate_sku_candidate(
    product: dict[str, Any],
    ingredient_name: str,
    *,
    product_query: str | None = None,
    expected_category: str | None = None,
    amount: float | None = None,
    unit: str | None = None,
    only_available: bool = True,
    _prepped: dict[str, Any] | None = None,
    _q_spec: dict[str, Any] | None = None,
) -> tuple[bool, float, str | None, dict[str, Any]]:
    """Validate and score a single Flaschenpost product against a culinary ingredient.

    Returns:
        (is_valid_match, score, reject_reason, enriched_candidate_dict)
    """
    if only_available and not bool(product.get("is_available", True)):
        return False, -9999.0, "out_of_stock", dict(product)

    prep = _prepped if _prepped is not None else _precompute_product(product)
    q_spec = (
        _q_spec
        if _q_spec is not None
        else _build_query_spec(ingredient_name, str(product_query or ""))
    )

    # 1. Hard supermarket-aisle / processed-food rejections
    cat_reject = _category_rejection_reason_fast(
        prep["cats_low"],
        prep["cats_norm"],
        prep["p_name_norm"],
        q_spec,
    )
    if cat_reject:
        return False, -5000.0, cat_reject, dict(product)

    # 2. Match against ingredient or any culinary synonym variant
    matched_any, best_variant_score = _match_variants_fast(prep, q_spec, score_mode=True)
    if not matched_any:
        return False, -2000.0, "no_token_match", dict(product)

    pack = compute_pack_plan(product, amount=amount, unit=unit)
    score = best_variant_score

    # 3. Availability & aisle bonus
    if bool(product.get("is_available", True)):
        score += 500.0

    cats_lower = prep["cats_lower"]
    if expected_category:
        exp_low = expected_category.lower()
        if any(exp_low in cl or cl in exp_low for cl in cats_lower):
            score += 80.0

    # Prefer raw/fresh cooking aisles over condiments/processed aisles
    if prep.get("has_raw_aisle"):
        score += 45.0

    # 4. Pack efficiency & overage check for weighted/liquid items
    u = str(unit or "").lower().strip()
    if u in ("g", "ml") and amount and float(amount) > 0:
        has_measure = (
            (u == "g" and product.get("package_weight_g"))
            or (u == "ml" and product.get("package_volume_ml"))
        )
        if has_measure:
            score += 30.0
            ov = float(pack.get("overage_ratio") or 1.0)
            if 1.0 <= ov <= 1.55:
                score += 35.0
            elif ov <= 2.2:
                score += 10.0
            elif ov > 2.5:
                score -= min(60.0, (ov - 2.0) * 18.0)

    # 5. Gentle price tie-breaker (prefers cheaper pack total among equally good culinary fits)
    line_total = float(pack.get("line_total_eur") or product.get("price_eur") or 0.0)
    if line_total > 0:
        score -= min(25.0, line_total * 1.4)

    enriched = {
        **product,
        **pack,
        "match_score": round(score, 2),
    }
    return True, score, None, enriched


def select_best_flaschenpost_sku(
    candidates: list[dict[str, Any]],
    ingredient_name: str,
    *,
    product_query: str | None = None,
    expected_category: str | None = None,
    amount: float | None = None,
    unit: str | None = None,
    only_available: bool = True,
    max_alternatives: int = 5,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Filter, validate, and rank Flaschenpost candidates for a recipe ingredient."""
    q_spec = _build_query_spec(ingredient_name, str(product_query or ""))
    scored: list[tuple[float, dict[str, Any]]] = []
    seen_aids: set[int] = set()

    for cand in candidates:
        aid = cand.get("article_id")
        if aid is not None:
            try:
                aid_int = int(aid)
                if aid_int in seen_aids:
                    continue
                seen_aids.add(aid_int)
            except (TypeError, ValueError):
                pass
        ok, score, _reason, enriched = evaluate_sku_candidate(
            cand,
            ingredient_name,
            product_query=product_query,
            expected_category=expected_category,
            amount=amount,
            unit=unit,
            only_available=only_available,
            _q_spec=q_spec,
        )
        if ok:
            scored.append((score, enriched))

    scored.sort(
        key=lambda pair: (
            pair[0],
            -float(pair[1].get("line_total_eur") or pair[1].get("price_eur") or 9999.0),
        ),
        reverse=True,
    )
    ranked = [item for _, item in scored]
    if not ranked:
        return None, []
    return ranked[0], ranked[:max_alternatives]


def _compact_alternative(item: dict[str, Any]) -> dict[str, Any]:
    """Build lightweight alternative SKU preview for UI modal & state."""
    return {
        "article_id": item.get("article_id"),
        "name": item.get("name"),
        "description": item.get("description"),
        "categories": list(item.get("categories") or [])[:3],
        "is_available": bool(item.get("is_available", True)),
        "price_eur": item.get("price_eur"),
        "packs": item.get("packs", 1),
        "line_total_eur": item.get("line_total_eur", item.get("price_eur")),
        "delivered_display": item.get("delivered_display"),
        "package_weight_g": item.get("package_weight_g"),
        "package_volume_ml": item.get("package_volume_ml"),
        "image_url": item.get("image_url"),
        "product_url": item.get("product_url"),
    }


class FlaschenpostCatalogIndex:
    """Fast local search & recipe-availability checker backed by synced Flaschenpost catalog."""

    def __init__(self, catalog_data: dict[str, Any] | None = None) -> None:
        raw = catalog_data or {}
        products_raw = raw.get("products") or {}
        self.warehouse_id: int | None = raw.get("warehouse_id")
        self.synced_at: str | None = raw.get("synced_at")
        self.products: dict[str, dict[str, Any]] = {
            str(k): v
            for k, v in products_raw.items()
            if isinstance(v, dict) and v.get("name")
        }
        self._items: list[tuple[dict[str, Any], dict[str, Any]]] = []
        self._tri_idx: dict[str, set[int]] = {}
        self._tok2_idx: dict[str, set[int]] = {}
        self._hay_tri_idx: dict[str, set[int]] = {}
        self._avail_memo: dict[tuple[str, str], bool] = {}

        for idx_i, prod in enumerate(self.products.values()):
            prep = _precompute_product(prod)
            self._items.append((prod, prep))
            tris: set[str] = set()
            for pt in prep["p_tokens"]:
                if len(pt) <= 2:
                    self._tok2_idx.setdefault(pt, set()).add(idx_i)
                else:
                    for off in range(len(pt) - 2):
                        tris.add(pt[off : off + 3])
            pnc = prep["p_name_compact"]
            if len(pnc) >= 3:
                for off in range(len(pnc) - 2):
                    tris.add(pnc[off : off + 3])
            for tri in tris:
                self._tri_idx.setdefault(tri, set()).add(idx_i)
                self._hay_tri_idx.setdefault(tri, set()).add(idx_i)
            cats_n = prep["cats_norm"]
            for ct in cats_n.split():
                if len(ct) >= 3:
                    for off in range(len(ct) - 2):
                        self._hay_tri_idx.setdefault(ct[off : off + 3], set()).add(idx_i)

    @property
    def is_populated(self) -> bool:
        """Return True if warehouse catalog contains synced products."""
        return len(self.products) > 0

    def get_by_article_id(self, article_id: int | str | None) -> dict[str, Any] | None:
        """Lookup product by exact Flaschenpost SKU (`article_id`)."""
        if article_id is None:
            return None
        return self.products.get(str(article_id))

    def _indices_for_token(self, tok: str) -> set[int]:
        if len(tok) <= 2:
            return self._tok2_idx.get(tok, set())
        direct = self._tri_idx.get(tok[:3], set())
        parts = _split_compound_parts_tuple(tok)
        if len(parts) >= 2:
            part_sets = [
                self._tok2_idx.get(pt, set()) if len(pt) <= 2 else self._tri_idx.get(pt[:3], set())
                for pt in parts
                if pt
            ]
            if part_sets:
                comp_match = set.intersection(*part_sets)
                if comp_match:
                    return direct | comp_match
        return direct

    def _candidate_indices_from_spec(self, q_spec: dict[str, Any]) -> set[int]:
        matched: set[int] = set()
        for _var, _var_compact, v_tokens in q_spec["variant_items"]:
            sets = [self._indices_for_token(tok) for tok in v_tokens]
            if not sets:
                continue
            sets.sort(key=len)
            if not sets[0]:
                continue
            cur = set(sets[0])
            for nxt in sets[1:]:
                cur &= nxt
                if not cur:
                    break
            matched |= cur
        return matched

    def _candidate_indices_strict(
        self, ingredient_name: str, product_query: str | None
    ) -> set[int]:
        q_spec = _build_query_spec(ingredient_name, str(product_query or ""))
        return self._candidate_indices_from_spec(q_spec)

    def has_ingredient_in_stock(
        self,
        canonical_name: str,
        *,
        product_query: str | None = None,
    ) -> bool:
        """Fast memoized availability check for planner recipe scoring (short-circuits on first valid SKU)."""
        if not self._items:
            return False
        pq_str = str(product_query or canonical_name or "").strip()
        memo_key = (canonical_name.lower(), pq_str.lower())
        cached = self._avail_memo.get(memo_key)
        if cached is not None:
            return cached

        q_spec = _build_query_spec(canonical_name, pq_str)
        cand_indices = self._candidate_indices_from_spec(q_spec)
        found = False
        if cand_indices:
            for idx_i in cand_indices:
                prod, prep = self._items[idx_i]
                if not bool(prod.get("is_available", True)):
                    continue
                if _category_rejection_reason_fast(
                    prep["cats_low"],
                    prep["cats_norm"],
                    prep["p_name_norm"],
                    q_spec,
                ):
                    continue
                ok, _ = _match_variants_fast(prep, q_spec, score_mode=False)
                if ok:
                    found = True
                    break

        if len(self._avail_memo) >= 16384:
            self._avail_memo.clear()
        self._avail_memo[memo_key] = found
        return found

    def search_products(
        self,
        query: str,
        *,
        ingredient_name: str | None = None,
        expected_category: str | None = None,
        amount: float | None = None,
        unit: str | None = None,
        only_available: bool = True,
        strict_culinary: bool = True,
        limit: int = 15,
    ) -> list[dict[str, Any]]:
        """Search synced warehouse catalog using strict culinary validation or interactive substring mode."""
        q_clean = str(query or "").strip()
        if not q_clean or not self._items:
            return []

        ing_eff = ingredient_name or q_clean
        q_spec = _build_query_spec(ing_eff, q_clean)
        if strict_culinary:
            cand_indices = self._candidate_indices_from_spec(q_spec)
            if not cand_indices:
                return []
            scored: list[tuple[float, dict[str, Any]]] = []
            for idx_i in cand_indices:
                prod, prep = self._items[idx_i]
                ok, sc, _reason, enriched = evaluate_sku_candidate(
                    prod,
                    ing_eff,
                    product_query=q_clean,
                    expected_category=expected_category,
                    amount=amount,
                    unit=unit,
                    only_available=only_available,
                    _prepped=prep,
                    _q_spec=q_spec,
                )
                if ok:
                    scored.append((sc, enriched))
            scored.sort(
                key=lambda pair: (
                    pair[0],
                    -float(pair[1].get("line_total_eur") or pair[1].get("price_eur") or 9999.0),
                ),
                reverse=True,
            )
            return [item for _, item in scored[:limit]]

        # Interactive user search in UI modal: looser substring/token matching across non-disallowed aisles
        q_tokens = _tokenize_tuple(q_clean)
        cand_indices_set: set[int] | None = None
        for t in q_tokens:
            if len(t) >= 3:
                s = self._hay_tri_idx.get(t[:3], set())
                cand_indices_set = s if cand_indices_set is None else (cand_indices_set & s)
        iter_indices = (
            cand_indices_set if cand_indices_set is not None else range(len(self._items))
        )
        matches: list[tuple[float, dict[str, Any]]] = []
        q_norm_clean = _norm_de(q_clean)
        for idx_i in iter_indices:
            prod, prep = self._items[idx_i]
            if only_available and not bool(prod.get("is_available", True)):
                continue
            if q_tokens and not all(t in prep["hay_norm"] for t in q_tokens):
                continue
            ok, sc, _, enriched = evaluate_sku_candidate(
                prod,
                ing_eff,
                product_query=q_clean,
                expected_category=expected_category,
                amount=amount,
                unit=unit,
                only_available=only_available,
                _prepped=prep,
                _q_spec=q_spec,
            )
            if ok:
                matches.append((sc + 500.0, enriched))
            else:
                pack = compute_pack_plan(prod, amount=amount, unit=unit)
                sub_score = 200.0 if q_norm_clean in prep["p_name_norm"] else 100.0
                if bool(prod.get("is_available", True)):
                    sub_score += 50.0
                matches.append((sub_score, {**prod, **pack}))

        matches.sort(key=lambda pair: pair[0], reverse=True)
        return [m for _, m in matches[:limit]]

    def resolve_ingredient(
        self,
        canonical_name: str,
        *,
        product_query: str | None = None,
        expected_category: str | None = None,
        amount: float | None = None,
        unit: str | None = None,
        pinned_article_id: int | None = None,
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """Resolve an ingredient cleanly from pinned SKU or local catalog search."""
        if pinned_article_id is not None:
            pinned = self.get_by_article_id(pinned_article_id)
            if pinned is not None:
                pack = compute_pack_plan(pinned, amount=amount, unit=unit)
                enriched_pin = {**pinned, **pack}
                alts = self.search_products(
                    product_query or canonical_name,
                    ingredient_name=canonical_name,
                    expected_category=expected_category,
                    amount=amount,
                    unit=unit,
                    only_available=True,
                    strict_culinary=True,
                    limit=5,
                )
                return enriched_pin, alts

        ranked = self.search_products(
            product_query or canonical_name,
            ingredient_name=canonical_name,
            expected_category=expected_category,
            amount=amount,
            unit=unit,
            only_available=True,
            strict_culinary=True,
            limit=5,
        )
        if not ranked:
            return None, []
        return ranked[0], ranked

    def check_recipe_availability(
        self,
        recipe: dict[str, Any],
        *,
        taste_profile: dict[str, Any],
        pantry_config: dict[str, list[str]],
        ingredient_cache: dict[str, dict[str, Any]] | None = None,
        out_of_stock_terms: set[str] | None = None,
    ) -> tuple[list[str], int | None]:
        """Return (unavailable_ingredient_names, availability_percent_or_None) for a recipe."""
        substitutions = taste_profile.get("substitutions") or {}
        oos_terms = out_of_stock_terms or set()
        cache = ingredient_cache or {}

        unavailable: list[str] = []
        checked_total = 0

        for raw_ing in recipe.get("ingredients") or []:
            parsed = parse_ingredient_entry(
                raw_ing,
                scale_factor=1.0,
                substitutions=substitutions,
                pantry_config=pantry_config,
                ingredient_cache=cache,
            )
            if parsed is None or parsed.is_trace:
                continue
            if parsed.pantry_bucket != "to_buy":
                continue

            canon = parsed.canonical_name
            canon_low = canon.lower()
            prod_low = parsed.product.lower()
            checked_total += 1

            cache_entry = cache.get(canon_low) if isinstance(cache.get(canon_low), dict) else {}
            if bool(cache_entry.get("not_available")):
                if canon not in unavailable:
                    unavailable.append(canon)
                continue

            if oos_terms and (canon_low in oos_terms or prod_low in oos_terms):
                if canon not in unavailable:
                    unavailable.append(canon)
                continue

            if self.is_populated:
                pinned_aid = cache_entry.get("article_id")
                if pinned_aid is not None:
                    pinned_prod = self.get_by_article_id(pinned_aid)
                    if pinned_prod is not None:
                        if not bool(pinned_prod.get("is_available", True)) and canon not in unavailable:
                            unavailable.append(canon)
                        continue

                _cat, prod_name = resolve_flaschenpost_category(canon, cache)
                if not self.has_ingredient_in_stock(canon, product_query=prod_name):
                    if canon not in unavailable:
                        unavailable.append(canon)

        if not self.is_populated and not unavailable:
            return [], None
        if checked_total == 0:
            return [], 100
        pct = max(0, round(((checked_total - len(unavailable)) / checked_total) * 100))
        return unavailable, pct


def extract_food_subcategories(tree: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Extract food-relevant leaf subcategories from Flaschenpost `get_categories` tree."""
    targets: list[dict[str, str]] = []
    seen: set[str] = set()

    def _walk(node: dict[str, Any], top_name: str, trail: list[str]) -> None:
        name = str(node.get("name") or "").strip()
        if not name:
            return
        name_low = name.lower()
        new_trail = [*trail, name]
        subs = [s for s in (node.get("subcategories") or []) if isinstance(s, dict)]

        if not subs:
            if name_low in _SKIP_LEAF_SUBCATEGORIES:
                return
            ext_id = str(node.get("external_id") or "")
            key = f"{top_name}::{name}".lower()
            if key not in seen:
                seen.add(key)
                targets.append(
                    {
                        "top_category": top_name,
                        "name": name,
                        "category_path": f"{top_name}::{name}",
                        "external_id": ext_id,
                    }
                )
            return

        for child in subs:
            _walk(child, top_name, new_trail)

    for top in tree or []:
        if not isinstance(top, dict):
            continue
        t_name = str(top.get("name") or "").strip()
        if not t_name or t_name.lower() not in FOOD_TOP_CATEGORIES:
            continue
        _walk(top, t_name, [])

    return targets


async def async_fetch_warehouse_catalog(hass: Any) -> dict[str, Any] | None:
    """Fetch food-relevant local Flaschenpost warehouse assortment non-destructively.

    Uses the sibling `flaschenpost` integration's `FlaschenpostApiClient` in read-only mode
    when present in `hass.data['flaschenpost']`, so full subcategory listings can be read cleanly.
    """
    client = None
    warehouse_id: int | None = None

    fp_domain = (getattr(hass, "data", None) or {}).get("flaschenpost")
    if isinstance(fp_domain, dict):
        for entry_obj in fp_domain.values():
            cand_client = getattr(entry_obj, "client", None)
            if cand_client is None and getattr(entry_obj, "coordinator", None) is not None:
                cand_client = getattr(entry_obj.coordinator, "client", None)
            if cand_client is None and isinstance(entry_obj, dict):
                cand_client = entry_obj.get("client")
            if cand_client is not None and hasattr(cand_client, "async_search_products"):
                client = cand_client
                warehouse_id = getattr(cand_client, "_warehouse_id", None)
                break

    if client is not None and hasattr(client, "async_get_categories"):
        try:
            async with asyncio.timeout(15.0):
                tree = await client.async_get_categories()
        except TimeoutError:
            _LOGGER.warning("Flaschenpost get_categories timed out after 15s")
            return None
        if warehouse_id is None:
            warehouse_id = getattr(client, "_warehouse_id", None)
        leaf_targets = extract_food_subcategories(tree)
        products_map: dict[str, dict[str, Any]] = {}
        sem = asyncio.Semaphore(6)

        async def _load_sub(sub_info: dict[str, str]) -> None:
            async with sem:
                try:
                    async with asyncio.timeout(10.0):
                        hits = await client.async_search_products(
                            query="",
                            category=sub_info["category_path"],
                            limit=500,
                            only_available=False,
                        )
                    for hit in hits or []:
                        if not isinstance(hit, dict) or hit.get("article_id") is None:
                            continue
                        comp = compact_catalog_product(hit)
                        if comp["article_id"] is not None:
                            products_map[str(comp["article_id"])] = comp
                except Exception as err:
                    _LOGGER.debug(
                        "Flaschenpost subcategory sync skipped for %s: %s",
                        sub_info["category_path"],
                        err,
                    )

        await asyncio.gather(*(_load_sub(sub) for sub in leaf_targets))
        return {
            "warehouse_id": warehouse_id,
            "synced_at": datetime.now(timezone.utc).isoformat(),
            "categories": [
                str(c.get("name"))
                for c in (tree or [])
                if isinstance(c, dict) and c.get("name")
            ],
            "subcategories_synced": len(leaf_targets),
            "products": products_map,
        }

    # Service-only fallback (e.g. unit test mocks or decoupled setups)
    services = getattr(hass, "services", None)
    if services is None or not services.has_service("flaschenpost", "get_categories"):
        return None

    cat_resp = await services.async_call(
        "flaschenpost",
        "get_categories",
        {},
        blocking=True,
        return_response=True,
    )
    tree = (cat_resp or {}).get("categories") or []
    return {
        "warehouse_id": warehouse_id,
        "synced_at": datetime.now(timezone.utc).isoformat(),
        "categories": [
            str(c.get("name"))
            for c in tree
            if isinstance(c, dict) and c.get("name")
        ],
        "subcategories_synced": len(extract_food_subcategories(tree)),
        "products": {},
    }
