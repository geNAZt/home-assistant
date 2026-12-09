"""Config flow and Options flow for Cookidoo Mealplanner."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
import logging
from typing import Any

from cookidoo_api import (
    CookidooAuthException,
    CookidooParseException,
    CookidooRequestException,
)
import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .catalog_search import CookidooCatalogSearchClient
from .const import (
    CONF_AUTO_ADD_TO_CART,
    CONF_CLEAR_CALENDAR_ON_COMMIT,
    CONF_COUNTRY,
    CONF_EMAIL,
    CONF_EVERY_WEEK_LIST_NAME,
    CONF_LANGUAGE,
    CONF_LLM_API_KEY,
    CONF_LLM_BASE_URL,
    CONF_LLM_MODEL,
    CONF_PASSWORD,
    CONF_TARGET_LIST_NAME,
    CONF_TOKEN,
    CONF_VERIFY_WAREHOUSE_STOCK,
    DEFAULT_AUTO_ADD_TO_CART,
    DEFAULT_CLEAR_CALENDAR_ON_COMMIT,
    DEFAULT_COUNTRY,
    DEFAULT_EVERY_WEEK_LIST_NAME,
    DEFAULT_LANGUAGE,
    DEFAULT_TARGET_LIST_NAME,
    DEFAULT_VERIFY_WAREHOUSE_STOCK,
    DOMAIN,
)
from .cookidoo_client import async_create_cookidoo_client
from .llm_helper import LocalLlmHelper

_LOGGER = logging.getLogger(__name__)

CONF_TEST_CONNECTION = "test_connection"


class CookidooMealplannerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Cookidoo Mealplanner."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize flow state."""
        self._user_data: dict[str, Any] = {}
        self._flaschenpost_data: dict[str, Any] = {}
        self._token: dict[str, Any] = {}
        self._user_uuid: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> CookidooMealplannerOptionsFlow:
        """Return the options flow."""
        return CookidooMealplannerOptionsFlow(config_entry)

    async def _validate_cookidoo(self, user_input: dict[str, Any]) -> dict[str, str]:
        """Validate Cookidoo OAuth login AND full-catalog search access."""
        errors: dict[str, str] = {}
        captured_token: dict[str, Any] = {}

        def _save_token(token_dict: dict[str, Any]) -> None:
            captured_token.update(token_dict)

        try:
            cookidoo, session = await async_create_cookidoo_client(
                self.hass,
                email=user_input[CONF_EMAIL],
                password=user_input[CONF_PASSWORD],
                country=user_input.get(CONF_COUNTRY, DEFAULT_COUNTRY),
                language=user_input.get(CONF_LANGUAGE, DEFAULT_LANGUAGE),
                on_token_update=_save_token,
            )
            await cookidoo.login()
            user_info = await cookidoo.get_user_info()
            self._user_uuid = user_info.id
            if not captured_token and cookidoo.auth_data is not None:
                captured_token = asdict(cookidoo.auth_data)
            self._token = captured_token

            search_client = CookidooCatalogSearchClient(cookidoo, session)
            search_ok, backend = await search_client.async_verify_access()
            if not search_ok:
                errors["base"] = "cannot_connect_search"
            else:
                _LOGGER.debug("Cookidoo catalog search verified via %s", backend)
        except CookidooAuthException:
            errors["base"] = "invalid_auth"
        except (CookidooRequestException, CookidooParseException):
            errors["base"] = "cannot_connect"
        except Exception:
            _LOGGER.exception("Unexpected Cookidoo validation error")
            errors["base"] = "unknown"
        return errors

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1: Cookidoo credentials and localization."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self._validate_cookidoo(user_input)
            if not errors:
                if self._user_uuid:
                    await self.async_set_unique_id(f"mealplanner_{self._user_uuid}")
                    self._abort_if_unique_id_configured()
                self._user_data = {
                    **user_input,
                    CONF_TOKEN: self._token,
                }
                return await self.async_step_flaschenpost()

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_EMAIL, default=(user_input or {}).get(CONF_EMAIL, "")
                ): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="email")
                ),
                vol.Required(CONF_PASSWORD): TextSelector(
                    TextSelectorConfig(
                        type=TextSelectorType.PASSWORD,
                        autocomplete="current-password",
                    )
                ),
                vol.Required(
                    CONF_COUNTRY,
                    default=(user_input or {}).get(CONF_COUNTRY, DEFAULT_COUNTRY),
                ): str,
                vol.Required(
                    CONF_LANGUAGE,
                    default=(user_input or {}).get(CONF_LANGUAGE, DEFAULT_LANGUAGE),
                ): str,
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=schema,
            errors=errors,
        )

    async def async_step_flaschenpost(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2: Flaschenpost integration binding."""
        if user_input is not None:
            self._flaschenpost_data = dict(user_input)
            return await self.async_step_llm()

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_TARGET_LIST_NAME, default=DEFAULT_TARGET_LIST_NAME
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                vol.Required(
                    CONF_EVERY_WEEK_LIST_NAME, default=DEFAULT_EVERY_WEEK_LIST_NAME
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                vol.Required(
                    CONF_VERIFY_WAREHOUSE_STOCK, default=DEFAULT_VERIFY_WAREHOUSE_STOCK
                ): BooleanSelector(),
                vol.Required(
                    CONF_AUTO_ADD_TO_CART, default=DEFAULT_AUTO_ADD_TO_CART
                ): BooleanSelector(),
                vol.Required(
                    CONF_CLEAR_CALENDAR_ON_COMMIT,
                    default=DEFAULT_CLEAR_CALENDAR_ON_COMMIT,
                ): BooleanSelector(),
            }
        )
        return self.async_show_form(step_id="flaschenpost", data_schema=schema)

    async def async_step_llm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 3: Optional OpenAI-compatible local LLM endpoint."""
        errors: dict[str, str] = {}
        if user_input is not None:
            base_url = str(user_input.get(CONF_LLM_BASE_URL) or "").strip()
            api_key = str(user_input.get(CONF_LLM_API_KEY) or "").strip()
            model = str(user_input.get(CONF_LLM_MODEL) or "").strip()
            test_conn = bool(user_input.get(CONF_TEST_CONNECTION, False))

            if base_url and test_conn:
                llm = LocalLlmHelper(
                    self.hass,
                    base_url=base_url,
                    api_key=api_key,
                    model=model,
                )
                ok, err_key = await llm.async_test_connection()
                if not ok and err_key:
                    errors["base"] = err_key

            if not errors:
                llm_data = {
                    CONF_LLM_BASE_URL: base_url,
                    CONF_LLM_API_KEY: api_key,
                    CONF_LLM_MODEL: model,
                }
                return self.async_create_entry(
                    title=f"Cookidoo Mealplanner ({self._user_data[CONF_EMAIL]})",
                    data={
                        **self._user_data,
                        **self._flaschenpost_data,
                        **llm_data,
                    },
                )

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_LLM_BASE_URL,
                    default=(user_input or {}).get(CONF_LLM_BASE_URL, ""),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.URL)),
                vol.Optional(
                    CONF_LLM_API_KEY,
                    default=(user_input or {}).get(CONF_LLM_API_KEY, ""),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
                vol.Optional(
                    CONF_LLM_MODEL,
                    default=(user_input or {}).get(CONF_LLM_MODEL, ""),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                vol.Optional(
                    CONF_TEST_CONNECTION,
                    default=False,
                ): BooleanSelector(),
            }
        )
        return self.async_show_form(step_id="llm", data_schema=schema, errors=errors)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication when Cookidoo tokens expire."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm Cookidoo credentials during reauth."""
        errors: dict[str, str] = {}
        reauth_entry = self._get_reauth_entry()

        if user_input is not None:
            merged = {**reauth_entry.data, **user_input}
            errors = await self._validate_cookidoo(merged)
            if not errors:
                return self.async_update_reload_and_abort(
                    reauth_entry,
                    data_updates={**user_input, CONF_TOKEN: self._token},
                )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_EMAIL, default=reauth_entry.data.get(CONF_EMAIL, "")
                ): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="email")
                ),
                vol.Required(CONF_PASSWORD): TextSelector(
                    TextSelectorConfig(
                        type=TextSelectorType.PASSWORD,
                        autocomplete="current-password",
                    )
                ),
            }
        )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=schema,
            errors=errors,
        )


