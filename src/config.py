"""設定・定数および安全なパス管理モジュール."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

JST = ZoneInfo("Asia/Tokyo")

# コア金融・取引ルール定数
INITIAL_CASH_YEN: float = 1_000_000.0
BANKRUPT_THRESHOLD_YEN: float = 300_000.0  # 初期資金の-70%（30万円未満で強制退場）
MAX_POSITION_WEIGHT: float = 0.70  # 1銘柄あたりの集中上限（総資産の70%）
COMMISSION_YEN: float = 0.0  # 現物・手数料0円

# ニュース取得のセキュリティ・省メモリ制約
NEWS_MAX_HEADLINE_LEN: int = 100
NEWS_MAX_ITEMS_PER_QUERY: int = 3
NEWS_HTTP_TIMEOUT_SEC: float = 8.0
NEWS_MAX_RESPONSE_BYTES: int = 1_048_576  # 1 MiB上限

# リポジトリルート（本ファイルの2階層上）
PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent


def resolve_safe_path(base_dir: Path, target: Path | str) -> Path:
    """基準ディレクトリ配下に収まることを検証した上でパスを解決する（パストラバーサル防止）."""
    resolved_base = base_dir.resolve()
    candidate = Path(target)
    if not candidate.is_absolute():
        candidate = resolved_base / candidate
    resolved_target = candidate.resolve()

    base_str = str(resolved_base)
    target_str = str(resolved_target)
    if target_str != base_str and not target_str.startswith(base_str + "/"):
        raise ValueError(
            f"許可されたディレクトリ外のパスは指定できません: {resolved_target}"
        )
    return resolved_target


@dataclass(frozen=True)
class AppPaths:
    """アプリケーションで使用するデータパス一式."""

    base_dir: Path
    user_data_dir: Path
    db_path: Path
    watchlist_path: Path
    watchlist_example_path: Path
    dashboard_json_path: Path

    @classmethod
    def from_base_dir(cls, base_dir: Path | None = None) -> "AppPaths":
        root = (base_dir or PROJECT_ROOT).resolve()
        user_data = resolve_safe_path(root, "user_data")
        return cls(
            base_dir=root,
            user_data_dir=user_data,
            db_path=resolve_safe_path(user_data, "sim.db"),
            watchlist_path=resolve_safe_path(user_data, "watchlist.json"),
            watchlist_example_path=resolve_safe_path(
                user_data, "watchlist.example.json"
            ),
            dashboard_json_path=resolve_safe_path(user_data, "dashboard.json"),
        )

    def ensure_user_data_dir(self) -> None:
        self.user_data_dir.mkdir(parents=True, exist_ok=True)
