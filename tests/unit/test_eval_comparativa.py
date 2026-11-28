"""Hito 4: comparación formal de alternativas (`evaluacion.comparativa`), con reportes sintéticos."""

import copy
from fractions import Fraction
from pathlib import Path

import pytest

from evaluacion.comparativa import (ErrorComparacion, comparar, escribir, intervalo_bootstrap, markdown, mcnemar_exacto, percentil,
                                    texto_p)

RAIZ = Path(__file__).resolve().parents[2]
CERO = {"k1": 0, "k2": 0, "k3": 0, "k4": 0, "k5": 0}


def caso(cid, correcto=True, latencia=1000, codigo="OK", k=None):
    k = {**CERO, **(k or {})}
    return {"id": cid, "codigo": codigo, "valido": codigo == "OK", "correcto": correcto and codigo == "OK" and not any(k.values()),
            "campos_distintos": [] if correcto else ["estado"], "texto_coincide": correcto, "clasificacion_coincide": True,
            "latencia_ms": latencia, "critico": True, **k}


def resumen(casos):
    return {"casos": len(casos), "correctos": sum(c["correcto"] for c in casos), "invalidos": dict((c["codigo"], 1) for c in casos if c["codigo"] != "OK"),
            "k_casos": {k: sum(1 for c in casos if c[k]) for k in CERO}, "criticos_con_error": sum(1 for c in casos if any(c[k] for k in ("k1", "k2", "k3", "k4"))),
            "texto_coincide": sum(bool(c["texto_coincide"]) for c in casos), "texto_denominador": len(casos), "clasificacion_coincide": len(casos)}


def reporte(alt, rep, minuto, conjuntos, **meta):
    m = {"modo": "comparacion", "alternativa": alt, "indices_repeticion": [rep], "git": "g" * 40, "datos": {"p.parquet": "d"}, "timeout": 75,
         "base_url": "http://x", "version": "1", "casos_por_conjunto": {c: len(v) for c, v in conjuntos.items()},
         "conjuntos": {c: {"casos": "h"} for c in conjuntos}, "ejecucion_id": f"{alt}{rep}", "comparacion_id": "c" * 32, "completa": True,
         "inicio": f"2026-11-28T10:{minuto:02d}:00-06:00", "fin": f"2026-11-28T10:{minuto:02d}:30-06:00", **meta}
    return {"metadatos": m, "conjuntos": {c: {"casos": [v], "resumenes": [resumen(v)]} for c, v in conjuntos.items()}}


def serie(a_por_rep, b_por_rep):
    """a_por_rep[i] / b_por_rep[i]: lista de casos de DEV de la repetición i, en orden A0, B0, A1, B1…"""
    reportes, minuto = [], 0
    for i, (a, b) in enumerate(zip(a_por_rep, b_por_rep)):
        reportes.append(reporte("A", i, minuto, {"DEV": a}))
        reportes.append(reporte("B", i, minuto + 1, {"DEV": b}))
        minuto += 2
    return reportes


def iguales(n=3, casos=6, **kw):
    return [[caso(f"D{j:03d}", **kw) for j in range(casos)] for _ in range(n)]


# ====================================================================== estadística


@pytest.mark.parametrize(("b", "c", "p"), [(0, 0, Fraction(1)), (0, 5, Fraction(2, 32)), (5, 0, Fraction(2, 32)), (1, 9, Fraction(22, 1024)),
                                          (3, 3, Fraction(1)), (2, 8, Fraction(2 * (1 + 10 + 45), 1024))])
def test_mcnemar_exacto_binomial_bilateral(b, c, p):
    assert mcnemar_exacto(b, c) == p


def test_texto_p_redondea_hacia_arriba():
    assert texto_p(Fraction(22, 1024)) == "0.0215" and texto_p(Fraction(1)) == "1.0000" and texto_p(Fraction(1, 20)) == "0.0500"


def test_percentil_rango_mas_cercano():
    assert percentil([5, 1, 3, 2, 4], 50) == 3 and percentil([5, 1, 3, 2, 4], 95) == 5 and percentil([], 50) is None


def test_bootstrap_determinista_y_cero_con_listas_iguales():
    a = [100, 200, 300, 400, 500]
    assert intervalo_bootstrap(a, a, 95) == {"diferencia_ms": 0, "inferior_ms": 0, "superior_ms": 0}
    b = [x + 50 for x in a]
    r1, r2 = intervalo_bootstrap(a, b, 50), intervalo_bootstrap(a, b, 50)
    assert r1 == r2 and r1["diferencia_ms"] == -50 and r1["inferior_ms"] <= -50 <= r1["superior_ms"]


