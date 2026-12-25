"""日本時間（JST）および東証（TSE）営業日判定モジュール."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import jpholiday

from src.config import JST


def now_jst() -> datetime:
    """現在時刻を必ず Asia/Tokyo (JST) で返す."""
    return datetime.now(JST)


def today_jst() -> date:
    """現在の日付を必ず Asia/Tokyo (JST) で返す."""
    return now_jst().date()


def parse_date_str(value: str) -> date:
    """YYYY-MM-DD 形式の文字列を厳密に date へ変換する."""
    cleaned = value.strip()
    try:
        return date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError(f"日付は YYYY-MM-DD 形式で指定してください: {value}") from exc


def get_market_closed_reason(target_date: date) -> str | None:
    """東証休場日であれば理由を返し、営業日であれば None を返す."""
    if (target_date.month == 12 and target_date.day == 31) or (
        target_date.month == 1 and target_date.day in (1, 2, 3)
    ):
        return "年末年始（12/31〜1/3 東証休場）"
    if target_date.weekday() == 5:
        return "土曜日（東証休場）"
    if target_date.weekday() == 6:
        return "日曜日（東証休場）"
    holiday_name = jpholiday.is_holiday_name(target_date)
    if holiday_name:
        return f"日本の祝日（{holiday_name}・東証休場）"
    return None


def is_tse_business_day(target_date: date) -> bool:
    """指定日が東証営業日かどうかを判定する."""
    return get_market_closed_reason(target_date) is None


def next_tse_business_day(base_date: date) -> date:
    """指定日の翌営業日（必ず base_date より後の営業日）を返す."""
    cursor = base_date + timedelta(days=1)
    while not is_tse_business_day(cursor):
        cursor += timedelta(days=1)
    return cursor


def prev_tse_business_day(base_date: date) -> date:
    """指定日の前営業日（必ず base_date より前の営業日）を返す."""
    cursor = base_date - timedelta(days=1)
    while not is_tse_business_day(cursor):
        cursor -= timedelta(days=1)
    return cursor
