"""Muse 運用用 CLI エントリーポイント (`python -m src.cli <command>`)."""

from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import sys
from typing import Any

from src.calendar_jp import parse_date_str
from src.config import AppPaths
from src.engine import PaperTradeEngine


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.cli",
        description="東証・日本株 仮想売買シミュレーション CLI（Meta Muse 運用向け）",
    )
    parser.add_argument(
        "--base-dir",
        type=Path,
        default=None,
        help="リポジトリ基準ディレクトリ（通常は自動検出）",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # init-season
    p_init = subparsers.add_parser(
        "init-season",
        help="初期シーズン（または次シーズン）をSQLiteに作成し、dashboard.jsonを初期化する",
    )
    p_init.add_argument(
        "--date",
        dest="as_of_date",
        default=None,
        help="開始基準日（YYYY-MM-DD、省略時はJST当日）",
    )
    p_init.add_argument(
        "--force",
        action="store_true",
        help="進行中のシーズンがある場合も強制終了して次シーズンを開始する",
    )

    # daily-prepare
    p_daily = subparsers.add_parser(
        "daily-prepare",
        help="営業日確認・PENDING注文始値約定・時価評価・退場判定・市場データ＆ニュースをJSON出力",
    )
    p_daily.add_argument(
        "--date",
        dest="as_of_date",
        default=None,
        help="対象営業日（YYYY-MM-DD、省略時はJST当日）",
    )
    p_daily.add_argument(
        "--skip-news",
        action="store_true",
        help="公開ニュースRSS取得をスキップする（オフライン・高速検証向け）",
    )

    # submit-orders
    p_submit = subparsers.add_parser(
        "submit-orders",
        help="AIの売買注文をルール検証し、翌営業日始値約定のPENDING注文として登録する",
    )
    p_submit.add_argument(
        "--orders-json",
        required=True,
        help='注文JSON文字列（例: \'[{"ticker":"7203.T","side":"BUY","budget_yen":200000,"reason":"..."}]\'）',
    )
    p_submit.add_argument(
        "--date",
        dest="as_of_date",
        default=None,
        help="注文受付日（YYYY-MM-DD、省略時はJST当日）",
    )

    # weekly-summary
    p_weekly = subparsers.add_parser(
        "weekly-summary",
        help="直近1週間の損益・勝敗・最大プラス／マイナス銘柄をJSON出力する",
    )
    p_weekly.add_argument(
        "--date",
        dest="as_of_date",
        default=None,
        help="集計基準日（YYYY-MM-DD、省略時はJST当日）",
    )

    # export-dashboard
    subparsers.add_parser(
        "export-dashboard",
        help="SQLiteから user_data/dashboard.json を再生成する",
    )

    return parser


def _parse_optional_date(raw: str | None) -> date | None:
    if raw is None:
        return None
    return parse_date_str(raw)


def run_cli(
    argv: list[str] | None = None,
    engine: PaperTradeEngine | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        paths = AppPaths.from_base_dir(args.base_dir)
        active_engine = engine or PaperTradeEngine(paths=paths)
        result: dict[str, Any]

        if args.command == "init-season":
            result = active_engine.init_season(
                as_of_date=_parse_optional_date(args.as_of_date),
                force_new=bool(args.force),
            )
        elif args.command == "daily-prepare":
            result = active_engine.daily_prepare(
                as_of_date=_parse_optional_date(args.as_of_date),
                skip_news=bool(args.skip_news),
            )
        elif args.command == "submit-orders":
            try:
                raw_payload = json.loads(args.orders_json)
            except json.JSONDecodeError as exc:
                raise ValueError(f"--orders-json のJSON構文が不正です: {exc.msg}") from exc
            result = active_engine.submit_orders(
                raw_orders_payload=raw_payload,
                as_of_date=_parse_optional_date(args.as_of_date),
            )
        elif args.command == "weekly-summary":
            result = active_engine.weekly_summary(
                as_of_date=_parse_optional_date(args.as_of_date),
            )
        elif args.command == "export-dashboard":
            out_path = active_engine.export_dashboard()
            result = {
                "status": "OK",
                "action": "export-dashboard",
                "dashboard_path": str(out_path),
            }
        else:
            raise ValueError(f"未対応のコマンドです: {args.command}")

        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, FileNotFoundError, RuntimeError) as exc:
        err_payload = {
            "status": "ERROR",
            "error_type": type(exc).__name__,
            "message": str(exc),
        }
        print(json.dumps(err_payload, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    except Exception:
        # 内部のSQL詳細やスタックトレースを露出しない安全なエラー出力
        err_payload = {
            "status": "ERROR",
            "error_type": "UnexpectedError",
            "message": "予期しない内部エラーが発生しました。",
        }
        print(json.dumps(err_payload, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2


def main() -> None:
    sys.exit(run_cli())


if __name__ == "__main__":
    main()
