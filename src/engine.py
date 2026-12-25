"""コア会計・仮想売買シミュレーションエンジン.

未来予知（ルックアヘッド）防止・東証休場日ガード・70%集中上限・ギャップアップ自動縮小・
株式分割調整・30万円未満強制退場（BANKRUPT）・ダッシュボードJSON出力を一元管理する。
"""

from __future__ import annotations

from datetime import date, timedelta
import json
import math
import os
from pathlib import Path
from typing import Any

from src.calendar_jp import (
    get_market_closed_reason,
    is_tse_business_day,
    next_tse_business_day,
    now_jst,
    today_jst,
)
from src.config import (
    AppPaths,
    BANKRUPT_THRESHOLD_YEN,
    INITIAL_CASH_YEN,
    MAX_POSITION_WEIGHT,
)
from src.db import SimDatabase
from src.market_data import (
    MarketDataProvider,
    StockHistoryResult,
    YFinanceMarketDataProvider,
    build_technical_summary,
)
from src.news import NewsProvider, fetch_market_and_stock_news
from src.validators import (
    WatchlistStock,
    is_valid_positive_price,
    load_watchlist,
    parse_order_requests,
)


class PaperTradeEngine:
    """東証・日本株仮想売買シミュレーションのコアエンジン."""

    def __init__(
        self,
        paths: AppPaths | None = None,
        market_provider: MarketDataProvider | None = None,
        news_provider: NewsProvider | None = None,
    ) -> None:
        self.paths = paths or AppPaths.from_base_dir()
        self.paths.ensure_user_data_dir()
        self.db = SimDatabase(self.paths.db_path)
        self.market_provider: MarketDataProvider = (
            market_provider or YFinanceMarketDataProvider()
        )
        self.news_provider: NewsProvider | None = news_provider

    # ------------------------------------------------------------------
    # 1. init-season
    # ------------------------------------------------------------------
    def init_season(
        self,
        as_of_date: date | None = None,
        force_new: bool = False,
    ) -> dict[str, Any]:
        """初期シーズンまたは次シーズンを作成し、dashboard.json を初期化する."""
        now_dt = now_jst()
        started_date = as_of_date or now_dt.date()
        started_at = now_dt.isoformat()

        with self.db.connect() as conn:
            latest = self.db.get_latest_season(conn)
            if latest is not None and latest["status"] == "ACTIVE":
                if not force_new:
                    raise RuntimeError(
                        f"シーズン {latest['season_id']} が既に進行中（ACTIVE）です。"
                        "強制的に次シーズンへ切り替える場合は --force を指定してください。"
                    )
                positions = self.db.get_positions(conn, latest["season_id"])
                market_val = sum(p["shares"] * p["last_price"] for p in positions)
                final_equity = float(latest["cash"]) + market_val
                self.db.cancel_all_pending_orders(
                    conn,
                    latest["season_id"],
                    executed_date=started_date.isoformat(),
                    executed_at=started_at,
                    status_note="次シーズン開始により自動キャンセル",
                )
                self.db.close_season(
                    conn,
                    latest["season_id"],
                    ended_at=started_at,
                    final_equity=final_equity,
                    status="CLOSED",
                )

            season = self.db.create_season(
                conn,
                started_at=started_at,
                initial_cash=INITIAL_CASH_YEN,
            )
            # 初期スナップショット（100万円・株式0円）を記録
            self.db.upsert_daily_snapshot(
                conn=conn,
                season_id=season["season_id"],
                snapshot_date=started_date.isoformat(),
                cash=INITIAL_CASH_YEN,
                market_value=0.0,
                total_equity=INITIAL_CASH_YEN,
                daily_return_pct=0.0,
                cumulative_return_pct=0.0,
                positions_json="[]",
                created_at=started_at,
            )

        dashboard_path = self.export_dashboard()
        return {
            "status": "OK",
            "action": "init-season",
            "season_id": season["season_id"],
            "initial_cash": INITIAL_CASH_YEN,
            "bankrupt_threshold": BANKRUPT_THRESHOLD_YEN,
            "max_position_weight": MAX_POSITION_WEIGHT,
            "started_at": started_at,
            "dashboard_path": str(dashboard_path),
        }

    # ------------------------------------------------------------------
    # 2. daily-prepare
    # ------------------------------------------------------------------
    def daily_prepare(
        self,
        as_of_date: date | None = None,
        skip_news: bool = False,
    ) -> dict[str, Any]:
        """営業日確認 → 分割調整 → 翌営業日始値約定 → 時価評価＆退場判定 → 市場データ＆ニュース出力."""
        target_date = as_of_date or today_jst()
        target_date_str = target_date.isoformat()
        now_iso = now_jst().isoformat()

        # 1. 東証営業日チェック（休場日は安全スキップ）
        closed_reason = get_market_closed_reason(target_date)
        if closed_reason is not None:
            return {
                "status": "MARKET_CLOSED",
                "date": target_date_str,
                "timezone": "Asia/Tokyo",
                "reason": closed_reason,
                "message": "東証休場日のため約定および売買準備をスキップしました。",
            }

        # ウォッチリスト読み込み
        watchlist = load_watchlist(self.paths.watchlist_path)
        watchlist_map: dict[str, WatchlistStock] = {s.ticker: s for s in watchlist}

        with self.db.connect() as conn:
            season = self.db.get_latest_season(conn)
            if season is None:
                raise RuntimeError(
                    "シーズンが存在しません。先に init-season を実行してください。"
                )

            season_id = int(season["season_id"])
            if season["status"] != "ACTIVE":
                portfolio = self._build_portfolio_summary(conn, season)
                return {
                    "status": season["status"],
                    "date": target_date_str,
                    "timezone": "Asia/Tokyo",
                    "season_id": season_id,
                    "bankrupt": season["status"] == "BANKRUPT",
                    "message": (
                        "このシーズンは既に終了（BANKRUPT/CLOSED）しています。"
                        "新規取引を行うには init-season で次シーズンを開始してください。"
                    ),
                    "portfolio": portfolio,
                }

            already_prepared = season.get("last_prepared_date") == target_date_str
            positions_before = self.db.get_positions(conn, season_id)
            pending_orders_due = self.db.get_pending_orders(
                conn, season_id, executable_on_or_before=target_date_str
            )

            # 必要銘柄（ウォッチリスト + 現保有 + 未約定注文）の履歴を一括取得（各銘柄1回のみ）
            required_tickers: list[str] = list(watchlist_map.keys())
            for pos in positions_before:
                if pos["ticker"] not in required_tickers:
                    required_tickers.append(pos["ticker"])
            for order in pending_orders_due:
                if order["ticker"] not in required_tickers:
                    required_tickers.append(order["ticker"])

            histories: dict[str, StockHistoryResult] = {
                ticker: self.market_provider.get_stock_history(ticker, target_date)
                for ticker in required_tickers
            }

            # 2. 株式分割調整（既存ポジションおよび分割前登録の未約定注文）
            applied_splits = self._apply_stock_splits(
                conn=conn,
                season_id=season_id,
                histories=histories,
                as_of_date=target_date,
                now_iso=now_iso,
            )

            # 3. PENDING注文の翌営業日始値（Open）約定処理（冪等）
            execution_results, skipped_orders = self._execute_due_orders(
                conn=conn,
                season_id=season_id,
                histories=histories,
                as_of_date=target_date,
                now_iso=now_iso,
            )

            # 4. 保有株の時価評価（当日終値・データ欠損時は前回有効価格を維持）
            price_warnings = self._mark_to_market(
                conn=conn,
                season_id=season_id,
                histories=histories,
                as_of_date=target_date,
            )

            # 最新の現金とポジションを再読込して日次スナップショット＆強制退場判定
            season = self.db.get_latest_season(conn)
            assert season is not None
            portfolio = self._build_portfolio_summary(conn, season)
            total_equity = float(portfolio["total_equity"])
            cash = float(portfolio["cash"])
            market_value = float(portfolio["market_value"])
            initial_cash = float(season["initial_cash"])

            prev_snapshots = [
                s
                for s in self.db.get_daily_snapshots(conn, season_id)
                if s["snapshot_date"] < target_date_str
            ]
            daily_return_pct: float | None = None
            if prev_snapshots:
                prev_equity = float(prev_snapshots[-1]["total_equity"])
                if prev_equity > 0:
                    daily_return_pct = ((total_equity - prev_equity) / prev_equity) * 100.0
            cumulative_return_pct = (
                ((total_equity - initial_cash) / initial_cash) * 100.0
                if initial_cash > 0
                else 0.0
            )

            self.db.upsert_daily_snapshot(
                conn=conn,
                season_id=season_id,
                snapshot_date=target_date_str,
                cash=cash,
                market_value=market_value,
                total_equity=total_equity,
                daily_return_pct=daily_return_pct,
                cumulative_return_pct=cumulative_return_pct,
                positions_json=json.dumps(portfolio["positions"], ensure_ascii=False),
                created_at=now_iso,
            )
            self.db.update_season_last_prepared_date(conn, season_id, target_date_str)

            # 5. 強制退場判定（総資産 300,000円未満）
            bankrupt_triggered = False
            cancelled_on_bankrupt = 0
            if total_equity < BANKRUPT_THRESHOLD_YEN:
                bankrupt_triggered = True
                self.db.mark_season_bankrupt(
                    conn=conn,
                    season_id=season_id,
                    bankrupt_at=now_iso,
                    final_equity=total_equity,
                )
                cancelled_on_bankrupt = self.db.cancel_all_pending_orders(
                    conn=conn,
                    season_id=season_id,
                    executed_date=target_date_str,
                    executed_at=now_iso,
                    status_note="総資産30万円未満の強制退場（BANKRUPT）により自動キャンセル",
                )
                season = self.db.get_latest_season(conn)
                assert season is not None
                portfolio = self._build_portfolio_summary(conn, season)

            remaining_pending = self.db.get_pending_orders(conn, season_id)

        # 6. ウォッチリスト全銘柄のテクニカル指標集計
        watchlist_market_data = [
            build_technical_summary(
                ticker=s.ticker,
                name=s.name,
                sector=s.sector,
                history=histories[s.ticker],
                as_of_date=target_date,
            )
            for s in watchlist
        ]

        # 7. 公開ニュースRSS取得（HTML/制御文字サニタイズ・100文字制限済み）
        if skip_news:
            news_bundle = {"market": [], "stocks": {}, "warnings": []}
        elif self.news_provider is not None:
            news_bundle = self.news_provider.fetch(watchlist)
        else:
            news_bundle = fetch_market_and_stock_news(watchlist)

        # ダッシュボードJSONを最新化
        dashboard_path = self.export_dashboard()

        return {
            "status": "BANKRUPT" if bankrupt_triggered else "OK",
            "date": target_date_str,
            "next_execution_date": next_tse_business_day(target_date).isoformat(),
            "timezone": "Asia/Tokyo",
            "season_id": season_id,
            "already_prepared": already_prepared,
            "bankrupt": bankrupt_triggered,
            "bankrupt_threshold": BANKRUPT_THRESHOLD_YEN,
            "cancelled_on_bankrupt": cancelled_on_bankrupt,
            "applied_splits": applied_splits,
            "executions": execution_results,
            "skipped_orders": skipped_orders,
            "price_warnings": price_warnings,
            "portfolio": portfolio,
            "pending_orders": remaining_pending,
            "market_data": watchlist_market_data,
            "news": news_bundle,
            "dashboard_path": str(dashboard_path),
        }

    # ------------------------------------------------------------------
    # 3. submit-orders
    # ------------------------------------------------------------------
    def submit_orders(
        self,
        raw_orders_payload: Any,
        as_of_date: date | None = None,
    ) -> dict[str, Any]:
        """AIからの売買注文を厳格検証して翌営業日始値約定の PENDING 注文として登録する."""
        order_date = as_of_date or today_jst()
        # 未来予知防止: 約定予定日は必ず注文受付日よりも後の「翌営業日」に固定
        target_exec_date = next_tse_business_day(order_date)
        now_iso = now_jst().isoformat()

        watchlist = load_watchlist(self.paths.watchlist_path)
        watchlist_map: dict[str, WatchlistStock] = {s.ticker: s for s in watchlist}
        requests = parse_order_requests(raw_orders_payload)

        accepted: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []

        with self.db.connect() as conn:
            season = self.db.get_latest_season(conn)
            if season is None:
                raise RuntimeError(
                    "シーズンが存在しません。先に init-season を実行してください。"
                )
            season_id = int(season["season_id"])

            # 強制退場または終了済みシーズンでは新規注文を一切受け付けない
            if season["status"] != "ACTIVE":
                return {
                    "status": "REJECTED_SEASON_INACTIVE",
                    "season_id": season_id,
                    "season_status": season["status"],
                    "message": (
                        f"シーズン {season_id} は {season['status']} のため新規注文を受け付けられません。"
                        "init-season で次シーズンを開始してください。"
                    ),
                    "accepted": [],
                    "rejected": [
                        {
                            "ticker": req.ticker,
                            "side": req.side,
                            "reason": f"シーズンが {season['status']} のため新規注文停止中",
                        }
                        for req in requests
                    ],
                }

            positions_map = {
                p["ticker"]: p for p in self.db.get_positions(conn, season_id)
            }
            existing_pending = self.db.get_pending_orders(conn, season_id)

            # 参照価格キャッシュ（保有銘柄は last_price、未保有銘柄はプロバイダから直近終値を取得）
            ref_prices: dict[str, float | None] = {}
            for ticker, pos in positions_map.items():
                ref_prices[ticker] = float(pos["last_price"])

            def get_ref_price(ticker: str) -> float | None:
                if ticker in ref_prices:
                    return ref_prices[ticker]
                hist = self.market_provider.get_stock_history(ticker, order_date)
                bar = hist.bar_on(order_date) or hist.latest_bar()
                price = bar.close if (bar and is_valid_positive_price(bar.close)) else None
                ref_prices[ticker] = price
                return price

            # 現在の想定総資産と予約済み現金・予約済み売却株数・銘柄別予約買付額を算出
            current_cash = float(season["cash"])
            current_market_value = sum(
                int(p["shares"]) * float(p["last_price"]) for p in positions_map.values()
            )
            total_equity = current_cash + current_market_value
            max_single_value = total_equity * MAX_POSITION_WEIGHT

            reserved_cash = 0.0
            pending_buy_value: dict[str, float] = {}
            pending_sell_shares: dict[str, int] = {}

            for po in existing_pending:
                t = po["ticker"]
                if po["side"] == "SELL" and po["requested_shares"]:
                    pending_sell_shares[t] = pending_sell_shares.get(t, 0) + int(
                        po["requested_shares"]
                    )
                elif po["side"] == "BUY":
                    if po["budget_yen"] is not None:
                        est = float(po["budget_yen"])
                    else:
                        rp = get_ref_price(t) or 0.0
                        est = int(po["requested_shares"] or 0) * rp
                    reserved_cash += est
                    pending_buy_value[t] = pending_buy_value.get(t, 0.0) + est

            for req in requests:
                # ウォッチリスト外銘柄を厳格拒否
                if req.ticker not in watchlist_map:
                    rejected.append(
                        {
                            "ticker": req.ticker,
                            "side": req.side,
                            "reason": "ウォッチリスト（watchlist.json）に含まれていない銘柄です",
                        }
                    )
                    continue

                stock_name = watchlist_map[req.ticker].name

                if req.side == "SELL":
                    pos = positions_map.get(req.ticker)
                    owned_shares = int(pos["shares"]) if pos else 0
                    already_selling = pending_sell_shares.get(req.ticker, 0)
                    available_to_sell = owned_shares - already_selling
                    assert req.shares is not None

                    if available_to_sell <= 0 or req.shares > available_to_sell:
                        rejected.append(
                            {
                                "ticker": req.ticker,
                                "side": "SELL",
                                "shares": req.shares,
                                "reason": (
                                    f"空売り禁止: 売却可能株数（{available_to_sell}株）を超える"
                                    f"売り注文（{req.shares}株）は受け付けられません"
                                ),
                            }
                        )
                        continue

                    created = self.db.create_order(
                        conn=conn,
                        season_id=season_id,
                        ticker=req.ticker,
                        name=stock_name,
                        side="SELL",
                        requested_shares=req.shares,
                        budget_yen=None,
                        order_date=order_date.isoformat(),
                        target_exec_date=target_exec_date.isoformat(),
                        reason=req.reason,
                        created_at=now_iso,
                    )
                    pending_sell_shares[req.ticker] = already_selling + req.shares
                    accepted.append(created)
                    continue

                # --- BUY 注文の厳格検証 ---
                ref_price = get_ref_price(req.ticker)
                if not is_valid_positive_price(ref_price):
                    rejected.append(
                        {
                            "ticker": req.ticker,
                            "side": "BUY",
                            "reason": "有効な参照株価を取得できないため買い注文を拒否しました",
                        }
                    )
                    continue
                assert ref_price is not None

                if req.budget_yen is not None:
                    est_shares = math.floor((req.budget_yen + 1e-9) / ref_price)
                    if est_shares < 1:
                        rejected.append(
                            {
                                "ticker": req.ticker,
                                "side": "BUY",
                                "budget_yen": req.budget_yen,
                                "reason": (
                                    f"予算（{req.budget_yen:,.0f}円）が参照株価"
                                    f"（{ref_price:,.1f}円）の1株未満です"
                                ),
                            }
                        )
                        continue
                    est_cost = req.budget_yen
                else:
                    assert req.shares is not None
                    est_cost = req.shares * ref_price

                # 現金残高超過チェック（空買い・信用取引禁止）
                available_cash = current_cash - reserved_cash
                if est_cost > available_cash + 1e-6:
                    rejected.append(
                        {
                            "ticker": req.ticker,
                            "side": "BUY",
                            "shares": req.shares,
                            "budget_yen": req.budget_yen,
                            "reason": (
                                f"現金残高不足: 想定買付額 {est_cost:,.0f}円 が"
                                f"利用可能現金 {available_cash:,.0f}円 を超えています"
                            ),
                        }
                    )
                    continue

                # 1銘柄70%集中上限チェック
                existing_val = (
                    int(positions_map[req.ticker]["shares"])
                    * float(positions_map[req.ticker]["last_price"])
                    if req.ticker in positions_map
                    else 0.0
                )
                projected_val = existing_val + pending_buy_value.get(req.ticker, 0.0) + est_cost
                if projected_val > max_single_value + 1e-6:
                    rejected.append(
                        {
                            "ticker": req.ticker,
                            "side": "BUY",
                            "shares": req.shares,
                            "budget_yen": req.budget_yen,
                            "reason": (
                                f"1銘柄70%集中上限超過: 買付後想定評価額 {projected_val:,.0f}円 が"
                                f"上限 {max_single_value:,.0f}円（総資産の70%）を超えています"
                            ),
                        }
                    )
                    continue

                created = self.db.create_order(
                    conn=conn,
                    season_id=season_id,
                    ticker=req.ticker,
                    name=stock_name,
                    side="BUY",
                    requested_shares=req.shares,
                    budget_yen=req.budget_yen,
                    order_date=order_date.isoformat(),
                    target_exec_date=target_exec_date.isoformat(),
                    reason=req.reason,
                    created_at=now_iso,
                )
                reserved_cash += est_cost
                pending_buy_value[req.ticker] = pending_buy_value.get(req.ticker, 0.0) + est_cost
                accepted.append(created)

        dashboard_path = self.export_dashboard()
        return {
            "status": "OK",
            "season_id": season_id,
            "order_date": order_date.isoformat(),
            "target_exec_date": target_exec_date.isoformat(),
            "accepted_count": len(accepted),
            "rejected_count": len(rejected),
            "accepted": accepted,
            "rejected": rejected,
            "dashboard_path": str(dashboard_path),
        }

    # ------------------------------------------------------------------
    # 4. weekly-summary
    # ------------------------------------------------------------------
    def weekly_summary(self, as_of_date: date | None = None) -> dict[str, Any]:
        """直近1週間（7日間）の損益・勝敗・最大プラス/マイナス銘柄を集計する."""
        end_date = as_of_date or today_jst()
        start_date = end_date - timedelta(days=6)
        start_str = start_date.isoformat()
        end_str = end_date.isoformat()

        with self.db.connect() as conn:
            season = self.db.get_latest_season(conn)
            if season is None:
                raise RuntimeError("シーズンが存在しません。先に init-season を実行してください。")
            season_id = int(season["season_id"])
            snapshots = [
                s
                for s in self.db.get_daily_snapshots(conn, season_id)
                if s["snapshot_date"] <= end_str
            ]
            trades = [
                t
                for t in self.db.get_trades(conn, season_id, since_date=start_str)
                if t["trade_date"] <= end_str
            ]
            portfolio = self._build_portfolio_summary(conn, season)

        if not snapshots:
            start_equity = float(season["initial_cash"])
            end_equity = float(portfolio["total_equity"])
        else:
            before_or_start = [
                s for s in snapshots if s["snapshot_date"] < start_str
            ]
            week_snaps = [s for s in snapshots if s["snapshot_date"] >= start_str]
            if before_or_start:
                start_equity = float(before_or_start[-1]["total_equity"])
            elif week_snaps:
                start_equity = float(week_snaps[0]["total_equity"])
            else:
                start_equity = float(snapshots[0]["total_equity"])
            end_equity = float(snapshots[-1]["total_equity"])

        weekly_pnl_yen = round(end_equity - start_equity, 2)
        weekly_pnl_pct = (
            round((weekly_pnl_yen / start_equity) * 100.0, 2)
            if start_equity > 0
            else 0.0
        )

        # 決済トレード（SELL）の勝敗集計
        sell_trades = [t for t in trades if t["side"] == "SELL" and t["realized_pnl"] is not None]
        wins = sum(1 for t in sell_trades if float(t["realized_pnl"]) > 0)
        losses = sum(1 for t in sell_trades if float(t["realized_pnl"]) < 0)
        draws = sum(1 for t in sell_trades if float(t["realized_pnl"]) == 0)
        win_rate = round((wins / len(sell_trades)) * 100.0, 1) if sell_trades else None

        # 銘柄別貢献損益（週間実現損益 + 現保有の含み損益）
        ticker_perf: dict[str, dict[str, Any]] = {}
        for t in sell_trades:
            tk = t["ticker"]
            entry = ticker_perf.setdefault(
                tk, {"ticker": tk, "name": t["name"], "realized_pnl": 0.0, "unrealized_pnl": 0.0}
            )
            entry["realized_pnl"] += float(t["realized_pnl"])

        for pos in portfolio["positions"]:
            tk = pos["ticker"]
            entry = ticker_perf.setdefault(
                tk, {"ticker": tk, "name": pos["name"], "realized_pnl": 0.0, "unrealized_pnl": 0.0}
            )
            entry["unrealized_pnl"] = float(pos["unrealized_pnl"])

        ranked: list[dict[str, Any]] = []
        for entry in ticker_perf.values():
            total_pnl = round(entry["realized_pnl"] + entry["unrealized_pnl"], 2)
            ranked.append(
                {
                    "ticker": entry["ticker"],
                    "name": entry["name"],
                    "realized_pnl": round(entry["realized_pnl"], 2),
                    "unrealized_pnl": round(entry["unrealized_pnl"], 2),
                    "total_pnl": total_pnl,
                }
            )

        ranked.sort(key=lambda x: x["total_pnl"], reverse=True)
        best_stock = ranked[0] if ranked and ranked[0]["total_pnl"] > 0 else None
        worst_stock = ranked[-1] if ranked and ranked[-1]["total_pnl"] < 0 else None

        return {
            "status": "OK",
            "season_id": season_id,
            "season_status": season["status"],
            "period_start": start_str,
            "period_end": end_str,
            "start_equity": round(start_equity, 2),
            "end_equity": round(end_equity, 2),
            "weekly_pnl_yen": weekly_pnl_yen,
            "weekly_pnl_pct": weekly_pnl_pct,
            "cumulative_pnl_yen": round(end_equity - float(season["initial_cash"]), 2),
            "cumulative_pnl_pct": round(
                ((end_equity - float(season["initial_cash"])) / float(season["initial_cash"]))
                * 100.0,
                2,
            ),
            "trade_count": len(trades),
            "closed_trades": {
                "total": len(sell_trades),
                "wins": wins,
                "losses": losses,
                "draws": draws,
                "win_rate_pct": win_rate,
            },
            "best_stock": best_stock,
            "worst_stock": worst_stock,
            "current_positions_count": len(portfolio["positions"]),
            "cash": portfolio["cash"],
        }

    # ------------------------------------------------------------------
    # 5. export-dashboard
    # ------------------------------------------------------------------
    def export_dashboard(self) -> Path:
        """DBから静的ダッシュボード用 user_data/dashboard.json をアトミック生成する."""
        with self.db.connect() as conn:
            latest = self.db.get_latest_season(conn)
            all_seasons = self.db.get_all_seasons(conn)

            if latest is None:
                payload: dict[str, Any] = {
                    "generated_at": now_jst().isoformat(),
                    "timezone": "Asia/Tokyo",
                    "rules": {
                        "initial_cash": INITIAL_CASH_YEN,
                        "bankrupt_threshold": BANKRUPT_THRESHOLD_YEN,
                        "max_position_weight": MAX_POSITION_WEIGHT,
                    },
                    "current_season": None,
                    "portfolio": None,
                    "equity_curve": [],
                    "pending_orders": [],
                    "trades": [],
                    "seasons_history": [],
                }
            else:
                season_id = int(latest["season_id"])
                portfolio = self._build_portfolio_summary(conn, latest)
                snapshots = self.db.get_daily_snapshots(conn, season_id)
                pending = self.db.get_pending_orders(conn, season_id)
                trades = self.db.get_trades(conn, season_id)

                seasons_history = []
                for s in all_seasons:
                    sid = int(s["season_id"])
                    if s["status"] == "ACTIVE" and sid == season_id:
                        eq = float(portfolio["total_equity"])
                    elif s["final_equity"] is not None:
                        eq = float(s["final_equity"])
                    else:
                        eq = float(s["cash"])
                    init_c = float(s["initial_cash"])
                    ret_pct = round(((eq - init_c) / init_c) * 100.0, 2) if init_c > 0 else 0.0
                    seasons_history.append(
                        {
                            "season_id": sid,
                            "status": s["status"],
                            "started_at": s["started_at"],
                            "ended_at": s["ended_at"],
                            "bankrupt_at": s["bankrupt_at"],
                            "initial_cash": init_c,
                            "final_equity": round(eq, 2),
                            "return_pct": ret_pct,
                        }
                    )

                payload = {
                    "generated_at": now_jst().isoformat(),
                    "timezone": "Asia/Tokyo",
                    "rules": {
                        "initial_cash": INITIAL_CASH_YEN,
                        "bankrupt_threshold": BANKRUPT_THRESHOLD_YEN,
                        "max_position_weight": MAX_POSITION_WEIGHT,
                    },
                    "current_season": {
                        "season_id": season_id,
                        "status": latest["status"],
                        "started_at": latest["started_at"],
                        "ended_at": latest["ended_at"],
                        "bankrupt_at": latest["bankrupt_at"],
                        "initial_cash": float(latest["initial_cash"]),
                        "last_prepared_date": latest["last_prepared_date"],
                    },
                    "portfolio": portfolio,
                    "equity_curve": [
                        {
                            "date": snap["snapshot_date"],
                            "cash": round(float(snap["cash"]), 2),
                            "market_value": round(float(snap["market_value"]), 2),
                            "total_equity": round(float(snap["total_equity"]), 2),
                            "daily_return_pct": snap["daily_return_pct"],
                            "cumulative_return_pct": snap["cumulative_return_pct"],
                        }
                        for snap in snapshots
                    ],
                    "pending_orders": pending,
                    "trades": trades,
                    "seasons_history": seasons_history,
                }

        # 一時ファイルへ書き出してから os.replace でアトミック置換
        out_path = self.paths.dashboard_json_path
        tmp_path = out_path.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp_path, out_path)
        return out_path

    # ------------------------------------------------------------------
    # 内部会計ロジック（株式分割・約定・時価評価・ポートフォリオ集計）
    # ------------------------------------------------------------------
    def _apply_stock_splits(
        self,
        conn: Any,
        season_id: int,
        histories: dict[str, StockHistoryResult],
        as_of_date: date,
        now_iso: str,
    ) -> list[dict[str, Any]]:
        """保有銘柄と未約定注文に未適用の株式分割イベントを適用する（冪等）."""
        applied: list[dict[str, Any]] = []
        positions = self.db.get_positions(conn, season_id)
        pending_orders = self.db.get_pending_orders(conn, season_id)

        for pos in positions:
            ticker = pos["ticker"]
            hist = histories.get(ticker)
            if not hist or not hist.splits:
                continue

            last_price_date = date.fromisoformat(pos["last_price_date"])
            for split in hist.splits:
                if not (last_price_date < split.split_date <= as_of_date):
                    continue
                split_date_str = split.split_date.isoformat()
                if self.db.has_split_event(conn, season_id, ticker, split_date_str):
                    continue
                if not is_valid_positive_price(split.ratio) or abs(split.ratio - 1.0) <= 1e-9:
                    continue

                # 最新のポジションを読み直して適用
                current_pos = self.db.get_position(conn, season_id, ticker)
                if current_pos is None:
                    break

                old_shares = int(current_pos["shares"])
                old_avg_cost = float(current_pos["avg_cost"])
                old_last_price = float(current_pos["last_price"])
                ratio = float(split.ratio)

                exact_new_shares = old_shares * ratio
                new_shares = math.floor(exact_new_shares + 1e-9)
                fractional = max(0.0, exact_new_shares - new_shares)
                new_avg_cost = old_avg_cost / ratio
                new_last_price = old_last_price / ratio

                # 端株が出た場合（併合や1:1.5分割等）は分割調整後価格で現金精算し資産の連続性を保持
                cash_adj = 0.0
                if fractional >= 1e-6:
                    cash_adj = round(fractional * new_last_price, 4)
                    season_now = self.db.get_latest_season(conn)
                    assert season_now is not None
                    self.db.update_season_cash(
                        conn, season_id, float(season_now["cash"]) + cash_adj
                    )

                if new_shares > 0:
                    self.db.upsert_position(
                        conn=conn,
                        season_id=season_id,
                        ticker=ticker,
                        name=current_pos["name"],
                        shares=new_shares,
                        avg_cost=new_avg_cost,
                        last_price=new_last_price,
                        last_price_date=split_date_str,
                    )
                else:
                    self.db.delete_position(conn, season_id, ticker)

                self.db.record_split_event(
                    conn=conn,
                    season_id=season_id,
                    ticker=ticker,
                    split_date=split_date_str,
                    ratio=ratio,
                    old_shares=old_shares,
                    new_shares=new_shares,
                    old_avg_cost=old_avg_cost,
                    new_avg_cost=new_avg_cost,
                    cash_adjustment=cash_adj,
                    applied_at=now_iso,
                )

                # 分割日より前に登録された株数指定のPENDING注文も分割比率で整合させる
                for po in pending_orders:
                    if (
                        po["ticker"] == ticker
                        and po["requested_shares"] is not None
                        and date.fromisoformat(po["order_date"]) < split.split_date
                    ):
                        adjusted_req = max(
                            1, math.floor(int(po["requested_shares"]) * ratio + 1e-9)
                        )
                        self.db.update_order_requested_shares(
                            conn=conn,
                            order_id=int(po["order_id"]),
                            requested_shares=adjusted_req,
                            status_note=f"株式分割（比率 {ratio}）に伴い注文株数を自動調整",
                        )

                applied.append(
                    {
                        "ticker": ticker,
                        "split_date": split_date_str,
                        "ratio": ratio,
                        "old_shares": old_shares,
                        "new_shares": new_shares,
                        "old_avg_cost": round(old_avg_cost, 2),
                        "new_avg_cost": round(new_avg_cost, 2),
                        "cash_adjustment": round(cash_adj, 2),
                    }
                )
        return applied

    def _execute_due_orders(
        self,
        conn: Any,
        season_id: int,
        histories: dict[str, StockHistoryResult],
        as_of_date: date,
        now_iso: str,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """target_exec_date <= as_of_date の PENDING 注文を対象営業日の始値（Open）で約定する."""
        as_of_str = as_of_date.isoformat()
        due_orders = self.db.get_pending_orders(
            conn, season_id, executable_on_or_before=as_of_str
        )
        executions: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []

        for order in due_orders:
            order_id = int(order["order_id"])
            ticker = order["ticker"]
            side = order["side"]
            hist = histories.get(ticker)
            bar = hist.bar_on(as_of_date) if hist else None

            if bar is None or not is_valid_positive_price(bar.open):
                skipped.append(
                    {
                        "order_id": order_id,
                        "ticker": ticker,
                        "side": side,
                        "reason": (
                            f"{as_of_str} の有効な始値データが取得できなかったため約定を見送り（PENDING維持）"
                        ),
                    }
                )
                continue

            open_price = float(bar.open)
            season_now = self.db.get_latest_season(conn)
            assert season_now is not None
            cash = float(season_now["cash"])

            if side == "SELL":
                pos = self.db.get_position(conn, season_id, ticker)
                owned = int(pos["shares"]) if pos else 0
                req_shares = int(order["requested_shares"] or 0)

                if owned <= 0 or req_shares <= 0:
                    note = "保有株が0株のため売り注文をキャンセル"
                    self.db.finalize_order(
                        conn, order_id, "CANCELLED", 0, open_price, as_of_str, now_iso, note
                    )
                    executions.append(
                        {
                            "order_id": order_id,
                            "ticker": ticker,
                            "side": "SELL",
                            "status": "CANCELLED",
                            "filled_shares": 0,
                            "fill_price": open_price,
                            "note": note,
                        }
                    )
                    continue

                exec_shares = min(req_shares, owned)
                status = "FILLED" if exec_shares == req_shares else "PARTIAL_FILLED"
                note = (
                    ""
                    if status == "FILLED"
                    else f"保有株数上限（{owned}株）に合わせて縮小約定"
                )
                gross = exec_shares * open_price
                assert pos is not None
                avg_cost = float(pos["avg_cost"])
                realized_pnl = (open_price - avg_cost) * exec_shares

                new_cash = cash + gross
                self.db.update_season_cash(conn, season_id, new_cash)
                remaining_shares = owned - exec_shares
                if remaining_shares > 0:
                    self.db.upsert_position(
                        conn,
                        season_id,
                        ticker,
                        pos["name"],
                        remaining_shares,
                        avg_cost,
                        open_price,
                        as_of_str,
                    )
                else:
                    self.db.delete_position(conn, season_id, ticker)

                self.db.finalize_order(
                    conn, order_id, status, exec_shares, open_price, as_of_str, now_iso, note
                )
                self.db.record_trade(
                    conn,
                    season_id,
                    order_id,
                    ticker,
                    order["name"],
                    "SELL",
                    exec_shares,
                    open_price,
                    gross,
                    realized_pnl,
                    as_of_str,
                    now_iso,
                    order["reason"],
                )
                executions.append(
                    {
                        "order_id": order_id,
                        "ticker": ticker,
                        "name": order["name"],
                        "side": "SELL",
                        "status": status,
                        "filled_shares": exec_shares,
                        "fill_price": round(open_price, 2),
                        "gross_amount": round(gross, 2),
                        "realized_pnl": round(realized_pnl, 2),
                        "note": note,
                    }
                )
                continue

            # --- BUY 注文の約定（ギャップアップ現金不足・70%集中上限の自動縮小/キャンセル） ---
            if order["budget_yen"] is not None:
                desired_shares = math.floor((float(order["budget_yen"]) + 1e-9) / open_price)
            else:
                desired_shares = int(order["requested_shares"] or 0)

            # 約定時点の総資産（始値ベース）を算出し、70%集中上限の最大買付可能株数を計算
            positions_now = self.db.get_positions(conn, season_id)
            total_pos_val = 0.0
            existing_ticker_val = 0.0
            for p in positions_now:
                p_hist = histories.get(p["ticker"])
                p_bar = p_hist.bar_on(as_of_date) if p_hist else None
                mark = (
                    float(p_bar.open)
                    if (p_bar and is_valid_positive_price(p_bar.open))
                    else float(p["last_price"])
                )
                val = int(p["shares"]) * mark
                total_pos_val += val
                if p["ticker"] == ticker:
                    existing_ticker_val = val

            equity_now = cash + total_pos_val
            allowed_ticker_val = equity_now * MAX_POSITION_WEIGHT
            headroom_yen = max(0.0, allowed_ticker_val - existing_ticker_val)

            max_shares_by_cap = math.floor((headroom_yen + 1e-9) / open_price)
            max_shares_by_cash = math.floor((cash + 1e-9) / open_price)
            exec_shares = min(desired_shares, max_shares_by_cap, max_shares_by_cash)

            if exec_shares <= 0:
                reasons: list[str] = []
                if desired_shares <= 0:
                    reasons.append(f"予算が当日始値（{open_price:,.1f}円）の1株未満")
                if max_shares_by_cash <= 0:
                    reasons.append(
                        f"ギャップアップ等による現金不足（現金 {cash:,.0f}円 < 始値 {open_price:,.1f}円）"
                    )
                if max_shares_by_cap <= 0:
                    reasons.append("1銘柄70%集中上限に到達済み")
                note = " / ".join(reasons) or "買付可能株数0のためキャンセル"
                self.db.finalize_order(
                    conn, order_id, "CANCELLED", 0, open_price, as_of_str, now_iso, note
                )
                executions.append(
                    {
                        "order_id": order_id,
                        "ticker": ticker,
                        "name": order["name"],
                        "side": "BUY",
                        "status": "CANCELLED",
                        "filled_shares": 0,
                        "fill_price": round(open_price, 2),
                        "note": note,
                    }
                )
                continue

            status = "FILLED"
            note = ""
            if exec_shares < desired_shares:
                status = "PARTIAL_FILLED"
                shrink_reasons: list[str] = []
                if max_shares_by_cash < desired_shares:
                    shrink_reasons.append(
                        f"ギャップアップによる現金不足（現金 {cash:,.0f}円で買える最大 {max_shares_by_cash}株へ縮小）"
                    )
                if max_shares_by_cap < desired_shares:
                    shrink_reasons.append(
                        f"1銘柄70%集中上限により最大 {max_shares_by_cap}株へ縮小"
                    )
                note = " / ".join(shrink_reasons)

            gross = exec_shares * open_price
            new_cash = cash - gross
            self.db.update_season_cash(conn, season_id, new_cash)

            existing_pos = self.db.get_position(conn, season_id, ticker)
            if existing_pos is None:
                new_shares = exec_shares
                new_avg_cost = open_price
            else:
                prev_shares = int(existing_pos["shares"])
                prev_cost = float(existing_pos["avg_cost"])
                new_shares = prev_shares + exec_shares
                new_avg_cost = (prev_shares * prev_cost + gross) / new_shares

            self.db.upsert_position(
                conn,
                season_id,
                ticker,
                order["name"],
                new_shares,
                new_avg_cost,
                open_price,
                as_of_str,
            )
            self.db.finalize_order(
                conn, order_id, status, exec_shares, open_price, as_of_str, now_iso, note
            )
            self.db.record_trade(
                conn,
                season_id,
                order_id,
                ticker,
                order["name"],
                "BUY",
                exec_shares,
                open_price,
                gross,
                None,
                as_of_str,
                now_iso,
                order["reason"],
            )
            executions.append(
                {
                    "order_id": order_id,
                    "ticker": ticker,
                    "name": order["name"],
                    "side": "BUY",
                    "status": status,
                    "requested_shares": desired_shares,
                    "filled_shares": exec_shares,
                    "fill_price": round(open_price, 2),
                    "gross_amount": round(gross, 2),
                    "note": note,
                }
            )

        return executions, skipped

    def _mark_to_market(
        self,
        conn: Any,
        season_id: int,
        histories: dict[str, StockHistoryResult],
        as_of_date: date,
    ) -> list[dict[str, str]]:
        """保有銘柄を当日終値で時価評価する。データ欠損/異常値時は前回有効価格を維持する."""
        warnings: list[dict[str, str]] = []
        as_of_str = as_of_date.isoformat()
        positions = self.db.get_positions(conn, season_id)

        for pos in positions:
            ticker = pos["ticker"]
            hist = histories.get(ticker)
            bar = hist.bar_on(as_of_date) if hist else None

            if bar is not None and is_valid_positive_price(bar.close):
                self.db.upsert_position(
                    conn=conn,
                    season_id=season_id,
                    ticker=ticker,
                    name=pos["name"],
                    shares=int(pos["shares"]),
                    avg_cost=float(pos["avg_cost"]),
                    last_price=float(bar.close),
                    last_price_date=as_of_str,
                )
            else:
                # 異常系ガード: 0円評価にせず前回有効価格を維持
                warnings.append(
                    {
                        "ticker": ticker,
                        "message": (
                            f"{as_of_str} の有効な終値が取得できなかったため、"
                            f"前回の有効価格（{float(pos['last_price']):,.1f}円）を維持しました。"
                        ),
                    }
                )
        return warnings

    def _build_portfolio_summary(
        self, conn: Any, season: dict[str, Any]
    ) -> dict[str, Any]:
        """現在の現金・保有銘柄・総資産・評価損益・構成比を集計する."""
        season_id = int(season["season_id"])
        cash = float(season["cash"])
        initial_cash = float(season["initial_cash"])
        raw_positions = self.db.get_positions(conn, season_id)

        market_value = sum(
            int(p["shares"]) * float(p["last_price"]) for p in raw_positions
        )
        total_equity = cash + market_value
        total_pnl = total_equity - initial_cash
        total_return_pct = (total_pnl / initial_cash) * 100.0 if initial_cash > 0 else 0.0

        positions_detail: list[dict[str, Any]] = []
        for p in raw_positions:
            shares = int(p["shares"])
            avg_cost = float(p["avg_cost"])
            last_price = float(p["last_price"])
            val = shares * last_price
            cost_basis = shares * avg_cost
            unrealized_pnl = val - cost_basis
            unrealized_pnl_pct = (
                (unrealized_pnl / cost_basis) * 100.0 if cost_basis > 0 else 0.0
            )
            weight_pct = (val / total_equity) * 100.0 if total_equity > 0 else 0.0
            positions_detail.append(
                {
                    "ticker": p["ticker"],
                    "name": p["name"],
                    "shares": shares,
                    "avg_cost": round(avg_cost, 2),
                    "last_price": round(last_price, 2),
                    "last_price_date": p["last_price_date"],
                    "market_value": round(val, 2),
                    "unrealized_pnl": round(unrealized_pnl, 2),
                    "unrealized_pnl_pct": round(unrealized_pnl_pct, 2),
                    "weight_pct": round(weight_pct, 2),
                }
            )

        positions_detail.sort(key=lambda x: x["market_value"], reverse=True)
        cash_weight_pct = (cash / total_equity) * 100.0 if total_equity > 0 else 0.0

        return {
            "season_id": season_id,
            "season_status": season["status"],
            "initial_cash": round(initial_cash, 2),
            "cash": round(cash, 2),
            "cash_weight_pct": round(cash_weight_pct, 2),
            "market_value": round(market_value, 2),
            "total_equity": round(total_equity, 2),
            "total_pnl": round(total_pnl, 2),
            "total_return_pct": round(total_return_pct, 2),
            "distance_to_bankrupt_yen": round(total_equity - BANKRUPT_THRESHOLD_YEN, 2),
            "positions": positions_detail,
        }
