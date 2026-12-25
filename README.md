# Muse 日本株 仮想売買シミュレーション＆ダッシュボード (`muse-auto-paper-trade`)

Meta の AI エージェント **「Muse」** に、東証の日本株を対象とした **仮想売買（ペーパートレード）** を毎日1回運用させ、その結果を Muse の **「スペース（Spaces）」** 上で可視化するための軽量・クリーンなオープンソースプロジェクトです。

> **免責事項**: 本ツールは教育・エンターテインメント・AIエージェント検証を目的とした **仮想売買シミュレーター** であり、実際の金銭の授受・証券会社への発注・投資助言を行うものではありません。

---

## 1. 概要・特徴

### 1フォルダ完結＆完全クリーン撤退
- ユーザーは自分の Muse VM 内にこのリポジトリを `git clone`（Pull専用）するだけで導入できます。
- Python 仮想環境（`venv/`）も、個人のウォッチリスト・SQLite データベース・ダッシュボード用 JSON も **すべてリポジトリ配下（`user_data/` は `.gitignore` 済み）に完結** します。
- 遊び終わったら **定期実行タスクを削除し、このリポジトリフォルダごと削除するだけ** で OS 側にゴミを残さずクリーンに終了できます。

### 省メモリ＆サーバーレス設計（Muse VM 最適化）
- ヘッドレスブラウザ等の重いツールは不使用。空きメモリ 1GB 前後の Muse VM でも軽快に動作します。
- `dashboard/` は常駐バックエンドサーバーを立てない純粋な静的 HTML/CSS/JS です。CLI が生成した `user_data/dashboard.json` を読み込み、資産推移グラフ・ポートフォリオ比率・保有銘柄・売買履歴・シーズン履歴を描画します。

### コア会計・取引ルール
DB 操作と損益計算をすべて専用 CLI（`python -m src.cli <command>`）に閉じ込めることで、計算ミスやルール逸脱を構造的に防ぎます。

| ルール項目 | 仕様 |
| :--- | :--- |
| **対象市場** | 東証の日本株のみ（`7203.T` だけでなく `285A.T` のような英字混じり証券コードに対応） |
| **基準タイムゾーン** | サーバーが UTC でも常に `Asia/Tokyo (JST)` で日付・時刻を判定 |
| **東証休場日ガード** | 土日・日本の祝日（`jpholiday`）・年末年始（12/31〜1/3）は `MARKET_CLOSED` を返し安全スキップ |
| **未来予知（ルックアヘッド）防止** | 引け後に受け付けた注文（`PENDING`）は、構造上 **必ず翌営業日の東証始値（Open）** で約定 |
| **資金・取引単位** | 初期資金 **1,000,000円** ／ 現物取引のみ ／ 手数料 0円 ／ **1株単位（単元未満株相当）** |
| **1銘柄集中上限** | 1銘柄あたりの評価額（買付後想定額）は **総資産の70%まで**（超過は拒否・約定時も自動縮小） |
| **破綻防止・空売り禁止** | 空売り・信用取引・現金残高超過は禁止。翌朝ギャップアップで現金不足時は買える最大株数に縮小（0株なら理由付きキャンセル） |
| **異常系ガード** | **株式分割（Stock Split）** を検知して株数・平均取得単価を自動調整。`yfinance` 欠損・`NaN`・0以下時は前回有効価格を維持し0円誤爆を防止 |
| **強制退場＆シーズン制** | 時価評価後の総資産が **300,000円未満（初期資金の -70%）** で `BANKRUPT` 強制退場。履歴を残したまま `init-season` で次シーズンへ移行可能 |
| **ニュース取得の安全性** | Google News Japan の公開 RSS のみ取得（掲示板等の不特定多数 UGC は非取得）。`defusedxml` で XXE/DTD を完全無効化し、HTML タグ・制御文字除去＋1見出し100文字上限 |

### ディレクトリ構成
```text
muse-auto-paper-trade/
├── src/                        # Python コアプログラム
│   ├── calendar_jp.py          # JST 変換・東証営業日／祝日／年末年始判定
│   ├── cli.py                  # CLI エントリーポイント
│   ├── config.py               # 定数・パストラバーサル防止付きパス管理
│   ├── db.py                   # SQLite リポジトリ（全クエリ完全パラメータ化）
│   ├── engine.py               # 会計・約定・分割調整・強制退場エンジン
│   ├── market_data.py          # yfinance 株価取得・テクニカル指標（SMA5/25, RSI14, 出来高比）
│   ├── news.py                 # 公開ニュース RSS 取得・サニタイズ
│   └── validators.py           # 東証ティッカー・ウォッチリスト・注文バリデーション
├── tests/                      # pytest による単体テスト＆ドライラン一式
├── dashboard/                  # Muse「スペース」用 静的 Web ダッシュボード
│   ├── index.html
│   ├── style.css
│   └── app.js
├── docs/
│   └── PROMPTS.md              # 人間コピペ用の Muse 初期設定・性格別・週間反省会プロンプト集
├── user_data/                  # 個人データ格納先（.gitignore 除外）
│   └── watchlist.example.json  # ウォッチリスト見本（24銘柄）
├── requirements.txt
├── pyproject.toml
└── README.md
```

