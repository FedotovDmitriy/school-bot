# School bot (Happy EDU → Telegram)

> Всё работает в **GitHub Actions**: ежедневная рассылка `daily.yml` (около 17:00 по Тбилиси, ручной запуск: Actions → Daily school digest → Run workflow) и список chat_id `ids.yml` (Actions → Telegram chat ids). Отправленные оценки хранятся в ветке `state`. Нужные секреты: `TELEGRAM_BOT_TOKEN`, `MOJO_LOGIN`, `MOJO_PASSWORD`, `CONFIG_JSON`.


В учебные дни в 17:00 по Тбилиси (cron `0 13 * * *` UTC; выходные, праздники и каникулы берутся из календаря Mojo и пропускаются) бот отправляет детям уроки и ДЗ на следующий день, а родителям — новые оценки и напоминания о каникулах.
Отправленные оценки хранятся в Cloudflare KV. Деплой запускается автоматически при каждом push в `main` (GitHub Actions).

## Локально
```bash
pip install -r requirements.txt
cp .env.example .env; cp config.example.yaml config.yaml
python run_local.py --dry
```
