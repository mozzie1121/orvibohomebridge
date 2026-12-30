"""Regression for issue #25: deviceType=500 must keep onoff.status across cloud poll."""

from __future__ import annotations

import importlib
import importlib.util
from pathlib import Path
import sys
import types
import unittest

COMPONENT = Path(__file__).parents[1] / "custom_components" / "orvibohomebridge"


def _load_protocol():
    path = COMPONENT / "protocol.py"
    spec = importlib.util.spec_from_file_location("orvibohomebridge_protocol_issue25", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _load_https_client_module():
    package_name = "orvibohomebridge_cloud_test"
    if package_name not in sys.modules:
        package = types.ModuleType(package_name)
        package.__path__ = [str(COMPONENT)]
        sys.modules[package_name] = package
    if "aiohttp" not in sys.modules:
        aiohttp = types.ModuleType("aiohttp")
        aiohttp.ClientSession = object
        aiohttp.ClientTimeout = object
        aiohttp.TCPConnector = object
        sys.modules["aiohttp"] = aiohttp
    importlib.import_module(f"{package_name}.cloud")
    return importlib.import_module(f"{package_name}.https_client")


def _device(protocol, **overrides):
    data = {
        "uid": "chan-1",
        "name": "Mix channel",
        "model": "mix",
        "device_type": "500",
        "sub_device_type": "0",
        "room": "客厅",
        "parent_uid": "",
        "online": True,
        "value1": 0,
        "properties": {"onoff": {"status": "on"}},
    }
    data.update(overrides)
    return protocol.OrviboDevice(**data)


class Issue25OnOffStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.protocol = _load_protocol()

    def test_infer_initial_state_prefers_onoff_properties_for_type_500(self) -> None:
        device = _device(self.protocol)
        self.assertTrue(self.protocol._infer_initial_state(device))
        self.assertTrue(self.protocol.device_to_dict(device)["state"])

    def test_infer_initial_state_type_500_without_onoff_stays_false(self) -> None:
        device = _device(self.protocol, value1=1, properties={})
        self.assertFalse(self.protocol._infer_initial_state(device))

    def test_state_from_onoff_properties_helper(self) -> None:
        self.assertTrue(
            self.protocol._state_from_onoff_properties({"onoff": {"status": "on"}})
        )
        self.assertFalse(
            self.protocol._state_from_onoff_properties({"onoff": {"status": "off"}})
        )
        self.assertIsNone(self.protocol._state_from_onoff_properties({}))


class Issue25ParseStatusListTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.https = _load_https_client_module()

    def test_parse_device_status_list_updates_state_from_merged_onoff(self) -> None:
        client = self.https.HttpsClient.__new__(self.https.HttpsClient)
        client._get_device_type = lambda item: "light"
        client._stamp_custom_platform = lambda device: device
        client._parse_online_status = lambda value: True

        payload = {
            "device": [
                {
                    "deviceId": "chan-1",
                    "deviceName": "Mix channel",
                    "deviceType": 500,
                    "subDeviceType": 0,
                    "classId": 0,
                    "uid": "u1",
                    "value1": 0,
                    "online": 1,
                    "properties": {},
                    "roomId": "",
                    "roomName": "客厅",
                }
            ],
            "deviceStatus": [
                {
                    "deviceId": "chan-1",
                    "properties": {"onoff": {"status": "on"}},
                }
            ],
            "room": [],
        }
        devices = client.parse_device_status_list(payload)
        match = next(d for d in devices if d["device_id"] == "chan-1")
        self.assertEqual(match["properties"]["onoff"]["status"], "on")
        self.assertTrue(
            match["state"],
            msg=f"expected on state after merge, got device={match}",
        )


if __name__ == "__main__":
    unittest.main()
