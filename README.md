# engleks

A Telegram trainer for English writing: it improves or translates your text and explains
every change. A FastAPI service does the work; an aiogram bot is a thin client of it.

## Quick start

```bash
make install
cp .env.example .env    # set API_ANTHROPIC_API_KEY and BOT_TELEGRAM_TOKEN
make up                 # Postgres, migrations, the API and the bot
```

Create the key in the [Claude Console](https://platform.claude.com/settings/keys). The API is at
http://localhost:8000/docs. `make down` stops the stack.

Compose does not notice changed secret values, so after editing a key, token or password in `.env`:

```bash
docker compose up -d --force-recreate --no-deps api bot
```

To run the API and bot on the host instead:

```bash
make dev-db
make migrate
uv run uvicorn engleks_api.main:create_app --factory --reload
uv run engleks-bot
```

The bot is invite-only: run `make invite` and send yourself the printed code to get in.

- [docs/access.md](docs/access.md): inviting people, managing users and limits
- [AGENTS.md](AGENTS.md): commands, layout, rules and conventions
- [docs/architecture.md](docs/architecture.md): MVP scope and architecture
