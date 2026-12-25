"""テスト4: 株式分割調整・二重適用防止・データ取得失敗/NaN/0円誤爆ガード・テクニカル指標."""

from __future__ import annotations

from datetime import date, timedelta
import math

from src.market_data import DailyBar, compute_rsi, compute_sma


def test_stock_split_adjusts_shares_and_avg_cost_without_false_crash(build_engine) -> None:
    """1:2 株式分割発生時に株数2倍・平均取得単価1/2となり、見かけの大暴落や誤退場を起こさないこと."""
    d1 = date(2026, 1, 5)
    d2 = date(2026, 1, 6)
    d3 = date(2026, 1, 7)  # ここで 1:2 株式分割が発生し、株価が 10,000円 -> 5,100円 になる

    bars = {
        "7203.T": [
            DailyBar(d1, 10_000, 10_000, 10_000, 10_000, 1_000_000),
            DailyBar(d2, 10_000, 10_000, 10_000, 10_000, 1_000_000),
            # 1:2分割（実質 +2% 上昇しているのに生株価は 5,100円）
            DailyBar(d3, 5_050, 5_150, 5_000, 5_100, 2_200_000, stock_split=2.0),
        ],
        "285A.T": [
            DailyBar(d1, 1000, 1000, 1000, 1000, 500_000),
            DailyBar(d2, 1000, 1000, 1000, 1000, 500_000),
            DailyBar(d3, 1000, 1000, 1000, 1000, 500_000),
        ],
        "9432.T": [
            DailyBar(d1, 150, 150, 150, 150, 1_000_000),
            DailyBar(d2, 150, 150, 150, 150, 1_000_000),
            DailyBar(d3, 150, 150, 150, 150, 1_000_000),
        ],
    }
    engine = build_engine(bars)
    engine.init_season(as_of_date=d1)
    engine.daily_prepare(as_of_date=d1, skip_news=True)

    # d1 引け後に 7203.T を 70株（70万円）購入 → d2始値10,000円で約定
    engine.submit_orders(
        [{"ticker": "7203.T", "side": "BUY", "shares": 70, "reason": "分割前購入"}],
        as_of_date=d1,
    )
    day2 = engine.daily_prepare(as_of_date=d2, skip_news=True)
    assert day2["portfolio"]["positions"][0]["shares"] == 70
    assert day2["portfolio"]["positions"][0]["avg_cost"] == 10_000.0
    assert day2["portfolio"]["total_equity"] == 1_000_000.0

    # d3 に 1:2 分割発生 → 140株、平均取得単価5,000円、終値5,100円 → 評価額 714,000円（+14,000円の利益！）
    day3 = engine.daily_prepare(as_of_date=d3, skip_news=True)
    assert day3["status"] == "OK"
    assert day3["bankrupt"] is False
    assert len(day3["applied_splits"]) == 1
    assert day3["applied_splits"][0]["old_shares"] == 70
    assert day3["applied_splits"][0]["new_shares"] == 140
    assert day3["applied_splits"][0]["new_avg_cost"] == 5_000.0

    pos = day3["portfolio"]["positions"][0]
    assert pos["shares"] == 140
    assert pos["avg_cost"] == 5_000.0
    assert pos["market_value"] == 140 * 5_100.0
    assert pos["unrealized_pnl"] == 14_000.0
    assert day3["portfolio"]["total_equity"] == 1_014_000.0

    # テクニカル指標の前日比も分割調整され +2.0%（-49% の誤暴落にならない！）
    toyota_md = next(m for m in day3["market_data"] if m["ticker"] == "7203.T")
    assert toyota_md["change_pct"] == 2.0

    # d3 を再実行しても分割が二重適用されない（冪等性）
    day3_again = engine.daily_prepare(as_of_date=d3, skip_news=True)
    assert len(day3_again["applied_splits"]) == 0
    assert day3_again["portfolio"]["positions"][0]["shares"] == 140


def test_data_fetch_failure_and_nan_guard_never_marks_zero(build_engine) -> None:
    """yfinance エラーや NaN・0以下の値が返った場合でも株価0円誤爆＆誤退場にならないこと."""
    d1 = date(2026, 1, 5)
    d2 = date(2026, 1, 6)
    d3 = date(2026, 1, 7)

    bars = {
        "7203.T": [
            DailyBar(d1, 2000, 2000, 2000, 2000, 1_000_000),
            DailyBar(d2, 2000, 2000, 2000, 2000, 1_000_000),
            # d3 に NaN 終値・負の始値が混入した異常データ
            DailyBar(d3, -10.0, float("nan"), float("nan"), float("nan"), 0.0),
        ],
        "285A.T": [
            DailyBar(d1, 1000, 1000, 1000, 1000, 500_000),
            DailyBar(d2, 1000, 1000, 1000, 1000, 500_000),
            DailyBar(d3, 1000, 1000, 1000, 1000, 500_000),
        ],
        "9432.T": [
            DailyBar(d1, 150, 150, 150, 150, 1_000_000),
            DailyBar(d2, 150, 150, 150, 150, 1_000_000),
            DailyBar(d3, 150, 150, 150, 150, 1_000_000),
        ],
    }
    engine = build_engine(bars)
    engine.init_season(as_of_date=d1)
    engine.daily_prepare(as_of_date=d1, skip_news=True)

    # 7203.T を 70万円分（350株）購入
    engine.submit_orders(
        [{"ticker": "7203.T", "side": "BUY", "shares": 350, "reason": "ガード検証"}],
        as_of_date=d1,
    )
    engine.daily_prepare(as_of_date=d2, skip_news=True)

    # d3 で 7203.T が NaN を返しても、前回有効価格 2000円を維持し、退場せず警告を出す
    day3 = engine.daily_prepare(as_of_date=d3, skip_news=True)
    assert day3["status"] == "OK"
    assert day3["bankrupt"] is False
    assert day3["portfolio"]["total_equity"] == 1_000_000.0
    assert day3["portfolio"]["positions"][0]["last_price"] == 2000.0
    assert len(day3["price_warnings"]) == 1
    assert day3["price_warnings"][0]["ticker"] == "7203.T"


def test_technical_indicators_sma_and_rsi() -> None:
    closes = [100.0 + i for i in range(30)]
    assert compute_sma(closes, 5) == 127.0
    assert compute_sma(closes, 25) == 117.0
    assert compute_rsi(closes, 14) == 100.0

    falling = [200.0 - i for i in range(20)]
    assert compute_rsi(falling, 14) == 0.0

    # 期間不足時は None
    assert compute_sma([100.0, 101.0], 5) is None
    assert compute_rsi([100.0] * 10, 14) is None
