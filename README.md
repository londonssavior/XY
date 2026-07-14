# goofish-discord-bot

Paste a [Goofish](https://www.goofish.com) (闲鱼 / Xianyu) listing link in a
channel and the bot replies with the listing's photos, the description
translated to English, and the price converted to USD.

Supported link formats:

- `https://www.goofish.com/item?id=…` (also `m.` / `h5.` subdomains)
- `https://m.tb.cn/h.…` short links from app share text

## Setup

1. Create a bot at the [Discord developer portal](https://discord.com/developers/applications):
   - **Bot** tab → enable **Message Content Intent**, copy the token.
   - **OAuth2 → URL Generator** → scope `bot`, permissions *Send Messages*,
     *Attach Files*, *Embed Links* → open the URL to invite it to your server.
2. Install and configure:

   ```sh
   python3 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   cp .env.example .env   # then paste your token into .env
   ```

3. Run it:

   ```sh
   .venv/bin/python bot.py
   ```

## Deploying

The bot only makes outbound connections (Discord gateway + Goofish API) — no
ports, no disk, no database. Any host that keeps a small container alive works;
avoid "web service" tiers that expect an HTTP port and health checks.

### Railway

1. Push this repo to GitHub.
2. On [railway.com](https://railway.com): **New Project → Deploy from GitHub
   repo** → pick the repo. The included `railway.json` makes it build from the
   `Dockerfile` and restart on failure.
3. In the service's **Variables** tab, add `DISCORD_TOKEN`.
4. Deploy — the logs should show `Logged in as <your bot>`. Don't generate a
   public domain; the bot doesn't serve HTTP.

### Docker (any VPS or container host)

With your token in `.env` (see Setup above):

```sh
docker compose up -d --build
```

Or without compose:

```sh
docker build -t goofish-discord-bot .
docker run -d --name goofish-discord-bot --restart unless-stopped \
  --env-file .env goofish-discord-bot
```

Either way, check the logs once after deploying: cloud/datacenter IPs are
sometimes treated more strictly by Goofish's anti-bot wall than residential
ones. The bot replies with a "rate-limited, try again" message when that
happens rather than crashing.

## How it works

- Listing data comes from Goofish's mtop h5 API
  (`mtop.taobao.idle.pc.detail`), which needs a `_m_h5_tk` cookie token +
  md5 sign handshake — see `goofish.py`. No Goofish account required.
- Translation uses Google Translate's free web endpoint; if it's ever
  unavailable the bot falls back to the original Chinese text.
- CNY→USD rate comes from [open.er-api.com](https://www.exchangerate-api.com)
  and is cached for 6 hours.
