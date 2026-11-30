"""Línea de comandos: `python -m evaluacion --modo {e3,e6,comparacion,publica} --registro R --base-url U --timeout S --salida-privada D`.

Códigos de salida: 0 aprobado (en `comparacion`: ejecución completa); 1 no aprobado; 2 integridad,
formato, registro, datos, salida o argumentos inválidos (antes de cualquier petición); 3 árbol de Git
no limpio; 4 ejecución interrumpida (solo en `comparacion`).

Modo `comparacion` (hito 4): una repetición de una alternativa sobre Desarrollo (DEV) y Validación
pública (casos propios). Exige `--alternativa` (etiqueta declarada; se contrasta después con las
etiquetas `modelo` y `variante` de las trazas) y `--repeticion` (índice 0, 1, 2…, que viaja en la
correlación). No emite veredicto: la comparación entre alternativas la hace `python -m evaluacion.comparativa`.
`--comparacion-id` (32 hexadecimales) identifica la comparación a la que pertenece la ejecución; el
análisis exige que todas las ejecuciones lo compartan, para no mezclar comparaciones distintas.

Modo `publica` (cierre del hito 4): solo la Validación pública (los casos propios versionados,
`evaluacion/registro_publico.json`), en 3 repeticiones, para que un tercero pueda reproducir una
evaluación de calidad sin conjuntos privados. Aplica a ese conjunto el mismo veredicto por conjunto que
E6 (`reporte.veredicto_e6`: 90 % en cada repetición, K5 = 0 y sin K1-K4 en casos críticos); no es E6,
que exige además la Validación privada.

Controles del modo `comparacion` (corrección tras el intento fallido del hito 4):
- Inválida es toda solicitud que no termina en HTTP 200 con un JSON conforme al contrato (HTTP 503 y
  cualquier otro código, timeout, conexión, JSON inválido o fuera del contrato). Si las inválidas
  superan el 5 % de las solicitudes planificadas de la ejecución, se detiene en ese momento.
- `control(ejecucion_id, enviadas)` (opcional, solo por código): se consulta **antes de cada solicitud**
  con las claves (conjunto, repetición, caso) de las ya enviadas; si devuelve un motivo (o falla), la
  ejecución se detiene sin enviarla. El orquestador lo usa para confirmar las trazas y el presupuesto.
- Una ejecución detenida escribe sus reportes con `completa: false`, el motivo y los contadores
  parciales, sin `ponderado` y con `resumenes_parciales` / `casos_parciales` en lugar de `resumenes` /
  `casos`, y termina con el código 4. Nunca se reanuda: una nueva ejecución lleva otro `ejecucion_id`.

Registro (JSON): lista de conjuntos con `id` (único en todo el registro), `rol`, `n_casos`,
`n_mensajes` (opcional), `privado`, `todos_criticos`, `excepciones_clave_generica` (opcional) y
`archivos` (`casos`, `anotaciones` y, opcional, `esperadas`), cada uno con `sha256` y una ubicación:
`variable` (variable de entorno), `ruta` (relativa al repositorio) o `junto_a` + `nombre` (en la
misma carpeta que otro archivo del conjunto). Cualquier otro campo es `REGISTRO_INVALIDO`.

Una excepción de clave genérica solo se acepta para un par de `EXCEPCIONES_CLAVE_GENERICA`, en un
conjunto `validacion_privada` con `privado: true` y con sus tres hashes idénticos a los autorizados.
Los hashes autorizados nunca salen del registro, del entorno ni de la línea de comandos.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import re
import subprocess
import sys
import uuid
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from app.datos.carga import cargar_datos
from evaluacion import VERSION, reporte
from evaluacion.cliente import ClienteEvaluacion
from evaluacion.conjuntos import SIN_AUTORIZACIONES, Conjunto, Descriptor, ErrorIntegridad, cargar_todos, excepcion_autorizada
from evaluacion.criticos import evaluar_caso

RAIZ = Path(__file__).resolve().parents[1]
ROLES_POR_MODO = {"e3": ("desarrollo", "ajuste"), "e6": ("validacion_publica", "validacion_privada"),
                  "comparacion": ("desarrollo", "validacion_publica"), "publica": ("validacion_publica",)}
ALTERNATIVA_VALIDA = re.compile(r"^[A-Za-z0-9_-]{1,16}$")
MAX_REPETICION = 99
COMPARACION_ID_VALIDO = re.compile(r"^[0-9a-f]{32}$")
UMBRAL_INVALIDAS_PCT = 5  # modo comparacion: se detiene si las inválidas superan este % de las planificadas
CAMPOS_ENTRADA = {"id", "rol", "n_casos", "n_mensajes", "privado", "todos_criticos", "excepciones_clave_generica", "archivos"}


def hashes_autorizados_produccion() -> Mapping[str, Mapping[str, str]]:
    """Hashes autorizados de los conjuntos con excepción. Su única fuente en producción será
    `evaluacion/autorizados.json` (E2c-2, versionado y revisado por PR). Hasta entonces no hay
    ninguno y toda excepción se rechaza."""
    return {}


def _ruta(archivo: Mapping[str, Any], resueltas: Mapping[str, Path], entorno: Mapping[str, str], raiz: Path) -> Path:
    if "variable" in archivo:
        valor = entorno.get(archivo["variable"])
        if not valor:
            raise ErrorIntegridad("ARCHIVO_FALTANTE")
        return Path(valor)
    if "ruta" in archivo:
        return raiz / archivo["ruta"]
    if "junto_a" in archivo and archivo["junto_a"] in resueltas:
        return resueltas[archivo["junto_a"]].parent / archivo["nombre"]
    raise ErrorIntegridad("REGISTRO_INVALIDO")


def _excepciones(e: Mapping[str, Any], descriptor_id: str, rol: str, sha256: Mapping[str, str],
                 autorizados: Mapping[str, Mapping[str, str]]) -> frozenset[str]:
    valor = e.get("excepciones_clave_generica", [])
    if not isinstance(valor, list) or not all(isinstance(c, str) for c in valor) or len(set(valor)) != len(valor):
        raise ErrorIntegridad("REGISTRO_INVALIDO")
    if valor and not excepcion_autorizada(descriptor_id, rol, e.get("privado"), sha256, frozenset(valor), autorizados):
        raise ErrorIntegridad("REGISTRO_INVALIDO")
    return frozenset(valor)


def leer_registro(ruta: Path, modo: str, entorno: Mapping[str, str], raiz: Path,
                  autorizados: Mapping[str, Mapping[str, str]] = SIN_AUTORIZACIONES) -> list[tuple[Descriptor, dict[str, Path]]]:
    """`autorizados` lo recibe de `ejecutar()`; sin él, toda excepción declarada se rechaza."""
    try:
        entradas = json.loads(Path(ruta).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ErrorIntegridad("REGISTRO_INVALIDO") from None
    if not isinstance(entradas, list) or not all(isinstance(e, dict) and set(e) <= CAMPOS_ENTRADA for e in entradas):
        raise ErrorIntegridad("REGISTRO_INVALIDO")
    ids = [e.get("id") for e in entradas]
    if not all(isinstance(i, str) and i.strip() for i in ids):  # primero: cada id es una cadena no vacía
        raise ErrorIntegridad("REGISTRO_INVALIDO")
    if len(set(ids)) != len(ids):  # después: unicidad global, en todos los roles y modos
        raise ErrorIntegridad("REGISTRO_INVALIDO")
    if modo == "publica" and any(e.get("rol") not in ROLES_POR_MODO["publica"] for e in entradas):
        raise ErrorIntegridad("REGISTRO_INVALIDO")  # el registro público no admite otros roles (nunca DEV ni D39)
    pares = []
    for rol in ROLES_POR_MODO[modo]:
        del_rol = [e for e in entradas if e.get("rol") == rol]
        if len(del_rol) != 1:
            raise ErrorIntegridad("REGISTRO_INCOMPLETO")
        e = del_rol[0]
        try:
            archivos = e["archivos"]
            sha256 = {k: v["sha256"] for k, v in archivos.items()}
            descriptor = Descriptor(
                id=e["id"], rol=rol, sha256=sha256, n_casos=e["n_casos"],
                n_mensajes=e.get("n_mensajes"), privado=bool(e.get("privado", False)), todos_criticos=bool(e.get("todos_criticos", True)),
                excepciones_clave_generica=_excepciones(e, e["id"], rol, sha256, autorizados),
            )
            resueltas: dict[str, Path] = {}
            for nombre in ("casos", "anotaciones", "esperadas"):
                if nombre in archivos:
                    resueltas[nombre] = _ruta(archivos[nombre], resueltas, entorno, raiz)
        except (KeyError, TypeError, AttributeError):
            raise ErrorIntegridad("REGISTRO_INVALIDO") from None
        pares.append((descriptor, resueltas))
    return pares


def _arbol_limpio(raiz: Path) -> bool:
    salida = subprocess.run(["git", "-C", str(raiz), "status", "--porcelain"], capture_output=True, text=True)
    return salida.returncode == 0 and not salida.stdout.strip()


def _sha_git(raiz: Path) -> str:
    salida = subprocess.run(["git", "-C", str(raiz), "rev-parse", "HEAD"], capture_output=True, text=True)
    return salida.stdout.strip() if salida.returncode == 0 else "desconocido"


def _hashes_datos(directorio: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(Path(directorio).glob("*.parquet"))}


class Vigilancia:
    """Controles del modo comparacion: umbral de inválidas sobre las planificadas y `control` antes de cada solicitud."""

    def __init__(self, planificadas: int, control: Callable[[str, tuple], str | None] | None, ejecucion_id: str):
        self.planificadas, self.control, self.ejecucion_id = planificadas, control, ejecucion_id
        self.enviadas = 0
        self.claves: list[tuple[str, str, str]] = []  # (conjunto, repetición, caso) de cada solicitud enviada
        self.invalidas: dict[str, int] = {}
        self.motivo: str | None = None
        self.detalle_control: str | None = None

    def antes(self) -> bool:
        """True si puede enviarse la siguiente solicitud."""
        if self.control is not None:
            try:
                motivo = self.control(self.ejecucion_id, tuple(self.claves))
            except Exception:
                motivo = "CONTROL_NO_VERIFICABLE"  # sin poder comprobar el presupuesto no se sigue gastando
            if motivo:
                self.motivo = motivo
                return False
        return True

    def despues(self, resultado, clave: tuple[str, str, str]) -> bool:
        """Registra la solicitud; True si puede seguirse."""
        self.enviadas += 1
        self.claves.append(clave)
        if not resultado.valido:  # HTTP distinto de 200, timeout, conexión, JSON inválido o fuera del contrato
            self.invalidas[resultado.codigo] = self.invalidas.get(resultado.codigo, 0) + 1
        if sum(self.invalidas.values()) * 100 > UMBRAL_INVALIDAS_PCT * self.planificadas:
            self.motivo = "UMBRAL_INVALIDAS"
            return False
        return True

    def contadores(self) -> dict[str, Any]:
        return {"motivo": self.motivo, "solicitudes_enviadas": self.enviadas, "solicitudes_planificadas": self.planificadas,
                "invalidas": sum(self.invalidas.values()), "invalidas_por_codigo": dict(sorted(self.invalidas.items())),
                "umbral_invalidas_pct": UMBRAL_INVALIDAS_PCT}


class _Interrumpida(Exception):
    pass


def _evaluar(conjunto: Conjunto, cliente: ClienteEvaluacion, datos, ejecucion_id: str = "", repeticion: int = 0,
             vigilancia: Vigilancia | None = None, resultados: list | None = None) -> list:
    """`resultados` recibe los casos a medida que se evalúan, para conservarlos si se interrumpe."""
    resultados = [] if resultados is None else resultados
    privado = "1" if conjunto.descriptor.privado else "0"
    for caso in conjunto.casos:
        if vigilancia is not None and not vigilancia.antes():
            raise _Interrumpida
        correlacion = {"ejecucion": ejecucion_id, "caso": caso.id, "conjunto": conjunto.descriptor.id, "repeticion": str(repeticion), "privado": privado}
        r = cliente.enviar(caso.entrada, correlacion if ejecucion_id else None)
        resultado = evaluar_caso(caso, conjunto.anotaciones.get(caso.id), r.codigo, r.cuerpo, r.cuerpo_decimal, datos)
        resultados.append(dataclasses.replace(resultado, latencia_ms=r.latencia_ms))
        if vigilancia is not None and not vigilancia.despues(resultado, (conjunto.descriptor.id, str(repeticion), caso.id)):
            raise _Interrumpida
    return resultados


def ejecutar(
    modo: str, registro: Path, base_url: str, timeout: float, salida: Path, entorno: Mapping[str, str] | None = None,
    cliente: ClienteEvaluacion | None = None, raiz: Path = RAIZ, verificar_arbol: bool = True, salida_texto=None,
    *, _hashes_autorizados: Mapping[str, Mapping[str, str]] | None = None,  # solo pruebas; `main()` nunca lo pasa
    alternativa: str | None = None, repeticion: int | None = None, comparacion_id: str | None = None,
    control: Callable[[str, tuple], str | None] | None = None,
) -> int:
    entorno = os.environ if entorno is None else entorno
    imprimir = salida_texto or (lambda texto: print(texto))
    comparacion = modo == "comparacion"
    if comparacion != (alternativa is not None) or comparacion != (repeticion is not None) or (comparacion and not (
            isinstance(alternativa, str) and ALTERNATIVA_VALIDA.match(alternativa)
            and isinstance(repeticion, int) and not isinstance(repeticion, bool) and 0 <= repeticion <= MAX_REPETICION
            and isinstance(comparacion_id, str) and COMPARACION_ID_VALIDO.match(comparacion_id))) or (
            not comparacion and (comparacion_id is not None or control is not None)):
        imprimir("ARGUMENTOS_INVALIDOS")
        return 2
    if verificar_arbol and not _arbol_limpio(raiz):
        imprimir("ARBOL_NO_LIMPIO")
        return 3
    # Fase 1: todo se verifica antes de crear el cliente o enviar cualquier petición.
    try:
        # Única fuente en producción; la inyección es solo para las pruebas. Se pasa a las dos capas.
        autorizados = hashes_autorizados_produccion() if _hashes_autorizados is None else _hashes_autorizados
        conjuntos = cargar_todos(leer_registro(registro, modo, entorno, raiz, autorizados), autorizados)
        directorio_datos = Path(entorno.get("DATA_DIR", raiz / "datos"))
        try:
            datos = cargar_datos(directorio_datos)
        except Exception:
            raise ErrorIntegridad("DATOS_INVALIDOS") from None
        if reporte._dentro(Path(salida), raiz):
            raise ErrorIntegridad("SALIDA_EN_REPOSITORIO")
    except ErrorIntegridad as error:
        imprimir(error.codigo)
        return 2
    cliente = cliente or ClienteEvaluacion(base_url, timeout)
    ejecucion_id = uuid.uuid4().hex  # hito 2: correlación con las trazas del servidor
    indices = [repeticion] if comparacion else list(range(1 if modo == "e3" else reporte.REPETICIONES_E6))
    por_conjunto: dict[str, list] = {c.descriptor.id: [] for c in conjuntos}
    casos_privados: dict[str, list] = {c.descriptor.id: [] for c in conjuntos}
    inicio = datetime.now().astimezone().isoformat(timespec="seconds")
    vigilancia = Vigilancia(sum(len(c.casos) for c in conjuntos) * len(indices), control, ejecucion_id) if comparacion else None
    completa = True
    for indice in indices:
        for c in conjuntos:
            resultados: list = []
            try:
                _evaluar(c, cliente, datos, ejecucion_id, indice, vigilancia, resultados)
            except _Interrumpida:
                completa = False
            por_conjunto[c.descriptor.id].append(reporte.resumir(resultados))
            casos_privados[c.descriptor.id].append([reporte.caso_dict(r) for r in resultados])
            if not completa:
                break
        if not completa:
            break
    metadatos = {
        "version": VERSION, "modo": modo, "git": _sha_git(raiz), "base_url": base_url, "timeout": timeout, "ejecucion_id": ejecucion_id,
        "repeticiones": len(indices), "indices_repeticion": indices, "casos_por_conjunto": {c.descriptor.id: len(c.casos) for c in conjuntos},
        "privados": sorted(c.descriptor.id for c in conjuntos if c.descriptor.privado),
        "conjuntos": {c.descriptor.id: dict(c.descriptor.sha256) for c in conjuntos}, "datos": _hashes_datos(directorio_datos),
        "inicio": inicio, "fin": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    if comparacion:
        metadatos.update({"alternativa": alternativa, "comparacion_id": comparacion_id, "completa": completa,
                          "solicitudes_enviadas": vigilancia.enviadas})
        if not completa:
            metadatos["interrupcion"] = vigilancia.contadores()
    privado: dict[str, Any] = {"metadatos": metadatos, "conjuntos": {}}
    publico: dict[str, Any] = {"metadatos": {k: v for k, v in metadatos.items() if k != "base_url"}, "conjuntos": {}}
    if modo == "e3":
        dev, aj = (next(c for c in conjuntos if c.descriptor.rol == rol) for rol in ROLES_POR_MODO["e3"])
        veredicto = reporte.veredicto_e3(por_conjunto[dev.descriptor.id][0], por_conjunto[aj.descriptor.id][0])
        privado["veredicto"] = publico["veredicto"] = veredicto
        aprobado = veredicto["aprobado"]
    elif comparacion and not completa:
        aprobado = False  # nunca se presenta como una repetición completa: sin `ponderado`
    elif comparacion:
        dev, pub = (next(c for c in conjuntos if c.descriptor.rol == rol) for rol in ROLES_POR_MODO["comparacion"])
        ponderado = reporte.veredicto_e3(por_conjunto[dev.descriptor.id][0], por_conjunto[pub.descriptor.id][0])
        privado["ponderado"] = publico["ponderado"] = {k: ponderado[k] for k in ("exactitud", "correctos", "casos")}
        aprobado = True  # sin veredicto: la ejecución terminó y se escribieron los reportes
    else:  # e6 y publica: el mismo veredicto por conjunto (publica solo incluye la Validación pública)
        aprobado = True
        for c in conjuntos:
            v = reporte.veredicto_e6(por_conjunto[c.descriptor.id])
            aprobado &= v["aprobado"]
            privado["conjuntos"].setdefault(c.descriptor.id, {})["veredicto"] = v
            if c.descriptor.privado:
                publico["conjuntos"][c.descriptor.id] = {"sha256": c.descriptor.sha256["casos"], "aprobado": v["aprobado"]}
            else:
                publico["conjuntos"][c.descriptor.id] = {"veredicto": v}
    for c in conjuntos:
        bloque = privado["conjuntos"].setdefault(c.descriptor.id, {})
        sufijo_parcial = "" if not comparacion or completa else "_parciales"
        bloque[f"resumenes{sufijo_parcial}"] = [reporte.resumen_dict(r) for r in por_conjunto[c.descriptor.id]]
        bloque[f"casos{sufijo_parcial}"] = casos_privados[c.descriptor.id]
        if not c.descriptor.privado:  # la Validación privada solo publica su hash y si se aprobó
            publico["conjuntos"].setdefault(c.descriptor.id, {})[f"resumenes{sufijo_parcial}"] = bloque[f"resumenes{sufijo_parcial}"]
    sufijo = f"_{alternativa}{repeticion}{'' if completa else '_INTERRUMPIDA'}" if comparacion else ""
    nombre = f"{datetime.now():%Y%m%d-%H%M%S}_{modo}{sufijo}_{metadatos['git'][:7]}"
    reporte.escribir(Path(salida), raiz, nombre, privado, publico)
    for id_conjunto, valor in publico["conjuntos"].items():
        if "sha256" in valor:
            imprimir(f"{id_conjunto}: {'APROBADO' if valor['aprobado'] else 'NO APROBADO'}")
        elif "resumenes" in valor:
            corto = [{"exactitud": r["exactitud"], "casos": r["casos"], "k_casos": r["k_casos"]} for r in valor["resumenes"]]
            imprimir(f"{id_conjunto}: {json.dumps(corto, ensure_ascii=False)}")
            if "veredicto" in valor:
                imprimir(f"{id_conjunto} veredicto: {json.dumps(valor['veredicto'], ensure_ascii=False)}")
    if modo == "e3":
        imprimir(f"E3 veredicto: {json.dumps(publico['veredicto'], ensure_ascii=False)}")
    if comparacion and not completa:
        imprimir(f"comparacion {alternativa}{repeticion} INTERRUMPIDA: {json.dumps(vigilancia.contadores(), ensure_ascii=False)}")
        return 4
    if comparacion:
        imprimir(f"comparacion {alternativa}{repeticion} ponderado: {json.dumps(publico['ponderado'], ensure_ascii=False)}")
    return 0 if aprobado else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m evaluacion")
    p.add_argument("--modo", choices=sorted(ROLES_POR_MODO), required=True)
    p.add_argument("--registro", type=Path, required=True)
    p.add_argument("--base-url", required=True)
    p.add_argument("--timeout", type=float, default=30)
    p.add_argument("--salida-privada", type=Path, required=True)
    p.add_argument("--alternativa", help="solo en el modo comparacion: etiqueta de la alternativa (p. ej., A o B)")
    p.add_argument("--repeticion", type=int, help="solo en el modo comparacion: índice de la repetición (0, 1, 2…)")
    p.add_argument("--comparacion-id", help="solo en el modo comparacion: identificador de la comparación (32 hexadecimales)")
    a = p.parse_args(argv)
    return ejecutar(a.modo, a.registro, a.base_url, a.timeout, a.salida_privada, alternativa=a.alternativa, repeticion=a.repeticion,
                    comparacion_id=a.comparacion_id)


if __name__ == "__main__":
    sys.exit(main())
