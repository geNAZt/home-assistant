"""Optional OpenAI-compatible local LLM helper with graceful fallback."""

from __future__ import annotations

import asyncio
from collections import Counter
import json
import logging
import re
import time
from typing import TYPE_CHECKING, Any

from aiohttp import ClientError
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

if TYPE_CHECKING:
    from .llm_audit import LlmAuditLog

_LOGGER = logging.getLogger(__name__)

# Characters unique to Polish, Czech/Slovak, Turkish, etc. that never appear in German recipes
_DEFINITE_NON_GERMAN_CHARS_RE = re.compile(r"[ąćęłńśźżĄĆĘŁŃŚŹŻşŞğĞıİřŘěĚčČžŽ]")
# Characters occasionally seen in Spanish/Italian/Polish/French/Portuguese words (never in German Crème fraîche/Chili)
_SECONDARY_NON_GERMAN_CHARS_RE = re.compile(r"[óÓñÑáÁíÍúÚìÌòÒàÀâÂôÔûÛçÇãÃõÕ]")

# Foreign culinary stopwords / units across Polish, Spanish, English, Italian, French, Portuguese
_FOREIGN_CULINARY_RE = re.compile(
    r"(?<![a-zäöüß])("
    # Polish
    r"chleb|twarogowy|twarogu|wody|soli|cukru|mąki|maki|oleju|oliwy|masła|masla|sera|"
    r"jajka|jajek|jajkami|cebuli|czosnku|pieczarek|pomidorów|śmietany|drożdży|szynki|"
    r"rukoli|łyżki|łyżeczki|lyzki|lyzeczki|szczypta|szczypty|ząbek|ząbki|pęczek|peczek|"
    r"plastrów|szklanki|ziaren|pieprzu|szczypiorku|mielonego|świeżego|pszennej|żółtego|"
    r"parmeńskiej|otrębów|płatków|siemienia|lnianego|proszku|pieczenia|owsianych|"
    # Spanish / Portuguese
    r"masa|básica|basica|cebolla|azúcar|azucar|harina|huevo|huevos|aceite|levadura|"
    r"pimiento|ajo|leche|agua|mantequilla|queso|tomate|pollo|cucharadita|cucharada|"
    r"pellizco|diente|dientes|pizca|fuerza|fresca|perejil|de|garbanzos|salsa|"
    r"cacahuate|massa|com|italiana|"
    # English
    r"with|and|chicken|garlic|onion|onions|flour|butter|sugar|olive oil|water|"
    r"salt|pepper|tbsp|tsp|cloves|chopped|sliced|diced|breast|mediterranean|creamy|"
    r"coconut|salad|salmon|shrimp|soup|parcels|"
    # Italian / French
    r"dolce|carote|mandorle|olio|aglio|cipolla|farina|zucchero|uova|latte|burro|"
    r"prezzemolo|lievito|acqua|sale|formaggio|pomodori|limone|cucchiaio|cucchiaino|"
    r"beurre|sucre|oignon|huile|farine|oeuf|oeufs|cuillère|pincée|di|crevettes|"
    r"pâtes|tomates|cerises|moules|riz|au|aux|et|coco"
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
    """Parse JSON object from LLM response, stripping reasoning tags and markdown fences."""
    raw = (text or "").strip()
    if not raw:
        return None
    # Strip <think>...</think> blocks produced by reasoning models (e.g. Qwen3 / DeepSeek-R1)
    raw = re.sub(r"<think>[\s\S]*?</think>", "", raw, flags=re.IGNORECASE).strip()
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


def _compact_recipe_examples(recipes: list[dict[str, Any]] | None, limit: int = 12) -> list[dict[str, Any]]:
    """Format compact few-shot taste examples for LLM prompts."""
    out: list[dict[str, Any]] = []
    for rec in (recipes or [])[:limit]:
        if not isinstance(rec, dict) or not rec.get("title"):
            continue
        out.append(
            {
                "title": str(rec.get("title") or ""),
                "categories": [str(c) for c in (rec.get("categories") or [])[:4] if c],
                "ingredients": [
                    str(ing.get("name") if isinstance(ing, dict) else ing)
                    for ing in (rec.get("ingredients") or [])[:8]
                    if (ing.get("name") if isinstance(ing, dict) else ing)
                ],
            }
        )
    return out


def _compact_virtual_pantry(
    virtual_pantry: list[dict[str, Any]] | None, limit: int = 12
) -> list[dict[str, Any]]:
    """Format active virtual pantry leftover items for LLM prompts."""
    out: list[dict[str, Any]] = []
    for item in virtual_pantry or []:
        if not isinstance(item, dict):
            continue
        try:
            amt = float(item.get("amount") or 0.0)
        except (TypeError, ValueError):
            continue
        if amt <= 0.01:
            continue
        name = str(item.get("canonical_name") or item.get("name") or "").strip()
        if not name:
            continue
        out.append(
            {
                "name": name,
                "amount": amt,
                "unit": str(item.get("unit") or "stk"),
            }
        )
        if len(out) >= limit:
            break
    return out


# Module-level JSON schemas for LM Studio / OpenAI-compatible json_schema response format
_SCHEMA_GENERIC_OBJECT: dict[str, Any] = {"name": "json_response", "strict": False, "schema": {"type": "object"}}

_SCHEMA_TEST_CONNECTION: dict[str, Any] = {
    "name": "test_connection",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
        "additionalProperties": False,
    },
}

