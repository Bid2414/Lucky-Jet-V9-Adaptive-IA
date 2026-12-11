from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent


def test_static_miniapp_exists_and_contains_approved_palette():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert "#080F20" in html
    assert "#12D9F5" in html
    assert "#8B5CF6" in html
    assert "data-mode=\"ultra\"" in html


def test_static_miniapp_keeps_core_screens_and_api_contracts():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    for token in (
        "data-mode=\"2X-10X\"", "data-mode=\"grosse\"", "data-mode=\"ultra\"",
        "/api/miniapp/me", "/api/miniapp/predict", "/api/miniapp/history",
        "/api/miniapp/stats", "/api/miniapp/analytics", "/api/miniapp/feedback",
        "data-feedback=\"gain\"", "data-feedback=\"perte\"",
        "data-feedback=\"late\"", "data-feedback=\"early\"",
    ):
        assert token in html


def test_main_serves_static_html_from_root_and_miniapp():
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "send_from_directory(static_dir, \"index.html\")" in source
    assert "@flask_app.route(\"/miniapp\", methods=[\"GET\"])" in source
    assert '    "/"\n)\ndef index()' in source
    assert "MINIAPP_HTML" not in source


def test_static_html_has_no_ocr_or_manual_round_capture_controls():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8").lower()
    for forbidden in ("pytesseract", "tesseract", "importer une capture", "saisir une cote du tour"):
        assert forbidden not in html


def test_inline_javascript_is_present():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", html, re.S)
    assert scripts and any("/api/miniapp/predict" in script for script in scripts)
