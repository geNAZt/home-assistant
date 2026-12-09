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

# Characters unique to Polish, Czech/Slovak, Turkish, etc. that never appear in German recipes
_DEFINITE_NON_GERMAN_CHARS_RE = re.compile(r"[ąćęłńśźżĄĆĘŁŃŚŹŻşŞğĞıİřŘěĚčČžŽ]")
# Characters occasionally seen in Spanish/Polish loanwords
_SECONDARY_NON_GERMAN_CHARS_RE = re.compile(r"[óÓñÑ]")

# Foreign culinary stopwords / units across Polish, Spanish, English, Italian, French
_FOREIGN_CULINARY_RE = re.compile(
    r"(?<![a-zäöüß])("
    # Polish
    r"wody|soli|cukru|mąki|maki|oleju|oliwy|masła|masla|sera|jajka|jajek|cebuli|"
    r"czosnku|pieczarek|pomidorów|śmietany|drożdży|szynki|rukoli|łyżki|łyżeczki|"
    r"lyzki|lyzeczki|szczypta|szczypty|ząbek|ząbki|pęczek|peczek|plastrów|szklanki|"
    r"ziaren|pieprzu|szczypiorku|mielonego|świeżego|pszennej|żółtego|parmeńskiej|"
    # Spanish
    r"cebolla|azúcar|azucar|harina|huevo|huevos|aceite|levadura|pimiento|ajo|"
    r"leche|agua|mantequilla|queso|tomate|pollo|cucharadita|cucharada|pellizco|"
    r"diente|dientes|pizca|fuerza|fresca|perejil|"
    # English
    r"with|chicken|garlic|onion|onions|flour|butter|sugar|olive oil|water|"
    r"salt|pepper|tbsp|tsp|cloves|chopped|sliced|diced|breast|"
    # Italian / French
    r"olio|aglio|cipolla|farina|zucchero|uova|latte|burro|prezzemolo|"
    r"cucchiaio|cucchiaino|beurre|sucre|oignon|huile|farine|oeuf|oeufs|"
    r"cuillère|pincée"
    r")(?![a-zäöüß])",
    flags=re.IGNORECASE,
)

# Spanish Cookidoo ingredients typically start with "de " ("de cebolla", "de azúcar")
_SPANISH_DE_PREFIX_RE = re.compile(r"^\s*de\s+[a-záéíóúñ]", flags=re.IGNORECASE)


