"""Request completion log for both console and windowed service entry points."""
from datetime import datetime
import json
from threading import Lock
from time import perf_counter

from core.public_messages import public_error_details
from core.runtime_paths import runtime_dir

_lock = Lock()


class RequestLog:
    def __init__(self, app):
        self.app = app
        self.path = runtime_dir() / "maii_ui.log"

    def _write(self, **record):
        record["time"] = datetime.now().astimezone().isoformat(timespec="milliseconds")
        line = json.dumps(public_error_details(record), ensure_ascii=False)
        try:
            with _lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as stream:
                    stream.write(line + "\n")
        except OSError:
            pass  # A full or read-only disk must not interrupt an editor operation.

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            async def service_state(message):
                if message["type"] in {"lifespan.startup.complete", "lifespan.shutdown.complete"}:
                    self._write(event=message["type"])
                await send(message)
            return await self.app(scope, receive, service_state)
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = perf_counter()
        status = 500

        async def observe(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, observe)
        finally:
            endpoint = getattr(scope.get("route"), "path", None)
            if not endpoint:
                # Auth may reject a request before the router matches it.
                endpoint = next((route.path for route in scope["app"].routes
                                 if route.path == scope.get("path")), "/…")
            record = dict(method=scope["method"], endpoint=endpoint, status=status,
                          elapsed_ms=round((perf_counter() - started) * 1000, 1))
            if status >= 400:
                record["error"] = scope.get("state", {}).get("request_error") or {
                    401: "身份校验失败。", 403: "操作未获授权。", 404: "未找到请求的资源。",
                    422: "请核对请求参数。", 503: "服务暂不可用。"}.get(status, "请求未完成。")
            self._write(**record)