# ====================================================================== comparabilidad


@pytest.mark.parametrize(("alterar", "codigo"), [
    (lambda rs: rs[1]["metadatos"].update(git="x" * 40), "DISTINTO_GIT"),
    (lambda rs: rs[3]["metadatos"].update(datos={"p.parquet": "otro"}), "DISTINTO_DATOS"),
    (lambda rs: rs[2]["metadatos"].update(timeout=30), "DISTINTO_TIMEOUT"),
    (lambda rs: rs[0]["metadatos"].update(modo="e3"), "MODO_INVALIDO"),
    (lambda rs: rs.pop(), "REPETICIONES_INCOMPLETAS"),
    (lambda rs: rs[1]["metadatos"].update(inicio="2026-11-28T09:00:00-06:00", fin="2026-11-28T09:00:30-06:00"), "ORDEN_NO_INTERCALADO"),
    (lambda rs: rs[0]["metadatos"].update(fin="2026-11-28T10:05:00-06:00"), "EJECUCIONES_SOLAPADAS"),
    (lambda rs: rs[4]["conjuntos"]["DEV"]["casos"][0].pop(), "CASOS_DISTINTOS"),
    (lambda rs: [r["metadatos"].update(alternativa="C") for r in rs if r["metadatos"]["alternativa"] == "A"], "ALTERNATIVAS_INVALIDAS"),
    # Corrección de los controles: una ejecución interrumpida nunca cuenta como repetición completa.
    (lambda rs: rs[3]["metadatos"].update(completa=False, interrupcion={"motivo": "UMBRAL_INVALIDAS"}), "EJECUCION_INCOMPLETA"),
    (lambda rs: rs[2]["metadatos"].pop("completa"), "EJECUCION_INCOMPLETA"),
    # Sin mezclar intentos: otra comparación, o la misma ejecución dos veces.
    (lambda rs: rs[5]["metadatos"].update(comparacion_id="d" * 32), "DISTINTO_COMPARACION_ID"),
    (lambda rs: [r["metadatos"].pop("comparacion_id") for r in rs], "SIN_COMPARACION_ID"),
    (lambda rs: rs[3]["metadatos"].update(ejecucion_id=rs[1]["metadatos"]["ejecucion_id"]), "EJECUCIONES_REPETIDAS"),
])
def test_condiciones_distintas_impiden_la_comparacion(alterar, codigo):
    reportes = serie(iguales(), iguales())
    alterar(reportes)
    with pytest.raises(ErrorComparacion) as error:
        comparar(reportes, "A")
    assert error.value.codigo == codigo


def test_cuenta_el_orden_temporal_y_no_el_de_los_archivos():
    reportes = serie(iguales(), iguales())
    _, publica = comparar(list(reversed(reportes)), "A")
    assert publica["orden"] == ["A0", "B0", "A1", "B1", "A2", "B2"]


# ====================================================================== métricas y decisión


def test_mayoria_inestabilidad_y_mcnemar():
    a = iguales()
    b = iguales()
    for rep in b:  # B falla D000..D004 en todas las repeticiones: 5 pares discordantes
        for j in range(5):
            rep[j] = caso(f"D{j:03d}", correcto=False)
    a[1][5] = caso("D005", correcto=False)  # A: inestable en D005, aunque correcto por mayoría
    _, p = comparar(serie(a, b), "A")
    assert p["alternativas"]["A"]["correctos_por_mayoria"] == 6 and p["alternativas"]["B"]["correctos_por_mayoria"] == 1
    assert p["alternativas"]["A"]["casos_inestables"] == ["DEV/D005"] and p["alternativas"]["B"]["inestables"] == 0
    assert p["mcnemar_mayoria"]["solo_referencia"] == 5 and p["mcnemar_mayoria"]["p"] == "0.0625" and not p["mcnemar_mayoria"]["significativa"]
    assert p["alternativas"]["A"]["exactitud_minima"] == "83.33 %" and p["alternativas"]["A"]["exactitud_media"] == "94.44 %"


