"""テスト2・3: 翌営業日始値約定・未来予知防止・ギャップアップ縮小/キャンセル・70%上限・空売り/現金超過拒否."""

from __future__ import annotations

from datetime import date

from src.market_data import DailyBar


def test_no_lookahead_and_next_business_day_open_execution(build_engine) -> None:
    """当日引け後に出した注文が当日始値で約定されないこと（未来予知の構造的防止）."""
    d1 = date(2026, 1, 5)
    d2 = date(2026, 1, 6)
    bars = {
        "7203.T": [
            DailyBar(d1, 2000, 2100, 1990, 2050, 1_000_000),
            DailyBar(d2, 2200, 2250, 2180, 2240, 1_100_000),
        ],
        "285A.T": [
            DailyBar(d1, 1000, 1050, 990, 1000, 500_000),
            DailyBar(d2, 1050, 1080, 1040, 1070, 600_000),
        ],
        "9432.T": [
            DailyBar(d1, 150, 152, 149, 150, 2_000_000),
            DailyBar(d2, 150, 153, 149, 152, 2_000_000),
        ],
    }
    engine = build_engine(bars)
    engine.init_season(as_of_date=d1)
    engine.daily_prepare(as_of_date=d1, skip_news=True)

    # 英字混じりティッカー 285A.T を budget_yen 指定で注文
    sub = engine.submit_orders(
        [{"ticker": "285A.T", "side": "BUY", "budget_yen": 210_000, "reason": "英字コードテスト"}],
        as_of_date=d1,
    )
    assert sub["accepted_count"] == 1
    assert sub["target_exec_date"] == d2.isoformat()

    # 同日 d1 にもう一度 daily-prepare しても d1 の始値(1000円)では絶対に約定しない
    same_day = engine.daily_prepare(as_of_date=d1, skip_news=True)
    assert len(same_day["executions"]) == 0
    assert same_day["portfolio"]["cash"] == 1_000_000.0

    # 翌営業日 d2 の daily-prepare で初めて d2 始値(1050円)で約定（210,000 / 1050 = 200株）
    next_day = engine.daily_prepare(as_of_date=d2, skip_news=True)
    assert len(next_day["executions"]) == 1
    ex = next_day["executions"][0]
    assert ex["ticker"] == "285A.T"
    assert ex["status"] == "FILLED"
    assert ex["filled_shares"] == 200
    assert ex["fill_price"] == 1050.0
    assert next_day["portfolio"]["cash"] == 1_000_000.0 - 210_000.0
    # 時価評価は d2 終値(1070円)
    pos = next_day["portfolio"]["positions"][0]
    assert pos["last_price"] == 1070.0
    assert pos["market_value"] == 200 * 1070.0


def test_gap_up_partial_fill_and_cancel_when_insufficient_cash(build_engine) -> None:
    """翌営業日始値ギャップアップ時: 買える最大株数に縮小、1株も買えなければキャンセル＋理由記録."""
    d1 = date(2026, 1, 5)
    d2 = date(2026, 1, 6)
    d3 = date(2026, 1, 7)
    bars = {
        "7203.T": [
            DailyBar(d1, 2000, 2000, 2000, 2000, 1_000_000),
            # 翌朝に 2000円 -> 4000円 へ2倍ギャップアップ！
            DailyBar(d2, 4000, 4050, 3950, 4000, 1_500_000),
            DailyBar(d3, 4000, 4050, 3950, 4000, 1_500_000),
        ],
        "285A.T": [
            DailyBar(d1, 5000, 5000, 5000, 5000, 500_000),
            DailyBar(d2, 5000, 5000, 5000, 5000, 500_000),
            # d3 に1株あたり残り現金を超える超ギャップアップ（残り現金 2,000円 < 始値 20,000円）
            DailyBar(d3, 20_000, 20_000, 20_000, 20_000, 500_000),
        ],
        "9432.T": [
            DailyBar(d1, 1000, 1000, 1000, 1000, 1_000_000),
            DailyBar(d2, 1000, 1000, 1000, 1000, 1_000_000),
            DailyBar(d3, 1000, 1000, 1000, 1000, 1_000_000),
        ],
    }
    engine = build_engine(bars)
    engine.init_season(as_of_date=d1)
    engine.daily_prepare(as_of_date=d1, skip_news=True)

    # まず現金の大半を別銘柄と 7203.T に振り分けてギャップアップ縮小を検証:
    # 9432.T に 600,000円（600株）、7203.T に 200株（d1終値2000円想定=400,000円、現金ちょうど100万円）
    sub1 = engine.submit_orders(
        [
            {"ticker": "9432.T", "side": "BUY", "shares": 600, "reason": "主力"},
            {"ticker": "7203.T", "side": "BUY", "shares": 200, "reason": "ギャップアップ縮小テスト"},
        ],
        as_of_date=d1,
    )
    assert sub1["accepted_count"] == 2

    # d2 朝: 9432.T は 1000円 x 600株 = 600,000円約定（残り現金 400,000円）
    # 7203.T は 4000円へギャップアップしたため 200株(80万円)は買えず、現金で買える最大100株に縮小約定！
    day2 = engine.daily_prepare(as_of_date=d2, skip_news=True)
    by_ticker = {e["ticker"]: e for e in day2["executions"]}
    assert by_ticker["9432.T"]["status"] == "FILLED"
    assert by_ticker["7203.T"]["status"] == "PARTIAL_FILLED"
    assert by_ticker["7203.T"]["filled_shares"] == 100
    assert "現金不足" in by_ticker["7203.T"]["note"]
    assert day2["portfolio"]["cash"] == 0.0

    # d2 引け後: 9432.T を 5株売って現金 5,000円を確保する代わりに、直接別ケースで「1株も買えずキャンセル」を検証
    # まず 9432.T を5株売却（d3始値1000円 -> 現金5,000円）と同時に 285A.T を1株買い注文するテストのため、
    # 先に現金を 5,000円 状態にする（テスト用シナリオとして d2に9432.Tを5株売却できないので、一旦cash=5000にして検証）
    with engine.db.connect() as conn:
        engine.db.update_season_cash(conn, 1, 5_000.0)

    sub2 = engine.submit_orders(
        [{"ticker": "285A.T", "side": "BUY", "shares": 1, "reason": "1株キャンセルテスト"}],
        as_of_date=d2,
    )
    assert sub2["accepted_count"] == 1

    # d3 朝: 285A.T が 20,000円へギャップアップ → 現金5,000円では1株も買えず CANCELLED＋理由記録
    day3 = engine.daily_prepare(as_of_date=d3, skip_news=True)
    assert len(day3["executions"]) == 1
    cancelled = day3["executions"][0]
    assert cancelled["ticker"] == "285A.T"
    assert cancelled["status"] == "CANCELLED"
    assert cancelled["filled_shares"] == 0
    assert "現金不足" in cancelled["note"]
    assert day3["portfolio"]["cash"] == 5_000.0


