"""東証株価データ取得・株式分割検知・テクニカル指標計算モジュール."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
import math
from typing import Protocol

from src.validators import is_valid_positive_price, validate_tse_ticker


@dataclass(frozen=True)
class DailyBar:
    """日足OHLCVデータ1日分."""

    bar_date: date
    open: float
    high: float
    low: float
    close: float
    volume: float
    stock_split: float = 0.0  # 分割なしは 0.0、2分割なら 2.0、5:1併合なら 0.2


@dataclass(frozen=True)
class SplitEvent:
    """株式分割イベント."""

    split_date: date
    ratio: float


@dataclass
class StockHistoryResult:
    """1銘柄分の履歴取得結果."""

    ticker: str
    bars: list[DailyBar] = field(default_factory=list)
    splits: list[SplitEvent] = field(default_factory=list)
    error: str | None = None

    def bar_on(self, target_date: date) -> DailyBar | None:
        for bar in self.bars:
            if bar.bar_date == target_date:
                return bar
        return None

    def latest_bar(self) -> DailyBar | None:
        return self.bars[-1] if self.bars else None


class MarketDataProvider(Protocol):
    """株価データプロバイダのインターフェース（テスト・ドライラン差し替え用）."""

    def get_stock_history(
        self,
        ticker: str,
        as_of_date: date,
        lookback_days: int = 90,
    ) -> StockHistoryResult:
        """as_of_date 以前の日足履歴と株式分割イベントを返す（未来データは絶対に含めない）."""
        ...


def compute_sma(values: list[float], window: int) -> float | None:
    """単純移動平均線（SMA）を計算する."""
    if len(values) < window or window <= 0:
        return None
    subset = values[-window:]
    return round(sum(subset) / window, 2)


def compute_rsi(closes: list[float], period: int = 14) -> float | None:
    """Wilder法による RSI(14) を計算する."""
    if len(closes) < period + 1:
        return None

    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(d, 0.0) for d in deltas]
    losses = [max(-d, 0.0) for d in deltas]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_loss == 0.0:
        return 100.0 if avg_gain > 0.0 else 50.0
    rs = avg_gain / avg_loss
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return round(rsi, 2)


def build_technical_summary(
    ticker: str,
    name: str,
    sector: str,
    history: StockHistoryResult,
    as_of_date: date,
) -> dict[str, object]:
    """銘柄の日次テクニカル指標（株価・前日比・5/25日SMA・RSI14・出来高比）を算出する."""
    if history.error or not history.bars:
        return {
            "ticker": ticker,
            "name": name,
            "sector": sector,
            "status": "DATA_UNAVAILABLE",
            "error": history.error or "有効な株価データが取得できませんでした",
        }

    # as_of_date 当日バーを優先、なければ直近バーを参考値として記録
    today_bar = history.bar_on(as_of_date)
    latest = today_bar or history.latest_bar()
    if latest is None or not is_valid_positive_price(latest.close):
        return {
            "ticker": ticker,
            "name": name,
            "sector": sector,
            "status": "DATA_UNAVAILABLE",
            "error": "終値が不正または欠損しています",
        }

    # 株式分割が直近履歴内にある場合、テクニカル指標用の終値系列は分割調整しておく
    bars_up_to = [b for b in history.bars if b.bar_date <= latest.bar_date]
    adjusted_closes = _split_adjusted_closes(bars_up_to)
    volumes = [b.volume for b in bars_up_to if math.isfinite(b.volume) and b.volume >= 0]

    prev_close = adjusted_closes[-2] if len(adjusted_closes) >= 2 else None
    change_pct: float | None = None
    if prev_close and prev_close > 0:
        change_pct = round(((adjusted_closes[-1] - prev_close) / prev_close) * 100.0, 2)

    sma5 = compute_sma(adjusted_closes, 5)
    sma25 = compute_sma(adjusted_closes, 25)
    rsi14 = compute_rsi(adjusted_closes, 14)

    volume_ratio: float | None = None
    if len(volumes) >= 2:
        prior_vols = volumes[:-1][-20:]
        avg_vol = sum(prior_vols) / len(prior_vols) if prior_vols else 0.0
        if avg_vol > 0:
            volume_ratio = round(volumes[-1] / avg_vol, 2)

    return {
        "ticker": ticker,
        "name": name,
        "sector": sector,
        "status": "OK" if today_bar is not None else "STALE_DATA",
        "price_date": latest.bar_date.isoformat(),
        "open": round(latest.open, 2) if is_valid_positive_price(latest.open) else None,
        "high": round(latest.high, 2) if is_valid_positive_price(latest.high) else None,
        "low": round(latest.low, 2) if is_valid_positive_price(latest.low) else None,
        "close": round(latest.close, 2),
        "prev_close": round(prev_close, 2) if prev_close is not None else None,
        "change_pct": change_pct,
        "sma5": sma5,
        "sma25": sma25,
        "rsi14": rsi14,
        "volume": int(latest.volume) if math.isfinite(latest.volume) else 0,
        "volume_ratio": volume_ratio,
        "recent_splits": [
            {"date": s.split_date.isoformat(), "ratio": s.ratio}
            for s in history.splits
            if s.split_date <= as_of_date
        ],
    }


def _split_adjusted_closes(bars: list[DailyBar]) -> list[float]:
    """生OHLCの終値系列を最新日基準で後ろ向きに分割調整する."""
    if not bars:
        return []
    adjusted = [b.close for b in bars]
    cumulative_factor = 1.0
    # 末尾から先頭へ遡り、分割日より前の終値を分割比率で割る
    for i in range(len(bars) - 1, -1, -1):
        adjusted[i] = bars[i].close / cumulative_factor
        ratio = bars[i].stock_split
        if is_valid_positive_price(ratio) and abs(ratio - 1.0) > 1e-9:
            cumulative_factor *= ratio
    return adjusted


class YFinanceMarketDataProvider:
    """yfinance を用いた省メモリな東証株価データプロバイダ."""

    def get_stock_history(
        self,
        ticker: str,
        as_of_date: date,
        lookback_days: int = 90,
    ) -> StockHistoryResult:
        normalized = validate_tse_ticker(ticker)
        try:
            import yfinance as yf  # 遅延インポートでCLI起動と省メモリを両立
        except ImportError as exc:
            return StockHistoryResult(
                ticker=normalized,
                error=f"yfinance がインストールされていません: {exc}",
            )

        start_date = as_of_date - timedelta(days=max(lookback_days, 45))
        # yfinance の end は排他的（exclusive）なので +1日
        end_date = as_of_date + timedelta(days=1)

        try:
            yf_ticker = yf.Ticker(normalized)
            # auto_adjust=False で生の始値/終値と Stock Splits 列を同時取得
            df = yf_ticker.history(
                start=start_date.isoformat(),
                end=end_date.isoformat(),
                interval="1d",
                auto_adjust=False,
                actions=True,
                raise_errors=False,
            )
        except Exception as exc:
            return StockHistoryResult(
                ticker=normalized,
                error=f"yfinance 取得エラー: {type(exc).__name__}",
            )

        if df is None or df.empty:
            return StockHistoryResult(
                ticker=normalized,
                error="株価履歴が空です",
            )

        bars: list[DailyBar] = []
        splits: list[SplitEvent] = []

        for idx, row in df.iterrows():
            bar_date = idx.date() if hasattr(idx, "date") else date.fromisoformat(str(idx)[:10])
            # 未来予知防止: as_of_date より未来のレコードは厳格に除外
            if bar_date > as_of_date:
                continue

            raw_open = _safe_float(row.get("Open"))
            raw_high = _safe_float(row.get("High"))
            raw_low = _safe_float(row.get("Low"))
            raw_close = _safe_float(row.get("Close"))
            raw_volume = _safe_float(row.get("Volume")) or 0.0
            raw_split = _safe_float(row.get("Stock Splits")) or 0.0

            if is_valid_positive_price(raw_split) and abs(raw_split - 1.0) > 1e-9:
                splits.append(SplitEvent(split_date=bar_date, ratio=raw_split))

            # 終値が不正（NaN / 0以下）な日は異常値としてスキップ
            if not is_valid_positive_price(raw_close):
                continue

            # 始値が欠損している場合でも、終値が有効ならバーは保持し open=NaN として約定側でガード
            open_val = raw_open if is_valid_positive_price(raw_open) else float("nan")
            high_val = raw_high if is_valid_positive_price(raw_high) else raw_close
            low_val = raw_low if is_valid_positive_price(raw_low) else raw_close
            vol_val = raw_volume if (math.isfinite(raw_volume) and raw_volume >= 0) else 0.0

            bars.append(
                DailyBar(
                    bar_date=bar_date,
                    open=open_val,
                    high=high_val,
                    low=low_val,
                    close=raw_close,
                    volume=vol_val,
                    stock_split=raw_split if is_valid_positive_price(raw_split) else 0.0,
                )
            )

        bars.sort(key=lambda b: b.bar_date)
        splits.sort(key=lambda s: s.split_date)
        return StockHistoryResult(ticker=normalized, bars=bars, splits=splits)


def _safe_float(value: object) -> float | None:
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None
