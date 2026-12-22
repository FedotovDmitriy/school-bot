"""Happy EDU (happyschool.mojo.education) -> Telegram daily digest. Core logic (async).

Используется и в Cloudflare Worker (src/entry.py), и локально (run_local.py).
"""
from __future__ import annotations

import datetime as dt
import html
import json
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
def _chunks(text: str, limit: int = 3900) -> list[str]:
    """Режем по границам абзацев, чтобы не ломать HTML-теги."""
    out, cur = [], ""
    raw, parts = text.split("\n\n"), []
    for piece in raw:  # не разрываем <blockquote>…</blockquote>
        if parts and parts[-1].count("<blockquote") > parts[-1].count("</blockquote>"):
            parts[-1] += "\n\n" + piece
        else:
            parts.append(piece)
    for part in parts:
        if cur and len(cur) + len(part) + 2 > limit:
            out.append(cur)
            cur = part
        else:
            cur = f"{cur}\n\n{part}" if cur else part
    out.append(cur)
    return out


async def send(token: str, chat_id, text: str, dry: bool = False, buttons: list | None = None):
    """buttons: [(подпись, url), ...] — показываются кнопками под последним сообщением."""
    if dry or not chat_id:
        print(f"\n=== to {chat_id} ===\n{text}")
        for b in buttons or []:
            print(f"  [{b[0]}] -> {b[1]}")
        return
    c = Http()
    try:
        parts = _chunks(text)
        for i, part in enumerate(parts):
            data = {"chat_id": chat_id, "text": part, "parse_mode": "HTML",
                    "disable_web_page_preview": "true"}
            if buttons and i == len(parts) - 1:
                rows = [[{"text": t[:60], "url": u}] for t, u in buttons[:20]]
                data["reply_markup"] = json.dumps({"inline_keyboard": rows}, ensure_ascii=False)
            r = await c.post(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
            if r.status_code >= 400:
                # токен в лог не пишем
                raise RuntimeError(f"Telegram {r.status_code} для chat_id={chat_id}: {r.text[:300]}")
    finally:
        await c.aclose()


async def safe_send(token, chat_id, text, dry=False, buttons=None):
    try:
        await send(token, chat_id, text, dry, buttons)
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


SUBJ_EMOJI = [
    ("матем", "📐"), ("алгеб", "📐"), ("геометр", "📏"), ("русск", "🇷🇺"), ("литер", "📖"),
    ("англ", "🇬🇧"), ("speaking", "🗣"), ("иврит", "🇮🇱"), ("грузин", "🇬🇪"), ("истор", "🏛"),
    ("географ", "🌍"), ("биолог", "🧬"), ("физик", "⚛️"), ("хими", "🧪"), ("физич", "⚽"),
    ("информ", "💻"), ("арт", "🎨"), ("изо", "🎨"), ("музык", "🎵"), ("нейро", "🧘"),
    ("классн", "🏫"), ("окружающ", "🌱"), ("технолог", "🛠"),
]


def subj_icon(subject: str) -> str:
    s = subject.lower()
    return next((e for k, e in SUBJ_EMOJI if k in s), "📘")


def is_new_year(d: dt.date) -> bool:
    return (d.month == 12 and d.day >= 20) or (d.month == 1 and d.day <= 10)


def day_sep(d: dt.date, ny: bool = False) -> str:
    label = f"{DAYS_RU[d.weekday()].upper()} {d:%d.%m}"
    return f"<b>❄️━━━ {label} ━━━❄️</b>" if ny else f"<b>━━━━ 📅 {label} ━━━━</b>"


def grade_icon(value: str) -> str:
    try:
        v = float(value.replace(",", "."))
    except ValueError:
        return "📝"
    if v <= 5:  # пятибалльная шкала
        v *= 20
    return "🟢" if v >= 80 else "🟡" if v >= 60 else "🔴"


def is_mojo(url: str) -> bool:
    return "mojo.education" in url


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} {one}"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return f"{n} {few}"
    return f"{n} {many}"


def _plural_days(n: int) -> str:
    return _plural(n, "день", "дня", "дней")


