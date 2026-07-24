#!/usr/bin/env python3
"""HSalarm — native GTK4 alarm clock daemon for GNOME/Wayland.

Wires together the alarm store (config.py), the GLib-timer scheduler
(scheduler.py), libnotify popups (notifications.py), GStreamer playback
(audio.py) and the tray icon (tray.py). Runs under a systemd --user
service; see systemd/alarmd.service.
"""
from __future__ import annotations

import datetime as dt
import logging
import signal
import subprocess
import sys
from pathlib import Path
from typing import Dict, Optional

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gio, GLib, Gtk  # noqa: E402

from audio import SoundPlayer  # noqa: E402
from config import DAYS, Alarm, AlarmStore  # noqa: E402
from notifications import NotificationManager  # noqa: E402
from scheduler import AlarmScheduler  # noqa: E402
from tray import TrayController  # noqa: E402

APP_ID = "org.hsalarm.Alarmd"
RESOURCES_DIR = Path(__file__).resolve().parent / "resources"
SYSTEMD_UNIT = "alarmd.service"

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s"
)
logger = logging.getLogger("HSalarm")


# ---------------------------------------------------------------------------
# Popup window shown when an alarm fires. Notifications can be missed or
# dismissed unread; this window guarantees the user sees the alarm.
# ---------------------------------------------------------------------------
class PopupWindow(Gtk.Window):
    def __init__(self, app: "AlarmApp", alarm: Alarm):
        super().__init__(application=app.gtk_app, title="Alarm")
        self.app = app
        self.alarm = alarm
        self.set_default_size(360, 220)
        self.set_resizable(False)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(24)
        box.set_margin_bottom(24)
        box.set_margin_start(24)
        box.set_margin_end(24)
        self.set_child(box)

        icon_path = RESOURCES_DIR / "alarm.svg"
        if icon_path.exists():
            image = Gtk.Image.new_from_file(str(icon_path))
            image.set_pixel_size(48)
            image.set_halign(Gtk.Align.CENTER)
            box.append(image)

        name_label = Gtk.Label(label=alarm.name)
        name_label.add_css_class("title-1")
        box.append(name_label)

        time_label = Gtk.Label(label=alarm.time)
        time_label.add_css_class("title-2")
        box.append(time_label)

        button_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=12, halign=Gtk.Align.CENTER
        )
        box.append(button_box)

        snooze_btn = Gtk.Button(label="Snooze")
        snooze_btn.connect("clicked", self._on_snooze)
        button_box.append(snooze_btn)

        dismiss_btn = Gtk.Button(label="Dismiss")
        dismiss_btn.add_css_class("destructive-action")
        dismiss_btn.connect("clicked", self._on_dismiss)
        button_box.append(dismiss_btn)

        self.connect("close-request", self._on_close_request)

    def _on_snooze(self, _btn: Gtk.Button) -> None:
        self.app.snooze_alarm(self.alarm)
        self.destroy()

    def _on_dismiss(self, _btn: Gtk.Button) -> None:
        self.app.dismiss_alarm(self.alarm)
        self.destroy()

    def _on_close_request(self, *_args) -> bool:
        self.app.dismiss_alarm(self.alarm)
        return False