---

## 2. セットアップ手順

### ターミナルでの標準セットアップ
```bash
# 1. リポジトリを取得（Pull専用）
git clone https://github.com/tencyo-sama/muse-auto-paper-trade.git
cd muse-auto-paper-trade

# 2. リポジトリ内に独立した Python 仮想環境を作成
python3 -m venv venv
source venv/bin/activate

# 3. 依存パッケージをインストール
pip install -r requirements.txt

# 4. 自動テスト（単体テスト＋5日間ドライラン）を実行して全件 PASS を確認
pytest
```

> **補足**: `uv` 環境では `uv sync && uv run pytest` でも同様にセットアップ・検証できます。

### Muse にセットアップを依頼するときのポイント
AI エージェント（Muse）は安全機能として、外部リポジトリのクローン直後に自動で `pip install` やテスト実行へ進むことを「コード実行リスク」として一度停止する場合があります。
そのため、セットアップは **`README.md` を自動解釈させるのではなく、人間側から明示的な手順として指示する** ことを推奨しています。

1. まず `git clone https://github.com/tencyo-sama/muse-auto-paper-trade.git` を実行する。
2. 次に [docs/PROMPTS.md](./docs/PROMPTS.md) の「**1. 初期セットアップ指示プロンプト**」をブラウザで開いてコピーし、Muse のチャットへ貼り付けて送信する（明示的許可付きで `venv` 作成・テスト・ウォッチリスト提案・`init-season`・スペース構築まで進みます）。

---

## 3. Muse 運用プロンプト集（コピペ用）

AI エージェントの間接プロンプトインジェクション誤検知を避けるため、コピペ用プロンプト一式は専用ファイル **[docs/PROMPTS.md](./docs/PROMPTS.md)** に分離しています。人間がブラウザ上で内容を確認し、使いたいものだけをコピーして Muse に貼り付けてください。

収録内容：
1. **初期セットアップ指示プロンプト**: 環境構築・日本株マイクロ縮図（20〜30銘柄）の提案＆承認・`user_data/watchlist.json` 保存・`init-season`・スペース構築
2. **日次定期タスク用「性格別プロンプト」3パターン**（全共通安全ルール・3段構成レポート・`MARKET_CLOSED` スキップ・`BANKRUPT` フィナーレ総括付き）:
   - ① **素の Muse そのまま（おすすめ）**
   - ② **冷静アナリストモード**
   - ③ **崖っぷち感情ジェットコースターモード**
3. **金曜夜の週間反省会用プロンプト**: `weekly-summary` による1週間の総括レポート

---

## 4. CLI コマンドリファレンス

| コマンド | 役割 |
| :--- | :--- |
| `venv/bin/python -m src.cli init-season` | 初期シーズン（または退場後の次シーズン）を `user_data/sim.db` に作成し、`user_data/dashboard.json` を初期化 |
| `venv/bin/python -m src.cli daily-prepare` | 営業日判定 → 分割調整 → `PENDING` 注文の始値約定 → 時価評価＆退場判定 → 市場データ＆ニュースを JSON 出力 |
| `venv/bin/python -m src.cli submit-orders --orders-json '<JSON>'` | 売買注文を検証して翌営業日始値約定の `PENDING` 注文として登録し、`dashboard.json` を更新 |
| `venv/bin/python -m src.cli weekly-summary` | 直近1週間の損益・勝敗・最大プラス／マイナス銘柄を JSON 出力 |
| `venv/bin/python -m src.cli export-dashboard` | SQLite から `user_data/dashboard.json` を再生成 |

#### `submit-orders` の注文 JSON 書式（BUY は `budget_yen` または `shares` のどちらか）
```json
[
  {
    "ticker": "7203.T",
    "side": "BUY",
    "budget_yen": 250000,
    "reason": "25日移動平均線を上抜け、出来高増加を確認したため押し目買い"
  },
  {
    "ticker": "285A.T",
    "side": "SELL",
    "shares": 50,
    "reason": "RSIが75超えで過熱感があるため半分を利益確定"
  }
]
```

---

## 5. クリーンアンインストール手順

本プロジェクトは仮想環境も個人データもすべて `muse-auto-paper-trade/` フォルダ内に完結しているため、以下の2ステップで OS 側にゴミを残さず完全に削除できます。

1. **Muse の定期実行タスクを削除**（日次売買タスク・金曜夜の週間反省会タスクを停止／削除し、必要に応じてスペースのリンクも解除）
2. **リポジトリフォルダを削除**
   ```bash
   cd ..
   rm -rf muse-auto-paper-trade
   ```

---

## 6. ライセンス

MIT License（詳細は [LICENSE](./LICENSE) を参照）
