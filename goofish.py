"""
Goofish (Xianyu) listing fetcher, plus translation and CNY->USD helpers.

The item detail comes from Goofish's public mtop h5 API, which uses a
token-and-sign handshake: the first request gets rejected with
FAIL_SYS_TOKEN_EMPTY but sets a `_m_h5_tk` cookie; subsequent requests
sign md5(token&timestamp&appKey&data) and succeed. The token lives in the
client's cookie jar, so reuse one httpx.AsyncClient across calls.
"""

import hashlib
import json
import re
import time
from dataclasses import dataclass

import httpx

APP_KEY = "34839810"
DETAIL_API = "mtop.taobao.idle.pc.detail"
DETAIL_URL = f"https://h5api.m.goofish.com/h5/{DETAIL_API}/1.0/"

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
}

MTOP_HEADERS = {
    "Origin": "https://www.goofish.com",
    "Referer": "https://www.goofish.com/",
}

# Full goofish.com item links and m.tb.cn short links from app share text
LINK_PATTERN = re.compile(
    r"https?://(?:(?:www|m|h5|pages)\.)?goofish\.com/[^\s<>\"']+"
    r"|https?://m\.tb\.cn/[^\s<>\"']+",
    re.IGNORECASE,
)
_ID_PATTERN = re.compile(r"[?&](?:id|itemId)=(\d+)", re.IGNORECASE)


class GoofishError(Exception):
    """The Goofish API refused or returned no usable listing."""


class ListingGoneError(GoofishError):
    """The listing does not exist or was deleted."""


class RateLimitedError(GoofishError):
    """Alibaba's anti-bot wall (RGV587) — retry later."""


@dataclass
class Listing:
    item_id: str
    title: str
    desc: str
    price: float | None
    image_urls: list[str]
    seller: str

    @property
    def url(self) -> str:
        return f"https://www.goofish.com/item?id={self.item_id}"


def make_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers=BROWSER_HEADERS, timeout=20, follow_redirects=True
    )


async def resolve_item_id(client: httpx.AsyncClient, url: str) -> str | None:
    """Pull the numeric item id out of a listing URL, following short links."""
    m = _ID_PATTERN.search(url)
    if m:
        return m.group(1)
    # Short link (m.tb.cn): follow it, then check the final URL and the
    # `var url = '...'` redirect embedded in the landing page's JS.
    try:
        resp = await client.get(url)
    except httpx.HTTPError:
        return None
    m = _ID_PATTERN.search(str(resp.url))
    if m:
        return m.group(1)
    js = re.search(r"var url = '([^']+)'", resp.text)
    if js:
        m = _ID_PATTERN.search(js.group(1))
        if m:
            return m.group(1)
    return None


def _sign(token: str, t: str, data: str) -> str:
    return hashlib.md5(f"{token}&{t}&{APP_KEY}&{data}".encode()).hexdigest()


def _parse_price(raw) -> float | None:
    try:
        return float(str(raw).replace(",", ""))
    except (TypeError, ValueError):
        return None


async def fetch_listing(client: httpx.AsyncClient, item_id: str) -> Listing:
    # First call on a fresh client: visit the site once like a browser would,
    # picking up baseline cookies — makes the anti-spider check less trigger-happy.
    if not client.cookies:
        try:
            await client.get("https://www.goofish.com/")
        except httpx.HTTPError:
            pass

    data = json.dumps({"itemId": item_id}, separators=(",", ":"))
    body = {}
    ret = ""
    for _ in range(3):
        token_cookie = client.cookies.get("_m_h5_tk") or ""
        token = token_cookie.split("_")[0]
        t = str(int(time.time() * 1000))
        params = {
            "jsv": "2.7.2",
            "appKey": APP_KEY,
            "t": t,
            "sign": _sign(token, t, data),
            "v": "1.0",
            "type": "originaljson",
            "accountSite": "xianyu",
            "dataType": "json",
            "timeout": "20000",
            "api": DETAIL_API,
            "sessionOption": "AutoLoginOnly",
            "spm_cnt": "a21ybx.item.0.0",
        }
        resp = await client.post(
            DETAIL_URL, params=params, data={"data": data}, headers=MTOP_HEADERS
        )
        body = resp.json()
        ret = body.get("ret", [""])[0]
        if ret.startswith("SUCCESS"):
            break
        if "TOKEN" not in ret:  # not the token handshake -> real failure
            if "ITEM_DEL_NOT_FOUND" in ret:
                raise ListingGoneError(ret)
            if ret.startswith("RGV587"):
                raise RateLimitedError(ret)
            raise GoofishError(ret)
    else:
        raise GoofishError(f"token handshake kept failing: {ret}")

    item = body.get("data", {}).get("itemDO") or {}
    if not item:
        raise GoofishError("API succeeded but returned no item data")

    title = (item.get("title") or "").strip()
    desc = (item.get("desc") or "").strip()
    # Goofish derives the title from the first line of the description;
    # drop the duplicate so the embed doesn't say everything twice.
    if title and desc.startswith(title):
        desc = desc[len(title):].lstrip()

    images = [
        info["url"].replace("http://", "https://", 1)
        for info in item.get("imageInfos", [])
        if info.get("url")
    ]
    seller = (body.get("data", {}).get("sellerDO") or {}).get("nick") or ""

    return Listing(
        item_id=item_id,
        title=title,
        desc=desc,
        price=_parse_price(item.get("soldPrice")),
        image_urls=images,
        seller=seller,
    )


async def translate(client: httpx.AsyncClient, text: str) -> str:
    """Translate Chinese text to English via Google's free web endpoint."""
    text = text.strip()
    if not text:
        return text
    resp = await client.get(
        "https://translate.googleapis.com/translate_a/single",
        params={
            "client": "gtx",
            "sl": "zh-CN",
            "tl": "en",
            "dt": "t",
            "q": text[:3000],
        },
    )
    resp.raise_for_status()
    segments = resp.json()[0] or []
    return "".join(seg[0] for seg in segments if seg and seg[0])


_fx_cache: tuple[float, float] | None = None  # (rate, fetched_at)
_FX_TTL = 6 * 3600


async def cny_to_usd_rate(client: httpx.AsyncClient) -> float | None:
    """Current CNY->USD rate, cached for a few hours. None if unavailable."""
    global _fx_cache
    now = time.time()
    if _fx_cache and now - _fx_cache[1] < _FX_TTL:
        return _fx_cache[0]
    try:
        resp = await client.get("https://open.er-api.com/v6/latest/CNY")
        rate = float(resp.json()["rates"]["USD"])
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return _fx_cache[0] if _fx_cache else None
    _fx_cache = (rate, now)
    return rate