def test_validation_70pct_cap_short_sell_cash_excess_and_watchlist(build_engine) -> None:
    """1銘柄70%上限・空売り禁止・現金超過・ウォッチリスト外銘柄を厳格拒否すること."""
    d1 = date(2026, 1, 5)
    bars = {
        "7203.T": [DailyBar(d1, 2000, 2000, 2000, 2000, 1_000_000)],
        "285A.T": [DailyBar(d1, 1000, 1000, 1000, 1000, 500_000)],
        "9432.T": [DailyBar(d1, 1000, 1000, 1000, 1000, 2_000_000)],
    }
    engine = build_engine(bars)
    engine.init_season(as_of_date=d1)
    engine.daily_prepare(as_of_date=d1, skip_news=True)

    # 1. 70%上限超過（100万円の70%=70万円を超える75万円の買い注文）→ 拒否
    res_cap = engine.submit_orders(
        [{"ticker": "7203.T", "side": "BUY", "budget_yen": 750_000, "reason": "一点張り"}],
        as_of_date=d1,
    )
    assert res_cap["accepted_count"] == 0
    assert res_cap["rejected_count"] == 1
    assert "70%集中上限超過" in res_cap["rejected"][0]["reason"]

    # 2. 空売り（未保有銘柄のSELL）→ 拒否
    res_short = engine.submit_orders(
        [{"ticker": "7203.T", "side": "SELL", "shares": 10, "reason": "空売り"}],
        as_of_date=d1,
    )
    assert res_short["accepted_count"] == 0
    assert res_short["rejected_count"] == 1
    assert "空売り禁止" in res_short["rejected"][0]["reason"]

    # 3. 現金超過（120万円の買い注文）→ 拒否
    res_cash = engine.submit_orders(
        [{"ticker": "285A.T", "side": "BUY", "budget_yen": 1_200_000, "reason": "信用買い"}],
        as_of_date=d1,
    )
    assert res_cash["accepted_count"] == 0
    assert res_cash["rejected_count"] == 1
    assert "現金残高不足" in res_cash["rejected"][0]["reason"]

    # 4. ウォッチリスト外銘柄（6758.T）→ 拒否
    res_wl = engine.submit_orders(
        [{"ticker": "6758.T", "side": "BUY", "budget_yen": 100_000, "reason": "リスト外"}],
        as_of_date=d1,
    )
    assert res_wl["accepted_count"] == 0
    assert res_wl["rejected_count"] == 1
    assert "ウォッチリスト" in res_wl["rejected"][0]["reason"]

    # 5. ちょうど70%以内（70万円）＋残り30万円の分散注文 → 両方受理、さらに追加買いは現金不足で拒否
    res_ok = engine.submit_orders(
        [
            {"ticker": "7203.T", "side": "BUY", "budget_yen": 700_000, "reason": "70%ちょうど"},
            {"ticker": "285A.T", "side": "BUY", "budget_yen": 300_000, "reason": "残り30%"},
            {"ticker": "9432.T", "side": "BUY", "budget_yen": 10_000, "reason": "現金超過分"},
        ],
        as_of_date=d1,
    )
    assert res_ok["accepted_count"] == 2
    assert res_ok["rejected_count"] == 1
    assert res_ok["rejected"][0]["ticker"] == "9432.T"
    assert "現金残高不足" in res_ok["rejected"][0]["reason"]
