# School bot (Happy EDU → Telegram)

> Ежедневная рассылка работает в **GitHub Actions** (`.github/workflows/daily.yml`, ~17:00 Тбилиси, ручной запуск: Actions → Daily school digest → Run workflow). Отправленные оценки хранятся в ветке `state`. Cloudflare Worker оставлен только для `/ids` и `/run`.


В учебные дни в 17:00 по Тбилиси (cron `0 13 * * *` UTC; выходные, праздники и каникулы берутся из календаря Mojo и пропускаются) бот отправляет детям уроки и ДЗ на следующий день, а родителям — новые оценки и напоминания о каникулах.
Отправленные оценки хранятся в Cloudflare KV. Деплой запускается автоматически при каждом push в `main` (GitHub Actions).

## Разовая настройка

**1. Cloudflare API token.** Dashboard → My Profile → API Tokens → Create Token → шаблон «Edit Cloudflare Workers».
Account ID: Dashboard → Workers & Pages (справа).

**2. Секреты GitHub.** Repo → Settings → Secrets and variables → Actions → New repository secret:

| Секрет | Значение |
|---|---|
| `CLOUDFLARE_API_TOKEN` | токен из шага 1 |
| `CLOUDFLARE_ACCOUNT_ID` | account id |
| `TELEGRAM_BOT_TOKEN` | токен от @BotFather |
| `MOJO_LOGIN`, `MOJO_PASSWORD` | вход на портал |
| `MOJO_COOKIE` | (необязательно) `laravel_session` из браузера, если вход по паролю не работает |
| `CONFIG_JSON` | настройки в JSON, см. ниже |
| `RUN_KEY` | (необязательно) любая строка для ручного запуска `https://school-bot.<sub>.workers.dev/run?key=...` |

`CONFIG_JSON` (одной строкой):
```json
{"children":[{"name":"Шон","id":374,"chat_id":111},{"name":"Адам","id":404,"chat_id":222}],
 "parents_chat_ids":[333],"holiday_warn_days":3,
 "textbooks":{"default":{"Математика":"https://..."},"Адам":{}}}
```
chat_id: каждый пишет боту `/start`, затем `python run_local.py ids`.

**3.** Запустите Actions → Deploy to Cloudflare → Run workflow, либо сделайте любой push. Секреты подхватываются при каждом деплое.

## Локально
```bash
uv sync
cp .env.example .env; cp config.example.yaml config.yaml   # заполнить
uv run python run_local.py --dry     # напечатать сообщения в консоль, ничего не отправлять
uv run pywrangler dev --test-scheduled   # эмуляция воркера
```
