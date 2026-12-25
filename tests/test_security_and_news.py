"""セキュリティ・ニュースサニタイズ・XXE防御・ダッシュボード静的検査テスト."""

from __future__ import annotations

from pathlib import Path
import defusedxml
import pytest

from src.config import PROJECT_ROOT, resolve_safe_path
from src.news import parse_rss_headlines, sanitize_headline
from src.validators import load_watchlist, validate_tse_ticker


def test_ticker_validation_allows_alphanumeric_tse_and_rejects_foreign() -> None:
    assert validate_tse_ticker("7203.T") == "7203.T"
    assert validate_tse_ticker("285a.t") == "285A.T"
    assert validate_tse_ticker(" 130A.T ") == "130A.T"

    for invalid in ("AAPL", "7203", "7203.OS", "A203.T", "7203.T; DROP TABLE", ""):
        with pytest.raises(ValueError):
            validate_tse_ticker(invalid)


def test_path_traversal_is_blocked(tmp_path: Path) -> None:
    base = tmp_path / "sandbox"
    base.mkdir()
    safe = resolve_safe_path(base, "user_data/sim.db")
    assert str(safe).startswith(str(base.resolve()) + "/")

    # ../ によるディレクトリ脱出を拒否
    with pytest.raises(ValueError):
        resolve_safe_path(base, "../outside.txt")

    # プレフィックス部分一致バイパス（/sandbox-malicious）を拒否
    evil = tmp_path / "sandbox-malicious" / "steal.db"
    with pytest.raises(ValueError):
        resolve_safe_path(base, evil)


def test_news_sanitization_strips_html_control_chars_limits_100_and_blocks_ugc() -> None:
    dirty = "<b>速報</b><script>alert(1)</script>トヨタ\x00\x07決算\u202e大幅増益 " + "あ" * 120
    clean = sanitize_headline(dirty)
    assert "<" not in clean and ">" not in clean
    assert "\x00" not in clean and "\x07" not in clean and "\u202e" not in clean
    assert len(clean) <= 100
    assert clean.endswith("…")

    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
      <item>
        <title>&lt;b&gt;日経平均が反発&lt;/b&gt; 半導体株に買い</title>
        <source>日本経済新聞</source>
        <pubDate>Mon, 05 Jan 2026 07:00:00 GMT</pubDate>
      </item>
      <item>
        <title>【朗報】掲示板で大盛り上がり</title>
        <source>Yahoo!ファイナンス掲示板</source>
        <pubDate>Mon, 05 Jan 2026 07:10:00 GMT</pubDate>
      </item>
    </channel></rss>
    """.encode("utf-8")

    items = parse_rss_headlines(rss_xml, max_items=5)
    assert len(items) == 1
    assert items[0]["title"] == "日経平均が反発 半導体株に買い"
    assert items[0]["source"] == "日本経済新聞"


def test_news_xml_parser_blocks_xxe_payload() -> None:
    xxe_payload = b"""<?xml version="1.0" encoding="UTF-8"?>
    <!DOCTYPE foo [ <!ENTITY xxe SYSTEM "file:///etc/passwd"> ]>
    <rss><channel><item><title>&xxe;</title></item></channel></rss>
    """
    with pytest.raises(defusedxml.DTDForbidden):
        parse_rss_headlines(xxe_payload)


def test_dashboard_static_security_controls() -> None:
    html_text = (PROJECT_ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
    js_text = (PROJECT_ROOT / "dashboard" / "app.js").read_text(encoding="utf-8")

    # CSPとSRIが設定され、unsafe-inlineが使われていないこと
    assert "Content-Security-Policy" in html_text
    assert "unsafe-inline" not in html_text
    assert "unsafe-eval" not in html_text
    assert 'integrity="sha384-' in html_text
    assert 'crossorigin="anonymous"' in html_text

    # XSS危険APIやネイティブダイアログを一切使っていないこと（コメント行を除く）
    code_lines = [
        line for line in js_text.splitlines() if not line.lstrip().startswith(("*", "//", "/*"))
    ]
    code_body = "\n".join(code_lines)
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "alert(", "confirm(", "prompt("):
        assert forbidden not in code_body, f"禁止されたDOM/ダイアログAPIが検出されました: {forbidden}"


def test_watchlist_example_json_is_valid() -> None:
    example_path = PROJECT_ROOT / "user_data" / "watchlist.example.json"
    stocks = load_watchlist(example_path)
    assert len(stocks) >= 20
    tickers = {s.ticker for s in stocks}
    assert "7203.T" in tickers
    assert "285A.T" in tickers
