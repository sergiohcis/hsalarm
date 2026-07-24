# HSalarm

Native GTK4 alarm clock daemon for AlmaLinux 9 + GNOME/Wayland. Runs as a
systemd `--user` service, driven entirely by the GLib main loop (no
threads anywhere in the codebase).

## Layout

- `alarmd.py` — entry point. `Gtk.Application` + `AlarmApp` glue class;
  also holds the `PopupWindow`, `MainWindow` (alarm list, opened via the
  tray's "Open"), and `AlarmEditDialog` GTK4 widgets.
- `scheduler.py` — `AlarmScheduler`, ticks via `GLib.timeout_add_seconds(1, ...)`.
  Fire logic: enabled? → today matches? → time reached? → already fired
  today? → fire. "Already fired today" is persisted to `alarms.json`
  (`Alarm.last_fired`) so a service restart mid-day can't double-fire.
- `notifications.py` — libnotify wrapper (`NotificationManager`).
- `audio.py` — GStreamer `playbin` looped playback (`SoundPlayer`), no
  external player process.
- `tray.py` — see "Tray icon architecture" below; this is the file most
  likely to need care when touched.
- `config.py` — `Alarm` dataclass + `AlarmStore` (atomic JSON read/write
  to `~/.config/HSalarm/alarms.json`; bundled `alarms.json` here is only
  the first-run seed template).
- `systemd/alarmd.service` — the unit; a copy lives at
  `~/.config/systemd/user/alarmd.service` on this machine (see below —
  it is NOT a symlink, edits to the repo copy don't take effect until
  re-copied + `daemon-reload`).

## Tray icon architecture — read before touching tray.py

`libappindicator`/`libayatana-appindicator`'s GObject-introspection
bindings are GTK **3**-only. GI only allows one version of a namespace
per process, so a GTK4 process cannot `gi.require_version("Gtk", "3.0")`
after GTK4 is loaded — it raises `ValueError`. There is no way to call
AppIndicator3 directly from this GTK4 process.

Workaround: `tray.py` plays two roles depending on how it's invoked:
- Imported by `alarmd.py` → `TrayController`, which spawns `tray.py`
  itself as a **child process** (`python3 tray.py --socket PATH`) and
  talks to it over a Unix socket (newline-delimited JSON), driven by
  `GLib.io_add_watch` on both ends — still no threads.
- Run directly → the child: loads GTK3 + `AyatanaAppIndicator3` (falls
  back to `AppIndicator3`), builds the Gtk3 menu, forwards clicks back
  to the parent over the socket.

If you ever consider "just importing AppIndicator3 from alarmd.py to
simplify this" — don't; it will crash on the `Gtk` namespace conflict
described above. The subprocess split is required, not incidental
complexity.

**Hard external dependency**: GNOME Shell does not implement
StatusNotifierItem/AppIndicator itself. The
`gnome-shell-extension-appindicator` package ("AppIndicator and
KStatusNotifierItem Support") must be installed **and enabled**, or no
tray icon appears regardless of whether the code is correct. Newly
installed GNOME Shell extensions are only picked up after a full
logout/login on Wayland (no X11-style `Alt+F2 r` shell restart
available).

**Icon**: do NOT point the indicator at a stock `-symbolic` icon name
(e.g. `alarm-symbolic`) looked up through the system icon theme. GNOME
Shell's symbolic-icon recolor pass for AppIndicator icons is unreliable
in practice — it rendered fully invisible except while hovered (hover's
highlight background gave an otherwise-transparent-looking fill enough
contrast to see). Fixed by bundling `resources/hsalarm-tray.svg` — an
opaque, pre-colored icon (`#2edddd`, no `currentColor`/theme lookup)
loaded via `indicator.set_icon_theme_path()` in `tray.py`'s `_run_child`,
with `ICON_NAME` set to `"hsalarm-tray"` (no `-symbolic` suffix, so the
shell doesn't attempt to recolor it). Keep it this way — reverting to a
theme-looked-up symbolic name reintroduces the hover-only bug.

## Service management

```
systemctl --user status alarmd.service
systemctl --user restart alarmd.service
journalctl --user -u alarmd.service -f
```

The unit tracks `graphical-session.target` (not `default.target`), so
it only runs inside an actual graphical login, and uses
`Restart=on-failure` (not `Restart=always`) — the tray's "Quit" action
calls `systemctl --user stop alarmd.service` itself, which an
`on-failure` policy respects as a clean stop instead of restart-looping
it back to life.

**When editing code**: this machine's installed unit points at
`/data/code/extra/HSalarm` directly (`ExecStart`/`WorkingDirectory`),
so editing files here and running `systemctl --user restart alarmd`
picks up changes immediately — no separate deploy/copy step, no reason
to look for a `~/HSalarm` checkout.

## Known untested surface

Business logic (scheduler firing/snooze/dedup, config round-trip, sound
playback, notification calls) has been exercised directly and works.
The actual tray icon click-through and popup window rendering have not
been visually verified in a live session — if the tray icon doesn't
appear after logout/login, check `journalctl --user -u alarmd.service`
for "Tray helper process exited" and confirm the shell extension is
enabled (`gnome-extensions list | grep appindicator`).
