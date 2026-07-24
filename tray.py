#!/usr/bin/env python3
"""Tray icon (StatusNotifierItem / AppIndicator).

Why this file has two personalities
------------------------------------
libappindicator3 / libayatana-appindicator3's GObject-introspection
bindings are built against GTK **3** (their `Indicator.set_menu()` wants
a `Gtk3.Menu`). GObject Introspection only allows one version of a given
namespace ("Gtk") to be loaded per process, so a GTK4 process can never
`gi.require_version("Gtk", "3.0")` after GTK4 is already loaded — it
raises `ValueError: Namespace Gtk is already loaded with version 4.0`.

So the tray icon has to live in its own process. This module plays two
roles:

* Imported by alarmd.py (the GTK4 daemon) -> `TrayController`. It spawns
  *this same file* as a child process and talks to it over a Unix
  socket with a tiny newline-delimited JSON protocol. No threads: both
  sides are driven by their own GLib main loop via `GLib.io_add_watch`.
* Run directly (`python3 tray.py --socket PATH`) -> the GTK3 +
  AppIndicator child process that actually owns the tray icon.

Requires `gnome-shell-extension-appindicator` (the "AppIndicator and
KStatusNotifierItem Support" extension) to be installed *and enabled* —
GNOME Shell does not implement the StatusNotifierItem/AppIndicator
protocol itself. Without it, this silently has no visible tray icon.
"""
from __future__ import annotations

import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger("HSalarm.tray")

# Deliberately NOT a "-symbolic" icon name / stock theme lookup. The
# gnome-shell-extension-appindicator recolor pass for symbolic icons is
# unreliable in practice (icon renders fully transparent except while
# hovered, when the panel's highlight background gives it contrast against
# an otherwise-invisible fill). Shipping our own opaque, pre-colored icon
# and pointing set_icon_theme_path() at it sidesteps that pass entirely.
ICON_NAME = "hsalarm-tray"
ICON_THEME_DIR = Path(__file__).resolve().parent / "resources"


def _runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    d = Path(base) / "HSalarm"
    d.mkdir(parents=True, exist_ok=True)
    return d


class LineSocket:
    """Newline-delimited JSON over a Unix socket, wired into the GLib loop."""

    def __init__(self, sock: socket.socket, on_message: Callable[[dict], None],
                 on_closed: Callable[[], None]):
        from gi.repository import GLib

        self._glib = GLib
        self._sock = sock
        self._sock.setblocking(False)
        self._on_message = on_message
        self._on_closed = on_closed
        self._buf = b""
        self._watch_id = GLib.io_add_watch(
            self._sock.fileno(), GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR, self._on_ready
        )

    def send(self, payload: dict) -> None:
        try:
            self._sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        except OSError as exc:
            logger.debug("tray socket send failed: %s", exc)

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass

    def _on_ready(self, _fd, condition) -> bool:
        if condition & (self._glib.IO_HUP | self._glib.IO_ERR):
            self._on_closed()
            return False
        try:
            chunk = self._sock.recv(4096)
        except BlockingIOError:
            return True
        except OSError:
            self._on_closed()
            return False
        if not chunk:
            self._on_closed()
            return False
        self._buf += chunk
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            if not line.strip():
                continue
            try:
                msg = json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                logger.debug("bad tray message: %s", exc)
                continue
            self._on_message(msg)
        return True


