"""東証ティッカー・ウォッチリスト・注文入力の厳格なバリデーションモジュール."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
from typing import Any

# 東証ティッカー: 先頭数字 + 英大文字または数字3文字 + ".T"
# 例: 7203.T（トヨタ）, 285A.T（キオクシア）, 9984.T（ソフトバンクG）
TSE_TICKER_PATTERN = re.compile(r"^[0-9][0-9A-Z]{3}\.T$")

MAX_WATCHLIST_SIZE = 100
MAX_ORDERS_PER_SUBMIT = 50
MAX_REASON_LEN = 300


@dataclass(frozen=True)
class WatchlistStock:
    """ウォッチリスト内の1銘柄."""

    ticker: str
    name: str
    sector: str = ""
    note: str = ""


@dataclass(frozen=True)
class OrderRequest:
    """検証済みの売買注文リクエスト."""

    ticker: str
    side: str  # "BUY" | "SELL"
    shares: int | None = None
    budget_yen: float | None = None
    reason: str = ""


def validate_tse_ticker(raw_ticker: Any) -> str:
    """東証ティッカー形式を検証して正規化（大文字化）して返す."""
    if not isinstance(raw_ticker, str):
        raise ValueError("ティッカーは文字列で指定してください")
    normalized = raw_ticker.strip().upper()
    if len(normalized) > 10 or not TSE_TICKER_PATTERN.match(normalized):
        raise ValueError(
            f"東証の日本株ティッカー形式ではありません（例: 7203.T, 285A.T）: {raw_ticker}"
        )
    return normalized


def is_valid_positive_price(value: Any) -> bool:
    """価格が有限かつ正の数であるかを検証する（NaN / Inf / 0以下を排除）."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value)) and float(value) > 0.0


def sanitize_text_field(raw: Any, max_len: int = MAX_REASON_LEN) -> str:
    """制御文字を除去し、文字数上限を適用した安全なプレーンテキストを返す."""
    if raw is None:
        return ""
    text = str(raw)
    # 制御文字（改行・タブ含む）をスペースに置換し、不可視制御文字を除去
    cleaned = re.sub(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e]", " ", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len]
    return cleaned


def load_watchlist(watchlist_path: Path) -> list[WatchlistStock]:
    """user_data/watchlist.json を安全に読み込み、全銘柄を検証して返す."""
    if not watchlist_path.exists():
        raise FileNotFoundError(
            f"ウォッチリストが見つかりません: {watchlist_path} "
            "（user_data/watchlist.example.json をコピーするか初期セットアップを実行してください）"
        )
    # ファイルサイズ上限（1MB）で極端な異常ファイルを拒否
    if watchlist_path.stat().st_size > 1_048_576:
        raise ValueError("watchlist.json のファイルサイズが上限（1MB）を超えています")

    raw_data = json.loads(watchlist_path.read_text(encoding="utf-8"))
    if isinstance(raw_data, dict):
        items = raw_data.get("stocks")
    elif isinstance(raw_data, list):
        items = raw_data
    else:
        raise ValueError("watchlist.json はオブジェクト（stocks配列）または配列である必要があります")

    if not isinstance(items, list) or len(items) == 0:
        raise ValueError("watchlist.json に有効な銘柄が1件も含まれていません")
    if len(items) > MAX_WATCHLIST_SIZE:
        raise ValueError(f"ウォッチリストは最大{MAX_WATCHLIST_SIZE}銘柄までです")

    stocks: list[WatchlistStock] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("watchlist.json の各要素はオブジェクトである必要があります")
        ticker = validate_tse_ticker(item.get("ticker"))
        if ticker in seen:
            continue
        seen.add(ticker)
        name = sanitize_text_field(item.get("name") or ticker, max_len=80)
        sector = sanitize_text_field(item.get("sector") or "", max_len=60)
        note = sanitize_text_field(item.get("note") or "", max_len=160)
        stocks.append(WatchlistStock(ticker=ticker, name=name, sector=sector, note=note))
    return stocks


def parse_order_requests(raw_payload: Any) -> list[OrderRequest]:
    """submit-orders で受け取った注文JSONを厳密にパース・構文検証する."""
    if isinstance(raw_payload, dict) and "orders" in raw_payload:
        order_items = raw_payload["orders"]
    elif isinstance(raw_payload, list):
        order_items = raw_payload
    else:
        raise ValueError("注文JSONは配列、または {\"orders\": [...]} 形式で指定してください")

    if not isinstance(order_items, list):
        raise ValueError("orders は配列である必要があります")
    if len(order_items) > MAX_ORDERS_PER_SUBMIT:
        raise ValueError(f"1回に提出できる注文は最大{MAX_ORDERS_PER_SUBMIT}件です")

    parsed: list[OrderRequest] = []
    for idx, item in enumerate(order_items):
        if not isinstance(item, dict):
            raise ValueError(f"注文[{idx}]がオブジェクトではありません")

        ticker = validate_tse_ticker(item.get("ticker"))
        raw_side = item.get("side")
        if not isinstance(raw_side, str):
            raise ValueError(f"注文[{idx}]の side は BUY または SELL を指定してください")
        side = raw_side.strip().upper()
        if side not in ("BUY", "SELL"):
            raise ValueError(f"注文[{idx}]の side が不正です（BUY/SELLのみ許可）: {raw_side}")

        raw_shares = item.get("shares")
        raw_budget = item.get("budget_yen")
        shares: int | None = None
        budget_yen: float | None = None

        if raw_shares is not None:
            if isinstance(raw_shares, bool) or not isinstance(raw_shares, int):
                raise ValueError(f"注文[{idx}]の shares は正の整数で指定してください")
            if raw_shares <= 0:
                raise ValueError(f"注文[{idx}]の shares は1以上の整数で指定してください")
            shares = raw_shares

        if raw_budget is not None:
            if isinstance(raw_budget, bool) or not isinstance(raw_budget, (int, float)):
                raise ValueError(f"注文[{idx}]の budget_yen は正の数値で指定してください")
            if not math.isfinite(float(raw_budget)) or float(raw_budget) <= 0.0:
                raise ValueError(f"注文[{idx}]の budget_yen は正の数値で指定してください")
            budget_yen = float(raw_budget)

        if side == "BUY":
            if shares is None and budget_yen is None:
                raise ValueError(
                    f"注文[{idx}] (BUY) は shares または budget_yen のいずれかが必須です"
                )
            if shares is not None and budget_yen is not None:
                raise ValueError(
                    f"注文[{idx}] (BUY) は shares と budget_yen を同時に指定できません"
                )
        else:
            if shares is None:
                raise ValueError(f"注文[{idx}] (SELL) は shares（正の整数）が必須です")
            if budget_yen is not None:
                raise ValueError(f"注文[{idx}] (SELL) では budget_yen は指定できません")

        reason = sanitize_text_field(item.get("reason") or "", max_len=MAX_REASON_LEN)
        parsed.append(
            OrderRequest(
                ticker=ticker,
                side=side,
                shares=shares,
                budget_yen=budget_yen,
                reason=reason,
            )
        )
    return parsed
