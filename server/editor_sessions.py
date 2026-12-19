"""Isolate editor choices between MCP connections and authenticated REST clients."""
from secrets import token_urlsafe
from threading import Lock

from fastapi import HTTPException, Request, Response


class EditorClient:
    def __init__(self, selection=None):
        self._selection = selection
        self._lock = Lock()

    def select(self, selection):
        with self._lock:
            self._selection = selection

    def editor_request(self, executor):
        with self._lock:
            initial = self._selection

        def follow_save(new_row):
            # A late Save As must never undo a concurrent explicit selection.
            with self._lock:
                if self._selection is initial:
                    self._selection = new_row

        return executor.editor_request(selection=initial, on_saved_selection=follow_save)


class RestTargets:
    """The client keeps an opaque reference. Never use the API key as a client ID."""

    def __init__(self):
        self._targets = {}
        self._lock = Lock()

    @staticmethod
    def _cookie(request: Request):
        return f"maii_editor_{request.url.port or 80}"

    def select(self, request: Request, response: Response, selection):
        cookie = self._cookie(request)
        token = "editor_" + token_urlsafe(24) if selection else None
        previous = request.headers.get("X-Maii-Editor-Target", request.cookies.get(cookie))
        with self._lock:
            self._targets.pop(previous, None)
            if token:
                if len(self._targets) >= 256:
                    del self._targets[next(iter(self._targets))]
                self._targets[token] = EditorClient(selection)
        if token:
            response.set_cookie(cookie, token, path="/api", httponly=True, samesite="strict")
        else:
            response.delete_cookie(cookie, path="/api")
        return token

    def lookup(self, request: Request, hwnd, token):
        if hwnd is not None and token is not None:
            raise HTTPException(422, "请只指定一个编辑器目标。")
        if hwnd is not None or request.url.path == "/api/editor/select":
            return None
        if token is None:
            token = request.cookies.get(self._cookie(request))
        if token is None:
            return None
        with self._lock:
            target = self._targets.get(token)
        if target is None:
            raise HTTPException(409, "编辑器选择已失效，请重新选择工程。")
        return target
