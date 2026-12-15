"""Full-catalog Cookidoo search client (Algolia + /search/{lang} JSON/HTML fallback)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import logging
import random
import re
import time
from typing import Any
from urllib.parse import quote, quote_plus, urlencode, urlsplit

from aiohttp import ClientError, ClientSession
from cookidoo_api import Cookidoo

from .normalizer import filter_virtual_pantry_for_week
from .const import (
    ALL_COOKIDOO_CATEGORIES,
    COOKIDOO_ALGOLIA_APP_ID,
    COOKIDOO_ALGOLIA_INDEX_PREFIX,
    DEFAULT_COUNTRY,
    DEFAULT_LANGUAGE,
    DEFAULT_MIN_RATING,
    MAIN_COURSE_CATEGORIES,
)

_LOGGER = logging.getLogger(__name__)

# UI quick-filter aliases -> Cookidoo category ID or search keyword
CATEGORY_FILTER_MAP: dict[str, tuple[str | None, str | None]] = {
    "vegetarisch": (ALL_COOKIDOO_CATEGORIES["vegetarisch"], None),
    "pasta": (ALL_COOKIDOO_CATEGORIES["pasta"], None),
    "pasta_reis": (ALL_COOKIDOO_CATEGORIES["pasta"], None),
    "fleisch": (ALL_COOKIDOO_CATEGORIES["fleisch"], None),
    "fisch": (ALL_COOKIDOO_CATEGORIES["fisch"], None),
    "suppen": (ALL_COOKIDOO_CATEGORIES["suppen"], None),
    "herzhaft_backen": (ALL_COOKIDOO_CATEGORIES["herzhaft-backen"], None),
    "vorspeisen": (ALL_COOKIDOO_CATEGORIES["vorspeisen"], None),
    "beilagen": (ALL_COOKIDOO_CATEGORIES["beilagen"], None),
    "desserts": (ALL_COOKIDOO_CATEGORIES["desserts"], None),
    "kuchen": (ALL_COOKIDOO_CATEGORIES["kuchen"], None),
    "brot": (ALL_COOKIDOO_CATEGORIES["brot"], None),
    "snacks": (ALL_COOKIDOO_CATEGORIES["snacks"], None),
    "asiatisch": (None, "Asiatisch"),
    "mediterran": (None, "Mediterran"),
    "one-pot": (None, "One-Pot"),
}

_EXCLUDED_TITLE_KEYWORDS = (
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

_EXCLUDED_CATEGORY_IDS = {
    ALL_COOKIDOO_CATEGORIES["desserts"],
    ALL_COOKIDOO_CATEGORIES["kuchen"],
    ALL_COOKIDOO_CATEGORIES["brot"],
    ALL_COOKIDOO_CATEGORIES["getraenke"],
    ALL_COOKIDOO_CATEGORIES["grundrezepte"],
    ALL_COOKIDOO_CATEGORIES["saucen"],
}


def get_catalog_crawl_slices() -> list[dict[str, Any]]:
    """Return deterministic category + letter slices covering the full Cookidoo catalog."""
    slices: list[dict[str, Any]] = []
    # 1. All Cookidoo categories (unfiltered main/side/baking/etc.)
    for cat_key, cat_id in ALL_COOKIDOO_CATEGORIES.items():
        slices.append(
            {
                "label": f"Kategorie: {cat_key}",
                "query": "",
                "categories": [cat_id],
            }
        )
    # 2. General top-level sweep (new/latest recipes)
    slices.append(
        {
            "label": "Gesamtkatalog",
            "query": "",
            "categories": None,
        }
    )
    # 3. Alphabetical slices to reach beyond Algolia's 1000-hit window in huge categories
    for ch in "abcdefghijklmnopqrstuvwxyzäöü":
        slices.append(
            {
                "label": f"Suchbuchstabe: {ch.upper()}",
                "query": ch,
                "categories": None,
            }
        )
    # 4. Category x letter slices to reach the full ~150k catalog beyond Algolia's 1000-hit window
    for cat_key, cat_id in ALL_COOKIDOO_CATEGORIES.items():
        for ch in "abcdefghijklmnopqrstuvwxyzäöü":
            slices.append(
                {
                    "label": f"Kategorie: {cat_key} ({ch.upper()})",
                    "query": ch,
                    "categories": [cat_id],
                }
            )
    return slices


@dataclass
class AlgoliaCredentials:
    """Cached short-lived Cookidoo Algolia search credentials."""

    app_id: str
    api_key: str
    index_name: str
    valid_until: float


def _localization_origin(url: str) -> str:
    """Extract https://cookidoo.xx origin from cookidoo localization URL."""
    parts = urlsplit(url)
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}"
    return "https://cookidoo.de"


