"""
Discord bot that detects Goofish (Xianyu) listing links in a channel and
replies with the listing's photos, its description translated to English,
and the price converted to USD.
"""

import asyncio
import io
import os
import sys

import discord
from dotenv import load_dotenv

import goofish

load_dotenv()

XIANYU_YELLOW = 0xFFE60F
MAX_IMAGES = 20
MAX_FILE_BYTES = 9 * 1024 * 1024  # stay under Discord's 10 MB upload cap


def _require_token() -> str:
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        sys.exit("Error: DISCORD_TOKEN not set in environment or .env file")
    return token


def _extension_for(content_type: str) -> str:
    ext = content_type.split("/")[-1].split(";")[0].strip().lower()
    if ext in ("jpeg", "jpg"):
        return ".jpg"
    if ext in ("png", "gif", "webp"):
        return f".{ext}"
    return ".jpg"


def _format_price(cny: float | None, rate: float | None) -> str:
    if cny is None:
        return "unknown"
    yuan = f"¥{cny:,.2f}".removesuffix(".00")
    if rate is None:
        return yuan
    return f"{yuan}  (≈ ${cny * rate:,.2f} USD)"


async def _safe_translate(client, text: str) -> str:
    """Translate, falling back to the original text if the endpoint fails."""
    try:
        return await goofish.translate(client, text)
    except Exception as exc:
        print(f"[warn] translation failed: {exc}", file=sys.stderr)
        return text


async def download_images(client, urls: list[str]) -> list[tuple[bytes, str]]:
    images: list[tuple[bytes, str]] = []
    for url in urls[:MAX_IMAGES]:
        try:
            resp = await client.get(url)
        except Exception as exc:
            print(f"[warn] image request failed {url[:90]}: {exc}", file=sys.stderr)
            continue
        if resp.status_code != 200 or not resp.content:
            print(f"[warn] HTTP {resp.status_code} for {url[:90]}", file=sys.stderr)
            continue
        if len(resp.content) > MAX_FILE_BYTES:
            print(f"[warn] skipping oversized image {url[:90]}", file=sys.stderr)
            continue
        ext = _extension_for(resp.headers.get("content-type", "image/jpeg"))
        images.append((resp.content, f"image_{len(images) + 1}{ext}"))
    return images


class GoofishBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents)
        self.http_client = goofish.make_client()

    async def on_ready(self):
        print(f"Logged in as {self.user} ({self.user.id})")

    async def close(self):
        await self.http_client.aclose()
        await super().close()

    async def on_message(self, message: discord.Message):
        if message.author == self.user:
            return

        # Search direct content plus any forwarded message snapshots
        texts = [message.content or ""]
        for snapshot in getattr(message, "message_snapshots", []):
            texts.append(snapshot.content or "")

        seen: set[str] = set()
        urls: list[str] = []
        for text in texts:
            for url in goofish.LINK_PATTERN.findall(text):
                if url not in seen:
                    seen.add(url)
                    urls.append(url)

        for url in urls:
            await self._handle_listing(message, url)

    async def _safe_reply(self, message: discord.Message, text: str):
        try:
            await message.reply(text, mention_author=False)
        except discord.HTTPException as exc:
            print(f"[error] Could not send reply: {exc}", file=sys.stderr)

    async def _handle_listing(self, message: discord.Message, url: str):
        async with message.channel.typing():
            item_id = await goofish.resolve_item_id(self.http_client, url)
            if not item_id:
                print(f"[info] no item id in {url}", file=sys.stderr)
                return

            try:
                listing = await goofish.fetch_listing(self.http_client, item_id)
            except goofish.ListingGoneError:
                await self._safe_reply(
                    message, "⚠️ That Goofish listing doesn't exist or was deleted."
                )
                return
            except goofish.RateLimitedError:
                await self._safe_reply(
                    message,
                    "⚠️ Goofish is rate-limiting us right now — try again in a minute.",
                )
                return
            except Exception as exc:
                print(f"[error] fetch failed for {item_id}: {exc}", file=sys.stderr)
                await self._safe_reply(
                    message,
                    "⚠️ Couldn't fetch that Goofish listing — the API refused "
                    "the request.",
                )
                return

            title_en, desc_en, rate, images = await asyncio.gather(
                _safe_translate(self.http_client, listing.title),
                _safe_translate(self.http_client, listing.desc),
                goofish.cny_to_usd_rate(self.http_client),
                download_images(self.http_client, listing.image_urls),
            )

            embed = discord.Embed(
                title=(title_en or "Goofish listing")[:256],
                url=listing.url,
                description=desc_en[:4000],
                color=XIANYU_YELLOW,
            )
            embed.add_field(
                name="Price", value=_format_price(listing.price, rate), inline=True
            )
            if listing.seller:
                embed.add_field(name="Seller", value=listing.seller[:1024], inline=True)
            embed.set_footer(text=f"Goofish · {listing.item_id}")

            # First message: embed + first batch of photos; Discord allows
            # 10 files per message, so overflow goes in follow-up messages.
            batches = [images[i : i + 10] for i in range(0, len(images), 10)] or [[]]
            try:
                for i, batch in enumerate(batches):
                    files = [
                        discord.File(io.BytesIO(data), filename=name)
                        for data, name in batch
                    ]
                    if i == 0:
                        await message.reply(
                            embed=embed, files=files, mention_author=False
                        )
                    else:
                        await message.channel.send(files=files)
            except discord.HTTPException as exc:
                print(f"[error] Discord send failed: {exc}", file=sys.stderr)
                await self._safe_reply(
                    message, "⚠️ Fetched the listing but Discord rejected the upload."
                )


def main():
    token = _require_token()
    bot = GoofishBot()
    bot.run(token)


if __name__ == "__main__":
    main()
