"""Cloudflare Worker entrypoint: cron -> school.run(). Состояние (отправленные оценки) хранится в KV."""
import datetime as dt
import json

from workers import Response, WorkerEntrypoint

import school

SECRET_NAMES = ("TELEGRAM_BOT_TOKEN", "MOJO_LOGIN", "MOJO_PASSWORD", "MOJO_COOKIE")
TZ = dt.timezone(dt.timedelta(hours=4))  # Asia/Tbilisi


def _env(env, name, default=""):
    try:
        v = getattr(env, name)
        return default if v is None else str(v)
    except Exception:
        return default


async def _run(env):
    cfg = json.loads(_env(env, "CONFIG_JSON", "{}"))
    secrets = {n: _env(env, n) for n in SECRET_NAMES}
    raw = await env.STATE.get("seen_marks")
    seen = set(json.loads(raw)) if raw else set()
    seen = await school.run(cfg, secrets, seen, dt.datetime.now(TZ).date())
    await env.STATE.put("seen_marks", json.dumps(sorted(seen), ensure_ascii=False))


class Default(WorkerEntrypoint):
    async def scheduled(self, controller, env, ctx):
        await _run(self.env)

    async def fetch(self, request):
        # Ручной запуск: GET /run?key=<RUN_KEY>
        url = str(request.url)
        key = _env(self.env, "RUN_KEY")
        if "/run" in url and key and f"key={key}" in url:
            await _run(self.env)
            return Response("done")
        return Response("school-bot ok")
