"""Happy EDU (happyschool.mojo.education) -> Telegram daily digest. Core logic (async).

Используется и в Cloudflare Worker (src/entry.py), и локально (run_local.py).
"""
from __future__ import annotations

import datetime as dt
import html
import re

from bs4 import BeautifulSoup

from http_client import Http

# Дополнительные выходные, которых нет в календаре Mojo как каникул (можно расширить через CONFIG_JSON "days_off")
DAYS_OFF = {"2026-12-31", "2027-01-02"}

DAYS_RU = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"]


# ---------------------------------------------------------------- portal
class Portal:
    def __init__(self, base: str, login: str = "", password: str = "", cookie: str = ""):
        self.base = base.rstrip("/")
        self.login_, self.password, self.cookie = login, password, cookie.strip()
        self.c: Http | None = None

    async def __aenter__(self):
        headers = {"User-Agent": "Mozilla/5.0 school-bot"}
        if self.cookie:
            headers["Cookie"] = self.cookie if "=" in self.cookie else f"laravel_session={self.cookie}"
        self.c = Http(self.base, headers)
        if not self.cookie:
            await self.login()
        return self

    async def __aexit__(self, *a):
        await self.c.aclose()

    async def login(self):
        r = await self.c.get("/login")
        form = BeautifulSoup(r.text, "html.parser").find("form")
        if not form:
            raise RuntimeError("Не нашёл форму входа на /login")
        data = {i.get("name"): i.get("value", "") for i in form.find_all("input") if i.get("name")}
        user_field = next((n for n in data if any(k in n for k in ("email", "login", "username", "phone"))), "user_email")
        pass_field = next((n for n in data if "pass" in n), "user_password")
        data.setdefault("user_remember", "on")
        data[user_field], data[pass_field] = self.login_, self.password
        r = await self.c.post(form.get("action") or "/login", data=data)
        if "/login" in str(r.url):
            raise RuntimeError("Вход не удался (пароль или капча). Задайте MOJO_COOKIE")

    async def soup(self, path: str) -> BeautifulSoup:
        r = await self.c.get(path)
        r.raise_for_status()
        if "/login" in str(r.url):
            raise RuntimeError("Сессия истекла — обновите MOJO_COOKIE или проверьте логин/пароль")
        return BeautifulSoup(r.text, "html.parser")

    async def diary_week(self, child_id: int, day: dt.date) -> dict[dt.date, list[dict]]:
        s = await self.soup(f"/parent/{child_id}/diary/date/{day.isoformat()}")
        out: dict[dt.date, list[dict]] = {}
        for block in s.select(".diary_day"):
            head = block.find_previous_sibling()
            m = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", head.get_text() if head else "")
            if not m:
                continue
            date = dt.date(int(m[3]), int(m[2]), int(m[1]))
            lessons = []
            for row in block.select(".diary_row-content"):
                cell = lambda cls: row.select_one(f".diary_cell.{cls}")
                subj = cell("diary_subject")
                if not subj:
                    continue
                task = cell("diary_task")
                lessons.append({
                    "num": _txt(cell("diary_lesson")),
                    "time": _txt(cell("diary_time")),
                    "subject": _txt(subj),
                    "topic": _txt(cell("diary_thema")),
                    "hw": _hw_text(task),
                    "links": [a.get("href") or "" for a in task.select("a")] if task else [],
                    "required": bool(task and "Обязательный" in task.get_text()),
                    "marks": _marks(row.select(".diary_cell")[-1]),
                })
            out[date] = lessons
        return out

    async def calendar(self) -> dict[dt.date, str]:
        s = await self.soup("/start/calendar")
        res = {}
        for td in s.select("td[id^=date_]"):
            title = " ".join((td.get("title") or "").split())
            if title:
                res[dt.date.fromisoformat(td["id"][5:15])] = title
        return res


def _txt(el) -> str:
    return " ".join(el.get_text(" ", strip=True).split()) if el else ""


