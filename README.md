# Main_Project

An AI platform that tests websites. `BUILD.md` is the plan and `PROGRESS.md` shows what is done.

## Set up

1. `cd backend && uv sync && uv run playwright install chromium`
2. Copy `.env.example` to `.env` and fill in the LLM settings.

## AI explorer (optional)

It finds pages that open only from menus or buttons. It needs Docker. Without it, the basic explorer
follows the links of the site.

1. In `.env`, set `GATEWAY_TOKEN` to a long random text and `GATEWAY_URL=http://127.0.0.1:8090`.
2. In the main folder, run `docker compose up --build --detach`.

A website on your own computer must listen on all addresses (`0.0.0.0`), or Docker cannot reach it.

## Check everything

`./scripts/verify.sh`, with Docker running.