# ---------------------------------------------------------------------------
# Add/edit dialog for a single alarm.
# ---------------------------------------------------------------------------
class AlarmEditDialog(Gtk.Window):
    def __init__(self, parent: Gtk.Window, alarm: Optional[Alarm], on_save):
        super().__init__(transient_for=parent, modal=True)
        self.set_title("Edit Alarm" if alarm else "New Alarm")
        self.set_default_size(360, 420)
        self._alarm = alarm
        self._on_save = on_save

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        root.set_margin_top(16)
        root.set_margin_bottom(16)
        root.set_margin_start(16)
        root.set_margin_end(16)
        self.set_child(root)

        root.append(Gtk.Label(label="Name", halign=Gtk.Align.START))
        self.name_entry = Gtk.Entry(text=alarm.name if alarm else "Alarm")
        root.append(self.name_entry)

        root.append(Gtk.Label(label="Time", halign=Gtk.Align.START))
        time_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        hh, mm = (alarm.time.split(":") if alarm else ("08", "00"))
        self.hour_spin = Gtk.SpinButton.new_with_range(0, 23, 1)
        self.hour_spin.set_value(int(hh))
        self.hour_spin.set_numeric(True)
        self.minute_spin = Gtk.SpinButton.new_with_range(0, 59, 1)
        self.minute_spin.set_value(int(mm))
        self.minute_spin.set_numeric(True)
        time_box.append(self.hour_spin)
        time_box.append(Gtk.Label(label=":"))
        time_box.append(self.minute_spin)
        root.append(time_box)

        root.append(Gtk.Label(label="Days", halign=Gtk.Align.START))
        days_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        active_days = set(alarm.days if alarm else DAYS)
        self.day_buttons: Dict[str, Gtk.ToggleButton] = {}
        for day in DAYS:
            btn = Gtk.ToggleButton(label=day)
            btn.set_active(day in active_days)
            days_box.append(btn)
            self.day_buttons[day] = btn
        root.append(days_box)

        root.append(Gtk.Label(label="Sound", halign=Gtk.Align.START))
        sound_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.sound_entry = Gtk.Entry(text=alarm.sound if alarm else "alarm.wav")
        self.sound_entry.set_hexpand(True)
        browse_btn = Gtk.Button(label="Browse…")
        browse_btn.connect("clicked", self._on_browse_sound)
        sound_box.append(self.sound_entry)
        sound_box.append(browse_btn)
        root.append(sound_box)

        self.repeat_check = Gtk.CheckButton(label="Repeat weekly")
        self.repeat_check.set_active(alarm.repeat if alarm else True)
        root.append(self.repeat_check)

        self.enabled_check = Gtk.CheckButton(label="Enabled")
        self.enabled_check.set_active(alarm.enabled if alarm else True)
        root.append(self.enabled_check)

        btn_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.END
        )
        root.append(btn_box)
        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.connect("clicked", lambda _b: self.destroy())
        save_btn = Gtk.Button(label="Save")
        save_btn.add_css_class("suggested-action")
        save_btn.connect("clicked", self._on_save_clicked)
        btn_box.append(cancel_btn)
        btn_box.append(save_btn)

    def _on_browse_sound(self, _btn: Gtk.Button) -> None:
        from audio import SOUNDS_DIR

        chooser = Gtk.FileChooserNative.new(
            "Choose alarm sound", self, Gtk.FileChooserAction.OPEN, "Select", "Cancel"
        )
        if SOUNDS_DIR.exists():
            chooser.set_current_folder(Gio.File.new_for_path(str(SOUNDS_DIR)))
        filt = Gtk.FileFilter()
        filt.set_name("Audio files")
        filt.add_mime_type("audio/*")
        chooser.add_filter(filt)

        def on_response(dlg: Gtk.FileChooserNative, response: int) -> None:
            if response == Gtk.ResponseType.ACCEPT:
                gfile = dlg.get_file()
                if gfile is not None:
                    self.sound_entry.set_text(gfile.get_path() or "")
            dlg.destroy()

        chooser.connect("response", on_response)
        chooser.show()

    def _on_save_clicked(self, _btn: Gtk.Button) -> None:
        name = self.name_entry.get_text().strip() or "Alarm"
        time_str = f"{int(self.hour_spin.get_value()):02d}:{int(self.minute_spin.get_value()):02d}"
        days = [d for d, btn in self.day_buttons.items() if btn.get_active()]
        alarm = Alarm(
            id=self._alarm.id if self._alarm else -1,
            name=name,
            time=time_str,
            days=days,
            enabled=self.enabled_check.get_active(),
            sound=self.sound_entry.get_text().strip() or "alarm.wav",
            repeat=self.repeat_check.get_active(),
            last_fired=self._alarm.last_fired if self._alarm else None,
        )
        self._on_save(alarm)
        self.destroy()