class CookidooMealplannerOptionsFlow(OptionsFlow):
    """Options flow to adjust Flaschenpost and LLM settings after setup."""

    def __init__(self, config_entry: ConfigEntry) -> None:
        """Initialize options flow."""
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage Flaschenpost and optional LLM settings."""
        errors: dict[str, str] = {}
        current = {**self._config_entry.data, **self._config_entry.options}

        if user_input is not None:
            base_url = str(user_input.get(CONF_LLM_BASE_URL) or "").strip()
            api_key = str(user_input.get(CONF_LLM_API_KEY) or "").strip()
            model = str(user_input.get(CONF_LLM_MODEL) or "").strip()
            test_conn = bool(user_input.get(CONF_TEST_CONNECTION, False))

            if base_url and test_conn:
                llm = LocalLlmHelper(
                    self.hass,
                    base_url=base_url,
                    api_key=api_key,
                    model=model,
                )
                ok, err_key = await llm.async_test_connection()
                if not ok and err_key:
                    errors["base"] = err_key

            if not errors:
                cleaned = {
                    CONF_TARGET_LIST_NAME: str(
                        user_input.get(CONF_TARGET_LIST_NAME) or DEFAULT_TARGET_LIST_NAME
                    ).strip(),
                    CONF_EVERY_WEEK_LIST_NAME: str(
                        user_input.get(CONF_EVERY_WEEK_LIST_NAME)
                        or DEFAULT_EVERY_WEEK_LIST_NAME
                    ).strip(),
                    CONF_VERIFY_WAREHOUSE_STOCK: bool(
                        user_input.get(
                            CONF_VERIFY_WAREHOUSE_STOCK, DEFAULT_VERIFY_WAREHOUSE_STOCK
                        )
                    ),
                    CONF_AUTO_ADD_TO_CART: bool(
                        user_input.get(CONF_AUTO_ADD_TO_CART, DEFAULT_AUTO_ADD_TO_CART)
                    ),
                    CONF_CLEAR_CALENDAR_ON_COMMIT: bool(
                        user_input.get(
                            CONF_CLEAR_CALENDAR_ON_COMMIT,
                            DEFAULT_CLEAR_CALENDAR_ON_COMMIT,
                        )
                    ),
                    CONF_LLM_BASE_URL: base_url,
                    CONF_LLM_API_KEY: api_key,
                    CONF_LLM_MODEL: model,
                }
                return self.async_create_entry(title="", data=cleaned)

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_TARGET_LIST_NAME,
                    default=current.get(CONF_TARGET_LIST_NAME, DEFAULT_TARGET_LIST_NAME),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                vol.Required(
                    CONF_EVERY_WEEK_LIST_NAME,
                    default=current.get(
                        CONF_EVERY_WEEK_LIST_NAME, DEFAULT_EVERY_WEEK_LIST_NAME
                    ),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                vol.Required(
                    CONF_VERIFY_WAREHOUSE_STOCK,
                    default=current.get(
                        CONF_VERIFY_WAREHOUSE_STOCK, DEFAULT_VERIFY_WAREHOUSE_STOCK
                    ),
                ): BooleanSelector(),
                vol.Required(
                    CONF_AUTO_ADD_TO_CART,
                    default=current.get(CONF_AUTO_ADD_TO_CART, DEFAULT_AUTO_ADD_TO_CART),
                ): BooleanSelector(),
                vol.Required(
                    CONF_CLEAR_CALENDAR_ON_COMMIT,
                    default=current.get(
                        CONF_CLEAR_CALENDAR_ON_COMMIT, DEFAULT_CLEAR_CALENDAR_ON_COMMIT
                    ),
                ): BooleanSelector(),
                vol.Optional(
                    CONF_LLM_BASE_URL,
                    default=current.get(CONF_LLM_BASE_URL, ""),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.URL)),
                vol.Optional(
                    CONF_LLM_API_KEY,
                    default=current.get(CONF_LLM_API_KEY, ""),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
                vol.Optional(
                    CONF_LLM_MODEL,
                    default=current.get(CONF_LLM_MODEL, ""),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                vol.Optional(
                    CONF_TEST_CONNECTION,
                    default=False,
                ): BooleanSelector(),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
