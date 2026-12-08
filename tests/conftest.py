import asyncio
import inspect
import json
from typing import Any, Callable, List

import httpx
import pytest

from nuvion import AsyncNuvion, Nuvion

KEY = "nv_live_sk_TESTKEY123"


class Call:
    def __init__(self, request: httpx.Request) -> None:
        self.url = request.url
        self.method = request.method
        self.headers = request.headers
        self.body = json.loads(request.content) if request.content else None


class Fake:
    """A transport that answers from a list (the last answer repeats), and records what it was sent."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.calls: List[Call] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(Call(request))
        a = self.answers.pop(0) if len(self.answers) > 1 else (self.answers[0] if self.answers else None)
        if isinstance(a, Exception):
            raise a
        a = a or {}
        body = a.get("body", {"status": "success", "message": "ok", "data": {}})
        content = body if isinstance(body, str) else json.dumps(body)
        headers = {"x-request-id": "req_1", **a.get("headers", {})}
        return httpx.Response(a.get("status", 200), content=content.encode(), headers=headers)

    def posts(self) -> List[Call]:
        return [c for c in self.calls if c.method == "POST"]


def ok(data: Any) -> dict:
    return {"body": {"status": "success", "message": "ok", "data": data}}


def page(*records: Any, has_next: bool = False, next_cursor: Any = None) -> dict:
    return ok({"data": list(records), "meta": {"pagination": {"has_next": has_next, "next_cursor": next_cursor}}})


def err(status: int, type_: str = "x") -> dict:
    return {"status": status, "body": {"status": "error", "type": type_, "message": "no"}}


class Mode:
    """Runs the same test against Nuvion and AsyncNuvion."""

    def __init__(self, kind: str) -> None:
        self.kind = kind

    def client(self, fake: Fake, **more: Any) -> Any:
        opts = {"retry_delay": 0, **more}
        env = opts.pop("environment", "sandbox")
        transport = httpx.MockTransport(fake)
        if self.kind == "sync":
            return Nuvion(KEY, env, http_client=httpx.Client(transport=transport), **opts)
        return AsyncNuvion(KEY, env, http_client=httpx.AsyncClient(transport=transport), **opts)

    def run(self, fn: Callable[[], Any]) -> Any:
        """Calls fn and, for the async client, awaits what it returns."""
        if self.kind == "sync":
            return fn()

        async def go() -> Any:
            result = fn()
            return await result if inspect.isawaitable(result) else result

        return asyncio.run(go())

    def collect(self, make: Callable[[], Any], stop: int = 0) -> List[Any]:
        """The records of an all() iterator, stopping after `stop` of them when it is set."""

        async def go() -> List[Any]:
            out = []
            async for x in make():
                out.append(x)
                if len(out) == stop:
                    break
            return out

        if self.kind == "async":
            return asyncio.run(go())
        out = []
        for x in make():
            out.append(x)
            if len(out) == stop:
                break
        return out


@pytest.fixture(params=["sync", "async"])
def m(request: Any) -> Mode:
    return Mode(request.param)
