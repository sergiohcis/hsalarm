"""Alarm scheduler driven entirely by the GLib main loop. No threads.

Fires once per second and walks: enabled? -> today matches? -> time
reached? -> already fired today? -> fire. "Already fired today" is
persisted to alarms.json (Alarm.last_fired) so a service restart
mid-day (e.g. systemd Restart=always after a crash) can't refire an
alarm that already went off in the current minute.
"""
from __future__ import annotations

import datetime as dt
from typing import Callable, Dict, Optional, Tuple

from gi.repository import GLib

from config import Alarm, AlarmStore, DAYS

SNOOZE_MINUTES_DEFAULT = 9


class AlarmScheduler:
    def __init__(self, store: AlarmStore, on_fire: Callable[[Alarm], None]):
        self.store = store
        self.on_fire = on_fire
        self.enabled = True  # global mute, toggled from the tray
        self._snoozes: Dict[int, dt.datetime] = {}
        self._source_id: Optional[int] = None

    def start(self) -> None:
        if self._source_id is None:
            self._source_id = GLib.timeout_add_seconds(1, self._tick)

    def stop(self) -> None:
        if self._source_id is not None:
            GLib.source_remove(self._source_id)
            self._source_id = None

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled

    def snooze(self, alarm_id: int, minutes: int = SNOOZE_MINUTES_DEFAULT) -> None:
        self._snoozes[alarm_id] = dt.datetime.now() + dt.timedelta(minutes=minutes)

    def cancel_snooze(self, alarm_id: int) -> None:
        self._snoozes.pop(alarm_id, None)

    def next_alarm(self) -> Optional[Tuple[Alarm, dt.datetime]]:
        """Best-effort lookahead (up to 7 days) for the tray's "Next Alarm" label."""
        now = dt.datetime.now()
        best: Optional[Tuple[Alarm, dt.datetime]] = None
        for alarm in self.store.alarms:
            if not alarm.enabled:
                continue
            try:
                hh, mm = (int(p) for p in alarm.time.split(":"))
            except ValueError:
                continue
            for offset in range(8):
                candidate_date = (now + dt.timedelta(days=offset)).date()
                if DAYS[candidate_date.weekday()] not in alarm.days:
                    continue
                candidate = dt.datetime.combine(candidate_date, dt.time(hh, mm))
                if candidate <= now:
                    continue
                if best is None or candidate < best[1]:
                    best = (alarm, candidate)
                break
        return best

    def _tick(self) -> bool:
        now = dt.datetime.now()
        today_str = now.strftime("%Y-%m-%d")
        today_abbr = DAYS[now.weekday()]
        hhmm = now.strftime("%H:%M")

        for alarm_id, fire_at in list(self._snoozes.items()):
            if now >= fire_at:
                del self._snoozes[alarm_id]
                alarm = self.store.get(alarm_id)
                if alarm is not None:
                    self.on_fire(alarm)

        if self.enabled:
            for alarm in self.store.alarms:
                if not alarm.enabled:
                    continue
                if today_abbr not in alarm.days:
                    continue
                if alarm.time != hhmm:
                    continue
                if alarm.last_fired == today_str:
                    continue
                alarm.last_fired = today_str
                self.store.save()
                self.on_fire(alarm)

        return GLib.SOURCE_CONTINUE
