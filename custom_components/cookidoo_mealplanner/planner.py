"""Deterministic HelloFresh-style weekly meal curation, synergy scoring, and slot logic."""

from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache
import heapq
import random
import re
import threading
from collections.abc import Mapping
from typing import Any

from .const import (
    ALL_COOKIDOO_CATEGORIES,
    DEFAULT_DISCOVERY_RATIO,
    DEFAULT_MIN_RATING,
    WEEKDAY_META,
    WEEKDAYS,
)
from .flaschenpost_catalog import FlaschenpostCatalogIndex
from .normalizer import (
    aggregate_week_ingredients,
    build_virtual_pantry_map,
    format_amount_display,
    match_virtual_pantry_entry,
    parse_ingredient_entry,
)

SUGGESTIONS_PER_SLOT = 5

_CATEGORY_ALIAS_MAP: dict[str, str] = {
    **ALL_COOKIDOO_CATEGORIES,
    "pasta_reis": ALL_COOKIDOO_CATEGORIES["pasta"],
    "herzhaft_backen": ALL_COOKIDOO_CATEGORIES["herzhaft-backen"],
}

_EXCLUDED_NON_MAIN_CATEGORY_IDS: set[str] = {
    ALL_COOKIDOO_CATEGORIES["desserts"],
    ALL_COOKIDOO_CATEGORIES["kuchen"],
    ALL_COOKIDOO_CATEGORIES["brot"],
    ALL_COOKIDOO_CATEGORIES["getraenke"],
    ALL_COOKIDOO_CATEGORIES["grundrezepte"],
    ALL_COOKIDOO_CATEGORIES["saucen"],
}

_EXCLUDED_NON_MAIN_TITLE_KEYWORDS: tuple[str, ...] = (
    "kuchen",
    "torte",
    "muffins",
    "brownies",
    "kekse",
    "plätzchen",
    "eiscreme",
    "sorbet",
    "pudding",
    "marmelade",
    "konfitüre",
    "likör",
    "smoothie",
    "cocktail",
    "babybrei",
    "brei ab",
    "gewürzpaste",
    "grundrezept",
)

_CAT_SPLIT_RE = re.compile(r"[-_&\s/]+")
_TAG_SPLIT_RE = re.compile(r"[&/,]+")
_HINT_WORD_RE = re.compile(r"[a-zäöüß]{4,}")


def _weight(taste_profile: dict[str, Any], key: str, default: float) -> float:
    """Read a configurable 0..100 scoring weight from taste_profile."""
    raw = taste_profile.get(key)
    if raw is None:
        return float(default)
    try:
        return max(0.0, min(100.0, float(raw)))
    except (TypeError, ValueError):
        return float(default)


def compute_target_week_start(reference_date: date | None = None) -> date:
    """Return Monday of current week (Mon-Tue) or upcoming Monday (Wed-Sun)."""
    today = reference_date or date.today()
    weekday = today.weekday()  # 0=Mon .. 6=Sun
    if weekday <= 1:
        return today - timedelta(days=weekday)
    return today + timedelta(days=7 - weekday)


def format_week_label(week_start: date, slots: list[dict[str, Any]] | None = None) -> str:
    """Format German human-readable week range label."""
    months_de = [
        "",
        "Jan",
        "Feb",
        "Mär",
        "Apr",
        "Mai",
        "Jun",
        "Jul",
        "Aug",
        "Sep",
        "Okt",
        "Nov",
        "Dez",
    ]
    if slots:
        dates = sorted(date.fromisoformat(s["date"]) for s in slots if s.get("date"))
    else:
        dates = [week_start, week_start + timedelta(days=4)]
    if not dates:
        dates = [week_start, week_start + timedelta(days=4)]
    start_d = dates[0]
    end_d = dates[-1]
    start_short = WEEKDAYS[start_d.weekday()][2]
    end_short = WEEKDAYS[end_d.weekday()][2]
    return (
        f"{start_short} {start_d.day}. {months_de[start_d.month]} – "
        f"{end_short} {end_d.day}. {months_de[end_d.month]}"
    )


def _recipe_searchable_text(recipe: dict[str, Any]) -> str:
    """Build lowercased searchable string from title, categories, and ingredients."""
    parts = [str(recipe.get("title") or "")]
    parts.extend(str(c) for c in (recipe.get("categories") or []))
    parts.extend(str(c) for c in (recipe.get("collections") or []))
    for ing in recipe.get("ingredients") or []:
        if isinstance(ing, dict):
            parts.append(str(ing.get("name") or ""))
        else:
            parts.append(str(ing))
    return " ".join(parts).lower()


def _recipe_header_text(recipe: dict[str, Any]) -> str:
    """Build lowercased searchable string from title, categories, and collections only."""
    parts = [str(recipe.get("title") or "")]
    parts.extend(str(c) for c in (recipe.get("categories") or []))
    parts.extend(str(c) for c in (recipe.get("collections") or []))
    return " ".join(parts).lower()


@lru_cache(maxsize=128)
def _compile_disliked_matchers(
    disliked: tuple[str, ...],
) -> tuple[tuple[str, re.Pattern[str]], ...]:
    out = []
    for bad in disliked:
        b = bad.strip().lower()
        if not b:
            continue
        pat = re.compile(rf"(?<![a-zäöüß]){re.escape(b)}(?![a-zäöüß])")
        out.append((b, pat))
    return tuple(out)


def _recipe_contains_disliked(
    recipe: dict[str, Any],
    disliked_ingredients: list[str],
    *,
    searchable: str | None = None,
) -> bool:
    """Return True if recipe contains any excluded/disliked ingredient."""
    if not disliked_ingredients:
        return False
    text = searchable if searchable is not None else _recipe_searchable_text(recipe)
    for b, pat in _compile_disliked_matchers(tuple(disliked_ingredients)):
        if (len(b) >= 5 and b in text) or pat.search(text):
            return True
    return False


@lru_cache(maxsize=128)
def _compile_pref_category_specs(
    pref_cats: tuple[str, ...],
) -> tuple[tuple[str, str | None, tuple[str, ...]], ...]:
    specs = []
    for pref in pref_cats:
        p = str(pref).strip()
        if not p:
            continue
        p_low = p.lower()
        mapped_id = p if p.startswith("VrkNavCategory") else _CATEGORY_ALIAS_MAP.get(p_low)
        tokens = tuple(
            tok
            for tok in _CAT_SPLIT_RE.split(p_low)
            if len(tok) >= 3 and tok != "vrknavcategory"
        )
        specs.append((p_low, mapped_id, tokens))
    return tuple(specs)


def _recipe_matches_preferred_categories(
    recipe: dict[str, Any],
    preferred_categories: list[str] | tuple[str, ...],
    *,
    header_text: str | None = None,
) -> bool:
    """Return True if recipe matches at least one user-selected Cookidoo category."""
    if not preferred_categories:
        return True
    specs = _compile_pref_category_specs(tuple(preferred_categories))
    if not specs:
        return True
    rec_cat_ids = {str(c) for c in (recipe.get("category_ids") or []) if c}
    rec_text = header_text if header_text is not None else _recipe_header_text(recipe)

    for p_low, mapped_id, tokens in specs:
        if mapped_id and mapped_id in rec_cat_ids:
            return True
        if p_low in rec_text or any(tok in rec_text for tok in tokens):
            return True
    return False


def _is_excluded_non_main_course(recipe: dict[str, Any]) -> bool:
    """Return True if recipe is clearly a dessert/cake/drink/bread/basic outside main courses."""
    title_l = str(recipe.get("title") or "").lower()
    if any(bad in title_l for bad in _EXCLUDED_NON_MAIN_TITLE_KEYWORDS):
        return True
    cat_ids = {str(c) for c in (recipe.get("category_ids") or []) if c}
    if cat_ids and cat_ids.issubset(_EXCLUDED_NON_MAIN_CATEGORY_IDS):
        return True
    return False


def extract_fresh_synergy_ingredients(
    recipe: dict[str, Any],
    taste_profile: dict[str, Any],
    pantry_config: dict[str, list[str]],
) -> set[str]:
    """Return set of canonical fresh/perishable ingredient names for synergy scoring."""
    substitutions = taste_profile.get("substitutions") or {}
    result: set[str] = set()
    for raw_ing in recipe.get("ingredients") or []:
        parsed = parse_ingredient_entry(
            raw_ing,
            scale_factor=1.0,
            substitutions=substitutions,
            pantry_config=pantry_config,
        )
        if parsed is None or parsed.is_trace:
            continue
        if parsed.pantry_bucket == "to_buy":
            result.add(parsed.canonical_name)
    return result


