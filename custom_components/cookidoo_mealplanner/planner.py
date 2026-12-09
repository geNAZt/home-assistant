"""Deterministic HelloFresh-style weekly meal curation, synergy scoring, and slot logic."""

from __future__ import annotations

from datetime import date, timedelta
import random
import re
from typing import Any

from .const import DEFAULT_DISCOVERY_RATIO, DEFAULT_MIN_RATING, WEEKDAY_META, WEEKDAYS
from .normalizer import (
    aggregate_week_ingredients,
    parse_ingredient_entry,
)

SUGGESTIONS_PER_SLOT = 5

# High-value perishable ingredients where sharing across 2 meals cuts food waste
HIGH_SYNERGY_KEYWORDS: set[str] = {
    "kokosmilch",
    "schlagsahne",
    "crème fraîche",
    "schmand",
    "saure sahne",
    "frischkäse",
    "ricotta",
    "mascarpone",
    "mozzarella",
    "feta",
    "hirtenkäse",
    "petersilie",
    "koriander",
    "schnittlauch",
    "basilikum",
    "dill",
    "minze",
    "frühlingszwiebeln",
    "weißkohl",
    "spitzkohl",
    "rotkohl",
    "babyspinat",
    "spinat",
    "karotten",
    "paprika",
    "zucchini",
    "lauch",
    "champignons",
    "ingwer",
    "limetten",
    "zitronen",
    "avocados",
    "salatgurke",
    "rucola",
    "tomatenmark",
    "passierte tomaten",
    "hähnchenbrustfilet",
    "hackfleisch",
    "rinderhackfleisch",
    "lachsfilet",
}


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


def _recipe_contains_disliked(
    recipe: dict[str, Any], disliked_ingredients: list[str]
) -> bool:
    """Return True if recipe contains any excluded/disliked ingredient."""
    if not disliked_ingredients:
        return False
    searchable = _recipe_searchable_text(recipe)
    for bad in disliked_ingredients:
        b = bad.strip().lower()
        if not b:
            continue
        if re.search(rf"(?<![a-zäöüß]){re.escape(b)}(?![a-zäöüß])", searchable) or (
            len(b) >= 5 and b in searchable
        ):
            return True
    return False


def extract_fresh_synergy_ingredients(
    recipe: dict[str, Any],
    taste_profile: dict[str, Any],
    pantry_config: dict[str, list[str]],
) -> set[str]:
    """Return set of canonical fresh/perishable ingredient names for synergy scoring."""
    substitutions = dict(taste_profile.get("substitutions") or {})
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