def _seconds_to_minutes(val: Any) -> int:
    """Convert Cookidoo duration (seconds or ISO-like int) to positive minutes."""
    if val is None or isinstance(val, bool):
        return 0
    try:
        secs = float(val)
    except (TypeError, ValueError):
        return 0
    if secs <= 0:
        return 0
    return max(1, round(secs / 60.0))


def _resolve_image_url(raw: Any, *, thumbnail: bool = False) -> str | None:
    """Normalize Cookidoo asset image URL or template."""
    if not raw:
        return None
    url = str(raw).strip()
    if not url:
        return None
    if "{assethost}" in url:
        url = url.replace("{assethost}", "assets.tmecosys.com")
    if "{transformation}" in url:
        url = url.replace(
            "{transformation}",
            "t_web_shared_recipe_221x240" if thumbnail else "t_web_rdp_recipe_584x480_1_5x",
        )
    if url.startswith("//"):
        url = f"https:{url}"
    return url


def _is_main_course_hit(hit: dict[str, Any]) -> bool:
    """Return True if a hit looks like a main meal rather than dessert/drink/baby food."""
    title_l = str(hit.get("title") or "").lower()
    if any(bad in title_l for bad in _EXCLUDED_TITLE_KEYWORDS):
        return False
    cat_ids = {str(c) for c in (hit.get("category_ids") or [])}
    if cat_ids and cat_ids.issubset(_EXCLUDED_CATEGORY_IDS):
        return False
    return True


def normalize_catalog_hit(
    raw: dict[str, Any],
    *,
    origin: str = "https://cookidoo.de",
    language: str = DEFAULT_LANGUAGE,
    source: str = "catalog",
) -> dict[str, Any] | None:
    """Normalize either an Algolia hit or a /search/{lang} JSON hit."""
    if not isinstance(raw, dict):
        return None
    rid = str(raw.get("id") or raw.get("objectID") or "").strip()
    title = str(raw.get("title") or raw.get("name") or "").strip()
    if not rid or not title:
        return None

    rating_val = raw.get("rating")
    if isinstance(rating_val, dict):
        rating_val = rating_val.get("average") or rating_val.get("value")
    try:
        rating = round(float(rating_val), 2) if rating_val is not None else None
    except (TypeError, ValueError):
        rating = None

    count_raw = (
        raw.get("numberOfRatings")
        or raw.get("ratingCount")
        or raw.get("ratingsCount")
        or raw.get("number_of_ratings")
    )
    try:
        rating_count = int(float(count_raw)) if count_raw is not None else 0
    except (TypeError, ValueError):
        rating_count = 0

    total_min = _seconds_to_minutes(raw.get("totalTime"))
    active_min = _seconds_to_minutes(
        raw.get("activeTime") or raw.get("prepTime") or raw.get("preparationTime")
    )
    if active_min <= 0 and total_min > 0:
        # Estimate active prep time conservatively when Algolia omits prepTime
        active_min = min(total_min, max(10, round(total_min * 0.65)))

    raw_cats = raw.get("categories") or []
    cat_ids: list[str] = []
    cat_names: list[str] = []
    for c in raw_cats:
        if isinstance(c, dict):
            if c.get("id"):
                cat_ids.append(str(c["id"]))
            if c.get("title") or c.get("name"):
                cat_names.append(str(c.get("title") or c.get("name")))
        elif isinstance(c, str):
            if c.startswith("VrkNavCategory"):
                cat_ids.append(c)
            else:
                cat_names.append(c)

    raw_img = raw.get("image") or raw.get("thumbnail")
    img = _resolve_image_url(raw_img, thumbnail=False)
    thumb = _resolve_image_url(raw.get("thumbnail") or raw_img, thumbnail=True)
    portions_raw = raw.get("servingSize") or raw.get("portions") or 2
    try:
        portions = max(1, int(portions_raw))
    except (TypeError, ValueError):
        portions = 2

    return {
        "recipe_id": rid,
        "title": title,
        "image_url": img,
        "thumbnail_url": thumb,
        "rating": rating,
        "rating_count": rating_count,
        "active_time_min": active_min,
        "total_time_min": total_min,
        "portions": portions,
        "categories": cat_names,
        "category_ids": cat_ids,
        "cookidoo_url": f"{origin}/recipes/recipe/{language}/{rid}",
        "source": source,
        "is_custom": False,
    }


