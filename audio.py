"""Alarm sound playback via GStreamer's playbin. No external process."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

Gst.init(None)

logger = logging.getLogger("HSalarm.audio")

SOUNDS_DIR = Path(__file__).resolve().parent / "sounds"
USER_SOUNDS_DIR = Path.home() / ".config" / "HSalarm" / "sounds"


def resolve_sound_path(sound: str) -> Optional[Path]:
    p = Path(sound).expanduser()
    if p.is_absolute():
        return p if p.exists() else None
    for base in (USER_SOUNDS_DIR, SOUNDS_DIR):
        candidate = (base / sound).resolve()
        if candidate.exists():
            return candidate
    return None


class SoundPlayer:
    """Loops a sound file until stop() is called."""

    def __init__(self):
        self._player = Gst.ElementFactory.make("playbin", "alarm-player")
        if self._player is None:
            raise RuntimeError(
                "GStreamer 'playbin' element unavailable; install "
                "gstreamer1-plugins-base"
            )
        bus = self._player.get_bus()
        bus.add_signal_watch()
        bus.connect("message::eos", self._on_eos)
        bus.connect("message::error", self._on_error)
        self._playing = False
        self._loop = True

    def play(self, sound: str, loop: bool = True) -> bool:
        path = resolve_sound_path(sound)
        if path is None:
            logger.warning("Sound file not found: %s", sound)
            return False
        self.stop()
        self._loop = loop
        self._player.set_property("uri", path.as_uri())
        self._player.set_state(Gst.State.PLAYING)
        self._playing = True
        return True

    def stop(self) -> None:
        if self._playing:
            self._player.set_state(Gst.State.NULL)
            self._playing = False

    def _on_eos(self, _bus, _message) -> None:
        if self._loop and self._playing:
            self._player.seek_simple(
                Gst.Format.TIME,
                Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
                0,
            )
        else:
            self.stop()

    def _on_error(self, _bus, message) -> None:
        err, debug = message.parse_error()
        logger.warning("GStreamer error: %s (%s)", err, debug)
        self.stop()
