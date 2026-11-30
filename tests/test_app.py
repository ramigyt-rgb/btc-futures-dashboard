"""Smoke test de la app Streamlit con datos sintéticos (corre en CI)."""
import pytest

pytest.importorskip("streamlit")
pytest.importorskip("plotly")


def test_app_renders(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("BTCDASH_PROVIDER", "synthetic")
    monkeypatch.setenv("BTCDASH_DB_PATH", str(tmp_path / "app.sqlite"))
    monkeypatch.delenv("ACCESS_KEY", raising=False)
    at = AppTest.from_file("../app.py", default_timeout=180)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert len(at.tabs) >= 5
    # correr el backtest desde la UI
    btn = [b for b in at.button if "Correr backtest" in b.label]
    assert btn
    btn[0].click().run()
    assert not at.exception, [e.value for e in at.exception]
    # cambiar de estrategia y de modo
    at.sidebar.selectbox[0].set_value("Sweep de Liquidez").run()
    at.sidebar.selectbox[1].set_value("Personalizado").run()
    assert not at.exception, [e.value for e in at.exception]


def test_app_requires_key(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("BTCDASH_PROVIDER", "synthetic")
    monkeypatch.setenv("BTCDASH_DB_PATH", str(tmp_path / "app2.sqlite"))
    monkeypatch.setenv("ACCESS_KEY", "secreta")
    at = AppTest.from_file("../app.py", default_timeout=60)
    at.run()
    assert not at.exception
    assert len(at.tabs) == 0
    at.text_input[0].input("mala")
    at.button[0].click().run()
    assert len(at.tabs) == 0
    at.text_input[0].input("secreta")
    at.button[0].click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert len(at.tabs) >= 5