def recipe_needs_translation(recipe: dict[str, Any]) -> bool:
    """Return True if a recipe title or ingredients appear non-German."""
    if not isinstance(recipe, dict):
        return False
    if recipe.get("translated_to") == "de":
        return False

    title = str(recipe.get("title") or "").strip()
    ingredients = recipe.get("ingredients") or []
    if not title and not ingredients:
        return False

    parts: list[str] = [title] if title else []
    spanish_de_hits = 0
    for ing in ingredients:
        if isinstance(ing, dict):
            name = str(ing.get("name") or "").strip()
            desc = str(ing.get("description") or "").strip()
            prep = str(ing.get("preparation") or "").strip()
            if name:
                parts.append(name)
                if _SPANISH_DE_PREFIX_RE.match(name):
                    spanish_de_hits += 1
            if desc:
                parts.append(desc)
            if prep:
                parts.append(prep)
        else:
            text = str(ing).strip()
            if text:
                parts.append(text)

    combined = " ".join(parts)
    if not combined:
        return False

    if _DEFINITE_NON_GERMAN_CHARS_RE.search(combined):
        return True

    signal_count = spanish_de_hits
    signal_count += len(_FOREIGN_CULINARY_RE.findall(combined))
    signal_count += len(_SECONDARY_NON_GERMAN_CHARS_RE.findall(combined))
    return signal_count >= 2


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

    async def async_translate_recipe_to_german(
        self, recipe: dict[str, Any]
    ) -> dict[str, Any]:
        """Translate a non-German recipe (title, categories, ingredients) into clean German."""
        if not self.is_configured or not recipe_needs_translation(recipe):
            return recipe

        orig_title = str(recipe.get("title") or "")
        orig_cats = [str(c) for c in (recipe.get("categories") or []) if c]
        raw_ings = recipe.get("ingredients") or []
        compact_ings: list[dict[str, Any]] = []
        for idx, ing in enumerate(raw_ings):
            if isinstance(ing, dict):
                compact_ings.append(
                    {
                        "idx": idx,
                        "name": str(ing.get("name") or ""),
                        "description": str(ing.get("description") or ""),
                        "preparation": str(ing.get("preparation") or ""),
                    }
                )
            else:
                compact_ings.append(
                    {
                        "idx": idx,
                        "name": str(ing),
                        "description": "",
                        "preparation": "",
                    }
                )

        system_prompt = (
            "Du bist ein präziser kulinarischer Übersetzer für Cookidoo-Rezepte und "
            "deutsche Flaschenpost-Einkaufslisten. Übersetze `title`, `categories` und "
            "alle `ingredients` vollständig ins Deutsche.\n"
            "WICHTIGE REGELN FÜR ZUTATEN:\n"
            "1. `name`: Gib den sauberen deutschen Zutatennamen im Nominativ zurück "
            "(z. B. polnisch 'mąki pszennej' -> 'Weizenmehl', 'wody' -> 'Wasser', "
            "'soli' -> 'Salz', 'cebuli' -> 'Zwiebeln', 'sera żółtego' -> 'Gouda', "
            "'szynki parmeńskiej' -> 'Parmaschinken', 'pieprzu czarnego, mielonego' -> "
            "'Schwarzer Pfeffer', 'szczypiorku, świeżego' -> 'Schnittlauch'; spanisch "
            "'de cebolla' -> 'Zwiebeln', 'de azúcar' -> 'Zucker', 'de harina de fuerza' -> "
            "'Weizenmehl Type 550'). Entferne Präpositionen wie 'de ' und Genitiv-Endungen vollständig!\n"
            "2. `description`: Behalte alle Zahlen und Mengenangaben exakt bei, übersetze aber "
            "fremdsprachige Einheiten und kurze Mengenzusätze ins Deutsche (z. B. "
            "'0.5 łyżeczki' -> '0.5 TL', '2 łyżki' -> '2 EL', '2 szczypty' -> '2 Prisen', "
            "'8 - 10 plastrów' -> '8 - 10 Scheiben', '1 cucharadita' -> '1 TL', "
            "'1 cucharada' -> '1 EL').\n"
            "3. `preparation`: Übersetze Zubereitungshinweise ins Deutsche (oder lasse '' leer).\n"
            "4. Gib genau dieselbe Anzahl Zutaten mit passendem `idx` zurück.\n"
            "Antworte AUSSCHLIESSLICH mit gültigem JSON im Format:\n"
            '{"title": "...", "categories": ["..."], "ingredients": [{"idx": 0, "name": "...", "description": "...", "preparation": "..."}]}'
        )
        payload = {
            "title": orig_title,
            "categories": orig_cats,
            "ingredients": compact_ings,
        }

        res = await self._chat_json(system_prompt, payload, timeout_seconds=30.0)
        if not res:
            return recipe

        new_title = str(res.get("title") or "").strip() or orig_title
        raw_cats = res.get("categories")
        new_cats = (
            [str(c).strip() for c in raw_cats if str(c).strip()]
            if isinstance(raw_cats, list)
            else orig_cats
        )
        if not new_cats:
            new_cats = orig_cats

        translated_by_idx: dict[int, dict[str, str]] = {}
        res_ings = res.get("ingredients")
        if isinstance(res_ings, list):
            for pos, item in enumerate(res_ings):
                if not isinstance(item, dict):
                    continue
                raw_idx = item.get("idx")
                try:
                    idx_val = int(raw_idx) if raw_idx is not None else pos
                except (TypeError, ValueError):
                    idx_val = pos
                t_name = str(item.get("name") or "").strip()
                t_desc = str(item.get("description") or "").strip()
                t_prep = str(item.get("preparation") or "").strip()
                if t_name:
                    translated_by_idx[idx_val] = {
                        "name": t_name,
                        "description": t_desc,
                        "preparation": t_prep,
                    }

        updated_ings: list[dict[str, str]] = []
        for idx, orig in enumerate(compact_ings):
            tr = translated_by_idx.get(idx)
            if tr:
                updated_ings.append(
                    {
                        "name": tr["name"],
                        "description": tr["description"] or orig["description"],
                        "preparation": tr["preparation"],
                    }
                )
            else:
                updated_ings.append(
                    {
                        "name": orig["name"],
                        "description": orig["description"],
                        "preparation": orig["preparation"],
                    }
                )

        if compact_ings and not translated_by_idx:
            return recipe

        updated = dict(recipe)
        updated["title"] = new_title
        updated["categories"] = new_cats
        updated["ingredients"] = updated_ings
        updated["translated_to"] = "de"
        if orig_title:
            updated["original_title"] = orig_title
        return updated

    async def async_translate_recipes_batch(
        self,
        recipes: list[dict[str, Any]],
        *,
        concurrency: int = 3,
    ) -> list[dict[str, Any]]:
        """Translate all non-German recipes in a list concurrently."""
        if not recipes or not self.is_configured:
            return recipes

        indices_to_translate = [
            idx for idx, rec in enumerate(recipes) if recipe_needs_translation(rec)
        ]
        if not indices_to_translate:
            return recipes

        sem = asyncio.Semaphore(max(1, concurrency))
        out = list(recipes)

        async def _translate_idx(idx: int) -> tuple[int, dict[str, Any]]:
            async with sem:
                try:
                    translated = await self.async_translate_recipe_to_german(out[idx])
                    return idx, translated
                except Exception as err:
                    _LOGGER.debug(
                        "Recipe translation skipped for %s: %s",
                        out[idx].get("recipe_id"),
                        err,
                    )
                    return idx, out[idx]

        results = await asyncio.gather(*(_translate_idx(i) for i in indices_to_translate))
        for idx, translated in results:
            out[idx] = translated
        return out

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