_SCHEMA_TRANSLATE_RECIPE: dict[str, Any] = {
    "name": "translate_recipe",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "categories": {"type": "array", "items": {"type": "string"}},
            "ingredients": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "idx": {"type": "integer"},
                        "name": {"type": "string"},
                        "description": {"type": "string"},
                        "preparation": {"type": "string"},
                    },
                    "required": ["idx", "name", "description", "preparation"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["title", "categories", "ingredients"],
        "additionalProperties": False,
    },
}

_SCHEMA_EXPAND_QUERIES: dict[str, Any] = {
    "name": "expand_search_queries",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "queries": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["queries"],
        "additionalProperties": False,
    },
}

_SCHEMA_LEARN_PROFILE: dict[str, Any] = {
    "name": "learn_profile",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "ai_hint": {"type": "string"},
            "suggested_liked_tags": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["ai_hint", "suggested_liked_tags"],
        "additionalProperties": False,
    },
}

_SCHEMA_RANK_WEEK: dict[str, Any] = {
    "name": "rank_and_curate_week",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "selected_recipe_ids": {"type": "array", "items": {"type": "string"}},
            "synergy_notes": {
                "type": "object",
                "additionalProperties": {"type": "string"},
            },
        },
        "required": ["selected_recipe_ids", "synergy_notes"],
        "additionalProperties": False,
    },
}

_SCHEMA_NORMALIZE_INGREDIENTS: dict[str, Any] = {
    "name": "normalize_ingredients",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "mappings": {
                "type": "object",
                "additionalProperties": {
                    "type": "object",
                    "properties": {
                        "category": {"type": "string"},
                        "product": {"type": "string"},
                    },
                    "required": ["category", "product"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["mappings"],
        "additionalProperties": False,
    },
}

_SCHEMA_SELECT_SKU: dict[str, Any] = {
    "name": "select_flaschenpost_sku",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "article_id": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
            "reason": {"type": "string"},
        },
        "required": ["article_id", "reason"],
        "additionalProperties": False,
    },
}


