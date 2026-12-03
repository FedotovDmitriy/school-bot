"""Локальный запуск без Cloudflare: python run_local.py [--dry]
Берёт секреты из .env, настройки из config.yaml, состояние из state.json."""
import asyncio, datetime as dt, json, os, sys
from pathlib import Path
import yaml
from dotenv import load_dotenv
sys.path.insert(0, str(Path(__file__).parent / "src"))
import school

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")
cfg = (json.loads(os.environ["CONFIG_JSON"]) if os.getenv("CONFIG_JSON")
       else yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8")))
dry = "--dry" in sys.argv
if "--print-config-json" in sys.argv:  # для `wrangler secret put CONFIG_JSON`
    print(json.dumps(cfg, ensure_ascii=False)); sys.exit()
if "ids" in sys.argv:  # chat_id тех, кто написал боту /start
    import httpx
    r = httpx.get(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/getUpdates").json()
    for u in r.get("result", []):
        ch = (u.get("message") or {}).get("chat") or {}
        if ch: print(ch["id"], ch.get("first_name", ""), ch.get("username", ""))
    sys.exit()
state = Path(os.getenv("STATE_FILE", ROOT / "state.json"))
seen = set(json.loads(state.read_text())) if state.exists() else set()
secrets = {k: os.getenv(k, "") for k in ("TELEGRAM_BOT_TOKEN", "MOJO_LOGIN", "MOJO_PASSWORD", "MOJO_COOKIE")}
seen = asyncio.run(school.run(cfg, secrets, seen, dt.datetime.now(dt.timezone(dt.timedelta(hours=4))).date(), dry))
if not dry:
    state.write_text(json.dumps(sorted(seen), ensure_ascii=False))