def vacations(cal: dict) -> list[tuple[dt.date, dt.date, str]]:
    """Периоды каникул из календаря Mojo: (начало, конец, название)."""
    res, days = [], sorted(d for d, t in cal.items() if "каникул" in t.lower())
    for d in days:
        if res and (d - res[-1][1]).days <= 3 and cal[d] == res[-1][2]:  # выходные внутри периода
            res[-1] = (res[-1][0], d, res[-1][2])
        else:
            res.append((d, d, cal[d]))
    return res


def footer(today: dt.date, cal: dict) -> list[str]:
    """Обратный отсчёт до Нового года / каникул и поздравление в последний учебный день."""
    out = []
    nxt = next(((a, b, t) for a, b, t in vacations(cal) if a > today), None)
    if nxt:
        a, b, t = nxt
        if next_school_day(today, cal) > b:  # завтра уже после каникул → сегодня последний учебный день
            out.append(f"🎉 <b>Ура, {html.escape(t.lower())}!</b> С {a:%d.%m} по {b:%d.%m}. Отличного отдыха!")
        elif (a - today).days <= 14:
            out.append(f"🏖 До каникул {_plural_days((a - today).days)} ({a:%d.%m}–{b:%d.%m})")
    if today.month == 12 and today.day < 31:
        ny = dt.date(today.year + 1, 1, 1)
        out.append(f"🎆 До Нового года {_plural_days((ny - today).days)}")
    return out


async def child_digest(p: Portal, cfg: dict, child: dict, today: dt.date, cal: dict):
    """Возвращает (текст ребёнку, кнопки ребёнку, текст для родителей, кнопки родителям, оценки).
    ДЗ на странице дня = задание к этому уроку, поэтому берём уроки завтрашнего (учебного) дня."""
    target = next_school_day(today, cal)
    weeks = {}
    for d in {today - dt.timedelta(days=7), today, target}:
        weeks.update(await p.diary_week(child["id"], d))
    lessons = weeks.get(target, [])
    e = html.escape
    ny = is_new_year(today)
    when = "завтра" if (target - today).days == 1 else "в " + DAYS_RU[target.weekday()].lower().replace("среда", "среду").replace("пятница", "пятницу")

    hw = []  # уроки с ДЗ, по одному на предмет
    for l in lessons:
        if (l["hw"] or l["links"]) and l["subject"] not in {x["subject"] for x in hw}:
            hw.append(l)
    hw_subj = {x["subject"] for x in hw}

    def build(for_parent: bool):
        head = f"{'🎄' if ny else '👤'} <b>{e(child['name'])}</b> · {when}{' ❄️' if ny else ''}"
        lines = [head, day_sep(target, ny)]
        if lessons:
            start = lessons[0]["time"].split("-")[0].strip()
            end = lessons[-1]["time"].split("-")[-1].strip()
            lines.append(f"<i>{_plural(len(lessons), 'урок', 'урока', 'уроков')} · {e(start)}–{e(end)} · ДЗ: {len(hw)} предм.</i>")
            lines.append("")
            for l in lessons:
                pin = " 📌" if l["subject"] in hw_subj else ""
                lines.append(f"{l['num']}. <code>{e(l['time'].split('-')[0].strip())}</code> "
                             f"{subj_icon(l['subject'])} {e(l['subject'])}{pin}")
        else:
            lines.append("Уроков нет 🎉")
        buttons = []
        if hw:
            lines += ["", "📌 <b>Домашнее задание</b>"]
            for l in hw:
                block = [f"\n{subj_icon(l['subject'])} <b>{e(l['subject'])}</b>{' ❗' if l['required'] else ''}"]
                if l["topic"]:
                    block.append(f"<i>Тема: {e(l['topic'])}</i>")
                if l["hw"]:
                    block.append("┃ " + e(l["hw"]).replace("\n", "\n┃ "))
                lines += block
                for i, link in enumerate(l["links"], 1):
                    if for_parent or not is_mojo(link):
                        n = f" {i}" if len(l["links"]) > 1 else ""
                        buttons.append((f"🔗 {l['subject']}{n}" + (f" · {child['name']}" if for_parent else ""), link))
                for name, url in textbooks(cfg, child["name"], l["subject"]):
                    buttons.append((f"📖 {l['subject']}: {name}" + (f" · {child['name']}" if for_parent else ""), url))
        else:
            lines += ["", "📌 ДЗ на завтра нет 🙌"]
        return "\n".join(lines), buttons

    kid_text, kid_btn = build(False)
    par_text, par_btn = build(True)
    marks = [{"date": d.isoformat(), "subject": l["subject"], **m}
             for d, ls in weeks.items() if d <= today for l in ls for m in l["marks"]]
    return kid_text, kid_btn, par_text, par_btn, marks