def parse_html_search_fallback(
    html: str,
    *,
    origin: str = "https://cookidoo.de",
    language: str = DEFAULT_LANGUAGE,
) -> list[dict[str, Any]]:
    """Extract recipe hits from Cookidoo HTML search page if JSON/Algolia rotates."""
    results: list[dict[str, Any]] = []
    seen: set[str] = set()

    # Check embedded JSON array blocks first
    for m in re.finditer(r'"hits"\s*:\s*(\[\{.*?\}\])', html, flags=re.DOTALL):
        try:
            arr = json.loads(m.group(1))
            if isinstance(arr, list):
                for raw in arr:
                    item = normalize_catalog_hit(raw, origin=origin, language=language)
                    if item and item["recipe_id"] not in seen:
                        seen.add(item["recipe_id"])
                        results.append(item)
        except json.JSONDecodeError:
            continue

    if results:
        return results

    # Fallback: parse <core-tile data-recipe-id="..."> HTML cards
    tile_re = re.compile(
        r'<core-tile[^>]*data-recipe-id=["\']([^"\']+)["\'][^>]*>(.*?)</core-tile>',
        flags=re.DOTALL | re.IGNORECASE,
    )
    for rid, block in tile_re.findall(html):
        if rid in seen:
            continue
        title_m = re.search(
            r'class=["\'][^"\']*core-tile__description-text[^"\']*["\'][^>]*>([^<]+)<',
            block,
        )
        title = title_m.group(1).strip() if title_m else ""
        if not title:
            continue
        img_m = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', block)
        rating_m = re.search(r'(\d+[.,]\d+)\s*(?:★|stars|Sterne)', block, flags=re.IGNORECASE)
        rating = float(rating_m.group(1).replace(",", ".")) if rating_m else None
        seen.add(rid)
        results.append(
            {
                "recipe_id": rid,
                "title": title,
                "image_url": _resolve_image_url(img_m.group(1)) if img_m else None,
                "thumbnail_url": _resolve_image_url(img_m.group(1)) if img_m else None,
                "rating": rating,
                "rating_count": 0,
                "active_time_min": 0,
                "total_time_min": 0,
                "portions": 2,
                "categories": [],
                "category_ids": [],
                "cookidoo_url": f"{origin}/recipes/recipe/{language}/{rid}",
                "source": "catalog",
                "is_custom": False,
            }
        )
    return results


def build_algolia_filter_string(
    *,
    categories: list[str] | None = None,
    main_courses_only: bool = True,
    max_total_time_min: int | None = None,
    min_rating: float | None = None,
    tm_version: str | None = None,
    strict: bool = True,
) -> str:
    """Build Algolia `filters` expression for Cookidoo recipe index."""
    clauses: list[str] = []

    resolved_cat_ids: list[str] = []
    for cat in categories or []:
        c_str = str(cat).strip()
        if not c_str:
            continue
        if c_str.startswith("VrkNavCategory"):
            resolved_cat_ids.append(c_str)
        elif c_str.lower() in CATEGORY_FILTER_MAP:
            cid, _ = CATEGORY_FILTER_MAP[c_str.lower()]
            if cid:
                resolved_cat_ids.append(cid)
        elif c_str.lower() in ALL_COOKIDOO_CATEGORIES:
            resolved_cat_ids.append(ALL_COOKIDOO_CATEGORIES[c_str.lower()])

    if resolved_cat_ids:
        cat_expr = " OR ".join(f"categories.id:{cid}" for cid in resolved_cat_ids)
        clauses.append(f"({cat_expr})" if len(resolved_cat_ids) > 1 else cat_expr)
    elif main_courses_only:
        main_expr = " OR ".join(
            f"categories.id:{cid}" for cid in MAIN_COURSE_CATEGORIES.values()
        )
        clauses.append(f"({main_expr})")

    if max_total_time_min and max_total_time_min > 0:
        clauses.append(f"totalTime <= {int(max_total_time_min) * 60}")

    if strict:
        if min_rating and min_rating > 0:
            clauses.append(f"rating >= {float(min_rating):.1f}")
        if tm_version:
            tm_clean = tm_version.strip().upper()
            if tm_clean == "TM7":
                clauses.append("(tmversion:TM7 OR tmversion:TM6)")
            elif tm_clean in ("TM6", "TM5"):
                clauses.append(f"tmversion:{tm_clean}")

    return " AND ".join(clauses)


