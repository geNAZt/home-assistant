"""Constants for the Cookidoo Mealplanner integration."""

from __future__ import annotations

from datetime import timedelta

DOMAIN = "cookidoo_mealplanner"

FRONTEND_URL = "/cookidoo_mealplanner"
CARD_JS_NAME = "cookidoo-mealplanner-card.js"
CARD_VERSION = "1.1.0"

# Storage
STORAGE_VERSION = 1
STORAGE_KEY_DATA = f"{DOMAIN}.data"
STORAGE_KEY_INGREDIENT_CACHE = f"{DOMAIN}.ingredient_cache"
STORAGE_KEY_DETAIL_CACHE = f"{DOMAIN}.recipe_detail_cache"
RECIPE_DETAIL_CACHE_MAX_SIZE = 1000

# Config & Options keys
CONF_EMAIL = "email"
CONF_PASSWORD = "password"
CONF_COUNTRY = "country"
CONF_LANGUAGE = "language"
CONF_TOKEN = "token"

CONF_TARGET_LIST_NAME = "target_list_name"
CONF_EVERY_WEEK_LIST_NAME = "every_week_list_name"
CONF_VERIFY_WAREHOUSE_STOCK = "verify_warehouse_stock"
CONF_AUTO_ADD_TO_CART = "auto_add_to_cart"
CONF_CLEAR_CALENDAR_ON_COMMIT = "clear_calendar_on_commit"

CONF_LLM_BASE_URL = "llm_base_url"
CONF_LLM_API_KEY = "llm_api_key"
CONF_LLM_MODEL = "llm_model"

# Defaults
DEFAULT_COUNTRY = "de"
DEFAULT_LANGUAGE = "de-DE"
DEFAULT_TARGET_LIST_NAME = "Mealplan"
DEFAULT_EVERY_WEEK_LIST_NAME = "Every week"
DEFAULT_VERIFY_WAREHOUSE_STOCK = True
DEFAULT_AUTO_ADD_TO_CART = False
DEFAULT_CLEAR_CALENDAR_ON_COMMIT = True
DEFAULT_DISCOVERY_RATIO = 80
DEFAULT_MIN_RATING = 4.3

# Sync intervals
SYNC_INTERVAL = timedelta(hours=24)

# Status values
STATUS_EMPTY = "empty"
STATUS_GENERATING = "generating"
STATUS_SYNCING = "generating"
STATUS_DRAFT_READY = "draft_ready"
STATUS_COMMITTED = "committed"

# Cookidoo Algolia & Main Course Categories (de-DE)
COOKIDOO_ALGOLIA_APP_ID = "3TA8NT85XJ"
COOKIDOO_ALGOLIA_INDEX_PREFIX = "recipes-production-"

# Main course / dinner categories for automatic weekly planning
MAIN_COURSE_CATEGORIES: dict[str, str] = {
    "suppen": "VrkNavCategory-RPF-002",
    "pasta_reis": "VrkNavCategory-RPF-003",
    "fleisch": "VrkNavCategory-RPF-004",
    "fisch": "VrkNavCategory-RPF-005",
    "vegetarisch": "VrkNavCategory-RPF-006",
    "herzhaft_backen": "VrkNavCategory-RPF-012",
}

ALL_COOKIDOO_CATEGORIES: dict[str, str] = {
    "vorspeisen": "VrkNavCategory-RPF-001",
    "suppen": "VrkNavCategory-RPF-002",
    "pasta": "VrkNavCategory-RPF-003",
    "fleisch": "VrkNavCategory-RPF-004",
    "fisch": "VrkNavCategory-RPF-005",
    "vegetarisch": "VrkNavCategory-RPF-006",
    "beilagen": "VrkNavCategory-RPF-008",
    "desserts": "VrkNavCategory-RPF-011",
    "herzhaft-backen": "VrkNavCategory-RPF-012",
    "kuchen": "VrkNavCategory-RPF-013",
    "brot": "VrkNavCategory-RPF-014",
    "getraenke": "VrkNavCategory-RPF-015",
    "grundrezepte": "VrkNavCategory-RPF-016",
    "saucen": "VrkNavCategory-RPF-018",
    "snacks": "VrkNavCategory-RPF-020",
}

# Weekdays (ISO Monday=0 .. Sunday=6)
WEEKDAYS: list[tuple[str, str, str, int]] = [
    ("mon", "Montag", "Mo", 0),
    ("tue", "Dienstag", "Di", 1),
    ("wed", "Mittwoch", "Mi", 2),
    ("thu", "Donnerstag", "Do", 3),
    ("fri", "Freitag", "Fr", 4),
    ("sat", "Samstag", "Sa", 5),
    ("sun", "Sonntag", "So", 6),
]

WEEKDAY_META: dict[str, tuple[str, str, int]] = {
    key: (label, short, offset) for key, label, short, offset in WEEKDAYS
}

DEFAULT_TASTE_PROFILE: dict[str, object] = {
    "active_weekdays": ["mon", "tue", "wed", "thu", "fri"],
    "max_active_minutes_weekday": 30,
    "max_active_minutes_weekend": 60,
    "cooldown_weeks": 6,
    "default_portions": 2,
    "discovery_ratio": DEFAULT_DISCOVERY_RATIO,
    "min_rating": DEFAULT_MIN_RATING,
    "preferred_tm_version": "TM7",
    "liked_tags": [
        "Asiatisch & Curry",
        "Reisgerichte",
        "Kartoffeln",
        "Hähnchen & Pute",
        "Mediterran",
        "One-Pot",
    ],
    "disliked_ingredients": [
        "Rosenkohl",
        "Sellerie",
        "Innereien",
        "Blätterteig",
    ],
    "ai_hint": "",
    "substitutions": {
        "Weizenmehl": "Glutenfreies Mehl",
        "Mehl": "Glutenfreies Mehl",
        "Spaghetti": "Glutenfreie Spaghetti",
        "Penne": "Glutenfreie Nudeln",
        "Nudeln": "Glutenfreie Nudeln",
        "Paniermehl": "Glutenfreies Paniermehl",
        "Semmelbrösel": "Glutenfreies Paniermehl",
        "Sojasauce": "Glutenfreie Sojasauce",
    },
    "loved_recipe_ids": [],
    "banned_recipe_ids": [],
}

DEFAULT_PANTRY_CONFIG: dict[str, list[str]] = {
    "always_ignore": [
        "Wasser",
        "Salz",
        "Pfeffer",
        "Zucker",
        "Olivenöl",
        "Rapsöl",
        "Sonnenblumenöl",
        "Gemüsebrühe",
        "Gewürzpaste für Gemüsebrühe",
        "Paprikapulver",
        "Currypulver",
        "Oregano",
        "Thymian",
        "Zimt",
        "Muskat",
        "Backpulver",
        "Natron",
        "Essig",
    ],
    "check_at_home": [
        "Zwiebeln",
        "Knoblauch",
        "Eier",
        "Butter",
        "Milch",
        "Reis",
        "Kartoffeln",
    ],
}

# Services
SERVICE_GENERATE_WEEK = "generate_week"
SERVICE_COMMIT_WEEK = "commit_week"
SERVICE_SYNC_RECIPES = "sync_recipes"
