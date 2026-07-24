"""Alarm configuration storage (~/.config/HSalarm/alarms.json)."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List, Optional

APP_NAME = "HSalarm"
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / APP_NAME


def config_path() -> Path:
    return config_dir() / "alarms.json"


def _bundled_default() -> Path:
    return Path(__file__).resolve().parent / "alarms.json"


@dataclass
class Alarm:
    id: int
    name: str
    time: str  # "HH:MM", 24h
    days: List[str] = field(default_factory=lambda: list(DAYS))
    enabled: bool = True
    sound: str = "alarm.wav"
    repeat: bool = True
    last_fired: Optional[str] = None  # ISO date "YYYY-MM-DD", guards double-firing

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Alarm":
        return cls(
            id=int(d["id"]),
            name=str(d.get("name", "Alarm")),
            time=str(d["time"]),
            days=[str(x) for x in d.get("days", DAYS)],
            enabled=bool(d.get("enabled", True)),
            sound=str(d.get("sound", "alarm.wav")),
            repeat=bool(d.get("repeat", True)),
            last_fired=d.get("last_fired"),
        )


class AlarmStore:
    """Loads/persists alarms.json. Writes are atomic (tmp file + rename)."""

    def __init__(self, path: Optional[Path] = None):
        self.path = path or config_path()
        self.alarms: List[Alarm] = []
        self.load()

    def load(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            default = _bundled_default()
            if default.exists():
                shutil.copyfile(default, self.path)
            else:
                self._write({"alarms": []})
        try:
            with self.path.open("r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            data = {"alarms": []}
        self.alarms = [Alarm.from_dict(a) for a in data.get("alarms", [])]

    def save(self) -> None:
        self._write({"alarms": [a.to_dict() for a in self.alarms]})

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=".alarms-", suffix=".json"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
                f.write("\n")
            os.replace(tmp_name, self.path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

    def next_id(self) -> int:
        return max((a.id for a in self.alarms), default=0) + 1

    def add(self, alarm: Alarm) -> None:
        self.alarms.append(alarm)
        self.save()

    def remove(self, alarm_id: int) -> None:
        self.alarms = [a for a in self.alarms if a.id != alarm_id]
        self.save()

    def get(self, alarm_id: int) -> Optional[Alarm]:
        return next((a for a in self.alarms if a.id == alarm_id), None)

    def update(self, alarm: Alarm) -> None:
        for i, a in enumerate(self.alarms):
            if a.id == alarm.id:
                self.alarms[i] = alarm
                break
        self.save()
