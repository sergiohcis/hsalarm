"""Desktop notifications via libnotify. Integrates natively with GNOME."""
from __future__ import annotations

import logging
from typing import Callable, Optional

import gi

gi.require_version("Notify", "0.7")
from gi.repository import GLib, Notify  # noqa: E402

logger = logging.getLogger("HSalarm.notifications")

APP_NAME = "HSalarm"
ICON_NAME = "alarm-symbolic"


class NotificationManager:
    def __init__(self):
        if not Notify.is_initted():
            Notify.init(APP_NAME)
        try:
            caps = Notify.get_server_caps() or []
        except GLib.Error:
            caps = []
        self._supports_actions = "actions" in caps
        self._current: Optional[Notify.Notification] = None

    def show_alarm(
        self,
        title: str,
        body: str,
        on_snooze: Optional[Callable[[], None]] = None,
        on_dismiss: Optional[Callable[[], None]] = None,
    ) -> None:
        self.withdraw()
        n = Notify.Notification.new(title, body, ICON_NAME)
        n.set_urgency(Notify.Urgency.CRITICAL)
        n.set_timeout(Notify.EXPIRES_NEVER)
        if self._supports_actions:
            if on_snooze is not None:
                n.add_action(
                    "snooze", "Snooze", lambda notif, _action: (on_snooze(), notif.close())
                )
            if on_dismiss is not None:
                n.add_action(
                    "dismiss", "Dismiss", lambda notif, _action: (on_dismiss(), notif.close())
                )
        try:
            n.show()
        except GLib.Error as exc:
            logger.warning("Failed to show notification: %s", exc)
            return
        self._current = n

    def withdraw(self) -> None:
        if self._current is not None:
            try:
                self._current.close()
            except GLib.Error:
                pass
            self._current = None
