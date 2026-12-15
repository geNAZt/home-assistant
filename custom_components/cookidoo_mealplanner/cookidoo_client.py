"""Async Cookidoo API client wrapper using cookidoo-api."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import date
import inspect
import logging
from typing import TYPE_CHECKING, Any, TypeVar

from aiohttp import ClientSession, CookieJar
from cookidoo_api import (
    Cookidoo,
    CookidooAuthData,
    CookidooAuthException,
    CookidooConfig,
    CookidooException,
    CookidooParseException,
    CookidooRequestException,
    CookidooShoppingRecipeDetails,
    get_localization_options,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .const import DEFAULT_COUNTRY, DEFAULT_LANGUAGE

if TYPE_CHECKING:
    from cookidoo_api.types import CookidooCustomRecipe

_LOGGER = logging.getLogger(__name__)
_T = TypeVar("_T")


class CookidooMealplannerAuthError(Exception):
    """Raised when Cookidoo authentication fails."""


class CookidooMealplannerConnectionError(Exception):
    """Raised when Cookidoo cannot be reached or returns invalid data."""


async def async_create_cookidoo_client(
    hass: HomeAssistant,
    *,
    email: str,
    password: str,
    country: str = DEFAULT_COUNTRY,
    language: str = DEFAULT_LANGUAGE,
    token_data: dict[str, Any] | None = None,
    on_token_update: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[Cookidoo, ClientSession]:
    """Create and configure an authenticated-capable Cookidoo client and its aiohttp session."""
    country_norm = (country or DEFAULT_COUNTRY).lower()
    lang_norm = language or DEFAULT_LANGUAGE
    localizations = await get_localization_options(
        country=country_norm,
        language=lang_norm,
    )
    if not localizations:
        localizations = await get_localization_options(country=country_norm)
    if not localizations:
        localizations = await get_localization_options(country="de", language="de-DE")

    @callback
    def _on_auth_update(auth_data: CookidooAuthData) -> None:
        if on_token_update is not None:
            on_token_update(asdict(auth_data))

    session = async_create_clientsession(hass, cookie_jar=CookieJar(unsafe=True))
    client = Cookidoo(
        session,
        CookidooConfig(
            email=email,
            password=password,
            localization=localizations[0],
        ),
        on_auth_data_update=_on_auth_update,
    )
    if token_data and all(
        k in token_data for k in ("access_token", "refresh_token", "expires_at")
    ):
        client.apply_auth_data(CookidooAuthData(**token_data))
    return client, session


def _normalize_asset_url(raw: Any, *, thumbnail: bool = False) -> str | None:
    """Normalize Cookidoo asset URLs, resolving placeholders like {assethost}."""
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


def _seconds_to_minutes(seconds: int | float | None) -> int:
    """Convert Cookidoo seconds duration to rounded positive minutes."""
    if not seconds or seconds <= 0:
        return 0
    return max(1, round(float(seconds) / 60.0))


def _extract_nutrition_entry(obj: Any) -> dict[str, str] | None:
    """Extract a single nutrition item from dict or cookidoo-api object."""
    if isinstance(obj, dict):
        name = str(obj.get("name") or obj.get("type") or "").strip()
        raw_val = obj.get("number") if obj.get("number") is not None else obj.get("value")
        val = str(raw_val).strip() if raw_val is not None else ""
        unit = str(obj.get("unittype") or obj.get("unit") or "").strip()
    else:
        name = str(getattr(obj, "name", None) or getattr(obj, "type", "") or "").strip()
        raw_val = getattr(obj, "number", None)
        if raw_val is None:
            raw_val = getattr(obj, "value", None)
        val = str(raw_val).strip() if raw_val is not None else ""
        unit = str(
            getattr(obj, "unittype", None) or getattr(obj, "unit", "") or ""
        ).strip()
    if name and val:
        return {"name": name, "value": val, "unit": unit}
    return None


def _extract_nutrition(details: Any) -> list[dict[str, str]] | None:
    """Safely extract optional nutrition facts if exposed by cookidoo-api model."""
    raw_groups = getattr(details, "nutrition_groups", None) or getattr(
        details, "nutritions", None
    )
    if not raw_groups or not isinstance(raw_groups, (list, tuple)):
        return None
    extracted: list[dict[str, str]] = []
    for item in raw_groups:
        direct = _extract_nutrition_entry(item)
        if direct:
            extracted.append(direct)

        # cookidoo-api 0.18.4+: CookidooNutritionGroup -> recipe_nutritions -> nutritions
        recipe_nutritions = getattr(item, "recipe_nutritions", None)
        if isinstance(recipe_nutritions, (list, tuple)) and recipe_nutritions:
            first_rn = recipe_nutritions[0]
            nested_list = getattr(first_rn, "nutritions", None)
            if isinstance(nested_list, (list, tuple)):
                for sub in nested_list:
                    parsed = _extract_nutrition_entry(sub)
                    if parsed:
                        extracted.append(parsed)

        nested = getattr(item, "nutritions", None)
        if isinstance(nested, (list, tuple)):
            for sub in nested:
                parsed = _extract_nutrition_entry(sub)
                if parsed:
                    extracted.append(parsed)
    return extracted[:8] if extracted else None


def _details_to_pool_entry(
    details: CookidooShoppingRecipeDetails,
    collection_names: list[str] | None = None,
    *,
    catalog_hint: dict[str, Any] | None = None,
    source: str = "catalog",
    is_favorite: bool = False,
) -> dict[str, Any]:
    """Convert CookidooShoppingRecipeDetails into internal recipe dict."""
    hint = catalog_hint or {}
    raw_rating = getattr(details, "rating", None)
    if raw_rating is None:
        raw_rating = hint.get("rating")
    try:
        rating = round(float(raw_rating), 2) if raw_rating is not None else None
    except (TypeError, ValueError):
        rating = None

    raw_count = (
        getattr(details, "number_of_ratings", None)
        or getattr(details, "rating_count", None)
        or hint.get("rating_count")
    )
    try:
        rating_count = int(float(raw_count)) if raw_count is not None else 0
    except (TypeError, ValueError):
        rating_count = 0

    col_names = list(collection_names or [])
    collections = list(
        dict.fromkeys(
            [*col_names, *(col.name for col in details.collections if col.name)]
        )
    )
    effective_fav = bool(is_favorite or collections)
    effective_source = "favorite" if effective_fav and source == "catalog" else source

    return {
        "recipe_id": details.id,
        "title": details.name,
        "image_url": _normalize_asset_url(
            details.image or details.thumbnail or hint.get("image_url"), thumbnail=False
        ),
        "thumbnail_url": _normalize_asset_url(
            details.thumbnail or details.image or hint.get("thumbnail_url"), thumbnail=True
        ),
        "rating": rating,
        "rating_count": rating_count,
        "active_time_min": _seconds_to_minutes(details.active_time)
        or int(hint.get("active_time_min") or 0),
        "total_time_min": _seconds_to_minutes(details.total_time)
        or int(hint.get("total_time_min") or 0),
        "portions": details.serving_size or int(hint.get("portions") or 2),
        "categories": [cat.name for cat in details.categories if cat.name]
        or list(hint.get("categories") or []),
        "category_ids": list(hint.get("category_ids") or []),
        "collections": collections,
        "ingredients": [
            {
                "name": getattr(ing, "name", "") or "",
                "description": getattr(ing, "description", "") or "",
                "preparation": getattr(ing, "preparation", "") or "",
            }
            for ing in (getattr(details, "ingredients", None) or [])
        ],
        "nutrition": _extract_nutrition(details),
        "cookidoo_url": details.url or hint.get("cookidoo_url") or "",
        "source": effective_source,
        "is_favorite": effective_fav,
        "is_custom": False,
    }


def _custom_recipe_to_pool_entry(recipe: CookidooCustomRecipe | Any) -> dict[str, Any]:
    """Convert CookidooCustomRecipe into internal recipe dict."""
    raw_ings = getattr(recipe, "ingredients", None) or []
    normalized_ings: list[dict[str, str]] = []
    for ing in raw_ings:
        if isinstance(ing, dict):
            normalized_ings.append(
                {
                    "name": str(ing.get("name") or ing.get("description") or "").strip(),
                    "description": str(
                        ing.get("description") or ing.get("name") or ""
                    ).strip(),
                    "preparation": str(ing.get("preparation") or "").strip(),
                }
            )
        elif isinstance(ing, str):
            text = ing.strip()
            if text:
                normalized_ings.append(
                    {"name": text, "description": text, "preparation": ""}
                )
        else:
            name = str(getattr(ing, "name", "") or "").strip()
            desc = str(getattr(ing, "description", "") or name).strip()
            prep = str(getattr(ing, "preparation", "") or "").strip()
            if name or desc:
                normalized_ings.append(
                    {"name": name or desc, "description": desc, "preparation": prep}
                )

    return {
        "recipe_id": recipe.id,
        "title": recipe.name,
        "image_url": recipe.image or recipe.thumbnail,
        "thumbnail_url": recipe.thumbnail or recipe.image,
        "rating": None,
        "rating_count": 0,
        "active_time_min": _seconds_to_minutes(recipe.active_time),
        "total_time_min": _seconds_to_minutes(recipe.total_time),
        "portions": recipe.serving_size or 2,
        "categories": ["Eigene Rezepte"],
        "category_ids": [],
        "collections": ["Eigene Rezepte"],
        "ingredients": normalized_ings,
        "nutrition": None,
        "cookidoo_url": recipe.url,
        "source": "custom",
        "is_favorite": True,
        "is_custom": True,
    }


class CookidooMealplannerClient:
    """High-level async wrapper around cookidoo-api for meal planning."""

    def __init__(self, cookidoo: Cookidoo, session: ClientSession) -> None:
        """Initialize wrapper with configured Cookidoo client and session."""
        self._cookidoo = cookidoo
        self._session = session
        self._auth_lock = asyncio.Lock()

    @property
    def cookidoo(self) -> Cookidoo:
        """Return underlying Cookidoo client."""
        return self._cookidoo

    @property
    def session(self) -> ClientSession:
        """Return shared aiohttp ClientSession."""
        return self._session

    async def async_ensure_logged_in(self) -> None:
        """Verify token or perform login if needed."""
        async with self._auth_lock:
            if self._cookidoo.auth_data is not None:
                try:
                    await self._cookidoo.get_user_info()
                    return
                except CookidooAuthException:
                    _LOGGER.debug("Stored Cookidoo token expired; logging in again")
                except (CookidooRequestException, CookidooParseException) as err:
                    raise CookidooMealplannerConnectionError(str(err)) from err

            try:
                await self._cookidoo.login()
            except CookidooAuthException as err:
                raise CookidooMealplannerAuthError(str(err)) from err
            except (CookidooRequestException, CookidooParseException) as err:
                raise CookidooMealplannerConnectionError(str(err)) from err

    async def _call(self, fn: Callable[[], Awaitable[_T]]) -> _T:
        """Execute a Cookidoo API call with automatic 1-time re-login on auth failure."""
        try:
            return await fn()
        except CookidooAuthException:
            async with self._auth_lock:
                try:
                    await self._cookidoo.login()
                except CookidooAuthException as err:
                    raise CookidooMealplannerAuthError(str(err)) from err
                except (CookidooRequestException, CookidooParseException) as err:
                    raise CookidooMealplannerConnectionError(str(err)) from err
            try:
                return await fn()
            except CookidooAuthException as err:
                raise CookidooMealplannerAuthError(str(err)) from err
            except (CookidooRequestException, CookidooParseException) as err:
                raise CookidooMealplannerConnectionError(str(err)) from err
        except (CookidooRequestException, CookidooParseException) as err:
            raise CookidooMealplannerConnectionError(str(err)) from err

    async def async_get_recipe_details(
        self,
        recipe_id: str,
        *,
        catalog_hint: dict[str, Any] | None = None,
        is_favorite: bool = False,
    ) -> dict[str, Any]:
        """Fetch full recipe details (ingredients, times, image, URL) for a single recipe_id."""
        await self.async_ensure_logged_in()
        details = await self._call(lambda: self._cookidoo.get_recipe_details(recipe_id))
        return _details_to_pool_entry(
            details,
            catalog_hint=catalog_hint,
            source="favorite" if is_favorite else "catalog",
            is_favorite=is_favorite,
        )

    async def async_fetch_recipe_details_batch(
        self,
        hits: list[dict[str, Any]],
        cache_getter: Callable[[str], dict[str, Any] | None],
        cache_putter: Callable[[dict[str, Any]], None],
        *,
        favorites_ids: set[str] | None = None,
        concurrency: int = 5,
    ) -> list[dict[str, Any]]:
        """Hydrate catalog search hits into full ingredient-bearing recipe dicts using LRU cache."""
        await self.async_ensure_logged_in()
        favs = favorites_ids or set()
        sem = asyncio.Semaphore(max(1, concurrency))
        hydrated: list[dict[str, Any]] = []

        async def _hydrate_one(hit: dict[str, Any]) -> dict[str, Any] | None:
            rid = str(hit.get("recipe_id") or "").strip()
            if not rid:
                return None
            cached = cache_getter(rid)
            if cached and cached.get("ingredients"):
                merged = dict(cached)
                if hit.get("rating") is not None:
                    merged["rating"] = hit["rating"]
                if hit.get("rating_count"):
                    merged["rating_count"] = hit["rating_count"]
                hit_cols = hit.get("collections") or []
                if hit_cols:
                    merged["collections"] = list(
                        dict.fromkeys([*(merged.get("collections") or []), *hit_cols])
                    )
                if rid in favs or hit.get("is_favorite"):
                    merged["is_favorite"] = True
                    merged["source"] = "favorite"
                return merged

            async with sem:
                try:
                    details = await self._call(
                        lambda r=rid: self._cookidoo.get_recipe_details(r)
                    )
                    entry = _details_to_pool_entry(
                        details,
                        hit.get("collections"),
                        catalog_hint=hit,
                        is_favorite=rid in favs or bool(hit.get("is_favorite")),
                    )
                    cache_putter(entry)
                    return entry
                except CookidooMealplannerAuthError:
                    raise
                except Exception as err:
                    _LOGGER.debug("Skipping catalog hit %s during hydration: %s", rid, err)
                    return None

        results = await asyncio.gather(*(_hydrate_one(h) for h in hits))
        for item in results:
            if item is not None:
                hydrated.append(item)
        return hydrated

    async def async_discover_favorite_recipe_stubs(
        self,
    ) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        """Discover recipe IDs & collection metadata from Cookidoo favorites, lists, and custom recipes."""
        await self.async_ensure_logged_in()
        discovered: dict[str, dict[str, Any]] = {}
        custom_pool: dict[str, dict[str, Any]] = {}

        # 1. Managed collections (saved Cookidoo collections)
        try:
            _, managed_pages = await self._call(self._cookidoo.count_managed_collections)
            for page in range(max(1, managed_pages)):
                collections = await self._call(
                    lambda p=page: self._cookidoo.get_managed_collections(page=p)
                )
                for col in collections:
                    for chapter in col.chapters:
                        for ch_recipe in chapter.recipes:
                            entry = discovered.setdefault(
                                ch_recipe.id,
                                {
                                    "recipe_id": ch_recipe.id,
                                    "name": ch_recipe.name,
                                    "title": ch_recipe.name,
                                    "total_time": ch_recipe.total_time,
                                    "collections": [],
                                    "is_favorite": True,
                                    "source": "favorite",
                                },
                            )
                            if col.name not in entry["collections"]:
                                entry["collections"].append(col.name)
        except CookidooMealplannerAuthError:
            raise
        except CookidooException as err:
            _LOGGER.warning("Could not fetch Cookidoo managed collections: %s", err)

        # 2. Custom collections (bookmarks / user lists)
        try:
            _, custom_pages = await self._call(self._cookidoo.count_custom_collections)
            for page in range(max(1, custom_pages)):
                collections = await self._call(
                    lambda p=page: self._cookidoo.get_custom_collections(page=p)
                )
                for col in collections:
                    for chapter in col.chapters:
                        for ch_recipe in chapter.recipes:
                            entry = discovered.setdefault(
                                ch_recipe.id,
                                {
                                    "recipe_id": ch_recipe.id,
                                    "name": ch_recipe.name,
                                    "title": ch_recipe.name,
                                    "total_time": ch_recipe.total_time,
                                    "collections": [],
                                    "is_favorite": True,
                                    "source": "favorite",
                                },
                            )
                            if col.name not in entry["collections"]:
                                entry["collections"].append(col.name)
        except CookidooMealplannerAuthError:
            raise
        except CookidooException as err:
            _LOGGER.warning("Could not fetch Cookidoo custom collections: %s", err)

        # 3. User-created custom recipes (if supported by installed cookidoo-api)
        if hasattr(self._cookidoo, "list_custom_recipes"):
            try:
                custom_recipes = await self._call(self._cookidoo.list_custom_recipes)
                for cr in custom_recipes:
                    custom_pool[cr.id] = _custom_recipe_to_pool_entry(cr)
            except CookidooMealplannerAuthError:
                raise
            except CookidooException as err:
                _LOGGER.debug("Could not fetch Cookidoo custom recipes: %s", err)

        return discovered, custom_pool

    async def async_sync_recipe_pool(
        self,
        existing_pool: dict[str, dict[str, Any]] | None = None,
        *,
        force_refresh_details: bool = False,
    ) -> dict[str, dict[str, Any]]:
        """Sync managed collections, custom collections, and created recipes (Favorites Boost)."""
        existing = existing_pool or {}
        discovered, custom_pool = await self.async_discover_favorite_recipe_stubs()
        new_pool: dict[str, dict[str, Any]] = dict(custom_pool)

        # 4. Fetch full recipe details for discovered saved recipes (bounded concurrency)
        sem = asyncio.Semaphore(4)

        async def _fetch_one(rid: str, meta: dict[str, Any]) -> None:
            if (
                not force_refresh_details
                and rid in existing
                and existing[rid].get("ingredients")
            ):
                cached = dict(existing[rid])
                cached["collections"] = list(
                    dict.fromkeys([*(cached.get("collections") or []), *meta["collections"]])
                )
                cached["is_favorite"] = True
                cached["source"] = cached.get("source") or "favorite"
                new_pool[rid] = cached
                return

            async with sem:
                try:
                    details = await self._call(
                        lambda r=rid: self._cookidoo.get_recipe_details(r)
                    )
                    new_pool[rid] = _details_to_pool_entry(
                        details,
                        meta["collections"],
                        source="favorite",
                        is_favorite=True,
                    )
                except CookidooMealplannerAuthError:
                    raise
                except Exception as err:
                    _LOGGER.debug(
                        "Skipping recipe %s (%s) during favorites sync: %s",
                        rid,
                        meta.get("name"),
                        err,
                    )
                    if rid in existing:
                        new_pool[rid] = existing[rid]

        await asyncio.gather(
            *(_fetch_one(rid, meta) for rid, meta in discovered.items() if rid not in new_pool)
        )
        return new_pool

    async def async_push_week_to_calendar(
        self,
        slots: list[dict[str, Any]],
        *,
        clear_existing: bool = True,
    ) -> int:
        """Push planned week recipes to Cookidoo calendar ('Meine Woche')."""
        await self.async_ensure_logged_in()
        dated_slots = [s for s in slots if s.get("date") and s.get("recipe")]
        if not dated_slots:
            return 0

        if clear_existing:
            target_dates = {str(s["date"]) for s in dated_slots}
            seen_weeks: set[str] = set()
            cal_params = inspect.signature(
                self._cookidoo.get_recipes_in_calendar_week
            ).parameters
            supports_resolve_custom = "resolve_custom_recipes" in cal_params

            for s in dated_slots:
                d = date.fromisoformat(str(s["date"]))
                monday_key = (d.fromordinal(d.toordinal() - d.weekday())).isoformat()
                if monday_key in seen_weeks:
                    continue
                seen_weeks.add(monday_key)
                if supports_resolve_custom:
                    week_days = await self._call(
                        lambda day_d=d: self._cookidoo.get_recipes_in_calendar_week(
                            day_d, resolve_custom_recipes=True
                        )
                    )
                else:
                    week_days = await self._call(
                        lambda day_d=d: self._cookidoo.get_recipes_in_calendar_week(day_d)
                    )

                for cal_day in week_days:
                    if cal_day.id not in target_dates:
                        continue
                    day_d = date.fromisoformat(cal_day.id)
                    removed_custom: set[str] = set()
                    for existing_rec in cal_day.recipes:
                        if getattr(existing_rec, "is_custom", False):
                            removed_custom.add(existing_rec.id)
                            await self._call(
                                lambda dd=day_d, r=existing_rec.id: self._cookidoo.remove_custom_recipe_from_calendar(
                                    dd, r
                                )
                            )
                        else:
                            await self._call(
                                lambda dd=day_d, r=existing_rec.id: self._cookidoo.remove_recipe_from_calendar(
                                    dd, r
                                )
                            )
                    for custom_rid in getattr(cal_day, "customer_recipe_ids", None) or []:
                        if custom_rid in removed_custom:
                            continue
                        removed_custom.add(custom_rid)
                        await self._call(
                            lambda dd=day_d, r=custom_rid: self._cookidoo.remove_custom_recipe_from_calendar(
                                dd, r
                            )
                        )

        pushed = 0
        for slot in dated_slots:
            day_d = date.fromisoformat(str(slot["date"]))
            rec = slot["recipe"]
            rid = str(rec["recipe_id"])
            is_custom = bool(rec.get("is_custom", False))
            if is_custom:
                await self._call(
                    lambda dd=day_d, r=rid: self._cookidoo.add_custom_recipes_to_calendar(
                        dd, [r]
                    )
                )
            else:
                await self._call(
                    lambda dd=day_d, r=rid: self._cookidoo.add_recipes_to_calendar(
                        dd, [r]
                    )
                )
            pushed += 1
        return pushed
