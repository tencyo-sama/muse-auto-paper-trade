"""テスト5・6: 30万円未満強制退場（BANKRUPT）・次シーズン移行・架空5日間E2Eドライラン."""

from __future__ import annotations

from datetime import date
import json

from src.cli import run_cli
from src.market_data import DailyBar


def test_full_5_day_dry_run_simulation_to_bankrupt_and_season_reset(build_engine) -> None:
    """架空の5日間株価データでの完全ドライラン:
    Day1: 市場確認＆買い注文提出 (7203.T 50万円, 285A.T 40万円)
    Day2: 始値約定 → 終値で値上がり（含み益発生）→ 7203.T を半分利益確定売り注文
    Day3: 一部売却が利益確定約定 → さらに 285A.T に集中追加投資（70%上限内）
    Day4: 285A.T と 7203.T が大暴落 → 総資産30万円未満となり BANKRUPT 強制退場＆新規注文拒否
    Day5: weekly-summary / dashboard.json 検証 → init-season でシーズン2（100万円）へ移行
    """
    d1 = date(2026, 1, 5)  # 月
    d2 = date(2026, 1, 6)  # 火
    d3 = date(2026, 1, 7)  # 水
    d4 = date(2026, 1, 8)  # 木
    d5 = date(2026, 1, 9)  # 金

    bars = {
        "7203.T": [
            DailyBar(d1, 2000, 2020, 1980, 2000, 1_000_000),
            # Day2: 始値2000円で約定 → 終値2400円（+20%上昇！）
            DailyBar(d2, 2000, 2450, 1990, 2400, 1_500_000),
            # Day3: 始値2500円で半分利確 → 終値2400円
            DailyBar(d3, 2500, 2550, 2380, 2400, 1_400_000),
            # Day4: 大暴落（終値 400円）
            DailyBar(d4, 1000, 1050, 380, 400, 5_000_000),
            DailyBar(d5, 410, 420, 390, 400, 3_000_000),
        ],
        "285A.T": [
            DailyBar(d1, 1000, 1020, 990, 1000, 800_000),
            # Day2: 始値1000円で約定 → 終値1200円（+20%上昇！）
            DailyBar(d2, 1000, 1220, 995, 1200, 1_200_000),
            # Day3: 始値1200円で追加買い約定 → 終値1200円
            DailyBar(d3, 1200, 1250, 1180, 1200, 1_300_000),
            # Day4: 大暴落（終値 150円）
            DailyBar(d4, 400, 420, 140, 150, 8_000_000),
            DailyBar(d5, 160, 170, 145, 155, 6_000_000),
        ],
        "9432.T": [
            DailyBar(d1, 150, 152, 149, 150, 2_000_000),
            DailyBar(d2, 150, 152, 149, 151, 2_000_000),
            DailyBar(d3, 151, 153, 150, 152, 2_000_000),
            DailyBar(d4, 148, 150, 145, 147, 2_500_000),
            DailyBar(d5, 147, 149, 146, 148, 2_000_000),
        ],
    }

    engine = build_engine(bars)

    # --- Day 1: シーズン1初期化・市場確認・買い注文提出 ---
    init_res = engine.init_season(as_of_date=d1)
    assert init_res["season_id"] == 1
    assert init_res["initial_cash"] == 1_000_000.0

    prep1 = engine.daily_prepare(as_of_date=d1, skip_news=True)
    assert prep1["status"] == "OK"
    assert prep1["portfolio"]["total_equity"] == 1_000_000.0

    # 7203.T に50万円（250株相当）、285A.T に40万円（400株相当）を買い注文
    sub1 = engine.submit_orders(
        [
            {"ticker": "7203.T", "side": "BUY", "budget_yen": 500_000, "reason": "主力押し目買い"},
            {"ticker": "285A.T", "side": "BUY", "budget_yen": 400_000, "reason": "半導体モメンタム"},
        ],
        as_of_date=d1,
    )
    assert sub1["accepted_count"] == 2
    assert sub1["rejected_count"] == 0

    # --- Day 2: 始値約定 → 終値で値上がり → 7203.T を半分利確売り＆285A.T へ追加買い ---
    prep2 = engine.daily_prepare(as_of_date=d2, skip_news=True)
    assert prep2["status"] == "OK"
    assert len(prep2["executions"]) == 2
    # 現金: 1,000,000 - 500,000 - 400,000 = 100,000円
    # 株式時価: 250 * 2400 (600,000) + 400 * 1200 (480,000) = 1,080,000円 → 総資産 1,180,000円
    assert prep2["portfolio"]["cash"] == 100_000.0
    assert prep2["portfolio"]["total_equity"] == 1_180_000.0
    assert prep2["portfolio"]["total_pnl"] == 180_000.0

    # 7203.T を125株（半分）売却し、現金余力10万円分で 285A.T を追加購入注文
    sub2 = engine.submit_orders(
        [
            {"ticker": "7203.T", "side": "SELL", "shares": 125, "reason": "上昇のため半分利益確定"},
            {"ticker": "285A.T", "side": "BUY", "budget_yen": 96_000, "reason": "強い半導体へ追撃"},
        ],
        as_of_date=d2,
    )
    assert sub2["accepted_count"] == 2

    # --- Day 3: 売却(2500円)＆追加買い(1200円 x 80株 = 96,000円)約定 ---
    prep3 = engine.daily_prepare(as_of_date=d3, skip_news=True)
    assert prep3["status"] == "OK"
    exec3 = {e["ticker"]: e for e in prep3["executions"]}
    # 7203.T 売却実現損益: (2500 - 2000) * 125 = +62,500円
    assert exec3["7203.T"]["side"] == "SELL"
    assert exec3["7203.T"]["realized_pnl"] == 62_500.0
    # 285A.T 追加買い: 80株約定（合計480株）
    assert exec3["285A.T"]["side"] == "BUY"
    assert exec3["285A.T"]["filled_shares"] == 80
    # 現金: 100,000 + 312,500 - 96,000 = 316,500円
    assert prep3["portfolio"]["cash"] == 316_500.0

    # Day 3 引け後: 残りの現金 300,000円をすべて 7203.T に再突入（フルインベストメント状態にする）
    sub3 = engine.submit_orders(
        [{"ticker": "7203.T", "side": "BUY", "budget_yen": 300_000, "reason": "押し目全力"}],
        as_of_date=d3,
    )
    assert sub3["accepted_count"] == 1

    # --- Day 4: 寄り付き約定後に歴史的大暴落 → 総資産30万円未満で BANKRUPT 強制退場 ---
    prep4 = engine.daily_prepare(as_of_date=d4, skip_news=True)
    assert prep4["status"] == "BANKRUPT"
    assert prep4["bankrupt"] is True
    # 現金: 316,500 - 300,000 = 16,500円
    # 7203.T: (125 + 300) = 425株 * 400円 = 170,000円
    # 285A.T: 480株 * 150円 = 72,000円
    # 総資産: 16,500 + 170,000 + 72,000 = 258,500円 (< 300,000円 → 強制退場！)
    assert prep4["portfolio"]["total_equity"] == 258_500.0
    assert prep4["portfolio"]["season_status"] == "BANKRUPT"

    # BANKRUPT 後に新規注文を出しても完全拒否される
    after_bankrupt_sub = engine.submit_orders(
        [{"ticker": "9432.T", "side": "BUY", "budget_yen": 10_000, "reason": "往生際の悪い買い"}],
        as_of_date=d4,
    )
    assert after_bankrupt_sub["status"] == "REJECTED_SEASON_INACTIVE"
    assert after_bankrupt_sub["accepted"] == []
    assert len(after_bankrupt_sub["rejected"]) == 1

    # --- Day 5: 週間サマリー＆dashboard.json 検証 ---
    weekly = engine.weekly_summary(as_of_date=d5)
    assert weekly["season_id"] == 1
    assert weekly["season_status"] == "BANKRUPT"
    assert weekly["closed_trades"]["total"] == 1
    assert weekly["closed_trades"]["wins"] == 1
    assert weekly["closed_trades"]["win_rate_pct"] == 100.0
    assert weekly["end_equity"] == 258_500.0
    assert weekly["worst_stock"] is not None

    dashboard_data = json.loads(engine.paths.dashboard_json_path.read_text(encoding="utf-8"))
    assert dashboard_data["current_season"]["status"] == "BANKRUPT"
    assert len(dashboard_data["equity_curve"]) == 4  # d1, d2, d3, d4
    assert len(dashboard_data["trades"]) >= 4

    # --- 次シーズン（シーズン2）へのリセット移行 ---
    s2 = engine.init_season(as_of_date=d5)
    assert s2["season_id"] == 2
    assert s2["initial_cash"] == 1_000_000.0

    # ダッシュボードのシーズン履歴に Season 1 (BANKRUPT) と Season 2 (ACTIVE) の両方が残る
    dashboard_s2 = json.loads(engine.paths.dashboard_json_path.read_text(encoding="utf-8"))
    assert dashboard_s2["current_season"]["season_id"] == 2
    assert dashboard_s2["current_season"]["status"] == "ACTIVE"
    assert len(dashboard_s2["seasons_history"]) == 2
    assert dashboard_s2["seasons_history"][0]["status"] == "BANKRUPT"
    assert dashboard_s2["seasons_history"][0]["final_equity"] == 258_500.0
    assert dashboard_s2["seasons_history"][1]["status"] == "ACTIVE"
    assert dashboard_s2["seasons_history"][1]["final_equity"] == 1_000_000.0