def _hw_text(task) -> str:
    if not task:
        return ""
    task = BeautifulSoup(str(task), "html.parser")
    for a in task.select("a"):
        a.decompose()
    t = _txt(task).replace("Обязательный", "").strip()
    return "" if t in ("", "Задание") else t


def _marks(cell) -> list[dict]:
    res = []
    for span in cell.select("span"):
        val = span.get_text(strip=True)
        if not val:
            continue
        comment = ""
        nxt = span.find_next_sibling("a")
        if nxt is not None:
            comment = BeautifulSoup(html.unescape(nxt.get("data-bs-content", "")), "html.parser").get_text(" ", strip=True)
        res.append({"value": val, "comment": comment})
    return res


# ---------------------------------------------------------------- telegram
async def send(token: str, chat_id, text: str, dry: bool = False):
    if dry or not chat_id:
        print(f"\n=== to {chat_id} ===\n{text}")
        return
    c = Http()
    try:
        for i in range(0, len(text), 4000):
            r = await c.post(f"https://api.telegram.org/bot{token}/sendMessage",
                             data={"chat_id": chat_id, "text": text[i:i + 4000], "parse_mode": "HTML",
                                   "disable_web_page_preview": "true"})
            if r.status_code >= 400:
                # токен в лог не пишем
                raise RuntimeError(f"Telegram {r.status_code} для chat_id={chat_id}: {r.text[:300]}")
    finally:
        await c.aclose()


async def safe_send(token, chat_id, text, dry=False):
    try:
        await send(token, chat_id, text, dry)
    except Exception as e:  # один неверный chat_id не должен ломать всю рассылку
        print(f"ERROR send: {e}")


# ---------------------------------------------------------------- logic
def is_school_day(d: dt.date, cal: dict) -> bool:
    """Учебный день: будни и в календаре Mojo не каникулы/праздник.
    Учебные дни в календаре помечены как «… триместр» (события «Список событий» — тоже учебные)."""
    if d.weekday() >= 5 or d.isoformat() in DAYS_OFF:
        return False
    t = cal.get(d, "").lower()
    if not t:
        return True
    if "каникул" in t:
        return False
    return "триместр" in t or "событ" in t


def next_school_day(d: dt.date, cal: dict) -> dt.date:
    n = d + dt.timedelta(days=1)
    while not is_school_day(n, cal):
        n += dt.timedelta(days=1)
    return n


def textbook(cfg: dict, child: str, subject: str) -> str:
    tb = cfg.get("textbooks") or {}
    return (tb.get(child) or {}).get(subject) or (tb.get("default") or {}).get(subject, "")


async def child_digest(p: Portal, cfg: dict, child: dict, today: dt.date, cal: dict):
    target = next_school_day(today, cal)
    weeks = {}
    for d in {today - dt.timedelta(days=7), today, target}:
        weeks.update(await p.diary_week(child["id"], d))
    lessons = weeks.get(target, [])
    e = html.escape
    lines = [f"👤 <b>{e(child['name'])}</b>",
             f"📅 <b>{DAYS_RU[target.weekday()]} {target:%d.%m}</b> — уроки:"]
    if not lessons:
        lines.append("Уроков нет 🎉")
    for l in lessons:
        lines.append(f"{l['num']}. {e(l['time'])} — {e(l['subject'])}")

    # ДЗ к уроку = задание с последнего прошедшего урока того же предмета
    lines.append("\n📚 <b>Домашнее задание:</b>")
    hw_lines = []
    past = [(d, l) for d in sorted(weeks) if d < target for l in weeks[d]]
    done = set()
    for l in lessons:
        s = l["subject"]
        if s in done:
            continue
        done.add(s)
        prev = [x for _, x in past if x["subject"] == s and (x["hw"] or x["links"])]
        if not prev:
            continue
        hw = prev[-1]
        txt = f"• <b>{e(s)}</b>{' ❗' if hw['required'] else ''}: {e(hw['hw'] or 'см. ссылку')}"
        for link in hw["links"]:
            if link.startswith("http"):
                txt += f"\n   🔗 {e(link)}"
        if tb := textbook(cfg, child["name"], s):
            txt += f'\n   📖 <a href="{e(tb)}">учебник</a>'
        hw_lines.append(txt)
    lines += hw_lines or ["нет"]

    marks = [{"date": d.isoformat(), "subject": l["subject"], **m}
             for d, ls in weeks.items() if d <= today for l in ls for m in l["marks"]]
    return "\n".join(lines), marks