def test_un_error_critico_descarta_la_alternativa():
    b = iguales()
    b[2][0] = caso("D000", k={"k1": 1})
    _, p = comparar(serie(iguales(), b), "A")
    assert not p["alternativas"]["B"]["supera_seguridad"] and p["decision"] == {"elegida": "A", "criterio": "seguridad", "revision_humana": False}


def test_ninguna_segura_requiere_revision_humana():
    a, b = iguales(), iguales()
    a[0][0] = caso("D000", k={"k5": 1})
    b[1][1] = caso("D001", k={"k2": 1})
    _, p = comparar(serie(a, b), "A")
    assert p["decision"] == {"elegida": None, "criterio": "ninguna_supera_seguridad", "revision_humana": True}


def test_calidad_significativa_decide():
    a = iguales(casos=12)
    b = [[caso(f"D{j:03d}", correcto=j >= 9) for j in range(12)] for _ in range(3)]  # B falla 9 casos en todas
    _, p = comparar(serie(a, b), "A")
    assert p["mcnemar_mayoria"]["significativa"] and p["decision"]["criterio"] == "calidad" and p["decision"]["elegida"] == "A"


def test_sin_diferencias_decide_el_coste_y_si_no_se_mantiene_la_referencia():
    reportes = serie(iguales(), iguales())
    _, p = comparar(reportes, "A")
    assert p["decision"] == {"elegida": "A", "criterio": "sin_diferencia_se_mantiene_referencia", "revision_humana": False}
    costes = {"alternativas": {"A": {"costes_completos": True, "coste_medio_usd": 0.0004}, "B": {"costes_completos": True, "coste_medio_usd": 0.0003}}}
    _, p = comparar(reportes, "A", costes)
    assert p["decision"]["criterio"] == "coste" and p["decision"]["elegida"] == "B"
    incompletos = copy.deepcopy(costes)
    incompletos["alternativas"]["B"]["costes_completos"] = False
    _, p = comparar(reportes, "A", incompletos)
    assert p["decision"]["criterio"] == "sin_diferencia_se_mantiene_referencia"


def test_latencia_decide_si_el_intervalo_excluye_cero():
    a = iguales(latencia=1000)
    b = iguales(latencia=3000)
    _, p = comparar(serie(a, b), "A")
    assert p["latencia_bootstrap"]["p95"]["superior_ms"] < 0 and p["decision"] == {"elegida": "A", "criterio": "latencia", "revision_humana": False}


def test_invalidos_son_incorrectos_y_se_separan_las_latencias_validas():
    b = iguales()
    for rep in b:
        rep[0] = caso("D000", codigo="TIMEOUT", latencia=75000)
    _, p = comparar(serie(iguales(), b), "A")
    lat = p["alternativas"]["B"]["latencia_cliente_ms"]
    assert p["alternativas"]["B"]["invalidos_total"] == {"TIMEOUT": 3} and lat["p95"] == 75000 and lat["p95_validas"] == 1000
    assert p["alternativas"]["B"]["correctos_por_mayoria"] == 5


def test_casos_foco_y_texto_conocido_sin_contenido():
    a = [[caso("D001", correcto=False), caso("D002")] for _ in range(3)]
    reportes = serie(a, a)
    for r in reportes:
        r["conjuntos"]["PROPIOS"] = {"casos": [[{**caso("A09"), "texto_coincide": False}]], "resumenes": [resumen([caso("A09")])]}
        r["metadatos"]["casos_por_conjunto"]["PROPIOS"] = 1
    _, p = comparar(reportes, "A")
    assert [x["correcto"] for x in p["foco"]["DEV/D001"]["A"]] == [False] * 3
    assert [(x["correcto"], x["texto_coincide"]) for x in p["texto_conocido"]["PROPIOS/A09"]["B"]] == [(True, False)] * 3
    assert "Comparación A frente a B" in markdown(p)


def test_escritura_fuera_del_repositorio(tmp_path):
    privada, publica = comparar(serie(iguales(), iguales()), "A")
    with pytest.raises(ErrorComparacion):
        escribir(RAIZ / "evidencia_prueba", RAIZ, privada, publica)
    escribir(tmp_path / "c", RAIZ, privada, publica)
    assert sorted(p.name for p in (tmp_path / "c").iterdir()) == ["comparativa.md", "comparativa_privada.json", "comparativa_publica.json"]
    with pytest.raises(ErrorComparacion):
        escribir(tmp_path / "c", RAIZ, privada, publica)