# ---------------------------------------------------------------------------
# Main alarm-list window (the tray's "Open" action).
# ---------------------------------------------------------------------------
class MainWindow(Gtk.ApplicationWindow):
    def __init__(self, app: "AlarmApp"):
        super().__init__(application=app.gtk_app, title="Alarms")
        self.app = app
        self.set_default_size(480, 420)

        header = Gtk.HeaderBar()
        self.set_titlebar(header)
        add_btn = Gtk.Button.new_from_icon_name("list-add-symbolic")
        add_btn.set_tooltip_text("Add alarm")
        add_btn.connect("clicked", self._on_add)
        header.pack_start(add_btn)

        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        self.set_child(scroller)

        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        scroller.set_child(self.listbox)

        self.connect("close-request", self._on_close_request)
        self.refresh_list()

    def _on_close_request(self, *_args) -> bool:
        self.hide()
        return True  # keep the window (and the process) alive; just hide it

    def _on_add(self, _btn: Gtk.Button) -> None:
        AlarmEditDialog(self, None, self._save_new).present()

    def _save_new(self, alarm: Alarm) -> None:
        alarm.id = self.app.store.next_id()
        self.app.store.add(alarm)
        self.refresh_list()

    def _save_edit(self, alarm: Alarm) -> None:
        self.app.store.update(alarm)
        self.refresh_list()

    def refresh_list(self) -> None:
        child = self.listbox.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.listbox.remove(child)
            child = nxt

        for alarm in sorted(self.app.store.alarms, key=lambda a: a.time):
            self.listbox.append(self._build_row(alarm))

    def _build_row(self, alarm: Alarm) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        row.set_margin_top(6)
        row.set_margin_bottom(6)
        row.set_margin_start(10)
        row.set_margin_end(10)

        switch = Gtk.Switch(active=alarm.enabled, valign=Gtk.Align.CENTER)

        def on_switch(sw: Gtk.Switch, _pspec) -> None:
            alarm.enabled = sw.get_active()
            self.app.store.update(alarm)

        switch.connect("notify::active", on_switch)
        row.append(switch)

        info_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        name_label = Gtk.Label(label=alarm.name, halign=Gtk.Align.START)
        name_label.add_css_class("heading")
        days_text = ", ".join(alarm.days) if len(alarm.days) < 7 else "Every day"
        detail_label = Gtk.Label(
            label=f"{alarm.time} · {days_text}", halign=Gtk.Align.START
        )
        detail_label.add_css_class("dim-label")
        info_box.append(name_label)
        info_box.append(detail_label)
        row.append(info_box)

        edit_btn = Gtk.Button.new_from_icon_name("document-edit-symbolic")
        edit_btn.set_valign(Gtk.Align.CENTER)
        edit_btn.connect(
            "clicked",
            lambda _b, a=alarm: AlarmEditDialog(self, a, self._save_edit).present(),
        )
        row.append(edit_btn)

        delete_btn = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        delete_btn.set_valign(Gtk.Align.CENTER)
        delete_btn.connect("clicked", lambda _b, a=alarm: self._confirm_delete(a))
        row.append(delete_btn)

        return row

    def _confirm_delete(self, alarm: Alarm) -> None:
        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.YES_NO,
            text=f'Delete "{alarm.name}"?',
        )

        def on_response(dlg: Gtk.MessageDialog, response: int) -> None:
            if response == Gtk.ResponseType.YES:
                self.app.store.remove(alarm.id)
                self.refresh_list()
            dlg.destroy()

        dialog.connect("response", on_response)
        dialog.present()