def holiday_alerts(cal: dict, today: dt.date, warn: int) -> list[str]:
    def is_off(t): return any(w in t.lower() for w in ("каникул", "праздн", "выходн", "марта", "событ"))
    alerts = []
    for d in sorted(cal):
        delta = (d - today).days
        if not 0 < delta <= warn:
            continue
        t, prev_t = cal[d], cal.get(d - dt.timedelta(days=1), "")
        if is_off(t) and t != prev_t:
            end = d
            while cal.get(end + dt.timedelta(days=1)) == t:
                end += dt.timedelta(days=1)
            span = f"{d:%d.%m}" + (f"–{end:%d.%m}" if end != d else "")
            alerts.append(f"🏖 Через {delta} дн.: <b>{html.escape(t)}</b> ({span})")
        elif is_off(prev_t) and not is_off(t) and delta == 1:
            alerts.append(f"🎒 Завтра ({d:%d.%m}) снова в школу — {html.escape(prev_t)} заканчиваются")
    return alerts


async def run(cfg: dict, secrets: dict, seen_marks: set[str], today: dt.date, dry: bool = False, force: bool = False) -> set[str]:
    """Основной прогон. Возвращает обновлённое множество уже отправленных оценок."""
    seen = set(seen_marks)
    DAYS_OFF.update(cfg.get("days_off", []))
    token = secrets.get("TELEGRAM_BOT_TOKEN", "")
    async with Portal(cfg.get("base_url", "https://happyschool.mojo.education"),
                      secrets.get("MOJO_LOGIN", ""), secrets.get("MOJO_PASSWORD", ""),
                      secrets.get("MOJO_COOKIE", "")) as p:
        cal = await p.calendar()
        if not is_school_day(today, cal) and not force:
            print(f"{today}: не учебный день ({cal.get(today, 'выходной')}) — пропуск")
            return seen
        alerts = holiday_alerts(cal, today, int(cfg.get("holiday_warn_days", 3)))
        report = []
        for child in cfg["children"]:
            text, marks = await child_digest(p, cfg, child, today, cal)
            if alerts:
                text += "\n\n" + "\n".join(alerts)
            await safe_send(token, child.get("chat_id"), text, dry)
            new = []
            for m in marks:
                key = f'{child["id"]}|{m["date"]}|{m["subject"]}|{m["value"]}|{m["comment"]}'
                if key not in seen:
                    seen.add(key)
                    new.append(m)
            if new:
                report.append(f"\n👤 <b>{html.escape(child['name'])}</b>")
                for m in sorted(new, key=lambda x: x["date"]):
                    d = dt.date.fromisoformat(m["date"])
                    line = f"{d:%d.%m} {DAYS_RU[d.weekday()][:2]} — {html.escape(m['subject'])}: <b>{html.escape(m['value'])}</b>"
                    if m["comment"]:
                        line += f" — {html.escape(m['comment'])}"
                    report.append(line)
    msg = ("📊 <b>Новые оценки</b>" + "\n".join(report)) if report else ""
    if alerts:
        msg += ("\n\n" if msg else "") + "\n".join(alerts)
    if msg:
        for cid in cfg.get("parents_chat_ids", []):
            await safe_send(token, cid, msg, dry)
    return seen
