"""テスト1: 東証休場日・年末年始スキップおよび二重約定防止（冪等性）."""

from __future__ import annotations

from datetime import date

from src.calendar_jp import (
    get_market_closed_reason,
    is_tse_business_day,
    next_tse_business_day,
)
from src.market_data import DailyBar


def test_tse_calendar_weekends_holidays_and_new_year() -> None:
    # 土日
    assert not is_tse_business_day(date(2026, 1, 10))  # 土曜
    assert not is_tse_business_day(date(2026, 1, 11))  # 日曜
    assert "土曜日" in (get_market_closed_reason(date(2026, 1, 10)) or "")

    # 年末年始（12/31〜1/3）
    for d in (
        date(2025, 12, 31),
        date(2026, 1, 1),
        date(2026, 1, 2),
        date(2026, 1, 3),
    ):
        assert not is_tse_business_day(d), f"{d} は年末年始休場であるべき"
        assert "年末年始" in (get_market_closed_reason(d) or "")

    # 日本の祝日（2026-01-12 成人の日）
    assert not is_tse_business_day(date(2026, 1, 12))
    assert "祝日" in (get_market_closed_reason(date(2026, 1, 12)) or "")

    # 通常営業日（2026-01-05 月曜・大発会）
    assert is_tse_business_day(date(2026, 1, 5))
    assert next_tse_business_day(date(2025, 12, 30)) == date(2026, 1, 5)
    assert next_tse_business_day(date(2026, 1, 9)) == date(2026, 1, 13)  # 三連休スキップ


def test_daily_prepare_skips_market_closed_days(build_engine) -> None:
    bars = {
        "7203.T": [DailyBar(date(2026, 1, 5), 2000, 2050, 1980, 2020, 1_000_000)],
        "285A.T": [DailyBar(date(2026, 1, 5), 1500, 1550, 1480, 1520, 500_000)],
        "9432.T": [DailyBar(date(2026, 1, 5), 150, 152, 149, 151, 2_000_000)],
    }
    engine = build_engine(bars)
    engine.init_season(as_of_date=date(2025, 12, 30))

    # 大晦日・三が日・祝日・土日はすべて MARKET_CLOSED で安全スキップ
    for closed_day in (
        date(2025, 12, 31),
        date(2026, 1, 1),
        date(2026, 1, 2),
        date(2026, 1, 3),
        date(2026, 1, 10),
        date(2026, 1, 12),
    ):
        res = engine.daily_prepare(as_of_date=closed_day, skip_news=True)
        assert res["status"] == "MARKET_CLOSED"
        assert res["timezone"] == "Asia/Tokyo"


def test_daily_prepare_idempotency_prevents_double_execution(build_engine) -> None:
    d1 = date(2026, 1, 5)  # 月曜
    d2 = date(2026, 1, 6)  # 火曜
    bars = {
        "7203.T": [
            DailyBar(d1, 2000, 2050, 1980, 2000, 1_000_000),
            DailyBar(d2, 2100, 2150, 2080, 2120, 1_200_000),
        ],
        "285A.T": [
            DailyBar(d1, 1000, 1020, 990, 1000, 500_000),
            DailyBar(d2, 1010, 1030, 1000, 1020, 520_000),
        ],
        "9432.T": [
            DailyBar(d1, 150, 152, 149, 150, 2_000_000),
            DailyBar(d2, 151, 153, 150, 152, 2_100_000),
        ],
    }
    engine = build_engine(bars)
    engine.init_season(as_of_date=d1)
    engine.daily_prepare(as_of_date=d1, skip_news=True)

    # d1 引け後に 7203.T を100株買い注文
    sub = engine.submit_orders(
        [{"ticker": "7203.T", "side": "BUY", "shares": 100, "reason": "テスト買い"}],
        as_of_date=d1,
    )
    assert sub["accepted_count"] == 1
    assert sub["target_exec_date"] == d2.isoformat()

    # d2 で1回目の daily-prepare → 始値2100円で100株約定
    first = engine.daily_prepare(as_of_date=d2, skip_news=True)
    assert first["status"] == "OK"
    assert not first["already_prepared"]
    assert len(first["executions"]) == 1
    assert first["executions"][0]["filled_shares"] == 100
    assert first["executions"][0]["fill_price"] == 2100.0
    assert first["portfolio"]["cash"] == 1_000_000.0 - 210_000.0

    # d2 で2回目の daily-prepare → 二重約定は一切起きず現金も株数も同一
    second = engine.daily_prepare(as_of_date=d2, skip_news=True)
    assert second["status"] == "OK"
    assert second["already_prepared"] is True
    assert len(second["executions"]) == 0
    assert second["portfolio"]["cash"] == 790_000.0
    assert second["portfolio"]["positions"][0]["shares"] == 100

    with engine.db.connect() as conn:
        trades = engine.db.get_trades(conn, 1)
        snapshots = engine.db.get_daily_snapshots(conn, 1)
    assert len(trades) == 1
    assert len([s for s in snapshots if s["snapshot_date"] == d2.isoformat()]) == 1