def filter_candidates(
    recipe_pool: dict[str, dict[str, Any]],
    taste_profile: dict[str, Any],
    cooking_history: list[dict[str, Any]],
    reference_date: date | None = None,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Return (allowed_recipes, cooldown_recipe_ids).

    Hard-filters banned recipes, disliked ingredients, and low-rated catalog items.
    """
    banned_ids = {str(x) for x in (taste_profile.get("banned_recipe_ids") or [])}
    loved_ids = {str(x) for x in (taste_profile.get("loved_recipe_ids") or [])}
    disliked = list(taste_profile.get("disliked_ingredients") or [])
    raw_cooldown = taste_profile.get("cooldown_weeks")
    cooldown_weeks = int(raw_cooldown if raw_cooldown is not None else 6)
    min_rating = float(
        taste_profile.get("min_rating")
        if taste_profile.get("min_rating") is not None
        else DEFAULT_MIN_RATING
    )
    recent_ids = get_cooldown_recipe_ids(cooking_history, cooldown_weeks, reference_date)

    allowed: list[dict[str, Any]] = []
    for recipe in recipe_pool.values():
        rid = str(recipe.get("recipe_id") or "")
        if not rid or rid in banned_ids:
            continue
        if _recipe_contains_disliked(recipe, disliked):
            continue
        is_fav = bool(recipe.get("is_favorite") or recipe.get("collections") or rid in loved_ids)
        rec_rating = recipe.get("rating")
        if not is_fav and rec_rating is not None:
            try:
                if float(rec_rating) < min_rating:
                    continue
            except (TypeError, ValueError):
                pass
        allowed.append(recipe)
    return allowed, recent_ids


def _primary_protein_or_type(recipe: dict[str, Any]) -> str:
    """Roughly classify primary dish style/protein for week diversity."""
    text = _recipe_searchable_text(recipe)
    for tag, keywords in (
        ("poultry", ("hähnchen", "pute", "hühnchen", "geflügel")),
        ("beef_pork", ("rind", "hackfleisch", "schwein", "speck")),
        ("fish", ("lachs", "fisch", "garnele", "kabeljau", "thunfisch")),
        ("soup", ("suppe", "eintopf", "cremesuppe")),
        ("pasta", ("spaghetti", "penne", "nudeln", "pasta", "lasagne", "gnocchi")),
        ("curry", ("curry", "kokosmilch")),
    ):
        if any(k in text for k in keywords):
            return tag
    return "other"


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
    jitter: float = 0.0,
) -> float:
    """Compute composite preference + synergy + rating + discovery + time-fit score."""
    rid = str(recipe.get("recipe_id") or "")
    score = 50.0

    # Loved boost
    loved_ids = {str(x) for x in (taste_profile.get("loved_recipe_ids") or [])}
    is_loved = rid in loved_ids
    if is_loved:
        score += 25.0

    # Cooldown penalty (soft if needed, usually filtered first)
    if rid in recent_ids:
        score -= 80.0

    # Star rating boost
    raw_rating = recipe.get("rating")
    if raw_rating is not None:
        try:
            score += max(-8.0, (float(raw_rating) - 4.0) * 12.0)
        except (TypeError, ValueError):
            pass

    # Discovery vs. Favorites ratio preference (0=all favorites .. 100=all new catalog)
    raw_ratio = taste_profile.get("discovery_ratio")
    discovery_ratio = int(raw_ratio if raw_ratio is not None else DEFAULT_DISCOVERY_RATIO)
    is_fav = bool(recipe.get("is_favorite") or is_loved)
    if not is_fav and discovery_ratio >= 55:
        score += (discovery_ratio - 50) * 0.28
    elif is_fav and discovery_ratio <= 45:
        score += (50 - discovery_ratio) * 0.32

    # Time budget fit
    is_weekend = day_key in ("sat", "sun")
    max_active = int(
        taste_profile.get(
            "max_active_minutes_weekend" if is_weekend else "max_active_minutes_weekday",
            60 if is_weekend else 30,
        )
    )
    active_min = int(recipe.get("active_time_min") or 0)
    if active_min > 0:
        if active_min <= max_active:
            score += 12.0
        else:
            overflow = active_min - max_active
            score -= min(45.0, 15.0 + overflow * 0.8)

    # Liked tags & AI hint keywords
    searchable = _recipe_searchable_text(recipe)
    for tag in taste_profile.get("liked_tags") or []:
        t_clean = tag.strip().lower()
        if not t_clean:
            continue
        tokens = [tok.strip() for tok in re.split(r"[&/,]+", t_clean) if len(tok.strip()) >= 3]
        if t_clean in searchable or any(tok in searchable for tok in tokens):
            score += 10.0

    ai_hint = str(taste_profile.get("ai_hint") or "").lower()
    if ai_hint:
        hint_words = [w for w in re.findall(r"[a-zäöüß]{4,}", ai_hint)]
        matches = sum(1 for w in set(hint_words) if w in searchable)
        score += min(20.0, matches * 5.0)

    # Fresh ingredients for synergy & out-of-stock penalty
    cand_fresh = synergy_cache.get(rid)
    if cand_fresh is None:
        cand_fresh = extract_fresh_synergy_ingredients(recipe, taste_profile, pantry_config)
        synergy_cache[rid] = cand_fresh

    if out_of_stock_terms:
        cand_lower = {c.lower() for c in cand_fresh}
        if cand_lower & out_of_stock_terms:
            score -= 25.0

    # Fresh-ingredient synergy with already selected recipes
    if selected_recipes:
        shared_items: set[str] = set()
        for other in selected_recipes:
            oid = str(other.get("recipe_id") or "")
            other_fresh = synergy_cache.get(oid)
            if other_fresh is None:
                other_fresh = extract_fresh_synergy_ingredients(
                    other, taste_profile, pantry_config
                )
                synergy_cache[oid] = other_fresh
            shared_items |= cand_fresh & other_fresh

        synergy_pts = 0.0
        for item in shared_items:
            synergy_pts += 15.0 if item.lower() in HIGH_SYNERGY_KEYWORDS else 9.0
        score += min(36.0, synergy_pts)

        # Diversity penalty against repeating same dish archetype too often
        cand_type = _primary_protein_or_type(recipe)
        same_type_count = sum(
            1 for other in selected_recipes if _primary_protein_or_type(other) == cand_type
        )
        if cand_type != "other" and same_type_count >= 2:
            score -= 18.0
        elif cand_type == "soup" and same_type_count >= 1:
            score -= 22.0

    if jitter > 0:
        score += random.uniform(0.0, jitter)

    return score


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
) -> dict[str, str]:
    """Compute human-readable German synergy badges per day_key."""
    slot_fresh: dict[str, set[str]] = {}
    slot_day_label: dict[str, str] = {}
    for slot in slots:
        recipe = slot.get("recipe")
        if not recipe:
            continue
        dk = str(slot["day_key"])
        slot_day_label[dk] = str(slot.get("day_label") or dk)
        slot_fresh[dk] = extract_fresh_synergy_ingredients(
            recipe, taste_profile, pantry_config
        )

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
                key=lambda x: (x.lower() not in HIGH_SYNERGY_KEYWORDS, x.lower()),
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
    exclude_ids: set[str] | None = None,
    boost_ids: set[str] | None = None,
    limit: int = 12,
) -> list[str]:
    """Build ranked list of alternative recipe IDs for instant 1-tap swap."""
    excl = used_recipe_ids | (exclude_ids or set())
    pool = [r for r in allowed_candidates if r["recipe_id"] not in excl]
    if len(pool) < 5:
        pool = [r for r in allowed_candidates if r["recipe_id"] not in used_recipe_ids]
    non_recent = [r for r in pool if r["recipe_id"] not in recent_ids]
    effective_pool = non_recent if len(non_recent) >= 5 else pool
    boost = boost_ids or set()

    scored = [
        (
            score_recipe_for_slot(
                r,
                day_key,
                taste_profile,
                selected_recipes,
                pantry_config,
                recent_ids,
                synergy_cache,
                out_of_stock_terms=out_of_stock_terms,
                jitter=2.0,
            )
            + (40.0 if r["recipe_id"] in boost else 0.0),
            r["recipe_id"],
        )
        for r in effective_pool
    ]
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [rid for _, rid in scored[:limit]]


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
                # Ensure recipe still exists in pool or is the active slot recipe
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
    ingredient_cache: dict[str, dict[str, str]] | None = None,
    llm_synergy_notes: dict[str, str] | None = None,
    out_of_stock_terms: set[str] | None = None,
    extra_cooldown_ids: set[str] | None = None,
    force_refresh_suggestions_day: str | None = None,
    exclude_suggestion_ids: set[str] | None = None,
    boost_recipe_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Recompute aggregated shopping lists, synergy badges, substitutions, alternatives, and 5 suggestions/day."""
    slots = draft.get("slots") or []
    prev_checked: dict[str, bool] = {}
    for bucket_name in ("to_buy", "pantry_check", "ignored"):
        for item in draft.get(bucket_name) or []:
            if "item_key" in item and "checked" in item:
                prev_checked[str(item["item_key"])] = bool(item["checked"])

    agg = aggregate_week_ingredients(
        slots,
        taste_profile=taste_profile,
        pantry_config=pantry_config,
        ingredient_cache=ingredient_cache,
        previous_checked_map=prev_checked,
    )
    synergies = compute_slot_synergy_badges(
        slots, taste_profile, pantry_config, llm_synergy_notes=llm_synergy_notes
    )

    allowed, recent_ids = filter_candidates(recipe_pool, taste_profile, cooking_history)
    effective_recent = recent_ids | (extra_cooldown_ids or set())
    banned_ids = {str(x) for x in (taste_profile.get("banned_recipe_ids") or [])}
    used_ids = {
        str(s["recipe"]["recipe_id"])
        for s in slots
        if s.get("recipe") and s["recipe"].get("recipe_id")
    }
    synergy_cache: dict[str, set[str]] = {}

    for slot in slots:
        dk = str(slot["day_key"])
        slot["synergy_badge"] = synergies.get(dk)
        slot["substitutions"] = agg["slot_substitutions"].get(dk, [])
        other_recipes = [
            s["recipe"]
            for s in slots
            if s.get("recipe") and s["day_key"] != dk
        ]
        other_used_ids = {
            str(r.get("recipe_id") or "") for r in other_recipes if r.get("recipe_id")
        }
        is_force_day = force_refresh_suggestions_day == dk
        slot["alternatives_queue"] = build_alternatives_queue(
            dk,
            used_ids,
            other_recipes,
            allowed,
            effective_recent,
            taste_profile,
            pantry_config,
            synergy_cache,
            out_of_stock_terms=out_of_stock_terms,
            exclude_ids=exclude_suggestion_ids if is_force_day else None,
            boost_ids=boost_recipe_ids if is_force_day else None,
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
    return draft


def generate_week_plan(
    *,
    recipe_pool: dict[str, dict[str, Any]],
    taste_profile: dict[str, Any],
    pantry_config: dict[str, list[str]],
    cooking_history: list[dict[str, Any]],
    existing_draft: dict[str, Any] | None = None,
    ingredient_cache: dict[str, dict[str, str]] | None = None,
    target_week_start: date | None = None,
    llm_selected_ids: list[str] | None = None,
    llm_synergy_notes: dict[str, str] | None = None,
    out_of_stock_terms: set[str] | None = None,
    extra_cooldown_ids: set[str] | None = None,
    boost_recipe_ids: set[str] | None = None,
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
    allowed, recent_ids = filter_candidates(recipe_pool, taste_profile, cooking_history)
    effective_recent = recent_ids | (extra_cooldown_ids or set())

    existing_slots_by_day: dict[str, dict[str, Any]] = {}
    if existing_draft:
        for s in existing_draft.get("slots") or []:
            existing_slots_by_day[str(s.get("day_key"))] = s

    slots: list[dict[str, Any]] = []
    selected_recipes: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    synergy_cache: dict[str, set[str]] = {}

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
                scored = [
                    (
                        score_recipe_for_slot(
                            r,
                            dk,
                            taste_profile,
                            selected_recipes,
                            pantry_config,
                            effective_recent,
                            synergy_cache,
                            out_of_stock_terms=out_of_stock_terms,
                            jitter=4.0,
                        ),
                        r,
                    )
                    for r in candidates
                ]
                scored.sort(key=lambda pair: pair[0], reverse=True)
                chosen = scored[0][1]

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
        extra_cooldown_ids=extra_cooldown_ids,
    )


def swap_slot_recipe(
    draft: dict[str, Any],
    day_key: str,
    *,
    recipe_pool: dict[str, dict[str, Any]],
    taste_profile: dict[str, Any],
    pantry_config: dict[str, list[str]],
    cooking_history: list[dict[str, Any]],
    ingredient_cache: dict[str, dict[str, str]] | None = None,
    mode: str = "smart",
    recipe_id: str | None = None,
    keep_suggestions: bool = True,
    out_of_stock_terms: set[str] | None = None,
    extra_cooldown_ids: set[str] | None = None,
    boost_recipe_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Swap a single day slot either with next smart alternative or explicit recipe_id."""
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
                fresh_pool.sort(
                    key=lambda r: score_recipe_for_slot(
                        r,
                        day_key,
                        taste_profile,
                        other_recipes,
                        pantry_config,
                        set(extra_cooldown_ids or set()),
                        synergy_cache,
                        out_of_stock_terms=out_of_stock_terms,
                        jitter=3.0,
                    ),
                    reverse=True,
                )
                chosen = fresh_pool[0]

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
                recipe_pool, taste_profile, cooking_history
            )
            effective_recent = recent_ids | (extra_cooldown_ids or set())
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
                synergy_cache: dict[str, set[str]] = {}
                scored = [
                    (
                        score_recipe_for_slot(
                            r,
                            day_key,
                            taste_profile,
                            other_recipes,
                            pantry_config,
                            effective_recent,
                            synergy_cache,
                            out_of_stock_terms=out_of_stock_terms,
                            jitter=3.0,
                        ),
                        r,
                    )
                    for r in pool
                ]
                scored.sort(key=lambda pair: pair[0], reverse=True)
                chosen = scored[0][1]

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
        extra_cooldown_ids=extra_cooldown_ids,
        force_refresh_suggestions_day=force_refresh_day,
        exclude_suggestion_ids=existing_suggestion_ids if force_refresh_day else None,
        boost_recipe_ids=boost_recipe_ids if force_refresh_day else None,
    )
