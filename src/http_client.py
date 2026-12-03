"""Минимальный async HTTP-клиент с cookie и редиректами.
В Cloudflare Workers использует JS fetch (сокеты там недоступны), локально — httpx."""
from __future__ import annotations

from urllib.parse import urlencode, urljoin

try:  # Cloudflare Workers (Pyodide)
    from js import Object, fetch as js_fetch
    from pyodide.ffi import to_js
    IN_WORKER = True
except ImportError:
    import httpx  # only for local runs
    IN_WORKER = False


class Resp:
    def __init__(self, status: int, url: str, text: str):
        self.status_code, self.url, self.text = status, url, text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code} for {self.url}")


class Http:
    def __init__(self, base: str = "", headers: dict | None = None):
        self.base = base.rstrip("/")
        self.headers = dict(headers or {})
        self.cookies: dict[str, str] = {}
        if c := self.headers.pop("Cookie", ""):
            for part in c.split(";"):
                if "=" in part:
                    k, v = part.strip().split("=", 1)
                    self.cookies[k] = v
        self._hx = None if IN_WORKER else httpx.AsyncClient(timeout=30)

    async def aclose(self):
        if self._hx:
            await self._hx.aclose()

    async def get(self, path: str) -> Resp:
        return await self.request("GET", path)

    async def post(self, path: str, data: dict | None = None) -> Resp:
        return await self.request("POST", path, data)

    async def request(self, method: str, path: str, data: dict | None = None) -> Resp:
        url = path if path.startswith("http") else self.base + path
        for _ in range(10):
            headers = dict(self.headers)
            body = None
            if data is not None:
                body = urlencode(data)
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            if self.cookies:
                headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
            status, location, set_cookies, text = await self._raw(method, url, headers, body)
            for sc in set_cookies:
                kv = sc.split(";", 1)[0]
                if "=" in kv:
                    k, v = kv.split("=", 1)
                    self.cookies[k.strip()] = v.strip()
            if status in (301, 302, 303, 307, 308) and location:
                url = urljoin(url, location)
                if status in (301, 302, 303):
                    method, data = "GET", None
                continue
            return Resp(status, url, text)
        raise RuntimeError("Слишком много редиректов")

    async def _raw(self, method, url, headers, body):
        if IN_WORKER:
            opts = {"method": method, "headers": headers, "redirect": "manual"}
            if body is not None:
                opts["body"] = body
            r = await js_fetch(url, to_js(opts, dict_converter=Object.fromEntries))
            try:
                sc = list(r.headers.getSetCookie())
            except Exception:
                h = r.headers.get("set-cookie")
                sc = [h] if h else []
            return int(r.status), r.headers.get("location"), sc, await r.text()
        r = await self._hx.request(method, url, headers=headers, content=body, follow_redirects=False)
        return r.status_code, r.headers.get("location"), r.headers.get_list("set-cookie"), r.text
