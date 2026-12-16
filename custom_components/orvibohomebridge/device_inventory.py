"""Device discovery and cloud inventory reconciliation."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, MutableMapping

from .device_types import DeviceCategory, classify_device, is_hidden_category
from .custom_devices import state_defaults_for as custom_state_defaults
from .lock_status import normalize_battery_properties
from .parsers import get_state_parser
from .state_store import StateSource, StateStore
from .const import CLOUD_RECORD_STALE_SECONDS


_LOGGER = logging.getLogger(__name__)

_BATTERY_FIELDS = (
    "dry_battery_level",
    "dry_battery_setup",
    "lithium_battery_level",
    "lithium_battery_setup",
)


class DeviceInventory:
    """Own device discovery, initial state construction, and cloud merges."""

    MISSING_DEVICE_TOLERANCE = 3

    def __init__(
        self,
        client: Any,
        devices: MutableMapping[str, dict[str, Any]],
        states: MutableMapping[str, dict[str, Any]],
        state_store: StateStore,
        on_removed: Callable[[str], None],
    ) -> None:
        self.client = client
        self.devices = devices
        self.states = states
        self.state_store = state_store
        self._on_removed = on_removed
        self._missing_counts: dict[str, int] = {}

    async def discover(self) -> tuple[Any, list[dict[str, Any]]]:
        """Discover devices via readtable, description, then homepage data."""
        status_data = await self.client.fetch_device_status()
        if not status_data:
            return None, []

        devices = self.client.parse_device_status_list(status_data)
        if not devices:
            _LOGGER.warning(
                "readtable 未解析到设备，回退到 getDeviceDesc 构建设备列表..."
            )
            description = await self.client.fetch_device_desc(last_update_time=0)
            if description:
                described = description.get(
                    "deviceDescList", description.get("devices", [])
                )
                if isinstance(described, list) and described:
                    devices = self.client.parse_device_status_list(
                        {"device": described, "deviceStatus": {}}
                    )
                    _LOGGER.info("getDeviceDesc 回退解析到 %s 个设备", len(devices))

        if not devices:
            _LOGGER.warning(
                "getDeviceDesc 未构建到设备，回退到 queryHomepageData..."
            )
            homepage = await self.client.fetch_homepage_data()
            if isinstance(homepage, dict):
                homepage_devices = homepage.get(
                    "deviceList", homepage.get("device", [])
                ) or []
                if isinstance(homepage_devices, list) and homepage_devices:
                    devices = self.client.parse_device_status_list(
                        {"device": homepage_devices, "deviceStatus": {}}
                    )
                    _LOGGER.info(
                        "queryHomepageData 回退解析到 %s 个设备", len(devices)
                    )

        return status_data, devices

    def initialize(self, discovered: list[dict[str, Any]]) -> None:
        """Populate visible devices and their category-specific initial state."""
        for device in discovered:
            device_id = device["device_id"]
            category = classify_device(device)
            _LOGGER.info(
                "设备分类: deviceId=%s, name=%s, deviceType=%s, category=%s",
                device_id,
                device.get("device_name", ""),
                device.get("device_type_raw", ""),
                category.name,
            )
            if is_hidden_category(category):
                _LOGGER.debug(
                    "[过滤] 跳过隐藏类别设备: %s category=%s",
                    device_id,
                    category.name,
                )
                continue

            self.devices[device_id] = device
            seed_values = self._cloud_values_allowed(device, category)
            state = self._initial_state(device, seed_values=seed_values)
            # 自定义设备 profile 可在 state_defaults 里补初始字段（如 online）
            state.update(custom_state_defaults(device))
            parser = get_state_parser(category)
            # 值解析仅当允许播种云端值时执行：陈旧记录的值不可信，
            # 否则刚被门控为 False 的 state 会被陈旧 value1 重新解析成 True
            # （nan_nan 场景：云端记录 8/24 说"开"，实际设备已关）。
            if parser is not None and seed_values:
                parser(
                    state,
                    {
                        "statusType": device.get("device_type_raw"),
                        "deviceType": (
                            29 if device.get("device_type_raw") == 29 else None
                        ),
                        "properties": device.get("properties", {}),
                        "value1": device.get("value1"),
                        "value2": device.get("value2"),
                        "value3": device.get("value3"),
                        "value4": device.get("value4"),
                    },
                ).apply_to(state)
            if category == DeviceCategory.DOOR_LOCK:
                state.update(self._battery_state(device))
            elif category == DeviceCategory.CLOTHES_HORSE:
                state.update(
                    {
                        "motor_state": "stop",
                        "lighting_state": False,
                        "heat_drying_state": False,
                        "wind_drying_state": False,
                        "sterilizing_state": False,
                        "main_switch_state": False,
                    }
                )
            elif category == DeviceCategory.VENTILATION_SYSTEM:
                state.update(
                    {
                        "fan_speed": device.get("fan_speed", "停"),
                        "temperature": device.get("temperature"),
                    }
                )
            self.states[device_id] = state

    def _cloud_record_fresh(self, device: dict) -> bool:
        """云端 deviceStatus 记录是否新鲜（updateTimeSec 在可信窗口内）。

        陈旧记录说明设备近期没有通过云端上报（LAN 通道推送的设备常见），
        其值字段不可信，不应覆盖运行时状态（否则会把"实际已关"显示成"开"）。
        """
        online_time = device.get("online_time")
        if not isinstance(online_time, (int, float)):
            return False
        return (time.time() - online_time) <= CLOUD_RECORD_STALE_SECONDS

    def _cloud_values_allowed(self, device: dict, category) -> bool:
        """云端值字段是否允许合并/播种。

        云端记录新鲜 → 允许；cloud_only 设备（晾衣机等，云端记录是唯一值来源）
        → 即使陈旧也允许；其余（LAN 通道设备，如灯光/窗帘）陈旧记录不可信。
        """
        if category == DeviceCategory.CLOTHES_HORSE:
            return True
        return self._cloud_record_fresh(device)

    def merge_cloud(self, discovered: list[dict[str, Any]]) -> None:
        """Merge a periodic cloud snapshot without overwriting fresh SSL fields."""
        seen: set[str] = set()
        for device in discovered:
            device_id = device["device_id"]
            category = classify_device(device)
            if is_hidden_category(category):
                self._remove(device_id)
                continue

            seen.add(device_id)
            self._missing_counts.pop(device_id, None)
            self.devices[device_id] = device
            seed_values = self._cloud_values_allowed(device, category)
            if device_id not in self.states:
                self.states[device_id] = self._periodic_initial_state(
                    device, seed_values=seed_values
                )

            # 云端快照合并：
            # - 不再把云端 online 直接写进运行时 "online"（readtable 的 online 可能陈旧，
            #   会把"实际在线但长时间无推送"的设备误判为离线）。改为独立字段
            #   cloud_online / cloud_online_time，由 coordinator 按记录新鲜度决定可用性。
            # - online 缺失保持 None，不强制写 False（未知 ≠ 离线）。
            # - 值字段（state/position/brightness/color_temp 等）仅允许播种云端值时合并：
            #   陈旧记录且非 cloud_only（设备走 LAN 推送、云端长期未更新）不覆盖运行时
            #   真实状态，避免"实际已关"的设备被陈旧的云端快照重新显示为"开"。
            cloud_state = {
                field: device[field]
                for field in (
                    "state",
                    "position",
                    "brightness",
                    "color_temp",
                    "temperature",
                    "humidity",
                )
                if field in device and device[field] is not None
            }
            if not seed_values:
                cloud_state.clear()
            cloud_online = device.get("online")
            cloud_online_time = device.get("online_time")
            if cloud_online is not None:
                cloud_state["cloud_online"] = bool(cloud_online)
            if cloud_online_time is not None:
                cloud_state["cloud_online_time"] = cloud_online_time
            status = device.get("status", {})
            if isinstance(status, dict):
                cloud_state.update(status)
            if seed_values and device.get("device_type_raw") in (22, 23):
                parser = get_state_parser(category)
                if parser is not None:
                    parser(
                        self.states[device_id],
                        {
                            "statusType": device["device_type_raw"],
                            "properties": device.get("properties", {}),
                            "value1": device.get("value1"),
                            "value2": device.get("value2"),
                            "value4": device.get("value4"),
                        },
                    ).apply_to(cloud_state)
            if cloud_state:
                self.state_store.merge(
                    device_id, cloud_state, StateSource.CLOUD
                )
            if category == DeviceCategory.DOOR_LOCK:
                self.state_store.merge(
                    device_id,
                    self._battery_state(device),
                    StateSource.CLOUD,
                )
                # 门锁为 cloud_only：周期云端快照需覆盖门磁/锁状态字段，
                # 仅靠 SSL 推送维护会在推送丢失/重启后残留旧值。
                # StateStore guard 保证 30s 内新的 SSL 值不被覆盖。
                # 仅当云端记录新鲜时才用快照值（陈旧记录的值不可信，
                # 避免把"实际已解锁"的门锁重新显示成"上锁"）。
                if not seed_values:
                    continue
                lock_state: dict[str, Any] = {}
                parser = get_state_parser(category)
                if parser is not None:
                    parser(
                        lock_state,
                        {
                            "properties": device.get("properties", {}),
                            "value1": device.get("value1"),
                            "value2": device.get("value2"),
                            "value3": device.get("value3"),
                            "value4": device.get("value4"),
                        },
                    ).apply_to(lock_state)
                if lock_state:
                    self.state_store.merge(
                        device_id, lock_state, StateSource.CLOUD
                    )

        self._remove_missing_devices(seen)

    def _remove_missing_devices(self, seen: set[str]) -> None:
        """Drop devices that disappeared from several consecutive cloud snapshots."""

        for device_id in tuple(self.devices):
            if device_id in seen:
                continue
            misses = self._missing_counts.get(device_id, 0) + 1
            if misses < self.MISSING_DEVICE_TOLERANCE:
                self._missing_counts[device_id] = misses
                continue
            _LOGGER.info("设备已连续 %s 次从云端清单缺失，移除: %s", misses, device_id)
            self._remove(device_id)

    def _remove(self, device_id: str) -> None:
        self.devices.pop(device_id, None)
        self.states.pop(device_id, None)
        self.state_store.remove(device_id)
        self._missing_counts.pop(device_id, None)
        self._on_removed(device_id)

    def _initial_state(
        self, device: dict[str, Any], *, seed_values: bool = True
    ) -> dict[str, Any]:
        online = device.get("online", False)
        if isinstance(online, str):
            online = online.strip().lower() in ("online", "1", "true", "yes")
        state = {
            "state": device.get("state", False),
            "online": bool(online),
            "position": device.get("position", 0),
            "brightness": device.get("brightness"),
            "color_temp": device.get("color_temp"),
            "uid": device.get("uid", ""),
            "status_id": device.get("status_id", ""),
            "app_device_id": device.get("app_device_id", ""),
            "gateway_id": device.get("gateway_id", ""),
            "ext_addr": device.get("ext_addr"),
            "properties": dict(device.get("properties") or {}),
            "raw_value1": device.get("value1"),
            "raw_value2": device.get("value2"),
            "raw_value3": device.get("value3"),
            "raw_value4": device.get("value4"),
        }
        if not seed_values:
            # 云端记录陈旧且设备非 cloud_only：不播种云端值字段
            # （state/position/brightness...），开关状态默认关，等真实推送/控制
            # 纠正；避免陈旧快照把"实际已关"的设备显示成"开"（nan_nan 场景）。
            # cloud_only 设备（晾衣机/门锁）豁免：云端记录是其唯一值来源。
            state["state"] = False
            state["position"] = None
            state["brightness"] = None
            state["color_temp"] = None
            state["properties"] = {}
        return state

    def _periodic_initial_state(
        self, device: dict[str, Any], *, seed_values: bool = True
    ) -> dict[str, Any]:
        state = {
            "state": device.get("state", False),
            "online": device.get("online", False),
            "position": device.get("position", 0),
            "brightness": device.get("brightness"),
            "color_temp": device.get("color_temp"),
            "properties": dict(device.get("properties") or {}),
        }
        if not seed_values:
            state["state"] = False
            state["position"] = None
            state["brightness"] = None
            state["color_temp"] = None
            state["properties"] = {}
        return state

    @staticmethod
    def _battery_state(device: dict[str, Any]) -> dict[str, Any]:
        normalized = normalize_battery_properties(device.get("properties") or {})
        return {
            field: normalized[field]
            for field in _BATTERY_FIELDS
            if field in normalized
        }
