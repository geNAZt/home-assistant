"""Minimal 5-field cron expression support (minute hour day-of-month month day-of-week)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
_NAMES = ("minute", "hour", "day-of-month", "month", "day-of-week")


def _parse_field(text: str, lo: int, hi: int, name: str) -> set[int]:
    values: set[int] = set()
    for part in text.split(","):
        if not part:
            raise ValueError(f"Leerer Eintrag im Feld {name}")
        base, _, step_txt = part.partition("/")
        step = 1
        if step_txt:
            if not step_txt.isdigit() or int(step_txt) < 1:
                raise ValueError(f"Ungültiger Schritt '{step_txt}' im Feld {name}")
            step = int(step_txt)
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            a, _, b = base.partition("-")
            if not (a.isdigit() and b.isdigit()):
                raise ValueError(f"Ungültiger Bereich '{base}' im Feld {name}")
            start, end = int(a), int(b)
        elif base.isdigit():
            start = int(base)
            end = hi if step_txt else start
        else:
            raise ValueError(f"Ungültiger Wert '{base}' im Feld {name}")
        if start < lo or end > hi or start > end:
            raise ValueError(f"Wert außerhalb {lo}-{hi} im Feld {name}")
        values.update(range(start, end + 1, step))
    return values


class CronExpression:
    """Parsed cron expression with next-run computation."""

    def __init__(self, expression: str) -> None:
        parts = str(expression or "").split()
        if len(parts) != 5:
            raise ValueError("Cron-Ausdruck braucht 5 Felder: Minute Stunde Tag Monat Wochentag")
        self.expression = " ".join(parts)
        sets = [
            _parse_field(p, lo, hi, n)
            for p, (lo, hi), n in zip(parts, _RANGES, _NAMES)
        ]
        self.minutes, self.hours, self.doms, self.months, dows = sets
        self.dows = {d % 7 for d in dows}  # 0 and 7 are Sunday
        self._dom_star = parts[2].startswith("*")
        self._dow_star = parts[4].startswith("*")

    def _day_matches(self, dt: datetime) -> bool:
        dom_ok = dt.day in self.doms
        dow_ok = (dt.weekday() + 1) % 7 in self.dows
        if self._dom_star or self._dow_star:
            return dom_ok and dow_ok
        return dom_ok or dow_ok  # standard cron: both restricted -> either matches

    def next_after(self, now: datetime) -> datetime:
        """Return the first matching minute strictly after `now`."""
        dt = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
        limit = dt + timedelta(days=366 * 5)
        while dt < limit:
            if dt.month not in self.months:
                year = dt.year + (1 if dt.month == 12 else 0)
                dt = dt.replace(
                    year=year, month=dt.month % 12 + 1, day=1, hour=0, minute=0
                )
            elif not self._day_matches(dt):
                dt = (dt + timedelta(days=1)).replace(hour=0, minute=0)
            elif dt.hour not in self.hours:
                dt = (dt + timedelta(hours=1)).replace(minute=0)
            elif dt.minute not in self.minutes:
                dt += timedelta(minutes=1)
            else:
                return dt
        raise ValueError("Cron-Ausdruck hat keinen Treffer in den nächsten 5 Jahren")


def validate_cron(expression: str) -> str:
    """Return the normalized expression or raise ValueError."""
    cron = CronExpression(expression)
    cron.next_after(dt_util.now())
    return cron.expression


def async_track_cron(
    hass: HomeAssistant, expression: str, action: Callable[[datetime], Any]
) -> Callable[[], None]:
    """Call `action` on every cron match. Returns an unsubscribe callable."""
    cron = CronExpression(expression)
    state: dict[str, Any] = {"unsub": None, "stopped": False}

    @callback
    def _arm() -> None:
        if state["stopped"]:
            return
        state["unsub"] = async_track_point_in_time(
            hass, _fire, cron.next_after(dt_util.now())
        )

    @callback
    def _fire(now: datetime) -> None:
        _arm()
        try:
            action(now)
        except Exception:  # noqa: BLE001 - a failing tick must not stop the schedule
            _LOGGER.exception("Cron action failed (%s)", cron.expression)

    @callback
    def _unsub() -> None:
        state["stopped"] = True
        if state["unsub"] is not None:
            state["unsub"]()
            state["unsub"] = None

    _arm()
    return _unsub
