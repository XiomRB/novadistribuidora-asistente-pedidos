"""Hito 4: agregación de costes y trazas por alternativa (`evaluacion_mlflow.comparativa.agregar`), sin MLflow."""

from evaluacion_mlflow.comparativa import agregar
from evaluacion_mlflow.registro import Costes, esperadas


def resumen(alt, rep, git="g"):
    return {"metadatos": {"alternativa": alt, "indices_repeticion": [rep], "ejecucion_id": f"{alt}{rep}", "git": git}}


def costes(esperadas_=4, encontradas=4, con_coste=4, cero=0, total=0.004, variante="base", modelo="m", version="g", latencias=(10, 20, 30, 40)):
    c = Costes(trazas_esperadas=esperadas_, trazas_encontradas=encontradas, con_coste=con_coste, coste_cero=cero, con_tokens=encontradas,
               tokens_entrada=100 * encontradas, tokens_salida=10 * encontradas, variantes=[variante], modelos=[modelo], versiones=[version],
               latencias_servidor_ms=list(latencias))
    c.coste_total_usd = total if c.completos else None
    return c


def test_esperadas_usa_los_indices_de_repeticion():
    assert esperadas({"casos_por_conjunto": {"DEV": 2, "PROPIOS": 1}, "repeticiones": 1, "indices_repeticion": [2]}) == {("DEV", "2"), ("PROPIOS", "2")}
    assert esperadas({"casos_por_conjunto": {"X": 1}, "repeticiones": 3}) == {("X", "0"), ("X", "1"), ("X", "2")}


def test_completo_y_comparable():
    r = agregar([resumen("A", 0), resumen("B", 0)], [costes(), costes(variante="catalogo", total=0.008, latencias=(50, 60, 70, 80))])
    a, b = r["alternativas"]["A"], r["alternativas"]["B"]
    assert r["comparable"] and r["incidencias"] == []
    assert (a["coste_total_usd"], a["coste_medio_usd"], a["coste_parcial_usd"]) == (0.004, 0.001, None)
    assert (b["latencia_servidor_p50_ms"], b["latencia_servidor_p95_ms"], b["latencias_servidor_n"]) == (60, 80, 4)


def test_costes_ausentes_no_dan_total_y_se_distinguen_de_cero():
    r = agregar([resumen("A", 0), resumen("B", 0)], [costes(con_coste=3, total=0.003), costes(variante="catalogo", cero=4, total=0.0)])
    a, b = r["alternativas"]["A"], r["alternativas"]["B"]
    assert a["coste_total_usd"] is None and a["coste_medio_usd"] is None and a["con_coste"] == 3
    assert "COSTES_INCOMPLETOS:A" in r["incidencias"] and r["comparable"]  # incompleto no invalida la calidad
    assert (b["coste_total_usd"], b["coste_cero"], b["costes_completos"]) == (0.0, 4, True)


def test_trazas_faltantes_y_etiquetas_incoherentes():
    r = agregar([resumen("A", 0), resumen("A", 1), resumen("B", 0)],
                [costes(encontradas=3, con_coste=3), costes(variante="catalogo"), costes(variante="catalogo")])
    assert "TRAZAS_FALTANTES:A" in r["incidencias"] and "ETIQUETAS_NO_UNICAS:A" in r["incidencias"] and not r["comparable"]


def test_versiones_y_modelos_distintos_invalidan():
    r = agregar([resumen("A", 0), resumen("B", 0, git="h")], [costes(), costes(variante="catalogo", modelo="otro", version="h")])
    assert {"MODELOS_DISTINTOS", "VERSIONES_DISTINTAS"} <= set(r["incidencias"]) and not r["comparable"]
    r = agregar([resumen("A", 0), resumen("B", 0)], [costes(), costes()])
    assert "VARIANTES_IGUALES" in r["incidencias"] and not r["comparable"]
    r = agregar([resumen("A", 0), resumen("B", 0)], [costes(), costes(variante="catalogo", version="otra")])
    assert "VERSION_DISTINTA_DEL_EVALUADOR:B0" in r["incidencias"] and not r["comparable"]
