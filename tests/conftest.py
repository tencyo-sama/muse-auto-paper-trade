"""pytest 共通フィクスチャと架空市場データプロバイダ."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
from typing import Any

import pytest

from src.config import AppPaths
from src.engine import PaperTradeEngine
from src.market_data import DailyBar, SplitEvent, StockHistoryResult
from src.validators import WatchlistStock


class FakeMarketDataProvider:
    """テスト・ドライラン用のインメモリ架空株価プロバイダ（未来データ遮断付き）."""

    def __init__(
        self,
        bars_by_ticker: dict[str, list[DailyBar]] | None = None,
        errors_by_ticker: dict[str, str] | None = None,
    ) -> None:
        self.bars_by_ticker: dict[str, list[DailyBar]] = bars_by_ticker or {}
        self.errors_by_ticker: dict[str, str] = errors_by_ticker or {}

    def get_stock_history(
        self,
        ticker: str,
        as_of_date: date,
        lookback_days: int = 90,
    ) -> StockHistoryResult:
        if ticker in self.errors_by_ticker:
            return StockHistoryResult(ticker=ticker, error=self.errors_by_ticker[ticker])

        raw_bars = self.bars_by_ticker.get(ticker, [])
        # ルックアヘッド防止: as_of_date 以前のデータのみ返却
        filtered = [b for b in raw_bars if b.bar_date <= as_of_date]
        filtered.sort(key=lambda b: b.bar_date)
        splits = [
            SplitEvent(split_date=b.bar_date, ratio=b.stock_split)
            for b in filtered
            if b.stock_split > 0 and abs(b.stock_split - 1.0) > 1e-9
        ]
        return StockHistoryResult(ticker=ticker, bars=filtered, splits=splits)


class DummyNewsProvider:
    """オフラインテスト用ダミーニュースプロバイダ."""

    def fetch(self, watchlist: list[WatchlistStock]) -> dict[str, Any]:
        return {
            "market": [
                {
                    "title": "東京株式市場は堅調に推移（テスト用ニュース）",
                    "source": "TestWire",
                    "published_at": "2026-01-05",
                }
            ],
            "stocks": {},
            "warnings": [],
        }


def make_test_paths(tmp_path: Path, stocks: list[dict[str, str]] | None = None) -> AppPaths:
    """テスト用一時ワークスペースと watchlist.json を準備する."""
    paths = AppPaths.from_base_dir(tmp_path)
    paths.ensure_user_data_dir()
    watchlist_stocks = stocks or [
        {"ticker": "7203.T", "name": "トヨタ自動車", "sector": "自動車", "note": ""},
        {"ticker": "285A.T", "name": "キオクシアホールディングス", "sector": "半導体", "note": ""},
        {"ticker": "9432.T", "name": "日本電信電話", "sector": "通信", "note": ""},
    ]
    paths.watchlist_path.write_text(
        json.dumps({"stocks": watchlist_stocks}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return paths


@pytest.fixture
def build_engine(tmp_path: Path):
    """FakeMarketDataProvider 注入済み PaperTradeEngine ファクトリ."""

    def _factory(
        bars_by_ticker: dict[str, list[DailyBar]],
        errors_by_ticker: dict[str, str] | None = None,
        stocks: list[dict[str, str]] | None = None,
    ) -> PaperTradeEngine:
        paths = make_test_paths(tmp_path, stocks=stocks)
        provider = FakeMarketDataProvider(
            bars_by_ticker=bars_by_ticker,
            errors_by_ticker=errors_by_ticker,
        )
        return PaperTradeEngine(
            paths=paths,
            market_provider=provider,
            news_provider=DummyNewsProvider(),
        )

    return _factory
