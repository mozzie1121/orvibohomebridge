"""Availability regression: the state-based relaxation applies to deviceType 29 only."""

from __future__ import annotations

import importlib
from pathlib import Path
import sys
import types
import unittest

COMPONENT_PATH = Path(__file__).parents[1] / "custom_components" / "orvibohomebridge"
S30_DEVICE_TYPE = 29
COCO_DEVICE_TYPE = 43


def _module(name: str, **attributes):
    module = types.ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module


def _load_switch():
    package_name = "orvibohomebridge_switch_avail_test"
    package = types.ModuleType(package_name)
    package.__path__ = [str(COMPONENT_PATH)]
    sys.modules[package_name] = package

    _module("homeassistant")
    _module("homeassistant.components")

    class _SwitchEntity:
        def __init__(self, *args, **kwargs):
            pass

    class _CoordinatorEntity:
        def __init__(self, *args, **kwargs):
            if args:
                self.coordinator = args[0]

    _module("homeassistant.components.switch", SwitchEntity=_SwitchEntity)
    _module("homeassistant.config_entries", ConfigEntry=object)
    _module("homeassistant.core", HomeAssistant=object)
    _module("homeassistant.helpers")
    _module("homeassistant.helpers.entity_platform", AddEntitiesCallback=object)
    _module(
        "homeassistant.helpers.update_coordinator",
        CoordinatorEntity=_CoordinatorEntity,
    )
    _module(
        f"{package_name}.const",
        DOMAIN="orvibohomebridge",
        MANUFACTURER="ORVIBO",
        DEVICE_TYPE_SWITCH="switch",
        DEVICE_TYPE_CLOTHES_HORSE="clothes_horse",
    )

    class Coordinator:
        def __init__(self, states):
            self.states = states

        def get_device_state(self, device_id):
            return self.states.get(device_id)

    _module(f"{package_name}.coordinator", OrviboMeshCoordinator=Coordinator)
    _module(f"{package_name}.custom_devices", profile_for_device=lambda _d: None)
    _module(f"{package_name}.selection", selected_device_ids=lambda _o, _d: set())
    return importlib.import_module(f"{package_name}.switch")


class SwitchAvailabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.module = _load_switch()

    def make_switch(self, device_type_raw: int, state):
        coordinator = type(
            "Coord", (), {"get_device_state": lambda self, _did: state}
        )()
        device = {
            "device_id": "dev-1",
            "device_name": "Switch",
            "device_type_raw": device_type_raw,
        }
        return self.module.OrviboSwitch(coordinator, device)

    def test_no_state_is_unavailable(self) -> None:
        self.assertFalse(self.make_switch(S30_DEVICE_TYPE, None).available)

    def test_s30_available_even_if_online_false(self) -> None:
        self.assertTrue(self.make_switch(S30_DEVICE_TYPE, {"online": False}).available)
        self.assertTrue(self.make_switch(S30_DEVICE_TYPE, {}).available)

    def test_other_switches_still_follow_online(self) -> None:
        self.assertFalse(self.make_switch(COCO_DEVICE_TYPE, {"online": False}).available)
        self.assertTrue(self.make_switch(COCO_DEVICE_TYPE, {"online": True}).available)


if __name__ == "__main__":
    unittest.main()
