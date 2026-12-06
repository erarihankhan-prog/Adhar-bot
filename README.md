# Aadhaar Bot

Production-hardened Telegram bot built on `python-telegram-bot` v22.8.

> **Sensitive data:** only use a self-service flow for the requester's own
> Aadhaar/mobile number where permitted. Do not deploy this as a tool to
> retrieve another person's identity data. Check current UIDAI rules, data
> retention, consent, access controls, and local law before production use.
> This project does not provide legal compliance by itself.

## What changed for production

- `ADMIN_IDS`, `BOT_OWNER`, links, `CHANNEL_ID`, `DB_PATH`, and proxy settings
  come from environment variables; no production IDs/tokens in source.
- `httpx`/`httpcore` request logging is disabled to prevent bot-token leakage.
- Sensitive Aadhaar/OTP payloads are **not forwarded**. A separate PDF-only
  copy can be sent to a store bot when `STORE_PDF_COPY=1` with existing
  `LOG_BOT_TOKEN` + `LOG_CHAT_ID`; it is disabled by default and no OTPs are copied.
- Persistent SQLite with WAL; settings upsert; download counting; parent
  directory creation; `data/` kept out of version control.
- Telegram error handler; generic user-facing error; safe callbacks.
- Longer network timeouts; `Update.ALL_TYPES`; duplicate pending updates dropped.

## Setup

```bash
python -m venv .venv
.venv/Scripts/activate        # Windows
# source .venv/bin/activate   # Linux
pip install -r requirements.txt
cp .env.example .env
```

Set `.env` (never commit):

```ini
TELEGRAM_BOT_TOKEN=...
ADMIN_IDS=123456789,987654321
DB_PATH=data/users.db
```

Optional OCR/captcha helper requires a `tesseract` binary installed; otherwise
the bot falls back to manual captcha.

```bash
python "bot (2).py"
```

## Secrets

- Never commit `.env`, `TELEGRAM_BOT_TOKEN`, `LOG_BOT_TOKEN`, or `LOG_CHAT_ID`.
- `httpx` INFO request logging is disabled because URLs contain the bot token.
- Keep `data/users.db` backed up with restricted permissions.
