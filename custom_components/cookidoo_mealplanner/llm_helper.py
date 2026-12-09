"""Optional OpenAI-compatible local LLM helper with graceful fallback."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from aiohttp import ClientError
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

_LOGGER = logging.getLogger(__name__)


def _normalize_completions_url(base_url: str) -> str:
    """Normalize user-entered base URL into a Chat Completions endpoint."""
    url = base_url.strip().rstrip("/")
    if not url:
        return ""
    if url.endswith("/chat/completions"):
        return url
    if url.endswith("/v1"):
        return f"{url}/chat/completions"
    return f"{url}/v1/chat/completions"


def _extract_json_object(text: str) -> dict[str, Any] | None:
    """Parse JSON object from LLM response, stripping optional markdown fences."""
    raw = (text or "").strip()
    if not raw:
        return None
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*```$", "", raw)
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        if not match:
            return None
        try:
            parsed = json.loads(match.group(0))
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None


class LocalLlmHelper:
    """Client for optional OpenAI-compatible Chat Completions endpoint."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        base_url: str = "",
        api_key: str = "",
        model: str = "",
    ) -> None:
        """Initialize optional LLM client."""
        self._hass = hass
        self._base_url = base_url.strip()
        self._api_key = api_key.strip()
        self._model = model.strip() or "llama3"

    @property
    def is_configured(self) -> bool:
        """Return True if a base URL is configured."""
        return bool(self._base_url)

    async def _chat_json(
        self,
        system_prompt: str,
        user_payload: dict[str, Any],
        *,
        timeout_seconds: float = 25.0,
    ) -> dict[str, Any] | None:
        """Send a JSON-mode chat completion request and return parsed JSON dict."""
        if not self.is_configured:
            return None

        endpoint = _normalize_completions_url(self._base_url)
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        body: dict[str, Any] = {
            "model": self._model,
            "temperature": 0.3,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": json.dumps(user_payload, ensure_ascii=False),
                },
            ],
        }

        session = async_get_clientsession(self._hass)
        try:
            async with asyncio.timeout(timeout_seconds):
                async with session.post(endpoint, headers=headers, json=body) as resp:
                    if resp.status >= 400:
                        text = await resp.text()
                        _LOGGER.debug(
                            "LLM endpoint %s returned %s: %s",
                            endpoint,
                            resp.status,
                            text[:300],
                        )
                        return None
                    data = await resp.json(content_type=None)
        except (TimeoutError, ClientError, ValueError) as err:
            _LOGGER.debug("LLM call failed (%s), falling back cleanly: %s", endpoint, err)
            return None

        choices = data.get("choices") or []
        if not choices or not isinstance(choices, list):
            return None
        message = choices[0].get("message") or {}
        content = message.get("content")
        if not isinstance(content, str):
            return None
        return _extract_json_object(content)

    async def async_test_connection(self) -> tuple[bool, str | None]:
        """Test connectivity and JSON output with configured endpoint."""
        if not self.is_configured:
            return True, None
        result = await self._chat_json(
            'Respond ONLY with JSON object {"ok": true}.',
            {"ping": "cookidoo_mealplanner"},
            timeout_seconds=10.0,
        )
        if result and result.get("ok") is True:
            return True, None
        return False, "cannot_connect_llm"

    async def async_expand_search_queries(
        self,
        taste_profile: dict[str, Any],
        *,
        count: int = 6,
    ) -> list[str]:
        """Expand family preferences & free-text hint into diverse German Cookidoo search queries."""
        if not self.is_configured:
            return []

        system_prompt = (
            "Du generierst kurze deutsche Suchbegriffe für den Cookidoo-Rezeptkatalog "
            "(Thermomix Hauptgerichte). Erzeuge `count` abwechslungsreiche Suchanfragen "
            "(je 1–3 Wörter, z. B. 'Thai Curry Hähnchen', 'Ofengemüse Feta', 'Lachs Reis'), "
            "passend zum Geschmacksprofil und frei von ausgeschlossenen Zutaten. "
            'Antworte AUSSCHLIESSLICH mit JSON: {"queries": ["..."]}.'
        )
        payload = {
            "count": count,
            "liked_tags": taste_profile.get("liked_tags", []),
            "ai_hint": taste_profile.get("ai_hint", ""),
            "disliked_ingredients": taste_profile.get("disliked_ingredients", []),
        }
        res = await self._chat_json(system_prompt, payload, timeout_seconds=12.0)
        if not res:
            return []
        queries = res.get("queries")
        if not isinstance(queries, list):
            return []
        cleaned: list[str] = []
        for q in queries:
            q_str = str(q).strip()
            if q_str and q_str not in cleaned:
                cleaned.append(q_str)
        return cleaned[:count]

    async def async_rank_and_curate_week(
        self,
        *,
        candidates: list[dict[str, Any]],
        taste_profile: dict[str, Any],
        needed_count: int,
        locked_recipes: list[dict[str, Any]],
    ) -> tuple[list[str], dict[str, str]] | None:
        """Ask LLM to pick `needed_count` complementary recipes with fresh-ingredient synergy."""
        if not self.is_configured or needed_count <= 0 or not candidates:
            return None

        compact_candidates = [
            {
                "id": c["recipe_id"],
                "title": c["title"],
                "active_min": c.get("active_time_min", 0),
                "rating": c.get("rating"),
                "is_favorite": bool(c.get("is_favorite", False)),
                "tags": (c.get("categories") or [])[:4] + (c.get("collections") or [])[:2],
                "ingredients": [
                    (ing.get("name") if isinstance(ing, dict) else str(ing))
                    for ing in (c.get("ingredients") or [])[:12]
                ],
            }
            for c in candidates[:42]
        ]
        compact_locked = [
            {
                "id": r["recipe_id"],
                "title": r["title"],
                "ingredients": [
                    (ing.get("name") if isinstance(ing, dict) else str(ing))
                    for ing in (r.get("ingredients") or [])[:10]
                ],
            }
            for r in locked_recipes
        ]

        system_prompt = (
            "Du bist ein deutscher Meal-Planning-Assistent im Stil von HelloFresh. "
            "Wähle exakt `needed_count` abwechslungsreiche Hauptgerichte aus `candidates`, "
            "die zum Geschmacksprofil (inkl. Entdeckungs- vs. Favoriten-Anteil `discovery_ratio`) "
            "passen und möglichst viele frische Zutaten (z. B. Kräuter, Kokosmilch, Crème fraîche, "
            "Gemüse) untereinander oder mit `locked_recipes` teilen, um Lebensmittelverschwendung "
            "zu vermeiden. Antworte AUSSCHLIESSLICH mit JSON im Format: "
            '{"selected_recipe_ids": ["id1", ...], "synergy_notes": {"id1": "Kurzer deutscher Hinweis"}}.'
        )
        payload = {
            "needed_count": needed_count,
            "taste_profile": {
                "liked_tags": taste_profile.get("liked_tags", []),
                "ai_hint": taste_profile.get("ai_hint", ""),
                "discovery_ratio": taste_profile.get("discovery_ratio", 80),
                "max_active_minutes_weekday": taste_profile.get(
                    "max_active_minutes_weekday", 30
                ),
            },
            "locked_recipes": compact_locked,
            "candidates": compact_candidates,
        }

        res = await self._chat_json(system_prompt, payload, timeout_seconds=25.0)
        if not res:
            return None
        selected = res.get("selected_recipe_ids")
        if not isinstance(selected, list):
            return None
        synergy_raw = res.get("synergy_notes")
        synergy_notes = (
            {str(k): str(v) for k, v in synergy_raw.items() if v}
            if isinstance(synergy_raw, dict)
            else {}
        )
        return [str(x) for x in selected], synergy_notes

    async def async_normalize_ingredients(
        self,
        ingredient_names: list[str],
        available_categories: list[str],
        substitutions: dict[str, str],
    ) -> dict[str, dict[str, str]]:
        """Map raw German ingredient names to Flaschenpost `Category` and `Product`."""
        if not self.is_configured or not ingredient_names:
            return {}

        system_prompt = (
            "Du normalisierst deutsche Kochzutaten für die Flaschenpost-Einkaufsliste. "
            "Wähle für jede Zutat die passendste Kategorie aus `available_categories` und einen "
            "sauberen, suchbaren deutschen Produktnamen (z. B. 'Kokosmilch', 'Schlagsahne', "
            "'Gehackte Tomaten', 'Hähnchenbrustfilet'). Wende ggf. `substitutions` an. "
            "Antworte AUSSCHLIESSLICH als JSON: "
            '{"mappings": {"<original_name>": {"category": "<Kategorie>", "product": "<Produkt>"}}}.'
        )
        payload = {
            "ingredients": ingredient_names[:40],
            "available_categories": available_categories,
            "substitutions": substitutions,
        }

        res = await self._chat_json(system_prompt, payload, timeout_seconds=25.0)
        if not res:
            return {}
        mappings = res.get("mappings")
        if not isinstance(mappings, dict):
            return {}

        valid_cats = set(available_categories)
        cleaned: dict[str, dict[str, str]] = {}
        for orig, entry in mappings.items():
            if not isinstance(entry, dict):
                continue
            cat = str(entry.get("category") or "").strip()
            prod = str(entry.get("product") or "").strip()
            if not prod:
                continue
            if valid_cats and cat not in valid_cats:
                cat = ""
            cleaned[str(orig).strip().lower()] = {"category": cat, "product": prod}
        return cleaned
