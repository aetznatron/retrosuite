"""Profile: gespeicherte Kombination aus Ziel und Optionen.

Ein Profil ist genau das, was man bei 150 Sätzen nicht jedes Mal neu einstellen
will: welches Ziel, welche Optionen, welcher Zielordner. Profile liegen neben den
Einstellungen als JSON und sind damit auch von Hand lesbar.
"""

from __future__ import annotations

import json
import os

from ..plat import config_dir

CONFIG_PATH = os.environ.get("RETROSUITE_CONFIG") or os.path.join(config_dir(), "settings.json")
PROFILES_PATH = os.environ.get("RETROSUITE_PROFILES") or os.path.join(
    os.path.dirname(CONFIG_PATH), "profiles.json"
)


def path() -> str:
    """Ablageort der Profildatei (neben settings.json)."""
    return PROFILES_PATH


def load() -> list[dict]:
    """Alle Profile; kaputte Dateien ergeben eine leere Liste statt eines Absturzes."""
    try:
        with open(path(), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    profiles = []
    for item in data:
        if not isinstance(item, dict) or not item.get("name") or not item.get("target_id"):
            continue
        options = item.get("options")
        profiles.append(
            {
                "name": str(item["name"]),
                "target_id": str(item["target_id"]),
                "options": dict(options) if isinstance(options, dict) else {},
                "platform": str(item.get("platform") or ""),
            }
        )
    return profiles


def save(profiles: list[dict]) -> None:
    """Profile schreiben (Ordner wird angelegt)."""
    target = path()
    folder = os.path.dirname(target)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(target, "w", encoding="utf-8") as handle:
        json.dump(profiles, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def upsert(profile: dict) -> list[dict]:
    """Profil gleichen Namens ersetzen, sonst anhängen."""
    profiles = load()
    for index, item in enumerate(profiles):
        if item["name"] == profile["name"]:
            profiles[index] = profile
            break
    else:
        profiles.append(profile)
    save(profiles)
    return profiles


def remove(name: str) -> list[dict]:
    remaining = [item for item in load() if item["name"] != name]
    save(remaining)
    return remaining


def for_platform(profiles: list[dict], platform: str | None) -> list[dict]:
    """Profile, die zu einer Plattform passen (leere Plattform = überall)."""
    return [item for item in profiles if not item.get("platform") or item.get("platform") == platform]


def apply_to(profile: dict, card) -> None:
    """Profil auf eine Zielkarte anwenden (Ziel wählen und Optionen setzen)."""
    card.set_checked(True)
    for key, value in (profile.get("options") or {}).items():
        try:
            card.set_option(key, value)
        except (KeyError, ValueError):
            continue