def _extract_recipe_vp_matches(
    recipe: dict[str, Any],
    taste_profile: dict[str, Any],
    pantry_config: dict[str, list[str]],
    vp_map: dict[str, Any],
    *,
    portions_override: int | None = None,
) -> dict[str, tuple[str, float, str]]:
    """Return {vp_key: (vp_canonical_name, scaled_need, vp_unit)} matched in recipe."""
    if not vp_map.get("entries"):
        return {}
    substitutions = taste_profile.get("substitutions") or {}
    default_portions = int(taste_profile.get("default_portions") or 2)
    rec_portions = int(recipe.get("portions") or default_portions or 2)
    target_portions = int(portions_override or default_portions or rec_portions or 2)
    scale_factor = float(target_portions) / float(rec_portions) if rec_portions > 0 else 1.0

    matched: dict[str, tuple[str, float, str]] = {}
    for raw_ing in recipe.get("ingredients") or []:
        parsed = parse_ingredient_entry(
            raw_ing,
            scale_factor=scale_factor,
            substitutions=substitutions,
            pantry_config=pantry_config,
        )
        if parsed is None or parsed.is_trace:
            continue
        if parsed.pantry_bucket not in ("to_buy", "pantry_check"):
            continue
        hit = match_virtual_pantry_entry(vp_map, parsed.canonical_name, parsed.unit)
        if hit is None:
            continue
        vp_key = str(hit["key"])
        prev = matched.get(vp_key)
        new_amt = parsed.amount + (prev[1] if prev else 0.0)
        matched[vp_key] = (
            str(hit["canonical_name"]),
            round(new_amt, 2 if hit["unit"] == "stk" else 1),
            str(hit["unit"]),
        )
    return matched


def recipe_matches_virtual_pantry(
    recipe: dict[str, Any],
    taste_profile: dict[str, Any],
    pantry_config: dict[str, list[str]],
    virtual_pantry: list[dict[str, Any]] | None,
    *,
    target_week_start: str | None = None,
) -> bool:
    """Return True if recipe uses at least one active ingredient from virtual_pantry."""
    vp_map = build_virtual_pantry_map(virtual_pantry, target_week_start=target_week_start)
    if not vp_map.get("entries"):
        return False
    return bool(_extract_recipe_vp_matches(recipe, taste_profile, pantry_config, vp_map))


def get_cooldown_recipe_ids(
    cooking_history: list[dict[str, Any]],
    cooldown_weeks: int,
    reference_date: date | None = None,
) -> set[str]:
    """Return recipe IDs cooked within the last `cooldown_weeks` weeks."""
    if cooldown_weeks <= 0:
        return set()
    ref = reference_date or date.today()
    cutoff = ref - timedelta(weeks=cooldown_weeks)
    recent: set[str] = set()
    for entry in cooking_history or []:
        rid = str(entry.get("recipe_id") or "")
        cooked_str = str(entry.get("cooked_date") or "")
        if not rid or not cooked_str:
            continue
        try:
            cooked_d = date.fromisoformat(cooked_str[:10])
        except ValueError:
            continue
        if cooked_d >= cutoff:
            recent.add(rid)
    return recent


_FILTER_CACHE_LOCK = threading.Lock()
_FILTER_CACHE_VERSION: tuple[Any, ...] | None = None
_FILTER_CACHE: dict[tuple[Any, ...], tuple[tuple[dict[str, Any], ...], dict[str, str]]] = {}


def _filter_profile_key(taste_profile: dict[str, Any]) -> tuple[Any, ...]:
    return (
        frozenset(str(x) for x in (taste_profile.get("banned_recipe_ids") or [])),
        frozenset(str(x) for x in (taste_profile.get("loved_recipe_ids") or [])),
        tuple(sorted(str(x).strip().lower() for x in (taste_profile.get("disliked_ingredients") or []) if str(x).strip())),
        float(taste_profile.get("min_rating", DEFAULT_MIN_RATING)),
        int(taste_profile.get("min_rating_count", 0) or 0),
        tuple(sorted(str(x).strip().lower() for x in (taste_profile.get("preferred_categories") or []) if str(x).strip())),
        bool(taste_profile.get("main_courses_only", True)),
    )


