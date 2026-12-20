"""Constants for the Cookidoo Mealplanner integration."""

from __future__ import annotations

from datetime import timedelta

DOMAIN = "cookidoo_mealplanner"

FRONTEND_URL = "/cookidoo_mealplanner"
CARD_JS_NAME = "cookidoo-mealplanner-card.js"
CARD_VERSION = "1.7.1"

# Storage
STORAGE_VERSION = 1
STORAGE_KEY_DATA = f"{DOMAIN}.data"
STORAGE_KEY_INGREDIENT_CACHE = f"{DOMAIN}.ingredient_cache"
STORAGE_KEY_DETAIL_CACHE = f"{DOMAIN}.recipe_detail_cache"
STORAGE_KEY_LLM_AUDIT = f"{DOMAIN}.llm_audit"
RECIPE_DETAIL_CACHE_MAX_SIZE = 200000
RECIPE_DETAIL_DB_FILENAME = "cookidoo_mealplanner_recipes.db"

# LLM audit log (Audit tab): last N request/response pairs
LLM_AUDIT_MAX_ENTRIES = 100
LLM_AUDIT_MAX_TEXT_CHARS = 12000
LLM_AUDIT_SAVE_DELAY_SECONDS = 15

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
DEFAULT_VIRTUAL_PANTRY_RESERVE_PCT = 20

# Sync intervals
SYNC_INTERVAL = timedelta(hours=24)

# Background translation cron (runs even when no user is active)
TRANSLATION_CRON_INTERVAL = timedelta(minutes=10)
TRANSLATION_CRON_STARTUP_DELAY_SECONDS = 90
TRANSLATION_CRON_BATCH_SIZE = 12
# Failed translations are retried by the cron after this cooldown
TRANSLATION_RETRY_AFTER = timedelta(hours=24)

# LLM search-term expansion cron (re-generates only when data changed)
SEARCH_TERMS_CRON_INTERVAL = timedelta(minutes=30)
SEARCH_TERMS_CRON_STARTUP_DELAY_SECONDS = 45

# User-controllable LLM usage: global pause switch + cron expressions of the LLM crons
DEFAULT_LLM_CONFIG: dict[str, object] = {
    "paused": False,
    "translation_cron": f"*/{int(TRANSLATION_CRON_INTERVAL.total_seconds() // 60)} * * * *",
    "search_terms_cron": f"*/{int(SEARCH_TERMS_CRON_INTERVAL.total_seconds() // 60)} * * * *",
}

# Number of weeks after the opened/current week that are planned automatically
AUTO_PLAN_LOOKAHEAD_WEEKS = 3

# Background catalog crawler defaults & bounds (sized to allow full ~150k catalog sync in <=3 days)
CRAWLER_MIN_INTERVAL_MINUTES = 1
CRAWLER_MAX_INTERVAL_MINUTES = 1440
CRAWLER_MIN_BATCH_SIZE = 5
CRAWLER_MAX_BATCH_SIZE = 1000
CRAWLER_HYDRATE_CONCURRENCY = 8
CRAWLER_FAVORITES_REFRESH_MINUTES = 15

DEFAULT_CRAWLER_CONFIG: dict[str, object] = {
    "cron_enabled": True,
    "cron_interval_minutes": 30,
    "cron_batch_size": 20,
}

# Status values
STATUS_EMPTY = "empty"
STATUS_GENERATING = "generating"
STATUS_DRAFT_READY = "draft_ready"
STATUS_COMMITTED = "committed"

# Cookidoo Algolia & Main Course Categories (de-DE)
COOKIDOO_ALGOLIA_APP_ID = "3TA8NT85XJ"
COOKIDOO_ALGOLIA_INDEX_PREFIX = "recipes-production-"

# Main course / dinner categories for automatic weekly planning when no custom categories selected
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

# Neutral defaults — every culinary preference and scoring bias lives in taste_profile
DEFAULT_TASTE_PROFILE: dict[str, object] = {
    "active_weekdays": ["mon", "tue", "wed", "thu", "fri"],
    "max_active_minutes_weekday": 30,
    "max_active_minutes_weekend": 60,
    "cooldown_weeks": 6,
    "default_portions": 2,
    "discovery_ratio": DEFAULT_DISCOVERY_RATIO,
    "min_rating": DEFAULT_MIN_RATING,
    "min_rating_count": 10,
    "preferred_tm_version": "TM7",
    "main_courses_only": True,
    "preferred_categories": [],
    "max_soups_per_week": 1,
    "synergy_weight": 50,
    "diversity_weight": 50,
    "rating_weight": 50,
    "time_fit_weight": 50,
    "tag_weight": 60,
    "loved_boost": 60,
    "out_of_stock_penalty_weight": 50,
    "virtual_pantry_reserve_pct": DEFAULT_VIRTUAL_PANTRY_RESERVE_PCT,
    "virtual_pantry_auto_leftovers": True,
    "liked_tags": [],
    "disliked_ingredients": [],
    "ai_hint": "",
    "substitutions": {},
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
SERVICE_DISCOVER_CATALOG_BATCH = "discover_catalog_batch"
SERVICE_SYNC_FLASCHENPOST_CATALOG = "sync_flaschenpost_catalog"
