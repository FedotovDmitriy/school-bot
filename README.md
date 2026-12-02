# School bot (Happy EDU → Telegram)

1. `pip install -r requirements.txt`
2. `cp .env.example .env`, затем впишите в `.env` токен бота, логин и пароль от портала.
3. `cp config.example.yaml config.yaml`: укажите ID детей и ссылки на учебники.
4. Каждый (дети и родители) отправляет боту `/start`. Потом запустите `python bot.py ids` и впишите полученные chat_id в `config.yaml`.
5. Проверьте без отправки: `python bot.py run --dry`
6. Добавьте в cron ежедневный запуск в 19:00:
   `0 19 * * * cd /path/school-bot && python3 bot.py run >> bot.log 2>&1`

Если вход по паролю не сработает (например, из-за капчи), скопируйте cookie `laravel_session`
из браузера (DevTools → Application → Cookies) в `MOJO_COOKIE`.
