"""Aviso de caída de Alpaca sin repetirse cada 30 min y texto libre -> comando."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import service
import commands


def test_alerta_una_vez_y_recordatorios_espaciados(monkeypatch):
    enviados = []
    monkeypatch.setattr(service, "say", lambda t, *a, **k: enviados.append(t))
    service._down_notes.clear()
    t0 = 1_000_000.0
    assert service.alert_down("alpaca", "caído", now=t0)
    for m in range(5, 119, 5):                      # cada 5 min durante casi 2 h: nada
        assert not service.alert_down("alpaca", "caído", now=t0 + m * 60)
    assert len(enviados) == 1
    assert service.alert_down("alpaca", "caído", now=t0 + 120 * 60)      # 1.er recordatorio a las 2 h
    assert not service.alert_down("alpaca", "caído", now=t0 + 125 * 60)
    assert service.alert_down("alpaca", "caído", now=t0 + 360 * 60)
    assert service.alert_down("alpaca", "caído", now=t0 + 1440 * 60)
    assert not service.alert_down("alpaca", "caído", now=t0 + 5000 * 60)  # después, calla
    assert len(enviados) == 4


def test_nueva_caida_vuelve_a_avisar(monkeypatch):
    enviados = []
    monkeypatch.setattr(service, "say", lambda t, *a, **k: enviados.append(t))
    service._down_notes.clear()
    service.alert_down("alpaca", "x", now=1.0)
    service._down_notes.pop("alpaca")               # lo que hace health() al recuperarse
    assert service.alert_down("alpaca", "x", now=2.0)


def test_texto_libre():
    f = commands.free_text_command
    assert f("Y ahora?") == "/estado"
    assert f("¿Cómo va?") == "/estado"
    assert f("qué tengo abierto") == "/posiciones"
    assert f("cómo ha ido hoy") == "/resumen"
    assert f("/estado") is None
    assert f("compra 10 acciones de AAPL ahora mismo por favor") is None
    assert f("asdfgh") is None