def test_cli_end_to_end_commands(build_engine, capsys) -> None:
    """CLI経由で init-season / daily-prepare / submit-orders / weekly-summary / export-dashboard が動作すること."""
    d1 = date(2026, 1, 5)
    bars = {
        "7203.T": [DailyBar(d1, 2000, 2050, 1980, 2010, 1_000_000)],
        "285A.T": [DailyBar(d1, 1000, 1020, 990, 1010, 500_000)],
        "9432.T": [DailyBar(d1, 150, 152, 149, 151, 2_000_000)],
    }
    engine = build_engine(bars)

    assert run_cli(["init-season", "--date", "2026-01-05"], engine=engine) == 0
    out_init = json.loads(capsys.readouterr().out)
    assert out_init["season_id"] == 1

    assert run_cli(["daily-prepare", "--date", "2026-01-05", "--skip-news"], engine=engine) == 0
    out_prep = json.loads(capsys.readouterr().out)
    assert out_prep["status"] == "OK"

    orders_str = json.dumps(
        [{"ticker": "7203.T", "side": "BUY", "budget_yen": 200_000, "reason": "CLIテスト"}]
    )
    assert (
        run_cli(
            ["submit-orders", "--orders-json", orders_str, "--date", "2026-01-05"],
            engine=engine,
        )
        == 0
    )
    out_sub = json.loads(capsys.readouterr().out)
    assert out_sub["accepted_count"] == 1

    assert run_cli(["weekly-summary", "--date", "2026-01-05"], engine=engine) == 0
    out_week = json.loads(capsys.readouterr().out)
    assert out_week["status"] == "OK"

    assert run_cli(["export-dashboard"], engine=engine) == 0
    out_exp = json.loads(capsys.readouterr().out)
    assert out_exp["status"] == "OK"