class TrayController:
    """Runs in the main GTK4 process; owns the tray helper subprocess."""

    def __init__(
        self,
        on_open: Callable[[], None],
        on_toggle_enabled: Callable[[bool], None],
        on_quit: Callable[[], None],
        get_enabled: Callable[[], bool],
        get_next_alarm_text: Callable[[], str],
    ):
        self._on_open = on_open
        self._on_toggle_enabled = on_toggle_enabled
        self._on_quit = on_quit
        self._get_enabled = get_enabled
        self._get_next_alarm_text = get_next_alarm_text

        self._proc: Optional[subprocess.Popen] = None
        self._listen_sock: Optional[socket.socket] = None
        self._link: Optional[LineSocket] = None
        self._sock_path = _runtime_dir() / f"tray-{os.getpid()}.sock"
        self._push_timer_id: Optional[int] = None
        self._warned_unavailable = False

    def start(self) -> None:
        from gi.repository import GLib

        if self._sock_path.exists():
            self._sock_path.unlink()

        self._listen_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._listen_sock.bind(str(self._sock_path))
        self._listen_sock.listen(1)
        self._listen_sock.setblocking(False)
        GLib.io_add_watch(self._listen_sock.fileno(), GLib.IO_IN, self._on_accept)

        script = str(Path(__file__).resolve())
        try:
            self._proc = subprocess.Popen(
                [sys.executable, script, "--socket", str(self._sock_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
            )
        except OSError as exc:
            logger.warning("Could not launch tray helper process: %s", exc)
            self._proc = None
            return

        GLib.io_add_watch(self._listen_sock.fileno(), GLib.IO_HUP, lambda *_: False)
        self._push_timer_id = GLib.timeout_add_seconds(20, self._periodic_push)

    def _on_accept(self, _fd, _condition) -> bool:
        assert self._listen_sock is not None
        try:
            conn, _addr = self._listen_sock.accept()
        except OSError:
            return True
        self._link = LineSocket(conn, self._on_message, self._on_child_closed)
        self.push_state()
        return True

    def _on_child_closed(self) -> None:
        if self._link is not None:
            self._link.close()
            self._link = None
        if not self._warned_unavailable:
            logger.warning(
                "Tray helper process exited (AppIndicator/StatusNotifierItem "
                "support missing, or the GNOME 'AppIndicator and "
                "KStatusNotifierItem Support' shell extension isn't enabled). "
                "Continuing without a tray icon."
            )
            self._warned_unavailable = True

    def _on_message(self, msg: dict) -> None:
        cmd = msg.get("cmd")
        if cmd == "open":
            self._on_open()
        elif cmd == "toggle_enabled":
            self._on_toggle_enabled(bool(msg.get("value")))
            self.push_state()
        elif cmd == "quit":
            self._on_quit()
        elif cmd == "get_state":
            self.push_state()

    def push_state(self) -> None:
        if self._link is not None:
            self._link.send(
                {
                    "enabled": self._get_enabled(),
                    "next_alarm": self._get_next_alarm_text(),
                }
            )

    def _periodic_push(self) -> bool:
        self.push_state()
        return True

    def stop(self) -> None:
        from gi.repository import GLib

        if self._push_timer_id is not None:
            GLib.source_remove(self._push_timer_id)
            self._push_timer_id = None
        if self._link is not None:
            self._link.close()
            self._link = None
        if self._listen_sock is not None:
            try:
                self._listen_sock.close()
            except OSError:
                pass
        if self._sock_path.exists():
            try:
                self._sock_path.unlink()
            except OSError:
                pass
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()


# --------------------------------------------------------------------------
# Child process: GTK3 + AppIndicator3/AyatanaAppIndicator3.
# --------------------------------------------------------------------------

def _load_indicator_module():
    import gi

    for ns in ("AyatanaAppIndicator3", "AppIndicator3"):
        try:
            gi.require_version(ns, "0.1")
            module = __import__("gi.repository", fromlist=[ns])
            return ns, getattr(module, ns)
        except (ValueError, ImportError):
            continue
    return None, None


def _run_child(socket_path: str) -> int:
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk

    ns_name, AppIndicator3 = _load_indicator_module()
    if AppIndicator3 is None:
        sys.stderr.write(
            "HSalarm tray: no AppIndicator3/AyatanaAppIndicator3 typelib "
            "found. Install libayatana-appindicator-gtk3 (or "
            "libappindicator-gtk3) and gnome-shell-extension-appindicator.\n"
        )
        return 1

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.connect(socket_path)
    except OSError as exc:
        sys.stderr.write(f"HSalarm tray: could not connect to {socket_path}: {exc}\n")
        return 1

    state = {"enabled": True, "next_alarm": "No upcoming alarm"}
    enable_item: Optional[Gtk.CheckMenuItem] = None
    next_item: Optional[Gtk.MenuItem] = None
    _suppress_toggle = {"value": False}

    def send(payload: dict) -> None:
        link.send(payload)

    def on_open(_item) -> None:
        send({"cmd": "open"})

    def on_toggle(item: Gtk.CheckMenuItem) -> None:
        if _suppress_toggle["value"]:
            return
        send({"cmd": "toggle_enabled", "value": item.get_active()})

    def on_quit(_item) -> None:
        send({"cmd": "quit"})

    menu = Gtk.Menu()

    open_item = Gtk.MenuItem(label="Open")
    open_item.connect("activate", on_open)
    menu.append(open_item)

    menu.append(Gtk.SeparatorMenuItem())

    enable_item = Gtk.CheckMenuItem(label="Enabled")
    enable_item.set_active(True)
    enable_item.connect("toggled", on_toggle)
    menu.append(enable_item)

    menu.append(Gtk.SeparatorMenuItem())

    next_item = Gtk.MenuItem(label=state["next_alarm"])
    next_item.set_sensitive(False)
    menu.append(next_item)

    menu.append(Gtk.SeparatorMenuItem())

    quit_item = Gtk.MenuItem(label="Quit")
    quit_item.connect("activate", on_quit)
    menu.append(quit_item)

    menu.show_all()

    indicator = AppIndicator3.Indicator.new(
        "hsalarm", ICON_NAME, AppIndicator3.IndicatorCategory.APPLICATION_STATUS
    )
    indicator.set_icon_theme_path(str(ICON_THEME_DIR))
    indicator.set_status(AppIndicator3.IndicatorStatus.ACTIVE)
    indicator.set_title("Alarm")
    indicator.set_menu(menu)

    def on_message(msg: dict) -> None:
        if "enabled" in msg:
            _suppress_toggle["value"] = True
            enable_item.set_active(bool(msg["enabled"]))
            _suppress_toggle["value"] = False
        if "next_alarm" in msg:
            next_item.set_label(str(msg["next_alarm"]))

    def on_closed() -> None:
        Gtk.main_quit()

    link = LineSocket(sock, on_message, on_closed)

    Gtk.main()
    return 0


def main(argv) -> int:
    logging.basicConfig(level=logging.INFO)
    if len(argv) < 3 or argv[1] != "--socket":
        sys.stderr.write("usage: tray.py --socket PATH\n")
        return 2
    return _run_child(argv[2])


if __name__ == "__main__":
    sys.exit(main(sys.argv))