def filter_candidates(
    recipe_pool: dict[str, dict[str, Any]],
    taste_profile: dict[str, Any],
    cooking_history: list[dict[str, Any]],
    reference_date: date | None = None,
    *,
    searchable_cache: dict[str, str] | None = None,
    catalog_version: int | None = None,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Return (allowed_recipes, cooldown_recipe_ids).

    Hard-filters banned recipes, disliked ingredients, configurable rating/count floors,
    and user-configured category constraints.
    """
    global _FILTER_CACHE_VERSION
    raw_cooldown = taste_profile.get("cooldown_weeks")
    cooldown_weeks = int(raw_cooldown if raw_cooldown is not None else 6)
    recent_ids = get_cooldown_recipe_ids(cooking_history, cooldown_weeks, reference_date)

    pkey: tuple[Any, ...] | None = None
    version_key: tuple[Any, ...] | None = None
    if catalog_version is not None:
        pkey = _filter_profile_key(taste_profile)
        version_key = (catalog_version, id(recipe_pool), len(recipe_pool))
        with _FILTER_CACHE_LOCK:
            if _FILTER_CACHE_VERSION == version_key and pkey in _FILTER_CACHE:
                cached_allowed, cached_searchable = _FILTER_CACHE[pkey]
                if searchable_cache is not None:
                    searchable_cache.update(cached_searchable)
                return list(cached_allowed), recent_ids

    banned_ids = {str(x) for x in (taste_profile.get("banned_recipe_ids") or [])}
    loved_ids = {str(x) for x in (taste_profile.get("loved_recipe_ids") or [])}
    disliked = list(taste_profile.get("disliked_ingredients") or [])
    raw_min_rating = taste_profile.get("min_rating")
    min_rating = float(raw_min_rating if raw_min_rating is not None else DEFAULT_MIN_RATING)
    raw_rc = taste_profile.get("min_rating_count")
    min_rating_count = max(0, int(raw_rc)) if raw_rc is not None else 0
    pref_categories = [
        str(c).strip()
        for c in (taste_profile.get("preferred_categories") or [])
        if str(c).strip()
    ]
    main_courses_only = bool(taste_profile.get("main_courses_only", True)) and not bool(
        pref_categories
    )

    s_cache: dict[str, str] = searchable_cache if searchable_cache is not None else {}
    allowed: list[dict[str, Any]] = []
    for recipe in recipe_pool.values():
        rid = str(recipe.get("recipe_id") or "")
        if not rid or rid in banned_ids:
            continue
        if disliked:
            s_txt = s_cache.get(rid)
            if s_txt is None:
                s_txt = _recipe_searchable_text(recipe)
                s_cache[rid] = s_txt
            if _recipe_contains_disliked(recipe, disliked, searchable=s_txt):
                continue
        is_fav = bool(recipe.get("is_favorite") or recipe.get("collections") or rid in loved_ids)

        if min_rating > 0 and not is_fav:
            rec_rating = recipe.get("rating")
            if rec_rating is not None:
                try:
                    if float(rec_rating) < min_rating:
                        continue
                except (TypeError, ValueError):
                    pass

        if min_rating_count > 0 and not is_fav:
            raw_count = recipe.get("rating_count")
            try:
                rc_val = int(raw_count or 0)
                if rc_val > 0 and rc_val < min_rating_count:
                    continue
            except (TypeError, ValueError):
                pass

        if pref_categories and not is_fav:
            if (recipe.get("categories") or recipe.get("category_ids")) and not _recipe_matches_preferred_categories(
                recipe, pref_categories
            ):
                continue
        elif main_courses_only and not is_fav:
            if _is_excluded_non_main_course(recipe):
                continue

        allowed.append(recipe)

    if version_key is not None and pkey is not None:
        allowed_searchable = {rid: s_cache[rid] for r in allowed if (rid := r.get("recipe_id")) in s_cache}
        with _FILTER_CACHE_LOCK:
            if _FILTER_CACHE_VERSION != version_key:
                _FILTER_CACHE.clear()
                _FILTER_CACHE_VERSION = version_key
            if len(_FILTER_CACHE) >= 8:
                _FILTER_CACHE.clear()
            _FILTER_CACHE[pkey] = (tuple(allowed), allowed_searchable)
    return allowed, recent_ids


def _is_soup_recipe(recipe: dict[str, Any]) -> bool:
    """Return True if recipe is a soup or stew by title, category, or category ID."""
    cat_ids = {str(cid) for cid in (recipe.get("category_ids") or [])}
    if ALL_COOKIDOO_CATEGORIES["suppen"] in cat_ids:
        return True
    header = " ".join(
        [
            str(recipe.get("title") or ""),
            *(str(c) for c in (recipe.get("categories") or [])),
        ]
    ).lower()
    return any(k in header for k in ("suppe", "eintopf", "cremesuppe"))


def _primary_protein_or_type(
    recipe: dict[str, Any], *, searchable: str | None = None
) -> str:
    """Roughly classify primary dish style/protein for week diversity (neutral, no cuisine bias)."""
    if _is_soup_recipe(recipe):
        return "soup"
    text = searchable if searchable is not None else _recipe_searchable_text(recipe)
    for tag, keywords in (
        ("poultry", ("hähnchen", "pute", "hühnchen", "geflügel")),
        ("beef_pork", ("rind", "hackfleisch", "schwein", "speck")),
        ("fish", ("lachs", "fisch", "garnele", "kabeljau", "thunfisch")),
        ("pasta", ("spaghetti", "penne", "nudeln", "pasta", "lasagne", "gnocchi")),
    ):
        if any(k in text for k in keywords):
            return tag
    return "other"


class _ScoringContext:
    """Precomputed scoring parameters & shared caches for batch recipe scoring."""

    __slots__ = (
        "taste_profile",
        "pantry_config",
        "recent_ids",
        "synergy_cache",
        "out_of_stock_terms",
        "fp_index",
        "has_fp_index",
        "ingredient_cache",
        "availability_cache",
        "searchable_cache",
        "target_week_start",
        "vp_map",
        "vp_entries",
        "vp_matches_cache",
        "vp_base_cache",
        "max_vp_bonus",
        "type_cache",
        "soup_cache",
        "base_no_oos_cache",
        "loved_w",
        "rating_w",
        "time_w",
        "tag_w",
        "oos_w",
        "synergy_w",
        "diversity_w",
        "max_soups",
        "loved_ids",
        "discovery_ratio",
        "max_active_weekday",
        "max_active_weekend",
        "liked_tag_specs",
        "pref_cats",
        "hint_words",
        "max_synergy_bonus",
    )

    def __init__(
        self,
        taste_profile: dict[str, Any],
        pantry_config: dict[str, list[str]],
        recent_ids: set[str],
        synergy_cache: dict[str, set[str]],
        *,
        out_of_stock_terms: set[str] | None = None,
        flaschenpost_catalog_index: FlaschenpostCatalogIndex | None = None,
        ingredient_cache: dict[str, dict[str, Any]] | None = None,
        availability_cache: dict[str, tuple[list[str], int | None]] | None = None,
        searchable_cache: dict[str, str] | None = None,
        virtual_pantry: list[dict[str, Any]] | None = None,
        target_week_start: str | None = None,
    ) -> None:
        self.taste_profile = taste_profile
        self.pantry_config = pantry_config
        self.recent_ids = recent_ids
        self.synergy_cache = synergy_cache
        self.out_of_stock_terms = out_of_stock_terms
        self.fp_index = flaschenpost_catalog_index
        self.has_fp_index = bool(
            flaschenpost_catalog_index is not None and flaschenpost_catalog_index.is_populated
        )
        self.ingredient_cache = ingredient_cache
        self.availability_cache = availability_cache if availability_cache is not None else {}
        self.searchable_cache = searchable_cache if searchable_cache is not None else {}
        self.target_week_start = str(target_week_start or "").strip()[:10] or None
        self.vp_map = build_virtual_pantry_map(
            virtual_pantry, target_week_start=self.target_week_start
        )
        self.vp_entries: dict[str, dict[str, Any]] = self.vp_map.get("entries") or {}
        self.vp_matches_cache: dict[str, dict[str, tuple[str, float, str]]] = {}
        self.vp_base_cache: dict[str, float] = {}
        self.type_cache: dict[str, str] = {}
        self.soup_cache: dict[str, bool] = {}
        self.base_no_oos_cache: dict[str, float] = {}

        self.loved_w = _weight(taste_profile, "loved_boost", 60.0)
        self.rating_w = _weight(taste_profile, "rating_weight", 50.0)
        self.time_w = _weight(taste_profile, "time_fit_weight", 50.0)
        self.tag_w = _weight(taste_profile, "tag_weight", 60.0)
        self.oos_w = _weight(taste_profile, "out_of_stock_penalty_weight", 50.0)
        self.synergy_w = _weight(taste_profile, "synergy_weight", 50.0)
        self.diversity_w = _weight(taste_profile, "diversity_weight", 50.0)
        raw_max_soups = taste_profile.get("max_soups_per_week")
        self.max_soups = max(0, int(raw_max_soups)) if raw_max_soups is not None else 1

        self.loved_ids = frozenset(str(x) for x in (taste_profile.get("loved_recipe_ids") or []))
        raw_ratio = taste_profile.get("discovery_ratio")
        self.discovery_ratio = int(raw_ratio if raw_ratio is not None else DEFAULT_DISCOVERY_RATIO)
        self.max_active_weekday = int(taste_profile.get("max_active_minutes_weekday", 30))
        self.max_active_weekend = int(taste_profile.get("max_active_minutes_weekend", 60))

        self.liked_tag_specs: list[tuple[str, tuple[str, ...]]] = []
        for tag in taste_profile.get("liked_tags") or []:
            t_clean = tag.strip().lower()
            if not t_clean:
                continue
            tokens = tuple(tok.strip() for tok in _TAG_SPLIT_RE.split(t_clean) if len(tok.strip()) >= 3)
            self.liked_tag_specs.append((t_clean, tokens))

        self.pref_cats = tuple(
            str(c).strip()
            for c in (taste_profile.get("preferred_categories") or [])
            if str(c).strip()
        )
        ai_hint = str(taste_profile.get("ai_hint") or "").lower()
        self.hint_words = frozenset(_HINT_WORD_RE.findall(ai_hint)) if ai_hint else frozenset()
        self.max_synergy_bonus = 36.0 * (self.synergy_w / 50.0)
        self.max_vp_bonus = 75.0 * (self.synergy_w / 50.0)

    def get_searchable(self, recipe: dict[str, Any], rid: str) -> str:
        s = self.searchable_cache.get(rid)
        if s is None:
            s = _recipe_searchable_text(recipe)
            if rid:
                self.searchable_cache[rid] = s
        return s

    def get_type(self, recipe: dict[str, Any], rid: str) -> str:
        t = self.type_cache.get(rid)
        if t is None:
            s = self.get_searchable(recipe, rid)
            t = _primary_protein_or_type(recipe, searchable=s)
            if rid:
                self.type_cache[rid] = t
        return t

    def get_is_soup(self, recipe: dict[str, Any], rid: str) -> bool:
        b = self.soup_cache.get(rid)
        if b is None:
            b = _is_soup_recipe(recipe)
            if rid:
                self.soup_cache[rid] = b
        return b

    def get_fresh(self, recipe: dict[str, Any], rid: str) -> set[str]:
        fresh = self.synergy_cache.get(rid)
        if fresh is None:
            fresh = extract_fresh_synergy_ingredients(recipe, self.taste_profile, self.pantry_config)
            if rid:
                self.synergy_cache[rid] = fresh
        return fresh

    def get_vp_matches(self, recipe: dict[str, Any], rid: str) -> dict[str, tuple[str, float, str]]:
        if not self.vp_entries:
            return {}
        if rid and rid in self.vp_matches_cache:
            return self.vp_matches_cache[rid]
        matches = _extract_recipe_vp_matches(
            recipe, self.taste_profile, self.pantry_config, self.vp_map
        )
        if rid:
            self.vp_matches_cache[rid] = matches
        return matches

    def get_vp_base_bonus(self, recipe: dict[str, Any], rid: str) -> float:
        """Compute un-depleted Virtual Pantry bonus weighted by synergy_weight."""
        if self.synergy_w <= 0 or not self.vp_entries:
            return 0.0
        if rid and rid in self.vp_base_cache:
            return self.vp_base_cache[rid]
        matches = self.get_vp_matches(recipe, rid)
        if not matches:
            if rid:
                self.vp_base_cache[rid] = 0.0
            return 0.0
        synergy_factor = self.synergy_w / 50.0
        pts = 0.0
        for vp_key, (_canon, rec_need, _unit) in matches.items():
            vp_init = float(self.vp_entries[vp_key]["initial_amount"])
            if vp_init <= 0.01:
                continue
            frac = min(vp_init, rec_need) / vp_init
            pts += (28.0 + 18.0 * frac) * synergy_factor
        bonus_val = min(self.max_vp_bonus, pts)
        if rid:
            self.vp_base_cache[rid] = bonus_val
        return bonus_val

    def base_score_no_oos(self, recipe: dict[str, Any], rid: str) -> float:
        """Compute slot-independent score excluding OOS/FP availability checks."""
        if rid:
            cached = self.base_no_oos_cache.get(rid)
            if cached is not None:
                return cached

        score = 50.0
        is_loved = rid in self.loved_ids
        if is_loved and self.loved_w > 0:
            score += 25.0 * (self.loved_w / 60.0)

        if rid in self.recent_ids:
            score -= 80.0

        raw_rating = recipe.get("rating")
        if self.rating_w > 0 and raw_rating is not None:
            try:
                score += max(-8.0, (float(raw_rating) - 4.0) * 12.0) * (self.rating_w / 50.0)
            except (TypeError, ValueError):
                pass

        is_fav = bool(recipe.get("is_favorite") or is_loved)
        if not is_fav and self.discovery_ratio >= 55:
            score += (self.discovery_ratio - 50) * 0.28
        elif is_fav and self.discovery_ratio <= 45:
            score += (50 - self.discovery_ratio) * 0.32

        if self.tag_w > 0 and (self.liked_tag_specs or self.pref_cats or self.hint_words):
            tag_factor = self.tag_w / 60.0
            searchable = self.get_searchable(recipe, rid)
            for t_clean, tokens in self.liked_tag_specs:
                if t_clean in searchable or any(tok in searchable for tok in tokens):
                    score += 10.0 * tag_factor

            if self.pref_cats and _recipe_matches_preferred_categories(
                recipe, self.pref_cats, header_text=searchable
            ):
                score += 12.0 * tag_factor

            if self.hint_words:
                matches = sum(1 for w in self.hint_words if w in searchable)
                score += min(20.0, matches * 5.0) * tag_factor

        score += self.get_vp_base_bonus(recipe, rid)

        if rid:
            self.base_no_oos_cache[rid] = score
        return score

    def time_delta(self, recipe: dict[str, Any], is_weekend: bool) -> float:
        if self.time_w <= 0:
            return 0.0
        active_min = int(recipe.get("active_time_min") or 0)
        if active_min <= 0:
            return 0.0
        max_active = self.max_active_weekend if is_weekend else self.max_active_weekday
        time_factor = self.time_w / 50.0
        if active_min <= max_active:
            return 12.0 * time_factor
        overflow = active_min - max_active
        return -min(45.0, 15.0 + overflow * 0.8) * time_factor


def _score_with_context(
    recipe: dict[str, Any],
    is_weekend: bool,
    ctx: _ScoringContext,
    selected_recipes: list[dict[str, Any]],
    *,
    selected_fresh_sets: list[set[str]] | None = None,
    selected_type_counts: dict[str, int] | None = None,
    selected_soup_count: int | None = None,
    selected_vp_remaining: dict[str, float] | None = None,
    jitter: float = 0.0,
    min_threshold: float | None = None,
    bonus: float = 0.0,
) -> float:
    """Fast batch scoring using precomputed _ScoringContext and per-slot aggregates."""
    rid = str(recipe.get("recipe_id") or "")
    score = ctx.base_score_no_oos(recipe, rid) + ctx.time_delta(recipe, is_weekend) + bonus

    # Adjust Virtual Pantry bonus for already-selected slots consuming leftovers:
    # base_score_no_oos already added vp_base (un-depleted), so this delta is strictly <= 0.0
    # preserving the exact branch-and-bound upper bound invariant!
    if selected_recipes and ctx.synergy_w > 0 and ctx.vp_entries:
        vp_base = ctx.get_vp_base_bonus(recipe, rid)
        if vp_base > 0.0:
            if selected_vp_remaining is not None:
                vp_rem = selected_vp_remaining
            else:
                vp_rem = {k: float(v["initial_amount"]) for k, v in ctx.vp_entries.items()}
                for other in selected_recipes:
                    oid = str(other.get("recipe_id") or "")
                    for vp_k, (_c, rec_need, _u) in ctx.get_vp_matches(other, oid).items():
                        if vp_k in vp_rem:
                            vp_rem[vp_k] = max(0.0, vp_rem[vp_k] - rec_need)
            actual_pts = 0.0
            synergy_factor = ctx.synergy_w / 50.0
            for vp_k, (_c, rec_need, _u) in ctx.get_vp_matches(recipe, rid).items():
                rem_avail = vp_rem.get(vp_k, 0.0)
                if rem_avail > 0.01:
                    vp_init = float(ctx.vp_entries[vp_k]["initial_amount"])
                    if vp_init > 0.01:
                        frac = min(rem_avail, rec_need) / vp_init
                        actual_pts += (28.0 + 18.0 * frac) * synergy_factor
            vp_actual = min(ctx.max_vp_bonus, actual_pts)
            score += vp_actual - vp_base

    # Fresh-ingredient synergy & diversity with already selected recipes (independent of OOS)
    if selected_recipes:
        if ctx.synergy_w > 0:
            cand_fresh = ctx.get_fresh(recipe, rid)
            shared_items: set[str] = set()
            if selected_fresh_sets is not None:
                for other_fresh in selected_fresh_sets:
                    shared_items |= cand_fresh & other_fresh
            else:
                for other in selected_recipes:
                    oid = str(other.get("recipe_id") or "")
                    shared_items |= cand_fresh & ctx.get_fresh(other, oid)

            synergy_factor = ctx.synergy_w / 50.0
            synergy_pts = len(shared_items) * 9.0 * synergy_factor
            score += min(36.0 * synergy_factor, synergy_pts)

        cand_type = ctx.get_type(recipe, rid)
        if selected_type_counts is not None:
            same_type_count = selected_type_counts.get(cand_type, 0)
        else:
            same_type_count = sum(
                1
                for other in selected_recipes
                if ctx.get_type(other, str(other.get("recipe_id") or "")) == cand_type
            )
        if cand_type != "other" and same_type_count >= 2 and ctx.diversity_w > 0:
            score -= 18.0 * (ctx.diversity_w / 50.0)

        if ctx.max_soups > 0 and ctx.get_is_soup(recipe, rid):
            soup_count = (
                selected_soup_count
                if selected_soup_count is not None
                else sum(
                    1
                    for other in selected_recipes
                    if ctx.get_is_soup(other, str(other.get("recipe_id") or ""))
                )
            )
            if soup_count >= ctx.max_soups:
                score -= 35.0

    if jitter > 0:
        score += random.uniform(0.0, jitter)

    # Exact branch-and-bound prune: OOS penalty is strictly <= 0, so if pre-OOS score
    # already cannot exceed min_threshold, skip expensive Flaschenpost availability checks.
    if min_threshold is not None and score <= min_threshold:
        return score

    # Availability / out-of-stock penalty
    if ctx.oos_w > 0:
        if ctx.has_fp_index and ctx.fp_index is not None:
            cached_av = ctx.availability_cache.get(rid)
            if cached_av is None:
                cached_av = ctx.fp_index.check_recipe_availability(
                    recipe,
                    taste_profile=ctx.taste_profile,
                    pantry_config=ctx.pantry_config,
                    ingredient_cache=ctx.ingredient_cache,
                    out_of_stock_terms=ctx.out_of_stock_terms,
                )
                if rid:
                    ctx.availability_cache[rid] = cached_av
            unavail_list, _pct = cached_av
            if unavail_list:
                score -= min(100.0, 25.0 * len(unavail_list)) * (ctx.oos_w / 50.0)
        elif ctx.out_of_stock_terms:
            cand_fresh = ctx.get_fresh(recipe, rid)
            cand_lower = {c.lower() for c in cand_fresh}
            overlap = cand_lower & ctx.out_of_stock_terms
            if overlap:
                score -= 25.0 * len(overlap) * (ctx.oos_w / 50.0)

    return score


def _prepare_selected_aggregates(
    selected_recipes: list[dict[str, Any]], ctx: _ScoringContext
) -> tuple[list[set[str]], dict[str, int], int, dict[str, float]]:
    """Compute per-slot aggregates once for all candidates in that slot."""
    fresh_sets: list[set[str]] = []
    type_counts: dict[str, int] = {}
    soup_count = 0
    vp_remaining: dict[str, float] = {
        k: float(v["initial_amount"]) for k, v in ctx.vp_entries.items()
    }
    for other in selected_recipes:
        oid = str(other.get("recipe_id") or "")
        if ctx.synergy_w > 0:
            fresh_sets.append(ctx.get_fresh(other, oid))
            if vp_remaining:
                for vp_k, (_c, rec_need, _u) in ctx.get_vp_matches(other, oid).items():
                    if vp_k in vp_remaining:
                        vp_remaining[vp_k] = max(0.0, vp_remaining[vp_k] - rec_need)
        otype = ctx.get_type(other, oid)
        type_counts[otype] = type_counts.get(otype, 0) + 1
        if ctx.max_soups > 0 and ctx.get_is_soup(other, oid):
            soup_count += 1
    return fresh_sets, type_counts, soup_count, vp_remaining


def _rank_top_k_with_ctx(
    candidates: list[dict[str, Any]],
    is_weekend: bool,
    ctx: _ScoringContext,
    selected_recipes: list[dict[str, Any]],
    *,
    limit: int,
    jitter: float = 0.0,
    boost_ids: set[str] | None = None,
) -> list[tuple[float, dict[str, Any]]]:
    """Rank top-K recipes using exact mathematical upper-bound branch-and-bound pruning."""
    if not candidates:
        return []
    fresh_sets, type_counts, soup_count, vp_remaining = _prepare_selected_aggregates(
        selected_recipes, ctx
    )
    boost = boost_ids or set()

    # For small candidate sets, score directly without upper-bound sort overhead
    if len(candidates) <= max(limit * 4, 80):
        scored = [
            (
                _score_with_context(
                    r,
                    is_weekend,
                    ctx,
                    selected_recipes,
                    selected_fresh_sets=fresh_sets,
                    selected_type_counts=type_counts,
                    selected_soup_count=soup_count,
                    selected_vp_remaining=vp_remaining,
                    jitter=jitter,
                )
                + (40.0 if r["recipe_id"] in boost else 0.0),
                r,
            )
            for r in candidates
        ]
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return scored[:limit]

    # Exact branch-and-bound:
    # max_exact_score(r) <= base_no_oos(r) + known_oos(if cached) + time_delta(r) + max_synergy(if selected) + boost(r) + jitter
    max_syn = ctx.max_synergy_bonus if (selected_recipes and fresh_sets and any(fresh_sets)) else 0.0
    oos_factor = ctx.oos_w / 50.0 if ctx.oos_w > 0 else 0.0
    upper_items: list[tuple[float, int, dict[str, Any]]] = []
    for idx_i, r in enumerate(candidates):
        rid = str(r.get("recipe_id") or "")
        known_oos = 0.0
        if oos_factor > 0 and rid in ctx.availability_cache:
            unavail_list, _ = ctx.availability_cache[rid]
            if unavail_list:
                known_oos = -min(100.0, 25.0 * len(unavail_list)) * oos_factor
        ub = (
            ctx.base_score_no_oos(r, rid)
            + known_oos
            + ctx.time_delta(r, is_weekend)
            + max_syn
            + (40.0 if rid in boost else 0.0)
            + jitter
        )
        upper_items.append((ub, idx_i, r))

    shortlist_cap = max(limit * 25, 300)
    if len(upper_items) > shortlist_cap:
        top_items = heapq.nlargest(shortlist_cap, upper_items, key=lambda t: (t[0], -t[1]))
        chosen_by_idx: dict[int, tuple[float, int, dict[str, Any]]] = {}
        if boost:
            for t in upper_items:
                rid = str(t[2].get("recipe_id") or "")
                if rid in boost and t[1] not in chosen_by_idx:
                    chosen_by_idx[t[1]] = t
        for t in top_items:
            chosen_by_idx.setdefault(t[1], t)
        ranked_items = list(chosen_by_idx.values())
        ranked_items.sort(key=lambda t: (t[0], -t[1]), reverse=True)
    else:
        upper_items.sort(key=lambda t: (t[0], -t[1]), reverse=True)
        ranked_items = upper_items

    min_heap: list[tuple[float, int, dict[str, Any]]] = []
    for ub, idx_i, r in ranked_items:
        threshold = min_heap[0][0] if len(min_heap) >= limit else None
        if threshold is not None and ub < threshold:
            break
        rid = str(r.get("recipe_id") or "")
        sc = _score_with_context(
            r,
            is_weekend,
            ctx,
            selected_recipes,
            selected_fresh_sets=fresh_sets,
            selected_type_counts=type_counts,
            selected_soup_count=soup_count,
            selected_vp_remaining=vp_remaining,
            jitter=jitter,
            min_threshold=threshold,
            bonus=40.0 if rid in boost else 0.0,
        )
        entry = (sc, -idx_i, r)
        if len(min_heap) < limit:
            heapq.heappush(min_heap, entry)
        elif (sc, -idx_i) > min_heap[0][:2]:
            heapq.heapreplace(min_heap, entry)

    min_heap.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [(sc, r) for sc, _, r in min_heap]


def score_recipe_for_slot(
    recipe: dict[str, Any],
    day_key: str,
    taste_profile: dict[str, Any],
    selected_recipes: list[dict[str, Any]],
    pantry_config: dict[str, list[str]],
    recent_ids: set[str],
    synergy_cache: dict[str, set[str]],
    *,
    out_of_stock_terms: set[str] | None = None,
    flaschenpost_catalog_index: FlaschenpostCatalogIndex | None = None,
    ingredient_cache: dict[str, dict[str, Any]] | None = None,
    availability_cache: dict[str, tuple[list[str], int | None]] | None = None,
    virtual_pantry: list[dict[str, Any]] | None = None,
    target_week_start: str | None = None,
    jitter: float = 0.0,
) -> float:
    """Compute composite preference + synergy + leftover + rating + discovery + time-fit score."""
    ctx = _ScoringContext(
        taste_profile,
        pantry_config,
        recent_ids,
        synergy_cache,
        out_of_stock_terms=out_of_stock_terms,
        flaschenpost_catalog_index=flaschenpost_catalog_index,
        ingredient_cache=ingredient_cache,
        availability_cache=availability_cache,
        virtual_pantry=virtual_pantry,
        target_week_start=target_week_start,
    )
    return _score_with_context(
        recipe,
        day_key in ("sat", "sun"),
        ctx,
        selected_recipes,
        jitter=jitter,
    )


def _slot_recipe_summary(recipe: dict[str, Any]) -> dict[str, Any]:
    """Return normalized recipe dict stored in a draft slot."""
    is_fav = bool(recipe.get("is_favorite") or recipe.get("collections"))
    source = str(recipe.get("source") or ("favorite" if is_fav else "catalog"))
    summary: dict[str, Any] = {
        "recipe_id": recipe["recipe_id"],
        "title": recipe["title"],
        "image_url": recipe.get("image_url"),
        "thumbnail_url": recipe.get("thumbnail_url") or recipe.get("image_url"),
        "rating": recipe.get("rating"),
        "rating_count": int(recipe.get("rating_count") or 0),
        "active_time_min": int(recipe.get("active_time_min") or 0),
        "total_time_min": int(recipe.get("total_time_min") or 0),
        "portions": int(recipe.get("portions") or 2),
        "categories": list(recipe.get("categories") or []),
        "category_ids": list(recipe.get("category_ids") or []),
        "collections": list(recipe.get("collections") or []),
        "ingredients": list(recipe.get("ingredients") or []),
        "nutrition": recipe.get("nutrition"),
        "cookidoo_url": recipe.get("cookidoo_url") or "",
        "source": source,
        "is_favorite": is_fav,
        "discovery_badge": "Euer Favorit" if is_fav else "Neu entdeckt",
        "is_custom": bool(recipe.get("is_custom", False)),
    }
    if recipe.get("translated_to"):
        summary["translated_to"] = str(recipe["translated_to"])
    if recipe.get("original_title"):
        summary["original_title"] = str(recipe["original_title"])
    return summary


def _suggestion_preview(recipe: dict[str, Any]) -> dict[str, Any]:
    """Return lightweight recipe preview for the 5-per-day UI selector."""
    is_fav = bool(recipe.get("is_favorite") or recipe.get("collections"))
    preview: dict[str, Any] = {
        "recipe_id": str(recipe["recipe_id"]),
        "title": str(recipe.get("title") or ""),
        "image_url": recipe.get("image_url"),
        "thumbnail_url": recipe.get("thumbnail_url") or recipe.get("image_url"),
        "rating": recipe.get("rating"),
        "rating_count": int(recipe.get("rating_count") or 0),
        "active_time_min": int(recipe.get("active_time_min") or 0),
        "total_time_min": int(recipe.get("total_time_min") or 0),
        "categories": list(recipe.get("categories") or [])[:3],
        "is_favorite": is_fav,
    }
    if recipe.get("translated_to"):
        preview["translated_to"] = str(recipe["translated_to"])
    if recipe.get("original_title"):
        preview["original_title"] = str(recipe["original_title"])
    return preview


def compute_slot_synergy_badges(
    slots: list[dict[str, Any]],
    taste_profile: dict[str, Any],
    pantry_config: dict[str, list[str]],
    llm_synergy_notes: dict[str, str] | None = None,
    *,
    synergy_cache: dict[str, set[str]] | None = None,
) -> dict[str, str]:
    """Compute human-readable German synergy badges per day_key."""
    slot_fresh: dict[str, set[str]] = {}
    slot_day_label: dict[str, str] = {}
    cache = synergy_cache if synergy_cache is not None else {}
    for slot in slots:
        recipe = slot.get("recipe")
        if not recipe:
            continue
        dk = str(slot["day_key"])
        rid = str(recipe.get("recipe_id") or "")
        slot_day_label[dk] = str(slot.get("day_label") or dk)
        fresh = cache.get(rid) if rid else None
        if fresh is None:
            fresh = extract_fresh_synergy_ingredients(
                recipe, taste_profile, pantry_config
            )
            if rid:
                cache[rid] = fresh
        slot_fresh[dk] = fresh

    badges: dict[str, str] = {}
    llm_notes = llm_synergy_notes or {}
    for slot in slots:
        recipe = slot.get("recipe")
        if not recipe:
            continue
        dk = str(slot["day_key"])
        rid = str(recipe.get("recipe_id") or "")
        my_fresh = slot_fresh.get(dk, set())

        best_partner_day: str | None = None
        best_shared: list[str] = []
        for other_slot in slots:
            odk = str(other_slot["day_key"])
            if odk == dk or not other_slot.get("recipe"):
                continue
            shared = sorted(
                my_fresh & slot_fresh.get(odk, set()),
                key=lambda x: x.lower(),
            )
            if len(shared) > len(best_shared):
                best_shared = shared
                best_partner_day = slot_day_label.get(odk, odk)

        if best_shared and best_partner_day:
            top_items = best_shared[:2]
            joined = " & ".join(top_items)
            badges[dk] = f"Teilt {joined} mit {best_partner_day}"
        elif rid in llm_notes and llm_notes[rid]:
            badges[dk] = str(llm_notes[rid])
        elif dk in llm_notes and llm_notes[dk]:
            badges[dk] = str(llm_notes[dk])

    return badges


def compute_slot_pantry_badges(
    slots: list[dict[str, Any]],
    taste_profile: dict[str, Any],
    pantry_config: dict[str, list[str]],
    virtual_pantry: list[dict[str, Any]] | None = None,
    *,
    week_start: str | None = None,
) -> dict[str, str]:
    """Compute human-readable German Virtual Pantry consumption badges per day_key."""
    vp_map = build_virtual_pantry_map(virtual_pantry, target_week_start=week_start)
    entries = vp_map.get("entries") or {}
    if not entries:
        return {}

    vp_rem = {k: float(v["initial_amount"]) for k, v in entries.items()}
    badges: dict[str, str] = {}

    def _fmt_part(amt: float, u: str, canon: str) -> str:
        disp = format_amount_display(amt, u)
        if u == "stk":
            disp = f"{disp} Stk."
        return f"{disp} {canon}" if disp else canon

    for slot in slots:
        recipe = slot.get("recipe")
        if not recipe:
            continue
        dk = str(slot["day_key"])
        matches = _extract_recipe_vp_matches(
            recipe,
            taste_profile,
            pantry_config,
            vp_map,
            portions_override=slot.get("portions_override"),
        )
        if not matches:
            continue
        used_parts: list[str] = []
        for vp_k, (canon, need, unit) in matches.items():
            rem_avail = vp_rem.get(vp_k, 0.0)
            if rem_avail <= 0.01:
                continue
            used = min(rem_avail, need)
            used = round(used, 2) if unit == "stk" else round(used, 1)
            if used <= 0.01:
                continue
            vp_rem[vp_k] = max(0.0, round(rem_avail - used, 2))
            used_parts.append(_fmt_part(used, unit, canon))

        if len(used_parts) == 1:
            badges[dk] = f"{used_parts[0]} aus Vorrat"
        elif len(used_parts) == 2:
            badges[dk] = f"{used_parts[0]} + {used_parts[1]} aus Vorrat"
        elif len(used_parts) > 2:
            badges[dk] = f"{used_parts[0]} +{len(used_parts) - 1} weitere aus Vorrat"

    return badges


def build_alternatives_queue(
    day_key: str,
    used_recipe_ids: set[str],
    selected_recipes: list[dict[str, Any]],
    allowed_candidates: list[dict[str, Any]],
    recent_ids: set[str],
    taste_profile: dict[str, Any],
    pantry_config: dict[str, list[str]],
    synergy_cache: dict[str, set[str]],
    *,
    out_of_stock_terms: set[str] | None = None,
    flaschenpost_catalog_index: FlaschenpostCatalogIndex | None = None,
    ingredient_cache: dict[str, dict[str, Any]] | None = None,
    availability_cache: dict[str, tuple[list[str], int | None]] | None = None,
    virtual_pantry: list[dict[str, Any]] | None = None,
    target_week_start: str | None = None,
    exclude_ids: set[str] | None = None,
    boost_ids: set[str] | None = None,
    limit: int = 12,
    _scoring_ctx: _ScoringContext | None = None,
) -> list[str]:
    """Build ranked list of alternative recipe IDs for instant 1-tap swap."""
    excl = used_recipe_ids | (exclude_ids or set())
    pool = [r for r in allowed_candidates if r["recipe_id"] not in excl]
    if len(pool) < 5:
        pool = [r for r in allowed_candidates if r["recipe_id"] not in used_recipe_ids]
    non_recent = [r for r in pool if r["recipe_id"] not in recent_ids]
    effective_pool = non_recent if len(non_recent) >= 5 else pool

    ctx = _scoring_ctx or _ScoringContext(
        taste_profile,
        pantry_config,
        recent_ids,
        synergy_cache,
        out_of_stock_terms=out_of_stock_terms,
        flaschenpost_catalog_index=flaschenpost_catalog_index,
        ingredient_cache=ingredient_cache,
        availability_cache=availability_cache,
        virtual_pantry=virtual_pantry,
        target_week_start=target_week_start,
    )
    top = _rank_top_k_with_ctx(
        effective_pool,
        day_key in ("sat", "sun"),
        ctx,
        selected_recipes,
        limit=limit,
        jitter=2.0,
        boost_ids=boost_ids,
    )
    return [str(r["recipe_id"]) for _, r in top]


def _build_slot_suggestions(
    slot: dict[str, Any],
    *,
    recipe_pool: dict[str, dict[str, Any]],
    other_day_used_ids: set[str],
    banned_ids: set[str],
    force_refresh: bool = False,
    exclude_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Build up to 5 stable selectable recipe previews (active + 4 alternatives) per day."""
    active_rec = slot.get("recipe")
    active_rid = str(active_rec.get("recipe_id") or "") if active_rec else ""

    existing_raw = list(slot.get("suggestions") or [])
    kept: list[dict[str, Any]] = []
    seen: set[str] = set()

    if not force_refresh and existing_raw:
        existing_ids = {str(s.get("recipe_id") or "") for s in existing_raw}
        if not active_rid or active_rid in existing_ids:
            for item in existing_raw:
                s_rid = str(item.get("recipe_id") or "")
                if not s_rid or s_rid in seen or s_rid in banned_ids:
                    continue
                if s_rid != active_rid and s_rid in other_day_used_ids:
                    continue
                source_rec = recipe_pool.get(s_rid) or (active_rec if s_rid == active_rid else item)
                kept.append(_suggestion_preview(source_rec))
                seen.add(s_rid)
                if len(kept) >= SUGGESTIONS_PER_SLOT:
                    return kept

    if active_rec and active_rid and active_rid not in seen:
        source_rec = recipe_pool.get(active_rid) or active_rec
        kept.append(_suggestion_preview(source_rec))
        seen.add(active_rid)

    excl = exclude_ids or set()
    for pass_exclude in (excl, set()):
        for alt_id in slot.get("alternatives_queue") or []:
            aid = str(alt_id or "")
            if (
                not aid
                or aid in seen
                or aid in banned_ids
                or aid in other_day_used_ids
                or aid in pass_exclude
            ):
                continue
            alt_rec = recipe_pool.get(aid)
            if not alt_rec:
                continue
            kept.append(_suggestion_preview(alt_rec))
            seen.add(aid)
            if len(kept) >= SUGGESTIONS_PER_SLOT:
                return kept[:SUGGESTIONS_PER_SLOT]
        if len(kept) >= SUGGESTIONS_PER_SLOT or not excl:
            break

    return kept[:SUGGESTIONS_PER_SLOT]


def refresh_draft_metadata(
    draft: dict[str, Any],
    recipe_pool: dict[str, dict[str, Any]],
    taste_profile: dict[str, Any],
    pantry_config: dict[str, list[str]],
    cooking_history: list[dict[str, Any]],
    ingredient_cache: dict[str, dict[str, Any]] | None = None,
    llm_synergy_notes: dict[str, str] | None = None,
    out_of_stock_terms: set[str] | None = None,
    flaschenpost_catalog_index: FlaschenpostCatalogIndex | None = None,
    extra_cooldown_ids: set[str] | None = None,
    force_refresh_suggestions_day: str | None = None,
    exclude_suggestion_ids: set[str] | None = None,
    boost_recipe_ids: set[str] | None = None,
    virtual_pantry: list[dict[str, Any]] | None = None,
    _pre_ctx: _ScoringContext | None = None,
    _pre_allowed: list[dict[str, Any]] | None = None,
    _pre_recent: set[str] | None = None,
    force_refresh_all_queues: bool = False,
    catalog_version: int | None = None,
) -> dict[str, Any]:
    """Recompute aggregated shopping lists, synergy/pantry badges, substitutions, and alternatives."""
    ws = str(draft.get("week_start") or "").strip()[:10] or None
    slots = draft.get("slots") or []
    prev_checked: dict[str, bool] = {}
    prev_items_map: dict[str, dict[str, Any]] = {}
    for bucket_name in ("to_buy", "pantry_check", "ignored"):
        for item in draft.get(bucket_name) or []:
            if "item_key" in item:
                ik = str(item["item_key"])
                prev_items_map[ik] = item
                if "checked" in item:
                    prev_checked[ik] = bool(item["checked"])

    agg = aggregate_week_ingredients(
        slots,
        taste_profile=taste_profile,
        pantry_config=pantry_config,
        ingredient_cache=ingredient_cache,
        previous_checked_map=prev_checked,
        previous_items_map=prev_items_map,
        virtual_pantry=virtual_pantry,
        week_start=ws,
    )
    synergy_cache = _pre_ctx.synergy_cache if _pre_ctx is not None else {}
    synergies = compute_slot_synergy_badges(
        slots,
        taste_profile,
        pantry_config,
        llm_synergy_notes=llm_synergy_notes,
        synergy_cache=synergy_cache,
    )
    pantry_badges = compute_slot_pantry_badges(
        slots,
        taste_profile,
        pantry_config,
        virtual_pantry=virtual_pantry,
        week_start=ws,
    )

    banned_ids = {str(x) for x in (taste_profile.get("banned_recipe_ids") or [])}
    used_ids = {
        str(s["recipe"]["recipe_id"])
        for s in slots
        if s.get("recipe") and s["recipe"].get("recipe_id")
    }
    effective_oos = set(out_of_stock_terms or set())
    confirmed_in_stock: set[str] = set()
    for bucket_name in ("to_buy", "pantry_check"):
        for it in agg.get(bucket_name) or []:
            if it.get("stock_status") == "not_found":
                if it.get("canonical_name"):
                    effective_oos.add(str(it["canonical_name"]).lower())
                if it.get("product"):
                    effective_oos.add(str(it["product"]).lower())
            elif it.get("stock_status") == "in_stock":
                if it.get("canonical_name"):
                    confirmed_in_stock.add(str(it["canonical_name"]).lower())

    avail_checker = flaschenpost_catalog_index or FlaschenpostCatalogIndex()

    allowed: list[dict[str, Any]] | None = None
    effective_recent: set[str] | None = None
    availability_cache: dict[str, tuple[list[str], int | None]] | None = None
    searchable_cache: dict[str, Any] | None = None
    scoring_ctx: _ScoringContext | None = None

    def _ensure_lazy() -> None:
        nonlocal allowed, effective_recent, availability_cache, searchable_cache, scoring_ctx
        if scoring_ctx is not None:
            return
        searchable_cache = _pre_ctx.searchable_cache if _pre_ctx is not None else {}
        availability_cache = _pre_ctx.availability_cache if _pre_ctx is not None else {}
        if _pre_allowed is not None and _pre_recent is not None:
            allowed = _pre_allowed
            effective_recent = _pre_recent
        else:
            allowed, recent_ids = filter_candidates(
                recipe_pool,
                taste_profile,
                cooking_history,
                searchable_cache=searchable_cache,
                catalog_version=catalog_version,
            )
            effective_recent = recent_ids | (extra_cooldown_ids or set())
        if (
            _pre_ctx is not None
            and effective_oos == (_pre_ctx.out_of_stock_terms or set())
            and _pre_ctx.target_week_start == ws
        ):
            scoring_ctx = _pre_ctx
        else:
            scoring_ctx = _ScoringContext(
                taste_profile,
                pantry_config,
                effective_recent,
                synergy_cache,
                out_of_stock_terms=effective_oos,
                flaschenpost_catalog_index=flaschenpost_catalog_index,
                ingredient_cache=ingredient_cache,
                availability_cache=availability_cache,
                searchable_cache=searchable_cache,
                virtual_pantry=virtual_pantry,
                target_week_start=ws,
            )
            if _pre_ctx is not None:
                scoring_ctx.type_cache = _pre_ctx.type_cache
                scoring_ctx.soup_cache = _pre_ctx.soup_cache
                scoring_ctx.base_no_oos_cache = _pre_ctx.base_no_oos_cache
                scoring_ctx.vp_matches_cache = _pre_ctx.vp_matches_cache
                scoring_ctx.vp_base_cache = _pre_ctx.vp_base_cache

    for slot in slots:
        dk = str(slot["day_key"])
        slot["synergy_badge"] = synergies.get(dk)
        slot["pantry_badge"] = pantry_badges.get(dk)
        slot["substitutions"] = agg["slot_substitutions"].get(dk, [])
        if slot.get("recipe"):
            unavail, avail_pct = avail_checker.check_recipe_availability(
                slot["recipe"],
                taste_profile=taste_profile,
                pantry_config=pantry_config,
                ingredient_cache=ingredient_cache,
                out_of_stock_terms=effective_oos,
            )
            unavail = [u for u in unavail if u.lower() not in confirmed_in_stock]
            slot["unavailable_ingredients"] = unavail
            slot["available_ingredients_pct"] = avail_pct
        else:
            slot["unavailable_ingredients"] = []
            slot["available_ingredients_pct"] = None
        other_recipes = [
            s["recipe"]
            for s in slots
            if s.get("recipe") and s["day_key"] != dk
        ]
        other_used_ids = {
            str(r.get("recipe_id") or "") for r in other_recipes if r.get("recipe_id")
        }
        is_force_day = force_refresh_suggestions_day == dk
        valid_existing: list[str] = []
        seen_existing: set[str] = set()
        for rid in (slot.get("alternatives_queue") or []):
            if isinstance(rid, str) and rid not in seen_existing and rid in recipe_pool and rid not in used_ids and rid not in banned_ids:
                valid_existing.append(rid)
                seen_existing.add(rid)
        if not is_force_day and not force_refresh_all_queues and len(valid_existing) >= 5:
            slot["alternatives_queue"] = valid_existing
        else:
            _ensure_lazy()
            slot["alternatives_queue"] = build_alternatives_queue(
                dk,
                used_ids,
                other_recipes,
                allowed,
                effective_recent,
                taste_profile,
                pantry_config,
                synergy_cache,
                out_of_stock_terms=effective_oos,
                flaschenpost_catalog_index=flaschenpost_catalog_index,
                ingredient_cache=ingredient_cache,
                availability_cache=availability_cache,
                virtual_pantry=virtual_pantry,
                target_week_start=ws,
                exclude_ids=exclude_suggestion_ids if is_force_day else None,
                boost_ids=boost_recipe_ids if is_force_day else None,
                _scoring_ctx=scoring_ctx,
            )
        slot["suggestions"] = _build_slot_suggestions(
            slot,
            recipe_pool=recipe_pool,
            other_day_used_ids=other_used_ids,
            banned_ids=banned_ids,
            force_refresh=is_force_day,
            exclude_ids=exclude_suggestion_ids if is_force_day else None,
        )

    week_start = date.fromisoformat(draft["week_start"])
    draft["week_label"] = format_week_label(week_start, slots)
    draft["to_buy"] = agg["to_buy"]
    draft["pantry_check"] = agg["pantry_check"]
    draft["ignored"] = agg["ignored"]
    draft["pantry_covered"] = agg["pantry_covered"]
    draft["virtual_pantry_usage"] = agg["virtual_pantry_usage"]
    return draft


def generate_week_plan(
    *,
    recipe_pool: dict[str, dict[str, Any]],
    taste_profile: dict[str, Any],
    pantry_config: dict[str, list[str]],
    cooking_history: list[dict[str, Any]],
    existing_draft: dict[str, Any] | None = None,
    ingredient_cache: dict[str, dict[str, Any]] | None = None,
    target_week_start: date | None = None,
    llm_selected_ids: list[str] | None = None,
    llm_synergy_notes: dict[str, str] | None = None,
    out_of_stock_terms: set[str] | None = None,
    flaschenpost_catalog_index: FlaschenpostCatalogIndex | None = None,
    extra_cooldown_ids: set[str] | None = None,
    boost_recipe_ids: set[str] | None = None,
    virtual_pantry: list[dict[str, Any]] | None = None,
    catalog_version: int | None = None,
) -> dict[str, Any]:
    """Generate a new weekly draft preserving locked slots."""
    week_start = target_week_start or (
        date.fromisoformat(existing_draft["week_start"])
        if existing_draft and existing_draft.get("week_start")
        else compute_target_week_start()
    )
    active_weekdays = list(
        taste_profile.get("active_weekdays") or ["mon", "tue", "wed", "thu", "fri"]
    )
    active_weekdays = [dk for dk, _, _, _ in WEEKDAYS if dk in active_weekdays]
    if not active_weekdays:
        active_weekdays = ["mon", "tue", "wed", "thu", "fri"]

    default_portions = int(taste_profile.get("default_portions") or 2)
    searchable_cache: dict[str, str] = {}
    allowed, recent_ids = filter_candidates(
        recipe_pool,
        taste_profile,
        cooking_history,
        searchable_cache=searchable_cache,
        catalog_version=catalog_version,
    )
    effective_recent = recent_ids | (extra_cooldown_ids or set())

    existing_slots_by_day: dict[str, dict[str, Any]] = {}
    if existing_draft:
        for s in existing_draft.get("slots") or []:
            existing_slots_by_day[str(s.get("day_key"))] = s

    slots: list[dict[str, Any]] = []
    selected_recipes: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    synergy_cache: dict[str, set[str]] = {}
    availability_cache: dict[str, tuple[list[str], int | None]] = {}
    scoring_ctx = _ScoringContext(
        taste_profile,
        pantry_config,
        effective_recent,
        synergy_cache,
        out_of_stock_terms=out_of_stock_terms,
        flaschenpost_catalog_index=flaschenpost_catalog_index,
        ingredient_cache=ingredient_cache,
        availability_cache=availability_cache,
        searchable_cache=searchable_cache,
        virtual_pantry=virtual_pantry,
        target_week_start=week_start.isoformat(),
    )

    # Pass 1: Keep locked slots first so unlocked slots synergize with them
    locked_map: dict[str, dict[str, Any]] = {}
    for dk in active_weekdays:
        prev = existing_slots_by_day.get(dk)
        if prev and prev.get("locked") and prev.get("recipe"):
            rid = str(prev["recipe"].get("recipe_id") or "")
            fresh_recipe = recipe_pool.get(rid, prev["recipe"])
            locked_map[dk] = {
                "recipe": _slot_recipe_summary(fresh_recipe),
                "portions_override": int(prev.get("portions_override") or default_portions),
                "locked": True,
                "suggestions": list(prev.get("suggestions") or []),
            }
            selected_recipes.append(fresh_recipe)
            used_ids.add(rid)

    allowed_by_id = {r["recipe_id"]: r for r in allowed}
    llm_queue = [
        allowed_by_id[rid]
        for rid in (llm_selected_ids or [])
        if rid in allowed_by_id and rid not in used_ids
    ]

    # Soft discovery quota when both new catalog hits & favorites are present
    raw_ratio = taste_profile.get("discovery_ratio")
    discovery_ratio = int(raw_ratio if raw_ratio is not None else DEFAULT_DISCOVERY_RATIO)
    unlocked_count = max(0, len(active_weekdays) - len(locked_map))
    target_favorites = round(unlocked_count * (100 - discovery_ratio) / 100.0)
    picked_favorites = 0

    # Pass 2: Fill each active weekday slot
    for dk in active_weekdays:
        day_label, day_short, offset = WEEKDAY_META[dk]
        slot_date = (week_start + timedelta(days=offset)).isoformat()

        if dk in locked_map:
            info = locked_map[dk]
            slots.append(
                {
                    "day_key": dk,
                    "day_label": day_label,
                    "day_short": day_short,
                    "date": slot_date,
                    "recipe": info["recipe"],
                    "locked": True,
                    "portions_override": info["portions_override"],
                    "synergy_badge": None,
                    "pantry_badge": None,
                    "substitutions": [],
                    "alternatives_queue": [],
                    "suggestions": info.get("suggestions") or [],
                }
            )
            continue

        chosen: dict[str, Any] | None = None
        while llm_queue and chosen is None:
            cand = llm_queue.pop(0)
            if cand["recipe_id"] not in used_ids:
                chosen = cand

        if chosen is None:
            pool_unused = [r for r in allowed if r["recipe_id"] not in used_ids]
            non_recent = [r for r in pool_unused if r["recipe_id"] not in effective_recent]
            candidates = non_recent if non_recent else pool_unused
            if not candidates and recipe_pool:
                candidates = [
                    r for r in allowed if r["recipe_id"] not in used_ids
                ] or list(allowed)

            # Respect discovery vs. favorites split when both subpools exist
            if candidates:
                catalog_only = [
                    r
                    for r in candidates
                    if not (r.get("is_favorite") or r.get("collections"))
                ]
                favorites_only = [
                    r for r in candidates if r.get("is_favorite") or r.get("collections")
                ]
                if catalog_only and favorites_only:
                    if picked_favorites < target_favorites and discovery_ratio < 95:
                        candidates = favorites_only
                    elif discovery_ratio >= 60 and picked_favorites >= target_favorites:
                        candidates = catalog_only

            if candidates:
                top = _rank_top_k_with_ctx(
                    candidates,
                    dk in ("sat", "sun"),
                    scoring_ctx,
                    selected_recipes,
                    limit=1,
                    jitter=4.0,
                )
                chosen = top[0][1]

        if chosen is not None:
            used_ids.add(chosen["recipe_id"])
            selected_recipes.append(chosen)
            if chosen.get("is_favorite") or chosen.get("collections"):
                picked_favorites += 1

        prev_slot = existing_slots_by_day.get(dk)
        portions_override = (
            int(prev_slot.get("portions_override"))
            if prev_slot and prev_slot.get("portions_override")
            else default_portions
        )

        slots.append(
            {
                "day_key": dk,
                "day_label": day_label,
                "day_short": day_short,
                "date": slot_date,
                "recipe": _slot_recipe_summary(chosen) if chosen else None,
                "locked": False,
                "portions_override": portions_override,
                "synergy_badge": None,
                "pantry_badge": None,
                "substitutions": [],
                "alternatives_queue": [],
                "suggestions": [],
            }
        )

    draft: dict[str, Any] = {
        "status": "draft" if any(s.get("recipe") for s in slots) else "empty",
        "week_start": week_start.isoformat(),
        "week_label": format_week_label(week_start, slots),
        "slots": slots,
        "to_buy": [],
        "pantry_check": [],
        "ignored": [],
        "pantry_covered": [],
        "virtual_pantry_usage": [],
        "virtual_pantry_committed": False,
        "committed_at": None,
    }

    return refresh_draft_metadata(
        draft,
        recipe_pool,
        taste_profile,
        pantry_config,
        cooking_history,
        ingredient_cache=ingredient_cache,
        llm_synergy_notes=llm_synergy_notes,
        out_of_stock_terms=out_of_stock_terms,
        flaschenpost_catalog_index=flaschenpost_catalog_index,
        extra_cooldown_ids=extra_cooldown_ids,
        virtual_pantry=virtual_pantry,
        _pre_ctx=scoring_ctx,
        _pre_allowed=allowed,
        _pre_recent=effective_recent,
        catalog_version=catalog_version,
    )


def swap_slot_recipe(
    draft: dict[str, Any],
    day_key: str,
    *,
    recipe_pool: dict[str, dict[str, Any]],
    taste_profile: dict[str, Any],
    pantry_config: dict[str, list[str]],
    cooking_history: list[dict[str, Any]],
    ingredient_cache: dict[str, dict[str, Any]] | None = None,
    mode: str = "smart",
    recipe_id: str | None = None,
    keep_suggestions: bool = True,
    out_of_stock_terms: set[str] | None = None,
    flaschenpost_catalog_index: FlaschenpostCatalogIndex | None = None,
    extra_cooldown_ids: set[str] | None = None,
    boost_recipe_ids: set[str] | None = None,
    virtual_pantry: list[dict[str, Any]] | None = None,
    catalog_version: int | None = None,
) -> dict[str, Any]:
    """Swap a single day slot either with next smart alternative or explicit recipe_id."""
    ws = str(draft.get("week_start") or "").strip()[:10] or None
    slots = draft.get("slots") or []
    target_slot = next((s for s in slots if s["day_key"] == day_key), None)
    if target_slot is None:
        return draft

    used_ids = {
        str(s["recipe"]["recipe_id"])
        for s in slots
        if s.get("recipe") and s["day_key"] != day_key
    }
    current_rid = (
        str(target_slot["recipe"]["recipe_id"]) if target_slot.get("recipe") else None
    )
    existing_suggestion_ids = {
        str(s.get("recipe_id") or "") for s in (target_slot.get("suggestions") or [])
    }

    chosen: dict[str, Any] | None = None
    force_refresh_day: str | None = None
    pre_allowed: list[dict[str, Any]] | None = None
    pre_recent: set[str] | None = None
    pre_ctx: _ScoringContext | None = None

    if recipe_id and recipe_id in recipe_pool:
        chosen = recipe_pool[recipe_id]
        if not (keep_suggestions and recipe_id in existing_suggestion_ids):
            force_refresh_day = day_key
    elif mode != "search":
        force_refresh_day = day_key
        boost = boost_recipe_ids or set()
        if boost:
            # Prefer freshly fetched Cookidoo recipes when rerolling ("Andere 5" / "Tauschen")
            fresh_pool = [
                recipe_pool[rid]
                for rid in boost
                if rid in recipe_pool
                and rid != current_rid
                and rid not in used_ids
                and rid not in existing_suggestion_ids
            ]
            if fresh_pool:
                other_recipes = [
                    s["recipe"] for s in slots if s.get("recipe") and s["day_key"] != day_key
                ]
                synergy_cache: dict[str, set[str]] = {}
                availability_cache_sw: dict[str, tuple[list[str], int | None]] = {}
                ctx_sw = _ScoringContext(
                    taste_profile,
                    pantry_config,
                    set(extra_cooldown_ids or set()),
                    synergy_cache,
                    out_of_stock_terms=out_of_stock_terms,
                    flaschenpost_catalog_index=flaschenpost_catalog_index,
                    ingredient_cache=ingredient_cache,
                    availability_cache=availability_cache_sw,
                    virtual_pantry=virtual_pantry,
                    target_week_start=ws,
                )
                top = _rank_top_k_with_ctx(
                    fresh_pool,
                    day_key in ("sat", "sun"),
                    ctx_sw,
                    other_recipes,
                    limit=1,
                    jitter=3.0,
                )
                chosen = top[0][1]

        queue = list(target_slot.get("alternatives_queue") or [])
        # Prefer alternatives not currently shown in the 5-suggestion strip
        if chosen is None:
            for alt_id in queue:
                if (
                    alt_id != current_rid
                    and alt_id not in used_ids
                    and alt_id not in existing_suggestion_ids
                    and alt_id in recipe_pool
                ):
                    chosen = recipe_pool[alt_id]
                    break
        if chosen is None:
            for alt_id in queue:
                if alt_id != current_rid and alt_id not in used_ids and alt_id in recipe_pool:
                    chosen = recipe_pool[alt_id]
                    break

        if chosen is None:
            allowed, recent_ids = filter_candidates(
                recipe_pool,
                taste_profile,
                cooking_history,
                catalog_version=catalog_version,
            )
            pre_allowed = allowed
            pre_recent = recent_ids | (extra_cooldown_ids or set())
            effective_recent = pre_recent
            pool = [
                r
                for r in allowed
                if r["recipe_id"] != current_rid
                and r["recipe_id"] not in used_ids
                and r["recipe_id"] not in existing_suggestion_ids
            ]
            if not pool:
                pool = [
                    r
                    for r in allowed
                    if r["recipe_id"] != current_rid and r["recipe_id"] not in used_ids
                ]
            if not pool:
                pool = [r for r in allowed if r["recipe_id"] != current_rid]
            if pool:
                other_recipes = [
                    s["recipe"] for s in slots if s.get("recipe") and s["day_key"] != day_key
                ]
                synergy_cache_fb: dict[str, set[str]] = {}
                availability_cache_fb: dict[str, tuple[list[str], int | None]] = {}
                ctx_fb = _ScoringContext(
                    taste_profile,
                    pantry_config,
                    effective_recent,
                    synergy_cache_fb,
                    out_of_stock_terms=out_of_stock_terms,
                    flaschenpost_catalog_index=flaschenpost_catalog_index,
                    ingredient_cache=ingredient_cache,
                    availability_cache=availability_cache_fb,
                    virtual_pantry=virtual_pantry,
                    target_week_start=ws,
                )
                pre_ctx = ctx_fb
                top_fb = _rank_top_k_with_ctx(
                    pool,
                    day_key in ("sat", "sun"),
                    ctx_fb,
                    other_recipes,
                    limit=1,
                    jitter=3.0,
                )
                chosen = top_fb[0][1]

    if chosen is not None:
        target_slot["recipe"] = _slot_recipe_summary(chosen)
        draft["status"] = "draft"

    return refresh_draft_metadata(
        draft,
        recipe_pool,
        taste_profile,
        pantry_config,
        cooking_history,
        ingredient_cache=ingredient_cache,
        out_of_stock_terms=out_of_stock_terms,
        flaschenpost_catalog_index=flaschenpost_catalog_index,
        extra_cooldown_ids=extra_cooldown_ids,
        force_refresh_suggestions_day=force_refresh_day,
        exclude_suggestion_ids=existing_suggestion_ids if force_refresh_day else None,
        boost_recipe_ids=boost_recipe_ids if force_refresh_day else None,
        virtual_pantry=virtual_pantry,
        _pre_allowed=pre_allowed,
        _pre_recent=pre_recent,
        _pre_ctx=pre_ctx,
        catalog_version=catalog_version,
    )