def greeting_31_12(today: dt.date) -> str:
    return (f"🎄🎆 <b>С Новым {today.year + 1} годом!</b> 🎆🎄\n\n"
            "Пусть в новом году будет много пятёрок, интересных уроков и мало домашки! "
            "Отдыхайте, набирайтесь сил ❄️")


async def run(cfg: dict, secrets: dict, seen_marks: set[str], today: dt.date, dry: bool = False, force: bool = False) -> set[str]:
    """Основной прогон. Возвращает обновлённое множество уже отправленных оценок."""
    seen = set(seen_marks)
    DAYS_OFF.update(cfg.get("days_off", []))
    token = secrets.get("TELEGRAM_BOT_TOKEN", "")
    parents = cfg.get("parents_chat_ids", [])
    kids = [c["chat_id"] for c in cfg["children"] if c.get("chat_id") and c["chat_id"] not in parents]

    if today.month == 12 and today.day == 31 and not force:
        for cid in dict.fromkeys(kids + parents):
            await safe_send(token, cid, greeting_31_12(today), dry)
        return seen

    async with Portal(cfg.get("base_url", "https://happyschool.mojo.education"),
                      secrets.get("MOJO_LOGIN", ""), secrets.get("MOJO_PASSWORD", ""),
                      secrets.get("MOJO_COOKIE", "")) as p:
        cal = await p.calendar()
        if not is_school_day(today, cal) and not force:
            print(f"{today}: не учебный день ({cal.get(today, 'выходной')}) — пропуск")
            return seen
        foot = footer(today, cal)
        ny = is_new_year(today)
        sections, par_buttons, report = [], [], []
        for child in cfg["children"]:
            kid_text, kid_btn, par_text, par_btn, marks = await child_digest(p, cfg, child, today, cal)
            if child.get("chat_id") and child["chat_id"] not in parents:
                await safe_send(token, child["chat_id"], kid_text + ("\n\n" + "\n".join(foot) if foot else ""),
                                dry, kid_btn)
            sections.append(f"<blockquote expandable>{par_text}</blockquote>")
            par_buttons += par_btn
            new = []
            for m in marks:
                key = f'{child["id"]}|{m["date"]}|{m["subject"]}|{m["value"]}|{m["comment"]}'
                if key not in seen:
                    seen.add(key)
                    new.append(m)
            if new:
                rep = [f"👤 <b>{html.escape(child['name'])}</b>"]
                last = None
                for m in sorted(new, key=lambda x: (x["date"], x["subject"])):
                    d = dt.date.fromisoformat(m["date"])
                    if d != last:
                        rep.append(day_sep(d, ny))
                        last = d
                    line = (f"{grade_icon(m['value'])} {subj_icon(m['subject'])} {html.escape(m['subject'])}"
                            + (f": <b>{html.escape(m['value'])}</b>" if m["value"] != "—" else ""))
                    if m["comment"]:
                        line += f"\n      <i>💬 {html.escape(m['comment'])}</i>"
                    rep.append(line)
                report.append("\n".join(rep))

    title = "🎄 <b>Школьная сводка</b> ❄️" if ny else "🏫 <b>Школьная сводка</b>"
    msg = [title, "<i>Нажмите на блок ребёнка, чтобы развернуть</i>", *sections]
    if report:
        msg.append("📊 <b>Новые оценки и комментарии</b>\n\n" + "\n\n".join(report))
    if foot:
        msg.append("\n".join(foot))
    for cid in parents:
        await safe_send(token, cid, "\n\n".join(msg), dry, par_buttons)
    return seen
