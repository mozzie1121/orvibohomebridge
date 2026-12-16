"""Small request/response correlation registry for the SSL protocol."""

from __future__ import annotations

import asyncio
from typing import Any


class PendingRequests:
    """Track at most one in-flight response for each correlation key."""

    def __init__(self) -> None:
        self._futures: dict[str, asyncio.Future[dict[str, Any] | None]] = {}
        self._uids: dict[str, str] = {}

    def register(
        self,
        key: str,
        *,
        replace: bool = False,
        uid: str | None = None,
    ) -> asyncio.Future[dict[str, Any] | None]:
        current = self._futures.get(key)
        if current is not None and not current.done():
            if not replace:
                raise RuntimeError(f"request already pending: {key}")
            current.set_result(None)
        future = asyncio.get_running_loop().create_future()
        self._futures[key] = future
        uid_value = str(uid).strip() if uid is not None else ""
        if uid_value:
            self._uids[key] = uid_value
        else:
            self._uids.pop(key, None)
        return future

    def get(self, key: str) -> asyncio.Future[dict[str, Any] | None] | None:
        return self._futures.get(key)

    def resolve(self, key: str, result: dict[str, Any] | None) -> bool:
        future = self._futures.get(key)
        if future is None or future.done():
            return False
        future.set_result(result)
        self._uids.pop(key, None)
        return True

    def resolve_control_by_uid(
        self, uid: str, result: dict[str, Any] | None
    ) -> bool:
        """按下发时记录的 uid 解析唯一待匹配控制请求。"""
        if not isinstance(uid, str):
            return False
        uid = uid.strip()
        if uid in ("", "0"):
            return False
        matches = [
            key
            for key, future in self._futures.items()
            if key.startswith("control:")
            and not future.done()
            and self._uids.get(key) == uid
        ]
        if len(matches) != 1:
            return False
        return self.resolve(matches[0], result)

    async def wait(
        self,
        key: str,
        future: asyncio.Future[dict[str, Any] | None],
        timeout: float,
    ) -> dict[str, Any] | None:
        try:
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            return None
        finally:
            if self._futures.get(key) is future:
                self._futures.pop(key, None)
                self._uids.pop(key, None)

    def cancel_all(self) -> None:
        for future in self._futures.values():
            if not future.done():
                future.set_result(None)
        self._futures.clear()
        self._uids.clear()

    def cancel(self, key: str, future: asyncio.Future | None = None) -> None:
        """取消单个未完成请求并移除注册（发送失败时避免等待器悬挂/阻塞后续请求）。"""
        if future is None:
            future = self._futures.get(key)
        if future is not None and not future.done():
            future.set_result(None)
        if self._futures.get(key) is future:
            self._futures.pop(key, None)
            self._uids.pop(key, None)
