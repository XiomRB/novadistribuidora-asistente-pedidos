"""Hito 4: agregación de costes y trazas por alternativa (`evaluacion_mlflow.comparativa.agregar`), sin MLflow."""

from types import SimpleNamespace

from evaluacion_mlflow.comparativa import agregar
from evaluacion_mlflow.registro import Costes, costes_de_ejecucion, esperadas


def resumen(alt, rep, git="g"):
    return {"metadatos": {"alternativa": alt, "indices_repeticion": [rep], "ejecucion_id": f"{alt}{rep}", "git": git}}


def costes(esperadas_=4, encontradas=4, con_coste=4, cero=0, total=0.004, variante="base", modelo="m", version="g", latencias=(10, 20, 30, 40)):
    c = Costes(trazas_esperadas=esperadas_, trazas_encontradas=encontradas, con_coste=con_coste, coste_cero=cero, con_tokens=encontradas,
               tokens_entrada=100 * encontradas, tokens_salida=10 * encontradas, variantes=[variante], modelos=[modelo], versiones=[version],
               latencias_servidor_ms=list(latencias))
    c.coste_total_usd = total if c.completos else None
    c.suma_informada_usd = total if con_coste else None  # parcial si faltan costes; None si no se informó ninguno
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


# ====================================================================== corrección de los controles


def test_costes_parciales_se_acumulan_y_la_cobertura_va_aparte():
    # A0 completo (0.004, 4/4) y A1 parcial (0.003 informado, 3/4): el informado suma 0.007, sin total.
    r = agregar([resumen("A", 0), resumen("B", 0), resumen("A", 1), resumen("B", 1)],
                [costes(), costes(variante="catalogo"), costes(con_coste=3, total=0.003), costes(variante="catalogo")])
    a, b = r["alternativas"]["A"], r["alternativas"]["B"]
    assert (a["coste_informado_usd"], a["coste_parcial_usd"], a["coste_total_usd"], a["coste_medio_usd"]) == (0.007, 0.007, None, None)
    assert a["cobertura_coste"] == "7/8" and not a["costes_completos"]
    assert (b["coste_informado_usd"], b["coste_total_usd"], b["cobertura_coste"]) == (0.008, 0.008, "8/8")


def test_sin_ningun_coste_informado_es_none_y_no_cero():
    r = agregar([resumen("A", 0), resumen("B", 0)], [costes(con_coste=0, total=None), costes(variante="catalogo", cero=4, total=0.0)])
    a, b = r["alternativas"]["A"], r["alternativas"]["B"]
    assert (a["coste_informado_usd"], a["coste_parcial_usd"], a["coste_total_usd"], a["cobertura_coste"]) == (None, None, None, "0/4")
    assert (b["coste_informado_usd"], b["coste_total_usd"], b["coste_cero"]) == (0.0, 0.0, 4)  # cero informado, distinto de ausente


def test_una_ejecucion_incompleta_invalida_la_comparabilidad():
    incompleta = resumen("B", 0)
    incompleta["metadatos"]["completa"] = False
    r = agregar([resumen("A", 0), incompleta], [costes(), costes(variante="catalogo")])
    assert "EJECUCION_INCOMPLETA:B0" in r["incidencias"] and not r["comparable"]


def _traza(caso, coste, ejecucion="e1", conjunto="DEV", repeticion="0"):
    tags = {"evaluacion.ejecucion": ejecucion, "evaluacion.conjunto": conjunto, "evaluacion.repeticion": repeticion, "evaluacion.caso": caso,
            "variante": "base", "modelo": "m", "version": "g"}
    spans = [SimpleNamespace(name="interprete", attributes={"coste_usd": coste, "tokens_entrada": 10, "tokens_salida": 1}),
             SimpleNamespace(name="pedido", attributes={"latencia_ms": 100})]
    return SimpleNamespace(info=SimpleNamespace(tags=tags), data=SimpleNamespace(spans=spans))


def _meta(**extra):
    return {"ejecucion_id": "e1", "casos_por_conjunto": {"DEV": 4}, "repeticiones": 1, "indices_repeticion": [0], **extra}


def test_costes_de_ejecucion_suma_lo_informado_sin_convertir_none_en_cero():
    trazas = [_traza("D1", 0.001), _traza("D2", None), _traza("D3", 0.002), _traza("D4", 0)]
    c = costes_de_ejecucion(_meta(), "x", espera_s=0, buscar=lambda *_: trazas)
    assert (c.suma_informada_usd, c.coste_total_usd, c.con_coste, c.coste_cero, c.completos) == (0.003, None, 3, 1, False)
    ninguno = costes_de_ejecucion(_meta(), "x", espera_s=0, buscar=lambda *_: [_traza(f"D{i}", None) for i in range(4)])
    assert (ninguno.suma_informada_usd, ninguno.coste_total_usd, ninguno.con_coste) == (None, None, 0)


def test_ejecucion_interrumpida_espera_solo_las_solicitudes_enviadas():
    c = costes_de_ejecucion(_meta(completa=False, solicitudes_enviadas=2), "x", espera_s=0,
                            buscar=lambda *_: [_traza("D1", 0.001), _traza("D2", 0.001)])
    assert (c.trazas_esperadas, c.trazas_encontradas, c.completos, c.suma_informada_usd) == (2, 2, True, 0.002)
