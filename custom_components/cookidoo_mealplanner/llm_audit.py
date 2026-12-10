"""Persistent ring buffer of recent LLM requests/responses for the Audit tab."""

from __future__ import annotations

from collections import deque
from datetime import UTC, datetime
import itertools
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import (
    LLM_AUDIT_MAX_ENTRIES,
    LLM_AUDIT_MAX_TEXT_CHARS,
    LLM_AUDIT_SAVE_DELAY_SECONDS,
    STORAGE_KEY_LLM_AUDIT,
    STORAGE_VERSION,
)

_LOGGER = logging.getLogger(__name__)

# Status values recorded for each LLM call
AUDIT_STATUS_OK = "ok"
AUDIT_STATUS_HTTP_ERROR = "http_error"
AUDIT_STATUS_TIMEOUT = "timeout"
AUDIT_STATUS_CONNECTION_ERROR = "connection_error"
AUDIT_STATUS_INVALID_JSON = "invalid_json"
AUDIT_STATUS_EMPTY = "empty"


def _truncate(value: Any, limit: int = LLM_AUDIT_MAX_TEXT_CHARS) -> str:
    """Return value as string truncated to limit characters."""
    text = "" if value is None else str(value)
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n… [{len(text) - limit} Zeichen gekürzt]"


class LlmAuditLog:
    """Keep the last N LLM conversations in memory and persist them lazily."""

    def __init__(
        self,
        hass: HomeAssistant | None,
        entry_id: str,
        *,
        max_entries: int = LLM_AUDIT_MAX_ENTRIES,
    ) -> None:
        """Initialize audit log; hass=None keeps it purely in memory."""
        self._hass = hass
        self._max_entries = max_entries
        self._entries: deque[dict[str, Any]] = deque(maxlen=max_entries)
        self._store: Store | None = (
            Store(hass, STORAGE_VERSION, f"{STORAGE_KEY_LLM_AUDIT}.{entry_id}")
            if hass is not None
            else None
        )
        self._counter = itertools.count(1)

    @property
    def max_entries(self) -> int:
        """Return configured ring buffer size."""
        return self._max_entries

    async def async_load(self) -> None:
        """Load persisted entries (oldest first) into the ring buffer."""
        if self._store is None:
            return
        try:
            data = await self._store.async_load()
        except Exception as err:  # noqa: BLE001 - corrupt audit log must never break setup
            _LOGGER.warning("Could not load LLM audit log: %s", err)
            return
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            return
        self._entries.clear()
        for item in entries[-self._max_entries :]:
            if isinstance(item, dict):
                self._entries.append(item)
        last_id = max((int(e.get("id") or 0) for e in self._entries), default=0)
        self._counter = itertools.count(last_id + 1)

    def record(
        self,
        *,
        purpose: str,
        model: str,
        endpoint: str,
        duration_ms: int,
        status: str,
        http_status: int | None = None,
        error: str | None = None,
        system_prompt: str = "",
        request: str = "",
        response: str = "",
    ) -> dict[str, Any]:
        """Append one LLM conversation to the log and schedule a lazy save."""
        entry: dict[str, Any] = {
            "id": next(self._counter),
            "ts": datetime.now(UTC).isoformat(timespec="seconds"),
            "purpose": purpose or "unknown",
            "model": model,
            "endpoint": endpoint,
            "duration_ms": int(duration_ms),
            "status": status,
            "http_status": http_status,
            "error": _truncate(error, 2000) if error else None,
            "system_prompt": _truncate(system_prompt),
            "request": _truncate(request),
            "response": _truncate(response),
        }
        self._entries.append(entry)
        self._schedule_save()
        return entry

    def entries(self, limit: int | None = None) -> list[dict[str, Any]]:
        """Return entries newest first."""
        items = list(reversed(self._entries))
        if limit is not None and limit >= 0:
            items = items[:limit]
        return items

    async def async_clear(self) -> None:
        """Remove all entries and persist the empty log."""
        self._entries.clear()
        if self._store is not None:
            await self._store.async_save(self._data_to_save())

    def _data_to_save(self) -> dict[str, Any]:
        return {"entries": list(self._entries)}

    def _schedule_save(self) -> None:
        if self._store is None:
            return
        delay_save = getattr(self._store, "async_delay_save", None)
        if callable(delay_save):
            delay_save(self._data_to_save, LLM_AUDIT_SAVE_DELAY_SECONDS)