class LocalLlmHelper:
    """Client for optional OpenAI-compatible Chat Completions endpoint."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        base_url: str = "",
        api_key: str = "",
        model: str = "",
        audit_log: LlmAuditLog | None = None,
    ) -> None:
        """Initialize optional LLM client."""
        self._hass = hass
        self._base_url = base_url.strip()
        self._api_key = api_key.strip()
        self._model = model.strip() or "llama3"
        self._audit_log = audit_log
        self.paused = False

    @property
    def has_endpoint(self) -> bool:
        """Return True if a base URL is configured (regardless of pause state)."""
        return bool(self._base_url)

    @property
    def is_configured(self) -> bool:
        """Return True if the LLM may be used: endpoint configured and not paused by the user.

        Every caller gates its LLM work on this, so pausing disables all new LLM calls.
        """
        return bool(self._base_url) and not self.paused

    async def _chat_json(
        self,
        system_prompt: str,
        user_payload: dict[str, Any],
        *,
        timeout_seconds: float = 25.0,
        purpose: str = "unknown",
        json_schema: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Send a JSON-mode chat completion request and return parsed JSON dict."""
        if not self.is_configured:
            return None

        endpoint = _normalize_completions_url(self._base_url)
        request_text = json.dumps(user_payload, ensure_ascii=False)
        started = time.monotonic()

        def _audit(
            status: str,
            *,
            response: str = "",
            error: str | None = None,
            http_status: int | None = None,
        ) -> None:
            if self._audit_log is None:
                return
            try:
                self._audit_log.record(
                    purpose=purpose,
                    model=self._model,
                    endpoint=endpoint,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    status=status,
                    http_status=http_status,
                    error=error,
                    system_prompt=system_prompt,
                    request=request_text,
                    response=response,
                )
            except Exception:  # noqa: BLE001 - auditing must never break LLM calls
                _LOGGER.debug("Could not record LLM audit entry", exc_info=True)

        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        body: dict[str, Any] = {
            "model": self._model,
            "temperature": 0.3,
            "response_format": {
                "type": "json_schema",
                "json_schema": json_schema if json_schema is not None else _SCHEMA_GENERIC_OBJECT,
            },
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": request_text},
            ],
        }

        session = async_get_clientsession(self._hass)
        try:
            async with asyncio.timeout(timeout_seconds):
                async with session.post(endpoint, headers=headers, json=body) as resp:
                    if resp.status >= 400:
                        text = await resp.text()
                        _LOGGER.warning(
                            "LLM endpoint %s returned HTTP %s: %s",
                            endpoint,
                            resp.status,
                            text[:300],
                        )
                        _audit(
                            "http_error",
                            response=text,
                            error=f"HTTP {resp.status}",
                            http_status=resp.status,
                        )
                        return None
                    raw_body = await resp.text()
                    http_status = resp.status
        except TimeoutError:
            _LOGGER.warning("LLM call timed out after %ss (%s)", timeout_seconds, endpoint)
            _audit("timeout", error=f"Timeout nach {timeout_seconds:g}s")
            return None
        except (ClientError, ValueError) as err:
            _LOGGER.warning("LLM call failed (%s): %s", endpoint, err)
            _audit("connection_error", error=f"{type(err).__name__}: {err}")
            return None

        try:
            data = json.loads(raw_body)
        except ValueError as err:
            _audit(
                "invalid_json",
                response=raw_body,
                error=f"Antwort ist kein gültiges JSON: {err}",
                http_status=http_status,
            )
            return None

        choices = data.get("choices") if isinstance(data, dict) else None
        if not choices or not isinstance(choices, list) or not isinstance(choices[0], dict):
            _audit("empty", response=raw_body, error="Keine choices in der Antwort", http_status=http_status)
            return None
        message = choices[0].get("message") or {}
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            _audit("empty", response=raw_body, error="Leerer message.content", http_status=http_status)
            return None
        parsed = _extract_json_object(content)
        if parsed is None:
            _audit(
                "invalid_json",
                response=content,
                error="message.content enthält kein JSON-Objekt",
                http_status=http_status,
            )
            return None
        _audit("ok", response=content, http_status=http_status)
        return parsed

    async def async_test_connection(self) -> tuple[bool, str | None]:
        """Test connectivity and JSON output with configured endpoint."""
        if not self.is_configured:
            return True, None
        result = await self._chat_json(
            'Respond ONLY with JSON object {"ok": true}.',
            {"ping": "cookidoo_mealplanner"},
            timeout_seconds=10.0,
            purpose="test_connection",
            json_schema=_SCHEMA_TEST_CONNECTION,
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

        res = await self._chat_json(
            system_prompt, payload, timeout_seconds=300.0, purpose="translate", json_schema=_SCHEMA_TRANSLATE_RECIPE
        )
        if not res:
            res = await self._chat_json(
                system_prompt, payload, timeout_seconds=300.0, purpose="translate", json_schema=_SCHEMA_TRANSLATE_RECIPE
            )
        if not res:
            _LOGGER.warning(
                "Translation of Cookidoo recipe %s (%s) returned no valid JSON",
                recipe.get("recipe_id"),
                orig_title,
            )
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
        concurrency: int = 1,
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
        loved_examples: list[dict[str, Any]] | None = None,
        banned_examples: list[dict[str, Any]] | None = None,
        virtual_pantry: list[dict[str, Any]] | None = None,
    ) -> list[str]:
        """Expand family preferences, leftovers, favorites & hint into neutral German Cookidoo queries."""
        if not self.is_configured:
            return []

        system_prompt = (
            "Du generierst kurze deutsche Suchbegriffe (je 1–3 Wörter) für den Cookidoo-Rezeptkatalog.\n"
            "Leite `count` abwechslungsreiche Suchanfragen AUSSCHLIESSLICH aus den übergebenen "
            "Profildaten (`liked_tags`, `preferred_categories`, `ai_hint`, `main_courses_only`), "
            "`virtual_pantry` und den positiven Trainings-Favoriten `loved_examples` ab.\n"
            "Wenn `virtual_pantry` aktive Reste enthält und `synergy_weight > 0` ist, baue proportional "
            "zum `synergy_weight` gezielte Suchbegriffe für diese Restzutaten ein.\n"
            "Erfinde KEINE eigenen Küchenrichtungen, Zutaten oder Biases, die nicht im Profil stehen, "
            "und meide alle `disliked_ingredients` und `banned_examples`.\n"
            'Antworte AUSSCHLIESSLICH mit JSON: {"queries": ["..."]}.'
        )
        payload = {
            "count": count,
            "liked_tags": taste_profile.get("liked_tags", []),
            "preferred_categories": taste_profile.get("preferred_categories", []),
            "main_courses_only": bool(taste_profile.get("main_courses_only", True)),
            "ai_hint": taste_profile.get("ai_hint", ""),
            "synergy_weight": taste_profile.get("synergy_weight", 50),
            "virtual_pantry": _compact_virtual_pantry(virtual_pantry),
            "disliked_ingredients": taste_profile.get("disliked_ingredients", []),
            "loved_examples": _compact_recipe_examples(loved_examples, limit=12),
            "banned_examples": [
                str(r.get("title") or "")
                for r in (banned_examples or [])[:10]
                if isinstance(r, dict) and r.get("title")
            ],
        }
        res = await self._chat_json(
            system_prompt, payload, timeout_seconds=30.0, purpose="expand_queries", json_schema=_SCHEMA_EXPAND_QUERIES
        )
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

    async def async_learn_profile_from_favorites(
        self,
        *,
        loved_recipes: list[dict[str, Any]],
        banned_recipes: list[dict[str, Any]],
        current_profile: dict[str, Any],
    ) -> dict[str, Any]:
        """Distill loved & banned training recipes into an updated AI taste hint and tags."""
        compact_loved = _compact_recipe_examples(loved_recipes, limit=25)
        compact_banned = [
            str(r.get("title") or "")
            for r in banned_recipes[:15]
            if isinstance(r, dict) and r.get("title")
        ]

        if self.is_configured and (compact_loved or compact_banned):
            system_prompt = (
                "Du analysierst ausschließlich die manuell kuratierten Trainings-Favoriten (`loved_recipes`) "
                "und abgelehnten Rezepte (`banned_recipes`) einer Familie, um ein präzises, neutrales "
                "Geschmacksprofil für die zukünftige Wochenplanung abzuleiten.\n"
                "Erzeuge ohne unaufgeforderte Vorlieben:\n"
                "- `ai_hint`: 1–2 prägnante deutsche Sätze über tatsächlich erkennbare Vorlieben und No-Gos.\n"
                "- `suggested_liked_tags`: Liste von 4–8 kurzen deutschen Schlagworten direkt aus `loved_recipes`.\n"
                "Antworte AUSSCHLIESSLICH mit JSON: "
                '{"ai_hint": "...", "suggested_liked_tags": ["..."]}.'
            )
            payload = {
                "loved_recipes": compact_loved,
                "banned_recipes": compact_banned,
                "existing_liked_tags": current_profile.get("liked_tags", []),
                "existing_ai_hint": current_profile.get("ai_hint", ""),
                "disliked_ingredients": current_profile.get("disliked_ingredients", []),
            }
            res = await self._chat_json(
                system_prompt, payload, timeout_seconds=25.0, purpose="learn_profile", json_schema=_SCHEMA_LEARN_PROFILE
            )
            if res:
                ai_hint = str(res.get("ai_hint") or "").strip()
                raw_tags = res.get("suggested_liked_tags")
                tags = (
                    [str(t).strip() for t in raw_tags if str(t).strip()]
                    if isinstance(raw_tags, list)
                    else []
                )
                if ai_hint or tags:
                    return {
                        "ai_hint": ai_hint or str(current_profile.get("ai_hint") or ""),
                        "suggested_liked_tags": tags[:10],
                        "trained_by": "llm",
                    }

        # Deterministic fallback when no LLM configured or LLM failed
        cat_counts: Counter[str] = Counter()
        titles: list[str] = []
        for rec in loved_recipes[:25]:
            if not isinstance(rec, dict):
                continue
            if rec.get("title"):
                titles.append(str(rec["title"]))
            for c in rec.get("categories") or []:
                c_str = str(c).strip()
                if c_str and c_str.lower() not in ("hauptgerichte", "eigene rezepte"):
                    cat_counts[c_str] += 1
        top_tags = [tag for tag, _ in cat_counts.most_common(6)]
        if titles:
            sample = ", ".join(titles[:5])
            hint = f"Orientiert an Familien-Lieblingen wie {sample}."
        else:
            hint = str(current_profile.get("ai_hint") or "")
        return {
            "ai_hint": hint,
            "suggested_liked_tags": top_tags,
            "trained_by": "heuristic",
        }

    async def async_rank_and_curate_week(
        self,
        *,
        candidates: list[dict[str, Any]],
        taste_profile: dict[str, Any],
        needed_count: int,
        locked_recipes: list[dict[str, Any]],
        loved_examples: list[dict[str, Any]] | None = None,
        banned_examples: list[dict[str, Any]] | None = None,
        virtual_pantry: list[dict[str, Any]] | None = None,
    ) -> tuple[list[str], dict[str, str]] | None:
        """Ask LLM to pick `needed_count` recipes weighted strictly by configurable profile parameters."""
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
            "Du bist ein deutscher Meal-Planning-Assistent. "
            "Wähle exakt `needed_count` Rezepte aus `candidates` streng gemäß dem übergebenen `taste_profile`.\n"
            "Gewichte die Kriterien entsprechend der Werte 0–100 in `taste_profile` "
            "(0 = Faktor komplett ignorieren, 100 = maximale Priorität):\n"
            "- `discovery_ratio` (Anteil neuer Rezepte vs. Favoriten)\n"
            "- `synergy_weight` (gemeinsame frische Zutaten zwischen Gerichten / mit `locked_recipes` sowie Resteverwertung aktiver Zutaten aus `virtual_pantry`)\n"
            "- `diversity_weight` (Abwechslung über verschiedene Gerichtstypen)\n"
            "- `rating_weight` (Sterne-Bewertung)\n"
            "- `time_fit_weight` (Einhaltung der aktiven Kochzeit)\n"
            "- `tag_weight` (Übereinstimmung mit `liked_tags`, `preferred_categories`, `ai_hint`)\n"
            "- `loved_boost` (Bevorzugung ähnlicher Rezepte wie `loved_examples`, meide `banned_examples`)\n"
            "- `max_soups_per_week` (0 = unbegrenzt, sonst Maximalanzahl Suppen/Eintöpfe)\n"
            "Erfinde KEINE eigenen Geschmacks-Biases außerhalb des Profils. "
            "Antworte AUSSCHLIESSLICH mit JSON im Format: "
            '{"selected_recipe_ids": ["id1", ...], "synergy_notes": {"id1": "Kurzer deutscher Hinweis"}}.'
        )
        payload = {
            "needed_count": needed_count,
            "taste_profile": {
                "liked_tags": taste_profile.get("liked_tags", []),
                "preferred_categories": taste_profile.get("preferred_categories", []),
                "main_courses_only": bool(taste_profile.get("main_courses_only", True)),
                "ai_hint": taste_profile.get("ai_hint", ""),
                "discovery_ratio": taste_profile.get("discovery_ratio", 80),
                "max_active_minutes_weekday": taste_profile.get(
                    "max_active_minutes_weekday", 30
                ),
                "max_active_minutes_weekend": taste_profile.get(
                    "max_active_minutes_weekend", 60
                ),
                "max_soups_per_week": taste_profile.get("max_soups_per_week", 1),
                "synergy_weight": taste_profile.get("synergy_weight", 50),
                "diversity_weight": taste_profile.get("diversity_weight", 50),
                "rating_weight": taste_profile.get("rating_weight", 50),
                "time_fit_weight": taste_profile.get("time_fit_weight", 50),
                "tag_weight": taste_profile.get("tag_weight", 60),
                "loved_boost": taste_profile.get("loved_boost", 60),
            },
            "virtual_pantry": _compact_virtual_pantry(virtual_pantry),
            "loved_examples": _compact_recipe_examples(loved_examples, limit=12),
            "banned_examples": [
                str(r.get("title") or "")
                for r in (banned_examples or [])[:10]
                if isinstance(r, dict) and r.get("title")
            ],
            "locked_recipes": compact_locked,
            "candidates": compact_candidates,
        }

        res = await self._chat_json(system_prompt, payload, timeout_seconds=60.0, purpose="rank_week", json_schema=_SCHEMA_RANK_WEEK)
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
        substitutions: dict[str, Any],
    ) -> dict[str, dict[str, str]]:
        """Map raw German ingredient names to Flaschenpost `Category` and `Product`."""
        if not self.is_configured or not ingredient_names:
            return {}

        clean_subs = {
            str(k): (
                str(v.get("target") or v.get("replacement") or k).strip()
                if isinstance(v, dict)
                else str(v)
            )
            for k, v in (substitutions or {}).items()
            if str(k).strip()
        }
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
            "substitutions": clean_subs,
        }

        res = await self._chat_json(system_prompt, payload, timeout_seconds=25.0, purpose="normalize_ingredients", json_schema=_SCHEMA_NORMALIZE_INGREDIENTS)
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

    async def async_select_flaschenpost_sku(
        self,
        *,
        ingredient_name: str,
        amount_display: str,
        candidates: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        """Ask optional LLM to pick the exact culinary Flaschenpost SKU or return None if none match."""
        if not self.is_configured or not candidates or not ingredient_name.strip():
            return None

        compact_cands: list[dict[str, Any]] = []
        valid_ids: set[int] = set()
        for c in candidates[:12]:
            aid = c.get("article_id")
            if aid is None:
                continue
            try:
                aid_int = int(aid)
            except (TypeError, ValueError):
                continue
            valid_ids.add(aid_int)
            compact_cands.append(
                {
                    "article_id": aid_int,
                    "name": str(c.get("name") or ""),
                    "brand": c.get("brand"),
                    "categories": list(c.get("categories") or [])[:4],
                    "description": c.get("description"),
                    "delivered_display": c.get("delivered_display"),
                    "price_eur": c.get("price_eur"),
                    "is_available": bool(c.get("is_available", True)),
                }
            )

        if not compact_cands:
            return None

        system_prompt = (
            "Du wählst für eine deutsche Kochzutat exakt die passende Flaschenpost-SKU aus `candidates`.\n"
            "STRENGE REGELN:\n"
            "1. Wähle NUR ein Produkt, das kulinarisch wirklich derselben Zutat entspricht "
            "(z. B. Mungobohnensprossen / Sojabohnenkeimlinge für 'Sojasprossen'; "
            "rohes Hähnchenbrustfilet statt Wurst/Aufschnitt für 'Hähnchenbrustfilet').\n"
            "2. Wähle NIEMALS unpassende Ersatzprodukte oder Fertigprodukte/Süßwaren "
            "(z. B. KEIN Tofu/Sojapudding für Sojasprossen, KEIN Milchreis/Zimtschnecke für Zimt, "
            "KEINE Limonade/Schokolade für Limettenblätter, KEIN Meersalz/Cayennepfeffer für Szechuanpfeffer).\n"
            '3. Wenn KEIN Kandidat wirklich passt, gib `"article_id": null` zurück.\n'
            'Antworte AUSSCHLIESSLICH mit JSON: {"article_id": <int oder null>, "reason": "<kurze Begründung>"}.'
        )
        payload = {
            "ingredient_name": ingredient_name,
            "amount_display": amount_display,
            "candidates": compact_cands,
        }

        res = await self._chat_json(
            system_prompt, payload, timeout_seconds=15.0, purpose="select_sku", json_schema=_SCHEMA_SELECT_SKU
        )
        if not res:
            return None
        raw_aid = res.get("article_id")
        reason = str(res.get("reason") or "").strip()
        if raw_aid is None:
            return {"article_id": None, "reason": reason}
        try:
            aid_int = int(raw_aid)
        except (TypeError, ValueError):
            return None
        if aid_int not in valid_ids:
            return None
        return {"article_id": aid_int, "reason": reason}
