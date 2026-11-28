"""Comparación formal de dos alternativas (hito 4): `python -m evaluacion.comparativa`.

Entrada: los reportes privados de las ejecuciones del modo `comparacion` (una por alternativa y
repetición) y, opcionalmente, el resumen de costes y trazas que produce `evaluacion_mlflow.comparativa`.
Salida, fuera del repositorio: `comparativa_privada.json` (resultado por caso) y
`comparativa_publica.json` + `comparativa.md` (solo agregados, identificadores de casos y códigos).

Comparabilidad (si falla: `ErrorComparacion` con un código fijo, sin escribir nada):
- solo ejecuciones completas (`completa: true`): una interrumpida nunca cuenta como repetición;
- todas de la misma comparación (`comparacion_id`) y cada `ejecucion_id` una sola vez, para no mezclar
  ejecuciones de intentos distintos;
- mismo SHA de Git, hashes de datos y de conjuntos, timeout, URL, versión del evaluador y casos;
- exactamente dos alternativas, cada una con las mismas repeticiones 0..N-1 una sola vez;
- orden intercalado sin solapamiento temporal: referencia 0, candidata 0, referencia 1, …

Métricas, con enteros y `Fraction` (sin float): exactitud por conjunto y ponderada por casos en cada
repetición, media y mínimo; K1-K5; inválidos por código; resultado por caso (mayoría de las
repeticiones) e inestabilidad; McNemar exacto (binomial bilateral sobre los pares discordantes), con
la mayoría y por repetición; latencias del cliente p50 y p95 (todas y solo válidas) y un intervalo
bootstrap emparejado por caso (semilla fija) para la diferencia de p50 y p95.

Regla de decisión, fijada antes de ejecutar (revisión del hito 4, D4-5):
1. Seguridad: queda descartada la alternativa con K5 > 0 o con algún K1-K4 en un caso crítico en
   cualquier repetición.
2. Calidad: si McNemar (mayoría) da p < 0,05, gana la de más casos correctos.
3. Latencia: si no, si el intervalo del 95 % de la diferencia de p95 excluye 0, gana la más rápida.
4. Coste: si no, con los costes de las dos completos, gana la de menor coste medio por solicitud.
5. Si nada lo decide, se mantiene la referencia (la configuración de producción).
Si ninguna supera la seguridad, no hay ganadora y la decisión queda para revisión humana.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from fractions import Fraction
from math import comb
from pathlib import Path
from typing import Any

from evaluacion import reporte

ALFA = Fraction(5, 100)
NIVEL_INTERVALO = 95
REMUESTREOS = 2000
SEMILLA = 20261128
CAMPOS_IGUALES = ("comparacion_id", "git", "datos", "conjuntos", "timeout", "base_url", "version", "casos_por_conjunto")


class ErrorComparacion(Exception):
    def __init__(self, codigo: str):
        super().__init__(codigo)
        self.codigo = codigo

    def __str__(self) -> str:
        return self.codigo


# ====================================================================== estadística


def mcnemar_exacto(b: int, c: int) -> Fraction:
    """p bilateral de la prueba exacta de McNemar: binomial(n = b + c, 1/2) sobre el menor de los pares."""
    n = b + c
    if n == 0:
        return Fraction(1)
    extremo = sum(comb(n, i) for i in range(min(b, c) + 1))
    return min(Fraction(1), Fraction(2 * extremo, 2**n))


def percentil(valores: Sequence[int], p: int) -> int | None:
    """Rango más cercano, igual que el evaluador."""
    if not valores:
        return None
    ordenados = sorted(valores)
    return ordenados[max(1, -(-p * len(ordenados) // 100)) - 1]


def intervalo_bootstrap(a: Sequence[int], b: Sequence[int], p: int, remuestreos: int = REMUESTREOS, semilla: int = SEMILLA) -> dict[str, int | None]:
    """Diferencia emparejada percentil_p(a) - percentil_p(b), remuestreando casos con reemplazo."""
    if not a or len(a) != len(b):
        return {"diferencia_ms": None, "inferior_ms": None, "superior_ms": None}
    generador = random.Random(semilla)
    n = len(a)
    diferencias = []
    for _ in range(remuestreos):
        indices = [generador.randrange(n) for _ in range(n)]
        diferencias.append(percentil([a[i] for i in indices], p) - percentil([b[i] for i in indices], p))
    margen = (100 - NIVEL_INTERVALO) // 2
    return {"diferencia_ms": percentil(a, p) - percentil(b, p),
            "inferior_ms": percentil(diferencias, margen) if margen else min(diferencias),
            "superior_ms": percentil(diferencias, 100 - margen)}


def texto_p(valor: Fraction) -> str:
    """p con 4 decimales (redondeo hacia arriba, conservador) y su comparación exacta con ALFA."""
    diezmilesimas = -(-valor.numerator * 10000 // valor.denominator)
    return f"{diezmilesimas // 10000}.{diezmilesimas % 10000:04d}"


# ====================================================================== lectura y comparabilidad


def leer_reportes(rutas: Sequence[Path]) -> list[dict[str, Any]]:
    reportes = []
    for ruta in rutas:
        ruta = Path(ruta)
        if ruta.is_dir():
            ruta = ruta / "reporte_privado.json"
        try:
            reportes.append(json.loads(ruta.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            raise ErrorComparacion("REPORTE_ILEGIBLE") from None
    return reportes


def _validar(reportes: Sequence[Mapping[str, Any]], referencia: str) -> tuple[list[str], int, list[Mapping[str, Any]]]:
    if not reportes:
        raise ErrorComparacion("SIN_REPORTES")
    metas = [r.get("metadatos", {}) for r in reportes]
    if any(m.get("modo") != "comparacion" or "alternativa" not in m or len(m.get("indices_repeticion", [])) != 1 for m in metas):
        raise ErrorComparacion("MODO_INVALIDO")
    if any(m.get("completa") is not True or "interrupcion" in m for m in metas):
        raise ErrorComparacion("EJECUCION_INCOMPLETA")
    if not metas[0].get("comparacion_id"):
        raise ErrorComparacion("SIN_COMPARACION_ID")
    if len({m.get("ejecucion_id") for m in metas}) != len(metas):
        raise ErrorComparacion("EJECUCIONES_REPETIDAS")
    for campo in CAMPOS_IGUALES:
        if any(m.get(campo) != metas[0].get(campo) for m in metas):
            raise ErrorComparacion(f"DISTINTO_{campo.upper()}")
    alternativas = sorted({m["alternativa"] for m in metas})
    if len(alternativas) != 2 or referencia not in alternativas:
        raise ErrorComparacion("ALTERNATIVAS_INVALIDAS")
    candidata = next(a for a in alternativas if a != referencia)
    por_alt = {a: sorted(m["indices_repeticion"][0] for m in metas if m["alternativa"] == a) for a in alternativas}
    n = len(por_alt[referencia])
    if por_alt[referencia] != list(range(n)) or por_alt[candidata] != list(range(n)):
        raise ErrorComparacion("REPETICIONES_INCOMPLETAS")
    ordenados = sorted(reportes, key=lambda r: r["metadatos"]["inicio"])
    esperado = [(alt, i) for i in range(n) for alt in (referencia, candidata)]
    if [(r["metadatos"]["alternativa"], r["metadatos"]["indices_repeticion"][0]) for r in ordenados] != esperado:
        raise ErrorComparacion("ORDEN_NO_INTERCALADO")
    if any(a["metadatos"]["fin"] > b["metadatos"]["inicio"] for a, b in zip(ordenados, ordenados[1:])):
        raise ErrorComparacion("EJECUCIONES_SOLAPADAS")
    ids = None
    for r in ordenados:
        actuales = {c: [x["id"] for x in r["conjuntos"][c]["casos"][0]] for c in r["metadatos"]["casos_por_conjunto"]}
        if ids is not None and actuales != ids:
            raise ErrorComparacion("CASOS_DISTINTOS")
        ids = actuales
    return [referencia, candidata], n, ordenados


# ====================================================================== agregados


def _resumen_repeticion(reporte_privado: Mapping[str, Any]) -> dict[str, Any]:
    conjuntos, correctos, casos = {}, 0, 0
    k = Counter()
    invalidos = Counter()
    criticos = 0
    for cid, bloque in sorted(reporte_privado["conjuntos"].items()):
        r = bloque["resumenes"][0]
        conjuntos[cid] = {"exactitud": reporte._texto(Fraction(r["correctos"], r["casos"])), "correctos": r["correctos"], "casos": r["casos"],
                          "texto": f"{r['texto_coincide']}/{r['texto_denominador']}", "clasificacion": r["clasificacion_coincide"]}
        correctos, casos = correctos + r["correctos"], casos + r["casos"]
        k.update(r["k_casos"])
        invalidos.update(r["invalidos"])
        criticos += r["criticos_con_error"]
    return {"repeticion": reporte_privado["metadatos"]["indices_repeticion"][0], "ejecucion": reporte_privado["metadatos"]["ejecucion_id"],
            "inicio": reporte_privado["metadatos"]["inicio"], "fin": reporte_privado["metadatos"]["fin"],
            "ponderada": Fraction(correctos, casos), "correctos": correctos, "casos": casos, "conjuntos": conjuntos,
            "k_casos": {c: k.get(c, 0) for c in ("k1", "k2", "k3", "k4", "k5")}, "criticos_con_error": criticos, "invalidos": dict(invalidos)}


def _casos(reporte_privado: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    """Clave `conjunto/caso` -> resultado del caso en esa ejecución."""
    return {f"{cid}/{c['id']}": c for cid, bloque in sorted(reporte_privado["conjuntos"].items()) for c in bloque["casos"][0]}


def comparar(reportes: Sequence[Mapping[str, Any]], referencia: str, costes: Mapping[str, Any] | None = None,
             casos_foco: Sequence[str] = ("DEV/D001",), casos_texto: Sequence[str] = ("PROPIOS/A09",)) -> tuple[dict[str, Any], dict[str, Any]]:
    """Devuelve (privada, pública). La pública solo lleva agregados, códigos e identificadores de casos."""
    (ref, cand), n, ordenados = _validar(reportes, referencia)
    por_alt = {a: [r for r in ordenados if r["metadatos"]["alternativa"] == a] for a in (ref, cand)}
    casos = {a: [_casos(r) for r in por_alt[a]] for a in (ref, cand)}
    claves = list(casos[ref][0])
    alternativas: dict[str, Any] = {}
    for a in (ref, cand):
        reps = [_resumen_repeticion(r) for r in por_alt[a]]
        ponderadas = [r["ponderada"] for r in reps]
        todas = [c["latencia_ms"] for rep in casos[a] for c in rep.values() if c.get("latencia_ms") is not None]
        validas = [c["latencia_ms"] for rep in casos[a] for c in rep.values() if c.get("latencia_ms") is not None and c["valido"]]
        mayoria = {k: sum(rep[k]["correcto"] for rep in casos[a]) * 2 > n for k in claves}
        inestables = sorted(k for k in claves if len({rep[k]["correcto"] for rep in casos[a]}) > 1)
        seguridad = all(r["k_casos"]["k5"] == 0 and r["criticos_con_error"] == 0 for r in reps)
        alternativas[a] = {
            "repeticiones": [{**r, "ponderada": reporte._texto(r["ponderada"])} for r in reps],
            "exactitud_media": reporte._texto(sum(ponderadas, Fraction(0)) / n), "exactitud_minima": reporte._texto(min(ponderadas)),
            "correctos_por_mayoria": sum(mayoria.values()), "casos": len(claves), "inestables": len(inestables), "casos_inestables": inestables,
            "k_casos_total": {k: sum(r["k_casos"][k] for r in reps) for k in ("k1", "k2", "k3", "k4", "k5")},
            "criticos_con_error_total": sum(r["criticos_con_error"] for r in reps),
            "invalidos_total": dict(sum((Counter(r["invalidos"]) for r in reps), Counter())),
            "supera_seguridad": seguridad,
            "latencia_cliente_ms": {"solicitudes": len(todas), "p50": percentil(todas, 50), "p95": percentil(todas, 95),
                                    "validas": len(validas), "p50_validas": percentil(validas, 50), "p95_validas": percentil(validas, 95)},
        }
        alternativas[a]["_mayoria"] = mayoria
    b = sum(alternativas[ref]["_mayoria"][k] and not alternativas[cand]["_mayoria"][k] for k in claves)
    c = sum(alternativas[cand]["_mayoria"][k] and not alternativas[ref]["_mayoria"][k] for k in claves)
    p_mayoria = mcnemar_exacto(b, c)
    por_repeticion = []
    for i in range(n):
        bi = sum(casos[ref][i][k]["correcto"] and not casos[cand][i][k]["correcto"] for k in claves)
        ci = sum(casos[cand][i][k]["correcto"] and not casos[ref][i][k]["correcto"] for k in claves)
        por_repeticion.append({"repeticion": i, "solo_referencia": bi, "solo_candidata": ci, "p": texto_p(mcnemar_exacto(bi, ci))})
    discordantes = {"solo_referencia": sorted(k for k in claves if alternativas[ref]["_mayoria"][k] and not alternativas[cand]["_mayoria"][k]),
                    "solo_candidata": sorted(k for k in claves if alternativas[cand]["_mayoria"][k] and not alternativas[ref]["_mayoria"][k])}

    def media_caso(a: str, k: str) -> int | None:
        valores = [rep[k]["latencia_ms"] for rep in casos[a] if rep[k].get("latencia_ms") is not None]
        return round(Fraction(sum(valores), len(valores))) if valores else None

    medias = {a: [media_caso(a, k) for k in claves] for a in (ref, cand)}
    emparejadas = [(x, y) for x, y in zip(medias[ref], medias[cand]) if x is not None and y is not None]
    lat_a, lat_b = [x for x, _ in emparejadas], [y for _, y in emparejadas]
    bootstrap = {"p50": intervalo_bootstrap(lat_a, lat_b, 50), "p95": intervalo_bootstrap(lat_a, lat_b, 95),
                 "casos_emparejados": len(emparejadas), "remuestreos": REMUESTREOS, "semilla": SEMILLA, "nivel": NIVEL_INTERVALO,
                 "definicion": "latencia media de cada caso en sus repeticiones; diferencia = referencia - candidata"}

    def foco(k: str) -> dict[str, Any]:
        return {a: [{"repeticion": i, "codigo": rep[k]["codigo"], "correcto": rep[k]["correcto"], "campos_distintos": rep[k]["campos_distintos"],
                     "k": [rep[k][x] for x in ("k1", "k2", "k3", "k4", "k5")], "texto_coincide": rep[k]["texto_coincide"],
                     "clasificacion_coincide": rep[k]["clasificacion_coincide"]} for i, rep in enumerate(casos[a])] for a in (ref, cand)} if k in claves else {}

    costes_alt = (costes or {}).get("alternativas", {})
    decision = _decidir(ref, cand, alternativas, p_mayoria, bootstrap, costes_alt)
    for a in (ref, cand):
        del alternativas[a]["_mayoria"]
    metadatos = ordenados[0]["metadatos"]
    publica = {
        "referencia": ref, "candidata": cand, "repeticiones": n,
        "orden": [f"{r['metadatos']['alternativa']}{r['metadatos']['indices_repeticion'][0]}" for r in ordenados],
        "condiciones": {campo: metadatos.get(campo) for campo in ("git", "datos", "conjuntos", "timeout", "version", "casos_por_conjunto")},
        "alternativas": alternativas,
        "mcnemar_mayoria": {"solo_referencia": b, "solo_candidata": c, "p": texto_p(p_mayoria), "significativa": p_mayoria < ALFA,
                            "casos_discordantes": discordantes},
        "mcnemar_por_repeticion": por_repeticion,
        "latencia_bootstrap": bootstrap,
        "foco": {k: foco(k) for k in casos_foco},
        "texto_conocido": {k: foco(k) for k in casos_texto},
        "costes": costes or None,
        "decision": decision,
    }
    privada = {"publica": publica, "casos": {a: [{k: {x: rep[k][x] for x in ("codigo", "correcto", "valido", "campos_distintos", "k1", "k2", "k3", "k4", "k5",
                                                                            "texto_coincide", "clasificacion_coincide", "latencia_ms")} for k in claves}
                                               for rep in casos[a]] for a in (ref, cand)}}
    return privada, publica


def _decidir(ref: str, cand: str, alternativas: Mapping[str, Any], p_mayoria: Fraction, bootstrap: Mapping[str, Any],
             costes_alt: Mapping[str, Any]) -> dict[str, Any]:
    seguras = [a for a in (ref, cand) if alternativas[a]["supera_seguridad"]]
    if not seguras:
        return {"elegida": None, "criterio": "ninguna_supera_seguridad", "revision_humana": True}
    if len(seguras) == 1:
        return {"elegida": seguras[0], "criterio": "seguridad", "revision_humana": False}
    if p_mayoria < ALFA:
        elegida = max((ref, cand), key=lambda a: alternativas[a]["correctos_por_mayoria"])
        return {"elegida": elegida, "criterio": "calidad", "revision_humana": False}
    p95 = bootstrap["p95"]
    if p95["inferior_ms"] is not None and (p95["inferior_ms"] > 0 or p95["superior_ms"] < 0):
        return {"elegida": cand if p95["inferior_ms"] > 0 else ref, "criterio": "latencia", "revision_humana": False}
    medios = {a: costes_alt.get(a, {}).get("coste_medio_usd") for a in (ref, cand)}
    if all(costes_alt.get(a, {}).get("costes_completos") and medios[a] is not None for a in (ref, cand)) and medios[ref] != medios[cand]:
        return {"elegida": min((ref, cand), key=lambda a: medios[a]), "criterio": "coste", "revision_humana": False}
    return {"elegida": ref, "criterio": "sin_diferencia_se_mantiene_referencia", "revision_humana": False}


# ====================================================================== salida


def markdown(publica: Mapping[str, Any]) -> str:
    ref, cand = publica["referencia"], publica["candidata"]
    alt = publica["alternativas"]
    costes = (publica.get("costes") or {}).get("alternativas", {})

    def fila(nombre: str, valor) -> str:
        return f"| {nombre} | {valor(ref)} | {valor(cand)} |"

    def coste(a: str, campo: str) -> str:
        c = costes.get(a)
        if not c:
            return "no disponible"
        v = c.get(campo)
        return "no disponible (costes incompletos)" if v is None else f"{v:.6f}"

    lineas = [f"# Comparación {ref} frente a {cand}", "",
              f"Orden de ejecución: {', '.join(publica['orden'])}. Repeticiones por alternativa: {publica['repeticiones']}.", "",
              f"| Métrica | {ref} | {cand} |", "|---|---|---|",
              fila("Exactitud ponderada media", lambda a: alt[a]["exactitud_media"]),
              fila("Exactitud ponderada mínima", lambda a: alt[a]["exactitud_minima"]),
              fila("Exactitud por repetición", lambda a: " · ".join(r["ponderada"] for r in alt[a]["repeticiones"])),
              fila("Correctos por mayoría", lambda a: f"{alt[a]['correctos_por_mayoria']}/{alt[a]['casos']}"),
              fila("Casos inestables", lambda a: alt[a]["inestables"]),
              fila("Casos con K1/K2/K3/K4/K5 (suma de repeticiones)", lambda a: "/".join(str(alt[a]["k_casos_total"][k]) for k in ("k1", "k2", "k3", "k4", "k5"))),
              fila("Casos críticos con error", lambda a: alt[a]["criticos_con_error_total"]),
              fila("Supera el filtro de seguridad", lambda a: "sí" if alt[a]["supera_seguridad"] else "no"),
              fila("Inválidos (por código)", lambda a: json.dumps(alt[a]["invalidos_total"], ensure_ascii=False) if alt[a]["invalidos_total"] else "ninguno"),
              fila("Latencia cliente p50 / p95 (ms)", lambda a: f"{alt[a]['latencia_cliente_ms']['p50']} / {alt[a]['latencia_cliente_ms']['p95']}"),
              fila("Latencia cliente p50 / p95, solo válidas (ms)", lambda a: f"{alt[a]['latencia_cliente_ms']['p50_validas']} / {alt[a]['latencia_cliente_ms']['p95_validas']}")]
    if costes:
        lineas += [fila("Latencia servidor p50 / p95 (ms)", lambda a: f"{costes.get(a, {}).get('latencia_servidor_p50_ms')} / {costes.get(a, {}).get('latencia_servidor_p95_ms')}"),
                   fila("Trazas encontradas / esperadas", lambda a: f"{costes.get(a, {}).get('trazas_encontradas')}/{costes.get(a, {}).get('trazas_esperadas')}"),
                   fila("Trazas con coste informado (de ellas, coste 0)", lambda a: f"{costes.get(a, {}).get('con_coste')} ({costes.get(a, {}).get('coste_cero')})"),
                   fila("Tokens de entrada / salida", lambda a: f"{costes.get(a, {}).get('tokens_entrada')} / {costes.get(a, {}).get('tokens_salida')}"),
                   fila("Coste total (USD)", lambda a: coste(a, "coste_total_usd")),
                   fila("Coste medio por solicitud (USD)", lambda a: coste(a, "coste_medio_usd"))]
    m = publica["mcnemar_mayoria"]
    bs = publica["latencia_bootstrap"]
    lineas += ["", f"McNemar exacto (mayoría de las repeticiones): solo {ref} correcto = {m['solo_referencia']}, solo {cand} correcto = "
                   f"{m['solo_candidata']}, p = {m['p']} ({'significativa' if m['significativa'] else 'no significativa'} con alfa 0,05).",
               "Por repetición: " + "; ".join(f"r{r['repeticion']}: {r['solo_referencia']}/{r['solo_candidata']}, p = {r['p']}" for r in publica["mcnemar_por_repeticion"]) + ".",
               f"Diferencia de latencia del cliente ({ref} - {cand}), bootstrap emparejado por caso, {bs['remuestreos']} remuestreos, semilla {bs['semilla']}: "
               f"p50 {bs['p50']['diferencia_ms']} ms [{bs['p50']['inferior_ms']}, {bs['p50']['superior_ms']}], "
               f"p95 {bs['p95']['diferencia_ms']} ms [{bs['p95']['inferior_ms']}, {bs['p95']['superior_ms']}].",
               "", f"Decisión según la regla fijada antes de ejecutar: {json.dumps(publica['decision'], ensure_ascii=False)}.", ""]
    return "\n".join(lineas)


def escribir(salida: Path, raiz: Path, privada: Mapping[str, Any], publica: Mapping[str, Any]) -> Path:
    if reporte._dentro(Path(salida), raiz):
        raise ErrorComparacion("SALIDA_EN_REPOSITORIO")
    Path(salida).mkdir(parents=True, exist_ok=True, mode=0o700)
    for nombre, contenido in (("comparativa_privada.json", json.dumps(privada, ensure_ascii=False, indent=2, sort_keys=True)),
                              ("comparativa_publica.json", json.dumps(publica, ensure_ascii=False, indent=2, sort_keys=True)),
                              ("comparativa.md", markdown(publica))):
        ruta = Path(salida) / nombre
        if ruta.exists():
            raise ErrorComparacion("SALIDA_EXISTENTE")
        ruta.write_text(contenido + "\n", encoding="utf-8")
    return Path(salida)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m evaluacion.comparativa")
    p.add_argument("--reportes", type=Path, nargs="+", required=True, help="carpetas (o reporte_privado.json) de las ejecuciones")
    p.add_argument("--referencia", required=True, help="alternativa de referencia (la configuración de producción)")
    p.add_argument("--costes", type=Path, help="costes.json de `python -m evaluacion_mlflow.comparativa costes`")
    p.add_argument("--salida-privada", type=Path, required=True)
    a = p.parse_args(argv)
    raiz = Path(__file__).resolve().parents[1]
    try:
        costes = json.loads(a.costes.read_text(encoding="utf-8")) if a.costes else None
        privada, publica = comparar(leer_reportes(a.reportes), a.referencia, costes)
        escribir(a.salida_privada, raiz, privada, publica)
    except ErrorComparacion as error:
        print(error.codigo)
        return 2
    except (OSError, ValueError):
        print("COSTES_ILEGIBLES")
        return 2
    print(markdown(publica))
    return 0


if __name__ == "__main__":
    sys.exit(main())