# ---------------------------------------------------------------------------
# Application glue.
# ---------------------------------------------------------------------------
class AlarmApp:
    def __init__(self, gtk_app: Gtk.Application):
        self.gtk_app = gtk_app
        self.store = AlarmStore()
        self.scheduler = AlarmScheduler(self.store, self.on_alarm_fired)
        self.notifier = NotificationManager()
        self.sound = SoundPlayer()
        self.main_window: Optional[MainWindow] = None
        self.popups: Dict[int, PopupWindow] = {}
        self.tray = TrayController(
            on_open=self.show_main_window,
            on_toggle_enabled=self.set_global_enabled,
            on_quit=self.quit,
            get_enabled=lambda: self.scheduler.enabled,
            get_next_alarm_text=self._next_alarm_text,
        )

    def start(self) -> None:
        self.scheduler.start()
        self.tray.start()
        for sig in (signal.SIGTERM, signal.SIGINT):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, self._on_term_signal)

    def _on_term_signal(self) -> bool:
        self.quit()
        return GLib.SOURCE_REMOVE

    def _next_alarm_text(self) -> str:
        result = self.scheduler.next_alarm()
        if result is None:
            return "No upcoming alarm"
        alarm, when = result
        now = dt.datetime.now()
        if when.date() == now.date():
            day_label = "Today"
        elif when.date() == (now + dt.timedelta(days=1)).date():
            day_label = "Tomorrow"
        else:
            day_label = when.strftime("%a")
        return f"{alarm.name} · {day_label} {when.strftime('%H:%M')}"

    def show_main_window(self) -> None:
        if self.main_window is None:
            self.main_window = MainWindow(self)
        else:
            self.main_window.refresh_list()
        self.main_window.present()

    def set_global_enabled(self, enabled: bool) -> None:
        self.scheduler.set_enabled(enabled)
        logger.info("Alarms globally %s", "enabled" if enabled else "disabled")

    def on_alarm_fired(self, alarm: Alarm) -> None:
        logger.info("Alarm fired: %s (%s)", alarm.name, alarm.time)
        self.sound.play(alarm.sound, loop=True)
        self.notifier.show_alarm(
            alarm.name,
            alarm.time,
            on_snooze=lambda a=alarm: self.snooze_alarm(a),
            on_dismiss=lambda a=alarm: self.dismiss_alarm(a),
        )
        if alarm.id not in self.popups:
            popup = PopupWindow(self, alarm)
            self.popups[alarm.id] = popup
            popup.present()
        if self.tray is not None:
            self.tray.push_state()

    def snooze_alarm(self, alarm: Alarm) -> None:
        self._stop_alarm_feedback(alarm)
        self.scheduler.snooze(alarm.id)
        logger.info("Snoozed: %s", alarm.name)

    def dismiss_alarm(self, alarm: Alarm) -> None:
        self._stop_alarm_feedback(alarm)
        self.scheduler.cancel_snooze(alarm.id)
        if not alarm.repeat:
            alarm.enabled = False
            self.store.update(alarm)
            if self.main_window is not None:
                self.main_window.refresh_list()
        logger.info("Dismissed: %s", alarm.name)

    def _stop_alarm_feedback(self, alarm: Alarm) -> None:
        self.sound.stop()
        self.notifier.withdraw()
        popup = self.popups.pop(alarm.id, None)
        if popup is not None:
            popup.destroy()

    def quit(self) -> None:
        logger.info("Shutting down")
        self.scheduler.stop()
        self.sound.stop()
        self.tray.stop()
        try:
            subprocess.Popen(
                ["systemctl", "--user", "stop", SYSTEMD_UNIT],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            pass
        self.gtk_app.quit()


def main() -> int:
    gtk_app = Gtk.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
    alarm_app: Dict[str, AlarmApp] = {}

    def on_activate(app: Gtk.Application) -> None:
        if "app" in alarm_app:
            return
        aa = AlarmApp(app)
        alarm_app["app"] = aa
        app.hold()  # keep running with no window open — this is a background service
        aa.start()

    gtk_app.connect("activate", on_activate)
    return gtk_app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
