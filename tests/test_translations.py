"""Checks that the translations stay complete."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

TRANSLATIONS = Path(__file__).parent.parent / "custom_components" / "iptime_tracker" / "translations"


def _keys(tree: dict[str, Any], prefix: str = "") -> set[str]:
    keys: set[str] = set()
    for key, value in tree.items():
        keys.add(prefix + key)
        if isinstance(value, dict):
            keys |= _keys(value, f"{prefix}{key}.")
    return keys


def test_languages_have_the_same_keys() -> None:
    english = json.loads((TRANSLATIONS / "en.json").read_text(encoding="utf-8"))
    korean = json.loads((TRANSLATIONS / "ko.json").read_text(encoding="utf-8"))
    assert _keys(english) == _keys(korean)


def test_tracked_device_flow_is_translated() -> None:
    korean = json.loads((TRANSLATIONS / "ko.json").read_text(encoding="utf-8"))
    device = korean["config_subentries"]["device"]
    assert set(device["initiate_flow"]) == {"user", "reconfigure"}
    assert set(device["step"]) == {"user", "reconfigure"}
    for step in device["step"].values():
        assert set(step["data"]) == {"name", "macs", "manual_macs"}
    assert set(device["error"]) == {"invalid_mac", "no_devices", "mac_in_use"}