def _resolve_category_ids(raw_categories: list[str] | None) -> list[str]:
    """Resolve user-friendly category keys or VrkNavCategory IDs into Algolia category IDs."""
    resolved: list[str] = []
    for cat in raw_categories or []:
        c_str = str(cat).strip()
        if not c_str:
            continue
        if c_str.startswith("VrkNavCategory"):
            resolved.append(c_str)
        elif c_str.lower() in ALL_COOKIDOO_CATEGORIES:
            resolved.append(ALL_COOKIDOO_CATEGORIES[c_str.lower()])
        elif c_str.lower() in CATEGORY_FILTER_MAP and CATEGORY_FILTER_MAP[c_str.lower()][0]:
            resolved.append(str(CATEGORY_FILTER_MAP[c_str.lower()][0]))
    return list(dict.fromkeys(resolved))


def build_sampling_queries(
    taste_profile: dict[str, Any],
    *,
    llm_queries: list[str] | None = None,
    virtual_pantry: list[dict[str, Any]] | None = None,
    target_week_start: str | None = None,
    count: int = 7,
    max_page: int = 4,
) -> list[dict[str, Any]]:
    """Build diverse parallel search specs across leftovers, profile preferences & categories."""
    specs: list[dict[str, Any]] = []
    used_queries: set[str] = set()

    pref_cat_ids = _resolve_category_ids(taste_profile.get("preferred_categories"))
    main_courses_only = bool(taste_profile.get("main_courses_only", True))
    fallback_pool = (
        list(MAIN_COURSE_CATEGORIES.values())
        if main_courses_only
        else list(ALL_COOKIDOO_CATEGORIES.values())
    )
    active_cat_ids = pref_cat_ids or fallback_pool

    # 0. Prioritize active Virtual Pantry leftover ingredients weighted by synergy_weight
    raw_syn = taste_profile.get("synergy_weight")
    synergy_w = int(raw_syn if raw_syn is not None else 50)
    vp_eligible = filter_virtual_pantry_for_week(virtual_pantry, target_week_start)
    if synergy_w > 0 and vp_eligible:
        active_vp = [
            e
            for e in vp_eligible
            if isinstance(e, dict)
            and float(e.get("amount") or 0.0) > 0.01
            and str(e.get("canonical_name") or e.get("name") or "").strip()
        ]
        active_vp.sort(key=lambda e: float(e.get("amount") or 0.0), reverse=True)
        vp_limit = 3 if synergy_w >= 70 else (2 if synergy_w >= 30 else 1)
        for vp_entry in active_vp:
            if len(specs) >= min(vp_limit, count):
                break
            q_clean = str(
                vp_entry.get("canonical_name") or vp_entry.get("name") or ""
            ).strip()
            if q_clean and q_clean.lower() not in used_queries:
                used_queries.add(q_clean.lower())
                specs.append(
                    {
                        "query": q_clean,
                        "categories": pref_cat_ids or None,
                        "page": random.randint(0, max(1, max_page // 2)),
                    }
                )

    # 1. Include LLM-expanded queries next if available
    for q in llm_queries or []:
        q_clean = str(q).strip()
        if q_clean and q_clean.lower() not in used_queries:
            used_queries.add(q_clean.lower())
            specs.append(
                {
                    "query": q_clean,
                    "categories": pref_cat_ids or None,
                    "page": random.randint(0, max(1, max_page // 2)),
                }
            )

    # 2. Extract keywords from taste_profile liked_tags
    tag_queries: list[str] = []
    for tag in taste_profile.get("liked_tags") or []:
        for part in re.split(r"[&/,]+", str(tag)):
            tok = part.strip()
            if len(tok) >= 3:
                tag_queries.append(tok)

    random.shuffle(tag_queries)
    for tq in tag_queries:
        if len(specs) >= count - 2:
            break
        if tq.lower() not in used_queries:
            used_queries.add(tq.lower())
            specs.append(
                {
                    "query": tq,
                    "categories": pref_cat_ids or None,
                    "page": random.randint(0, max(2, max_page - 1)),
                }
            )

    # 3. Fill remaining slots evenly across configured/neutral categories
    shuffled_cats = list(active_cat_ids)
    random.shuffle(shuffled_cats)
    idx = 0
    while len(specs) < count and shuffled_cats:
        cid = shuffled_cats[idx % len(shuffled_cats)]
        specs.append(
            {
                "query": "",
                "categories": [cid],
                "page": random.randint(0, max(2, max_page)),
            }
        )
        idx += 1

    return specs[:count]


class CookidooCatalogSearchClient:
    """Async full-catalog search client backed by Cookidoo Algolia + /search fallback."""

    def __init__(self, cookidoo: Cookidoo, session: ClientSession) -> None:
        """Initialize search client sharing authenticated Cookidoo session."""
        self._cookidoo = cookidoo
        self._session = session
        self._algolia_creds: AlgoliaCredentials | None = None
        self._token_lock = asyncio.Lock()

    def _origin_and_locale(self) -> tuple[str, str, str]:
        loc = self._cookidoo.localization
        origin = _localization_origin(loc.url)
        country = (loc.country_code or DEFAULT_COUNTRY).lower()
        language = loc.language or DEFAULT_LANGUAGE
        return origin, country, language

    def _auth_headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
        }
        auth = self._cookidoo.auth_data
        if auth and auth.access_token:
            headers["Authorization"] = f"Bearer {auth.access_token}"
        return headers

    async def _ensure_algolia_credentials(
        self, force_refresh: bool = False
    ) -> AlgoliaCredentials | None:
        """Fetch or reuse short-lived Algolia search token from Cookidoo."""
        now = time.time()
        if (
            not force_refresh
            and self._algolia_creds is not None
            and self._algolia_creds.valid_until > now + 180
        ):
            return self._algolia_creds

        async with self._token_lock:
            now = time.time()
            if (
                not force_refresh
                and self._algolia_creds is not None
                and self._algolia_creds.valid_until > now + 180
            ):
                return self._algolia_creds

            origin, country, language = self._origin_and_locale()
            default_index = f"{COOKIDOO_ALGOLIA_INDEX_PREFIX}{country}"
            token_url = f"{origin}/search/api/subscription/token"

            try:
                async with asyncio.timeout(12):
                    async with self._session.get(
                        token_url, headers=self._auth_headers()
                    ) as resp:
                        if resp.status == 200:
                            data = await resp.json(content_type=None)
                            api_key = str(data.get("apiKey") or "").strip()
                            if api_key:
                                valid_until = float(
                                    data.get("validUntil") or (now + 1800)
                                )
                                app_id = str(
                                    data.get("appId")
                                    or data.get("applicationId")
                                    or COOKIDOO_ALGOLIA_APP_ID
                                ).strip()
                                index_name = str(
                                    data.get("indexName") or default_index
                                ).strip()
                                self._algolia_creds = AlgoliaCredentials(
                                    app_id=app_id,
                                    api_key=api_key,
                                    index_name=index_name,
                                    valid_until=valid_until,
                                )
                                return self._algolia_creds
            except (TimeoutError, ClientError, ValueError) as err:
                _LOGGER.debug("Cookidoo subscription token endpoint unavailable: %s", err)

            # Fallback: extract Algolia config from authenticated /search/{lang} HTML
            search_page_url = f"{origin}/search/{quote(language, safe='')}"
            try:
                async with asyncio.timeout(12):
                    async with self._session.get(
                        search_page_url,
                        headers={**self._auth_headers(), "Accept": "text/html"},
                    ) as resp:
                        if resp.status == 200:
                            html = await resp.text()
                            key_m = re.search(
                                r'"(?:algoliaApiKey|searchApiKey|apiKey)"\s*:\s*"([^"]+)"',
                                html,
                            )
                            app_m = re.search(
                                r'"(?:algoliaAppId|applicationId|appId)"\s*:\s*"([A-Z0-9]{8,16})"',
                                html,
                            )
                            idx_m = re.search(
                                r'"(?:algoliaIndexName|indexName)"\s*:\s*"(recipes-production-[a-z-]+)"',
                                html,
                            )
                            if key_m:
                                self._algolia_creds = AlgoliaCredentials(
                                    app_id=app_m.group(1)
                                    if app_m
                                    else COOKIDOO_ALGOLIA_APP_ID,
                                    api_key=key_m.group(1),
                                    index_name=idx_m.group(1) if idx_m else default_index,
                                    valid_until=now + 1500,
                                )
                                return self._algolia_creds
            except (TimeoutError, ClientError, ValueError) as err:
                _LOGGER.debug("Cookidoo /search HTML bootstrap fallback failed: %s", err)

        return None

    async def _query_algolia(
        self,
        *,
        query: str,
        categories: list[str] | None,
        main_courses_only: bool,
        max_total_time_min: int | None,
        min_rating: float | None,
        tm_version: str | None,
        page: int,
        hits_per_page: int,
    ) -> dict[str, Any] | None:
        """Execute Algolia multi-index / index query with automatic strict->relaxed fallback."""
        creds = await self._ensure_algolia_credentials()
        if creds is None:
            return None

        origin, _, language = self._origin_and_locale()

        async def _post(strict: bool, creds_obj: AlgoliaCredentials) -> tuple[int, dict[str, Any] | None]:
            filter_str = build_algolia_filter_string(
                categories=categories,
                main_courses_only=main_courses_only,
                max_total_time_min=max_total_time_min,
                min_rating=min_rating,
                tm_version=tm_version,
                strict=strict,
            )
            params_dict: dict[str, Any] = {
                "query": query,
                "page": max(0, int(page)),
                "hitsPerPage": max(1, min(60, int(hits_per_page))),
            }
            if filter_str:
                params_dict["filters"] = filter_str

            multi_url = (
                f"https://{creds_obj.app_id.lower()}-dsn.algolia.net/1/indexes/*/queries"
            )
            multi_body = {
                "requests": [
                    {
                        "indexName": creds_obj.index_name,
                        "params": urlencode(params_dict, quote_via=quote_plus),
                    }
                ]
            }
            headers = {
                "X-Algolia-Application-Id": creds_obj.app_id,
                "X-Algolia-API-Key": creds_obj.api_key,
                "Content-Type": "application/json",
            }
            async with asyncio.timeout(12):
                async with self._session.post(
                    multi_url, headers=headers, json=multi_body
                ) as resp:
                    if resp.status >= 400:
                        return resp.status, None
                    payload = await resp.json(content_type=None)
                    results_list = payload.get("results") or []
                    if results_list and isinstance(results_list[0], dict):
                        return resp.status, results_list[0]
                    return resp.status, None

        try:
            status, res = await _post(True, creds)
            if status in (401, 403):
                creds = await self._ensure_algolia_credentials(force_refresh=True)
                if creds is not None:
                    status, res = await _post(True, creds)
            if status == 400:
                # Retry without optional rating/tmversion facets if index schema differs
                status, res = await _post(False, creds)
            if res is None:
                return None

            hits: list[dict[str, Any]] = []
            for raw_hit in res.get("hits") or []:
                norm = normalize_catalog_hit(
                    raw_hit, origin=origin, language=language, source="catalog"
                )
                if norm:
                    hits.append(norm)
            return {
                "hits": hits,
                "total_hits": int(res.get("nbHits") or len(hits)),
                "total_pages": int(res.get("nbPages") or 1),
                "page": int(res.get("page") or page),
                "backend": "algolia",
            }
        except (TimeoutError, ClientError, ValueError) as err:
            _LOGGER.debug("Algolia catalog query error: %s", err)
            return None

    async def _query_cookidoo_search_endpoint(
        self,
        *,
        query: str,
        categories: list[str] | None,
        max_total_time_min: int | None,
        min_rating: float | None,
        tm_version: str | None,
        page: int,
        hits_per_page: int,
    ) -> dict[str, Any] | None:
        """Fallback query directly against cookidoo.{tld}/search/{language} JSON/HTML."""
        origin, country, language = self._origin_and_locale()
        lang_path = quote(language, safe="")
        q_params: dict[str, Any] = {
            "query": query,
            "context": "recipes",
            "countries": country,
            "limit": max(1, min(50, int(hits_per_page))),
            "page": max(0, int(page)),
        }
        if max_total_time_min and max_total_time_min > 0:
            q_params["totalTime"] = int(max_total_time_min) * 60
        if categories:
            resolved = []
            for c in categories:
                if c.startswith("VrkNavCategory"):
                    resolved.append(c)
                elif c.lower() in CATEGORY_FILTER_MAP and CATEGORY_FILTER_MAP[c.lower()][0]:
                    resolved.append(str(CATEGORY_FILTER_MAP[c.lower()][0]))
            if resolved:
                q_params["categories"] = ",".join(resolved)
        if min_rating and min_rating > 0:
            q_params["ratings"] = int(min_rating)
        if tm_version:
            q_params["tmv"] = tm_version

        url = f"{origin}/search/{lang_path}?{urlencode(q_params, quote_via=quote_plus)}"
        try:
            async with asyncio.timeout(15):
                async with self._session.get(url, headers=self._auth_headers()) as resp:
                    if resp.status >= 400:
                        return None
                    ctype = resp.headers.get("Content-Type", "").lower()
                    body = await resp.text()
                    if "json" in ctype or body.lstrip().startswith("{"):
                        payload = json.loads(body)
                        data = payload.get("data") if isinstance(payload, dict) else None
                        if isinstance(data, list):
                            hits = [
                                item
                                for item in (
                                    normalize_catalog_hit(
                                        raw,
                                        origin=origin,
                                        language=language,
                                        source="catalog",
                                    )
                                    for raw in data
                                )
                                if item is not None
                            ]
                            return {
                                "hits": hits,
                                "total_hits": int(
                                    payload.get("totalHits")
                                    or payload.get("nbHits")
                                    or len(hits)
                                ),
                                "total_pages": int(payload.get("totalPages") or 1),
                                "page": page,
                                "backend": "cookidoo_json",
                            }
                    # HTML fallback if endpoint returned SSR page
                    html_hits = parse_html_search_fallback(
                        body, origin=origin, language=language
                    )
                    return {
                        "hits": html_hits,
                        "total_hits": len(html_hits),
                        "total_pages": 1,
                        "page": page,
                        "backend": "cookidoo_html",
                    }
        except (TimeoutError, ClientError, ValueError, json.JSONDecodeError) as err:
            _LOGGER.debug("Cookidoo /search fallback error: %s", err)
            return None

    async def async_verify_access(self) -> tuple[bool, str | None]:
        """Verify full-catalog search connectivity for ConfigFlow Step 1 (neutral query)."""
        res = await self.async_search_catalog(
            query="",
            main_courses_only=False,
            min_rating=None,
            min_rating_count=0,
            tm_version=None,
            hits_per_page=3,
        )
        if res.get("hits"):
            return True, res.get("backend")
        # Even if query returned 0 hits, check if Algolia credentials resolved
        creds = await self._ensure_algolia_credentials()
        if creds is not None:
            return True, "algolia_auth"
        return False, None

    async def async_search_catalog(
        self,
        *,
        query: str = "",
        categories: list[str] | None = None,
        main_courses_only: bool = True,
        max_active_time: int | None = None,
        max_total_time: int | None = None,
        min_rating: float | None = DEFAULT_MIN_RATING,
        min_rating_count: int = 5,
        tm_version: str | None = "TM7",
        page: int = 0,
        hits_per_page: int = 24,
    ) -> dict[str, Any]:
        """Search the full Cookidoo catalog with post-filtering on rating/time/main courses."""
        effective_query = query.strip()
        effective_cats = list(categories or [])

        # Expand friendly category aliases -> Cookidoo category ID or keyword query
        mapped_cats: list[str] = []
        for cat in effective_cats:
            c_low = cat.strip().lower()
            if c_low in CATEGORY_FILTER_MAP:
                cid, extra_q = CATEGORY_FILTER_MAP[c_low]
                if cid:
                    mapped_cats.append(cid)
                elif extra_q and extra_q.lower() not in effective_query.lower():
                    effective_query = f"{effective_query} {extra_q}".strip()
            else:
                mapped_cats.append(cat)

        # Estimate upper bound for totalTime if only active_time is specified
        total_bound = max_total_time
        if not total_bound and max_active_time and max_active_time > 0:
            total_bound = max(max_active_time + 25, round(max_active_time * 1.75))

        raw_result = await self._query_algolia(
            query=effective_query,
            categories=mapped_cats or None,
            main_courses_only=main_courses_only,
            max_total_time_min=total_bound,
            min_rating=min_rating,
            tm_version=tm_version,
            page=page,
            hits_per_page=hits_per_page,
        )
        if raw_result is None or not raw_result.get("hits"):
            fallback = await self._query_cookidoo_search_endpoint(
                query=effective_query,
                categories=mapped_cats or None,
                max_total_time_min=total_bound,
                min_rating=min_rating,
                tm_version=tm_version,
                page=page,
                hits_per_page=hits_per_page,
            )
            if fallback and fallback.get("hits"):
                raw_result = fallback

        if not raw_result:
            return {
                "hits": [],
                "total_hits": 0,
                "total_pages": 0,
                "page": page,
                "backend": "none",
            }

        filtered: list[dict[str, Any]] = []
        for hit in raw_result.get("hits") or []:
            if main_courses_only and not effective_query and not _is_main_course_hit(hit):
                continue
            if min_rating and hit.get("rating") is not None:
                if float(hit["rating"]) < float(min_rating):
                    continue
            if min_rating_count > 0 and hit.get("rating_count", 0) > 0:
                if int(hit["rating_count"]) < min_rating_count:
                    continue
            if max_active_time and max_active_time > 0:
                if hit.get("active_time_min", 0) > max_active_time:
                    continue
            filtered.append(hit)

        return {
            "hits": filtered,
            "total_hits": raw_result.get("total_hits", len(filtered)),
            "total_pages": raw_result.get("total_pages", 1),
            "page": raw_result.get("page", page),
            "backend": raw_result.get("backend", "algolia"),
        }

    async def async_sample_weekly_candidates(
        self,
        taste_profile: dict[str, Any],
        *,
        llm_queries: list[str] | None = None,
        virtual_pantry: list[dict[str, Any]] | None = None,
        target_week_start: str | None = None,
        per_query_hits: int = 12,
        max_page: int = 4,
    ) -> list[dict[str, Any]]:
        """Run parallel fan-out of targeted queries across the full Cookidoo catalog."""
        raw_min_rating = taste_profile.get("min_rating")
        min_rating: float | None = (
            float(raw_min_rating)
            if raw_min_rating is not None
            else DEFAULT_MIN_RATING
        )
        if min_rating is not None and min_rating <= 0:
            min_rating = None

        raw_rc = taste_profile.get("min_rating_count")
        min_rating_count = int(raw_rc) if raw_rc is not None else 10

        max_active_weekend = int(taste_profile.get("max_active_minutes_weekend") or 60)
        tm_raw = taste_profile.get("preferred_tm_version")
        tm_version = str(tm_raw).strip() if tm_raw else None

        pref_cats = _resolve_category_ids(taste_profile.get("preferred_categories"))
        main_courses_only = bool(taste_profile.get("main_courses_only", True)) and not bool(pref_cats)

        specs = build_sampling_queries(
            taste_profile,
            llm_queries=llm_queries,
            virtual_pantry=virtual_pantry,
            target_week_start=target_week_start,
            count=7,
            max_page=max_page,
        )
        tasks = [
            self.async_search_catalog(
                query=spec["query"],
                categories=spec["categories"],
                main_courses_only=main_courses_only,
                max_active_time=max(max_active_weekend, 45),
                min_rating=min_rating,
                min_rating_count=min_rating_count,
                tm_version=tm_version,
                page=spec["page"],
                hits_per_page=per_query_hits,
            )
            for spec in specs
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        deduped: dict[str, dict[str, Any]] = {}
        for res in results:
            if isinstance(res, Exception) or not isinstance(res, dict):
                continue
            for hit in res.get("hits") or []:
                rid = str(hit.get("recipe_id") or "")
                if rid and rid not in deduped:
                    deduped[rid] = hit

        candidates = list(deduped.values())
        random.shuffle(candidates)
        return candidates
