"""Tests for SSL request/response correlation."""

from __future__ import annotations

import importlib
from pathlib import Path
import sys
import types
import unittest

COMPONENT_PATH = Path(__file__).parents[1] / "custom_components" / "orvibohomebridge"


def _load_module():
    package_name = "orvibohomebridge_pending_test"
    package = types.ModuleType(package_name)
    package.__path__ = [str(COMPONENT_PATH)]
    sys.modules[package_name] = package
    return importlib.import_module(f"{package_name}.pending_requests")


class PendingRequestsTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.module = _load_module()

    async def test_resolve_response_registered_before_send(self) -> None:
        pending = self.module.PendingRequests()
        future = pending.register("request")

        self.assertTrue(pending.resolve("request", {"code": 0}))
        self.assertEqual(
            await pending.wait("request", future, timeout=0.1),
            {"code": 0},
        )

    async def test_duplicate_and_timeout(self) -> None:
        pending = self.module.PendingRequests()
        future = pending.register("request")
        with self.assertRaises(RuntimeError):
            pending.register("request")
        self.assertIsNone(await pending.wait("request", future, timeout=0.001))
        self.assertFalse(pending.resolve("request", {"late": True}))

    async def test_cancel_all_unblocks_waiter(self) -> None:
        pending = self.module.PendingRequests()
        future = pending.register("request")
        pending.cancel_all()
        self.assertIsNone(await future)

    async def test_cancel_unblocks_single_waiter_and_frees_key(self) -> None:
        pending = self.module.PendingRequests()
        future = pending.register("temp_authorization")
        pending.cancel("temp_authorization", future)
        self.assertIsNone(await future)
        # 发送失败清理后，后续请求可以重新注册（不再 "already pending"）
        future2 = pending.register("temp_authorization")
        self.assertIsNotNone(future2)

    async def test_cancel_without_future_uses_registry(self) -> None:
        pending = self.module.PendingRequests()
        pending.register("cos_auth")
        pending.cancel("cos_auth")
        self.assertIsNone(pending.get("cos_auth"))

    async def test_replace_unblocks_previous_control_waiter(self) -> None:
        pending = self.module.PendingRequests()
        first = pending.register("control:device-1")
        second = pending.register("control:device-1", replace=True)

        self.assertIsNone(await first)
        self.assertIs(pending.get("control:device-1"), second)
        self.assertTrue(
            pending.resolve("control:device-1", {"deviceId": "device-1"})
        )
        self.assertEqual(
            await pending.wait("control:device-1", second, timeout=0.1),
            {"deviceId": "device-1"},
        )

    async def test_resolve_control_by_uid_unique_and_ambiguous(self) -> None:
        pending = self.module.PendingRequests()
        first = pending.register("control:a", uid="uid-a")
        second = pending.register("control:b", uid="uid-b")
        self.assertTrue(pending.resolve_control_by_uid("uid-b", {"id": "b"}))
        self.assertFalse(first.done())
        self.assertTrue(second.done())
        third = pending.register("control:c", uid="same")
        fourth = pending.register("control:d", uid="same")
        self.assertFalse(pending.resolve_control_by_uid("same", {}))
        self.assertFalse(third.done() or fourth.done())

    async def test_uid_metadata_cleaned_up(self) -> None:
        pending = self.module.PendingRequests()
        first = pending.register("control:r", uid="old")
        second = pending.register("control:r", replace=True, uid="new")
        self.assertIsNone(await first)
        self.assertFalse(pending.resolve_control_by_uid("old", {}))
        pending.cancel("control:r", second)
        self.assertFalse(pending.resolve_control_by_uid("new", {}))
        future = pending.register("control:t", uid="timeout")
        self.assertIsNone(await pending.wait("control:t", future, timeout=0.001))
        self.assertFalse(pending.resolve_control_by_uid("timeout", {}))
        pending.register("control:c", uid="cancel")
        pending.cancel("control:c")
        self.assertFalse(pending.resolve_control_by_uid("cancel", {}))
        pending.register("control:all", uid="all")
        pending.cancel_all()
        self.assertFalse(pending.resolve_control_by_uid("all", {}))


if __name__ == "__main__":
    unittest.main()
