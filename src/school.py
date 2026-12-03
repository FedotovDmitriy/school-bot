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
                    "links": _hw_links(task),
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


def _popover(el) -> BeautifulSoup:
    return BeautifulSoup(html.unescape(el.get("data-bs-content", "")), "html.parser")


def _hw_text(task) -> str:
    """Текст ДЗ: содержимое всплывающего окна «Задание» (+ видимый текст ячейки)."""
    if not task:
        return ""
    parts = []
    for pop in task.select("[data-bs-toggle=popover]"):
        t = _popover(pop).get_text(" ", strip=True)
        if t:
            parts.append(" ".join(t.split()))
    rest = BeautifulSoup(str(task), "html.parser")
    for el in rest.select("a, [data-bs-toggle=popover], .badge"):
        el.decompose()
    t = _txt(rest)
    if t and t not in ("Задание",) and t not in parts:
        parts.append(t)
    return "\n".join(parts)


def _hw_links(task) -> list[str]:
    if not task:
        return []
    links = [a.get("href") or "" for a in task.select("a")]
    for pop in task.select("[data-bs-toggle=popover]"):
        links += [a.get("href") or "" for a in _popover(pop).select("a")]
    return [l for l in dict.fromkeys(links) if l.startswith("http")]


def _marks(cell) -> list[dict]:
    """Оценки и комментарии учителя (комментарий может быть и без оценки)."""
    vals, comments = [], []
    for el in cell.select("[data-bs-toggle=popover]"):
        label = el.get_text(strip=True)
        content = " ".join(_popover(el).get_text(" ", strip=True).split())
        if label.lower().startswith("комментар"):
            comments.append(content)
        elif label:
            vals.append(label)
    if not vals and not comments:
        return []
    comment = "; ".join(c for c in comments if c)
    if not vals:
        return [{"value": "—", "comment": comment}]
    return [{"value": v, "comment": comment if i == 0 else ""} for i, v in enumerate(vals)]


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


def textbooks(cfg: dict, child: str, subject: str) -> list[tuple[str, str]]:
    """Книги предмета: строка-URL, список URL или {"название": URL}."""
    tb = cfg.get("textbooks") or {}
    v = (tb.get(child) or {}).get(subject) or (tb.get("default") or {}).get(subject)
    if not v:
        return []
    if isinstance(v, str):
        return [("учебник", v)]
    if isinstance(v, dict):
        return list(v.items())
    return [(f"книга {i}" if len(v) > 1 else "учебник", u) for i, u in enumerate(v, 1)]


def day_sep(d: dt.date) -> str:
    return f"<b>━━━━━ 📅 {DAYS_RU[d.weekday()].upper()} {d:%d.%m} ━━━━━</b>"


def is_mojo(url: str) -> bool:
    return "mojo.education" in url


async def child_digest(p: Portal, cfg: dict, child: dict, today: dt.date, cal: dict):
    """Возвращает (текст для ребёнка, текст для родителей, оценки).
    ДЗ на странице дня = задание к этому уроку, поэтому берём уроки завтрашнего дня."""
    target = next_school_day(today, cal)
    weeks = {}
    for d in {today - dt.timedelta(days=7), today, target}:
        weeks.update(await p.diary_week(child["id"], d))
    lessons = weeks.get(target, [])
    e = html.escape

    def build(for_parent: bool) -> str:
        lines = [f"👤 <b>{e(child['name'])}</b>", day_sep(target), "<b>Уроки:</b>"]
        if not lessons:
            lines.append("Уроков нет 🎉")
        for l in lessons:
            lines.append(f"{l['num']}. {e(l['time'])} — {e(l['subject'])}")
        lines.append("\n📚 <b>Домашнее задание:</b>")
        hw_lines, done = [], set()
        for l in lessons:
            if not (l["hw"] or l["links"]) or l["subject"] in done:
                continue
            done.add(l["subject"])
            txt = f"\n• <b>{e(l['subject'])}</b>{' ❗обязательно' if l['required'] else ''}"
            if l["topic"]:
                txt += f"\n   <i>Тема: {e(l['topic'])}</i>"
            if l["hw"]:
                txt += "\n   " + e(l["hw"]).replace("\n", "\n   ")
            for link in l["links"]:
                if for_parent or not is_mojo(link):
                    txt += f"\n   🔗 {e(link)}"
            for name, url in textbooks(cfg, child["name"], l["subject"]):
                txt += f'\n   📖 <a href="{e(url)}">{e(name)}</a>'
            hw_lines.append(txt)
        lines += hw_lines or ["нет"]
        return "\n".join(lines)

    marks = [{"date": d.isoformat(), "subject": l["subject"], **m}
             for d, ls in weeks.items() if d <= today for l in ls for m in l["marks"]]
    return build(False), build(True), marks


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
        parents = cfg.get("parents_chat_ids", [])
        report = []
        for child in cfg["children"]:
            kid_text, parent_text, marks = await child_digest(p, cfg, child, today, cal)
            if alerts:
                kid_text += "\n\n" + "\n".join(alerts)
            if child.get("chat_id") and child["chat_id"] not in parents:
                await safe_send(token, child["chat_id"], kid_text, dry)
            for cid in parents:
                await safe_send(token, cid, parent_text, dry)
            new = []
            for m in marks:
                key = f'{child["id"]}|{m["date"]}|{m["subject"]}|{m["value"]}|{m["comment"]}'
                if key not in seen:
                    seen.add(key)
                    new.append(m)
            if new:
                report.append(f"\n👤 <b>{html.escape(child['name'])}</b>")
                last = None
                for m in sorted(new, key=lambda x: (x["date"], x["subject"])):
                    d = dt.date.fromisoformat(m["date"])
                    if d != last:
                        report.append(day_sep(d))
                        last = d
                    line = f"• {html.escape(m['subject'])}: <b>{html.escape(m['value'])}</b>"
                    if m["comment"]:
                        line += f" — 💬 {html.escape(m['comment'])}"
                    report.append(line)
    msg = ("📊 <b>Оценки и комментарии учителей</b>" + "\n".join(report)) if report else ""
    if alerts:
        msg += ("\n\n" if msg else "") + "\n".join(alerts)
    if msg:
        for cid in parents:
            await safe_send(token, cid, msg, dry)
    return seen
