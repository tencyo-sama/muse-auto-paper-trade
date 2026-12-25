"""公開ニュースRSS取得・サニタイズモジュール.

セキュリティ対策:
- 取得先は Google News Japan RSS (HTTPS) のみに固定（SSRF防止・掲示板等のUGC非取得）
- defusedxml によるXXE/DTD完全無効化パース
- HTMLタグ除去・制御文字除去・1見出し100文字制限
"""

from __future__ import annotations

import html
import re
from typing import Any, Protocol
from urllib.error import URLError
from urllib.parse import quote_plus
from urllib.request import Request, urlopen

import defusedxml.ElementTree as SafeET

from src.config import (
    NEWS_HTTP_TIMEOUT_SEC,
    NEWS_MAX_HEADLINE_LEN,
    NEWS_MAX_ITEMS_PER_QUERY,
    NEWS_MAX_RESPONSE_BYTES,
)
from src.validators import WatchlistStock

GOOGLE_NEWS_RSS_BASE = "https://news.google.com/rss/search"
USER_AGENT = "muse-auto-paper-trade/0.1 (RSS Headline Reader)"

# 不特定多数UGC（掲示板・個人ブログ・SNSまとめ系）の配信元を除外する簡易ガード
BLOCKED_UGC_KEYWORDS = (
    "5ちゃんねる",
    "2ちゃんねる",
    "yahoo!ファイナンス掲示板",
    "掲示板",
    "まとめ",
    "twitter",
    "x.com",
    "note.com",
)

HTML_TAG_RE = re.compile(r"<[^>]*>")
CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\ufeff]")
WHITESPACE_RE = re.compile(r"\s+")


class NewsProvider(Protocol):
    """ニュース取得プロバイダのプロトコル（テスト差し替え用）."""

    def fetch(self, watchlist: list[WatchlistStock]) -> dict[str, Any]:
        ...


def sanitize_headline(raw_text: str, max_len: int = NEWS_MAX_HEADLINE_LEN) -> str:
    """HTMLタグ除去・制御文字除去・1見出し100文字制限を適用した安全な見出しを返す."""
    if not raw_text:
        return ""
    # HTMLエンティティをアンエスケープ前後で2回タグ除去して二重エンコードタグも無害化
    text = HTML_TAG_RE.sub(" ", str(raw_text))
    text = html.unescape(text)
    text = HTML_TAG_RE.sub(" ", text)
    text = CONTROL_CHAR_RE.sub(" ", text)
    text = WHITESPACE_RE.sub(" ", text).strip()
    if len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text


def parse_rss_headlines(
    xml_bytes: bytes,
    max_items: int = NEWS_MAX_ITEMS_PER_QUERY,
) -> list[dict[str, str]]:
    """RSS XMLを defusedxml で安全にパースし、サニタイズ済み見出しリストを返す."""
    if not xml_bytes:
        return []
    root = SafeET.fromstring(
        xml_bytes,
        forbid_dtd=True,
        forbid_entities=True,
        forbid_external=True,
    )
    items: list[dict[str, str]] = []

    for item in root.findall(".//item"):
        title_el = item.find("title")
        pub_el = item.find("pubDate")
        source_el = item.find("source")

        raw_title = title_el.text if (title_el is not None and title_el.text) else ""
        raw_source = source_el.text if (source_el is not None and source_el.text) else ""
        raw_pub = pub_el.text if (pub_el is not None and pub_el.text) else ""

        source_clean = sanitize_headline(raw_source, max_len=40)
        title_clean = sanitize_headline(raw_title, max_len=NEWS_MAX_HEADLINE_LEN)
        pub_clean = sanitize_headline(raw_pub, max_len=40)

        if not title_clean:
            continue

        # 掲示板等の不特定多数UGCらしきソースを除外
        lower_check = f"{source_clean} {title_clean}".lower()
        if any(kw in lower_check for kw in BLOCKED_UGC_KEYWORDS):
            continue

        items.append(
            {
                "title": title_clean,
                "source": source_clean,
                "published_at": pub_clean,
            }
        )
        if len(items) >= max_items:
            break

    return items


def _fetch_google_news_rss(query: str, max_items: int) -> list[dict[str, str]]:
    """Google News Japan RSS から安全にXMLを取得してパースする."""
    encoded_q = quote_plus(query)
    url = f"{GOOGLE_NEWS_RSS_BASE}?q={encoded_q}&hl=ja&gl=JP&ceid=JP:ja"
    if not url.startswith("https://news.google.com/rss/"):
        raise ValueError("許可されていないニュース取得URLです")

    req = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(req, timeout=NEWS_HTTP_TIMEOUT_SEC) as resp:  # noqa: S310
        raw_bytes = resp.read(NEWS_MAX_RESPONSE_BYTES + 1)
        if len(raw_bytes) > NEWS_MAX_RESPONSE_BYTES:
            raw_bytes = raw_bytes[:NEWS_MAX_RESPONSE_BYTES]
    return parse_rss_headlines(raw_bytes, max_items=max_items)


def fetch_market_and_stock_news(
    watchlist: list[WatchlistStock],
    max_market_items: int = 5,
    max_stock_items: int = NEWS_MAX_ITEMS_PER_QUERY,
) -> dict[str, Any]:
    """日本株市場全体とウォッチリスト銘柄の最新ニュース見出しを取得する."""
    warnings: list[str] = []
    market_news: list[dict[str, str]] = []
    stock_news: dict[str, list[dict[str, str]]] = {}

    try:
        market_news = _fetch_google_news_rss(
            "日経平均 OR 東京株式市場 OR 東証",
            max_items=max_market_items,
        )
    except (URLError, TimeoutError, ValueError, Exception) as exc:
        warnings.append(f"市場ニュース取得をスキップしました: {type(exc).__name__}")

    for stock in watchlist:
        code = stock.ticker.replace(".T", "")
        query = f"{stock.name} 株価 OR {code}"
        try:
            headlines = _fetch_google_news_rss(query, max_items=max_stock_items)
            if headlines:
                stock_news[stock.ticker] = headlines
        except (URLError, TimeoutError, ValueError, Exception) as exc:
            warnings.append(
                f"{stock.ticker} のニュース取得をスキップしました: {type(exc).__name__}"
            )

    return {
        "market": market_news,
        "stocks": stock_news,
        "warnings": warnings,
    }
