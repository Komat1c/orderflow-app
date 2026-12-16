from __future__ import annotations

from pathlib import Path


def test_android_dark_mode_invariants() -> None:
    prefs = Path("android/app/src/main/java/com/orderflow/app/Prefs.kt").read_text(encoding="utf-8")
    main_kt = Path("android/app/src/main/java/com/orderflow/app/MainActivity.kt").read_text(encoding="utf-8")
    settings_kt = Path("android/app/src/main/java/com/orderflow/app/SettingsActivity.kt").read_text(encoding="utf-8")

    assert "THEME_DARK" in prefs and "fun isDarkTheme(" in prefs and "fun setTheme(" in prefs
    assert "fun setTheme(mode: String)" in main_kt
    assert "fun getTheme(): String" in main_kt
    assert "&theme=$themeMode" in main_kt
    assert "TradingService.restart(" in main_kt
    assert "TradingService.stopBot(" in main_kt
    assert "healthInstance()" in main_kt
    assert "Prefs.isDarkTheme(this)" in settings_kt
    assert "#0D1016" in settings_kt
    assert "WindowInsets.Type.ime()" in settings_kt


def test_dashboard_dark_mode_toggle_invariants() -> None:
    css = Path("src/orderflow/runtime/static/style.css").read_text(encoding="utf-8")
    html = Path("src/orderflow/runtime/static/index.html").read_text(encoding="utf-8")
    js = Path("src/orderflow/runtime/static/app.js").read_text(encoding="utf-8")

    assert ':root[data-theme="dark"]' in css
    assert ':root[data-theme="light"]' in css
    assert 'data-theme-opt="dark"' in html
    assert 'data-theme-opt="light"' in html
    assert 'data-theme-opt="system"' in html
    assert "function applyTheme(" in js
    assert "const px = (v) =>" in js
    assert "grossLoss > 0 ? grossWin / grossLoss : null" in js
