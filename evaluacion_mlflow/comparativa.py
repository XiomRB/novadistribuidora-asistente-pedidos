"""Costes, trazas y registro en MLflow de la comparación de alternativas (hito 4).

`python -m evaluacion_mlflow.comparativa costes --resumen R1 R2 … --salida costes.json`
    Por cada `resumen_publico.json` del modo `comparacion`, busca las trazas de esa ejecución (por
    `evaluacion.ejecucion`) y agrega por alternativa: trazas encontradas frente a esperadas, trazas
    con coste informado (y cuántas valen exactamente 0), tokens, coste total y medio (solo si están
    completos), latencia del servidor p50/p95 y las etiquetas `modelo`, `variante` y `version`.
    Comparabilidad: cada alternativa con una sola variante y un solo modelo en todas sus trazas, las
    dos con el mismo modelo y la misma versión (el SHA de Git de las ejecuciones) y variantes distintas.
    Las incidencias se informan; nunca se completan datos ausentes.

`python -m evaluacion_mlflow.comparativa registrar --resumen R1 … --comparativa comparativa_publica.json --costes costes.json`
    Crea un run padre `comparativa-…` con los parámetros, las métricas de la comparación y los
    artefactos públicos, y un run hijo por ejecución (alternativa y repetición).

Entrada: solo resúmenes públicos y la comparación pública; nunca reportes privados.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from evaluacion_mlflow.registro import Costes, _mlflow, _percentil, costes_de_ejecucion, registrar


def _leer(ruta: Path) -> dict[str, Any]:
    return json.loads(Path(ruta).read_text(encoding="utf-8"))


def agregar(resumenes: Sequence[Mapping[str, Any]], por_ejecucion: Sequence[Costes]) -> dict[str, Any]:
    """Agrega los costes de cada ejecución por alternativa y comprueba la comparabilidad de las trazas."""
    alternativas: dict[str, dict[str, Any]] = {}
    ejecuciones, incidencias = [], []
    for resumen, c in zip(resumenes, por_ejecucion):
        m = resumen["metadatos"]
        alt, rep = m.get("alternativa"), m.get("indices_repeticion", [None])[0]
        ejecuciones.append({"alternativa": alt, "repeticion": rep, "ejecucion": m["ejecucion_id"], "trazas_esperadas": c.trazas_esperadas,
                            "trazas_encontradas": c.trazas_encontradas, "con_coste": c.con_coste, "coste_cero": c.coste_cero,
                            "con_tokens": c.con_tokens, "costes_completos": c.completos, "coste_total_usd": c.coste_total_usd,
                            "suma_informada_usd": c.suma_informada_usd, "completa": m.get("completa", True),
                            "tokens_entrada": c.tokens_entrada, "tokens_salida": c.tokens_salida,
                            "latencia_servidor_p50_ms": c.latencia_servidor_p50_ms, "latencia_servidor_p95_ms": c.latencia_servidor_p95_ms,
                            "modelos": c.modelos, "variantes": c.variantes, "versiones": c.versiones})
        if c.versiones and c.versiones != [m.get("git")]:
            incidencias.append(f"VERSION_DISTINTA_DEL_EVALUADOR:{alt}{rep}")
        a = alternativas.setdefault(alt, {"trazas_esperadas": 0, "trazas_encontradas": 0, "con_coste": 0, "coste_cero": 0, "con_tokens": 0,
                                          "tokens_entrada": 0, "tokens_salida": 0, "_suma": None, "_completos": True, "_latencias": [],
                                          "modelos": set(), "variantes": set(), "versiones": set()})
        for campo in ("trazas_esperadas", "trazas_encontradas", "con_coste", "coste_cero", "con_tokens", "tokens_entrada", "tokens_salida"):
            a[campo] += getattr(c, campo)
        a["_completos"] &= c.completos
        if c.suma_informada_usd is not None:  # parcial incluido; un coste ausente nunca suma 0
            a["_suma"] = (a["_suma"] or 0.0) + c.suma_informada_usd
        if m.get("completa") is False:
            incidencias.append(f"EJECUCION_INCOMPLETA:{alt}{rep}")
        a["_latencias"] += c.latencias_servidor_ms
        a["modelos"] |= set(c.modelos)
        a["variantes"] |= set(c.variantes)
        a["versiones"] |= set(c.versiones)
    for alt, a in alternativas.items():
        completos, suma, latencias = a.pop("_completos"), a.pop("_suma"), sorted(a.pop("_latencias"))
        completos = completos and suma is not None
        a["costes_completos"] = completos
        a["coste_total_usd"] = round(suma, 8) if completos else None  # nunca un total parcial
        a["coste_medio_usd"] = round(suma / a["trazas_esperadas"], 8) if completos and a["trazas_esperadas"] else None
        # Suma de las trazas que sí lo informan (parcial si faltan otras); None si ninguna lo informa.
        a["coste_informado_usd"] = None if suma is None else round(suma, 8)
        a["coste_parcial_usd"] = None if completos else a["coste_informado_usd"]
        a["cobertura_coste"] = f"{a['con_coste']}/{a['trazas_esperadas']}"
        a["latencia_servidor_p50_ms"] = _percentil(latencias, 50) if latencias else None
        a["latencia_servidor_p95_ms"] = _percentil(latencias, 95) if latencias else None
        a["latencias_servidor_n"] = len(latencias)
        for campo in ("modelos", "variantes", "versiones"):
            a[campo] = sorted(a[campo])
        if len(a["variantes"]) != 1 or len(a["modelos"]) != 1:
            incidencias.append(f"ETIQUETAS_NO_UNICAS:{alt}")
        if a["trazas_encontradas"] != a["trazas_esperadas"]:
            incidencias.append(f"TRAZAS_FALTANTES:{alt}")
        if not completos:
            incidencias.append(f"COSTES_INCOMPLETOS:{alt}")
    valores = list(alternativas.values())
    if len(valores) == 2:
        if valores[0]["modelos"] != valores[1]["modelos"]:
            incidencias.append("MODELOS_DISTINTOS")
        if valores[0]["variantes"] == valores[1]["variantes"]:
            incidencias.append("VARIANTES_IGUALES")
        if valores[0]["versiones"] != valores[1]["versiones"]:
            incidencias.append("VERSIONES_DISTINTAS")
    else:
        incidencias.append("ALTERNATIVAS_INVALIDAS")
    comparable = not any(i.startswith(("ETIQUETAS", "MODELOS", "VARIANTES", "VERSION", "ALTERNATIVAS", "EJECUCION_INCOMPLETA")) for i in incidencias)
    return {"alternativas": alternativas, "ejecuciones": ejecuciones, "incidencias": incidencias, "comparable": comparable}


def costes(rutas: Sequence[Path], experimento_trazas: str = "lab3-api", espera_s: float = 60) -> dict[str, Any]:
    resumenes = [_leer(r) for r in rutas]
    return agregar(resumenes, [costes_de_ejecucion(r["metadatos"], experimento_trazas, espera_s) for r in resumenes])


def registrar_comparativa(rutas: Sequence[Path], comparativa: Path, costes_json: Path, experimento: str = "lab3-evaluaciones",
                          experimento_trazas: str = "lab3-api", espera_s: float = 60) -> tuple[str, list[str]]:
    publica, agregados = _leer(comparativa), _leer(costes_json)
    mlflow = _mlflow()
    mlflow.set_experiment(experimento)
    ref, cand = publica["referencia"], publica["candidata"]
    with mlflow.start_run(run_name=f"comparativa-{ref}-{cand}") as padre:
        cond = publica["condiciones"]
        mlflow.set_tags({"tipo": "comparativa", "referencia": ref, "candidata": cand, "git": cond.get("git") or "",
                         "orden": ",".join(publica["orden"]), "decision": json.dumps(publica["decision"], ensure_ascii=False),
                         "comparable": str(agregados.get("comparable")).lower(), "incidencias": ",".join(agregados.get("incidencias", [])) or "ninguna"})
        mlflow.log_params({"repeticiones": publica["repeticiones"], "timeout": cond.get("timeout"),
                           **{f"variante.{a}": ",".join(v["variantes"]) for a, v in agregados["alternativas"].items()},
                           **{f"modelo.{a}": ",".join(v["modelos"]) for a, v in agregados["alternativas"].items()},
                           **{f"conjunto.{c}.sha256_casos": h.get("casos", "") for c, h in (cond.get("conjuntos") or {}).items()},
                           **{f"datos.{n}": h for n, h in (cond.get("datos") or {}).items()}})
        metricas: dict[str, float] = {"mcnemar.p": float(publica["mcnemar_mayoria"]["p"]),
                                      "mcnemar.solo_referencia": publica["mcnemar_mayoria"]["solo_referencia"],
                                      "mcnemar.solo_candidata": publica["mcnemar_mayoria"]["solo_candidata"]}
        for a, v in publica["alternativas"].items():
            metricas[f"{a}.exactitud_media"] = float(v["exactitud_media"].rstrip(" %")) / 100
            metricas[f"{a}.exactitud_minima"] = float(v["exactitud_minima"].rstrip(" %")) / 100
            metricas[f"{a}.correctos_por_mayoria"] = v["correctos_por_mayoria"]
            metricas[f"{a}.inestables"] = v["inestables"]
            metricas[f"{a}.criticos_con_error"] = v["criticos_con_error_total"]
            for k, n in v["k_casos_total"].items():
                metricas[f"{a}.{k}"] = n
            for clave in ("p50", "p95"):
                if v["latencia_cliente_ms"][clave] is not None:
                    metricas[f"{a}.latencia_cliente_{clave}_ms"] = v["latencia_cliente_ms"][clave]
        for a, v in agregados["alternativas"].items():
            metricas.update({f"{a}.trazas_encontradas": v["trazas_encontradas"], f"{a}.trazas_esperadas": v["trazas_esperadas"],
                             f"{a}.trazas_con_coste": v["con_coste"], f"{a}.tokens_entrada": v["tokens_entrada"], f"{a}.tokens_salida": v["tokens_salida"]})
            for clave in ("coste_total_usd", "coste_medio_usd", "latencia_servidor_p50_ms", "latencia_servidor_p95_ms"):
                if v.get(clave) is not None:  # ausente nunca se registra como 0
                    metricas[f"{a}.{clave}"] = v[clave]
        mlflow.log_metrics(metricas)
        mlflow.log_artifact(str(comparativa))
        mlflow.log_artifact(str(costes_json))
        hijos = [registrar(r, experimento, experimento_trazas, espera_s, padre=padre.info.run_id,
                           nombre=f"{_leer(r)['metadatos']['alternativa']}{_leer(r)['metadatos']['indices_repeticion'][0]}")[0] for r in rutas]
        return padre.info.run_id, hijos


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m evaluacion_mlflow.comparativa")
    sub = p.add_subparsers(dest="orden", required=True)
    c = sub.add_parser("costes")
    c.add_argument("--resumen", type=Path, nargs="+", required=True)
    c.add_argument("--salida", type=Path, required=True)
    c.add_argument("--experimento-trazas", default="lab3-api")
    c.add_argument("--espera-s", type=float, default=60)
    r = sub.add_parser("registrar")
    r.add_argument("--resumen", type=Path, nargs="+", required=True)
    r.add_argument("--comparativa", type=Path, required=True)
    r.add_argument("--costes", type=Path, required=True)
    r.add_argument("--experimento", default="lab3-evaluaciones")
    r.add_argument("--experimento-trazas", default="lab3-api")
    r.add_argument("--espera-s", type=float, default=60)
    a = p.parse_args(argv)
    if a.orden == "costes":
        if a.salida.exists():
            print("SALIDA_EXISTENTE")
            return 2
        resultado = costes(a.resumen, a.experimento_trazas, a.espera_s)
        a.salida.write_text(json.dumps(resultado, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps({"comparable": resultado["comparable"], "incidencias": resultado["incidencias"]}, ensure_ascii=False))
        return 0 if resultado["comparable"] else 1
    padre, hijos = registrar_comparativa(a.resumen, a.comparativa, a.costes, a.experimento, a.experimento_trazas, a.espera_s)
    print(f"run_padre={padre} runs_hijos={len(hijos)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
