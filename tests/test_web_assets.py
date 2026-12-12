"""页面升级后必须引用当前资源，避免旧脚本与新策略目录混用。"""

import hashlib

from web import backend


def test_page_versions_assets_and_disables_html_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "STATIC_DIR", tmp_path)
    page = tmp_path / "index.html"
    page.write_text('<link href="/static/style.css"><script src="/static/backtest.js"></script>', encoding="utf-8")
    (tmp_path / "style.css").write_text("body {}", encoding="utf-8")
    script = tmp_path / "backtest.js"
    script.write_text("first version", encoding="utf-8")
    first = backend.render_page(page)
    assert first.headers["cache-control"] == "no-store"
    version = hashlib.sha256(script.read_bytes()).hexdigest()[:12]
    assert f'/static/backtest.js?v={version}"' in first.body.decode()
    script.write_text("second version", encoding="utf-8")
    second = backend.render_page(page)
    assert first.body != second.body


def test_research_relative_assets_are_versioned(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "STATIC_DIR", tmp_path)
    page = tmp_path / "research.html"
    page.write_text('<script src="./static/research.js"></script>', encoding="utf-8")
    (tmp_path / "research.js").write_text("research", encoding="utf-8")
    assert './static/research.js?v=' in backend.render_page(page).body.decode()
