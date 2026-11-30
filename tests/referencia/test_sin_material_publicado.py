"""D43: ningún archivo versionable contiene mensajes publicados ni respuestas esperadas.

Revisa los archivos rastreados (incluido el staging) y los que `git add -A` incorporaría.

Coincidencias estructurales admitidas (auditoría del hito 4), sin debilitar la detección de copias:
- La respuesta canónica `fuera_de_alcance` que fija el contrato (sin líneas, sustituciones, pendientes
  ni motivos; total 0 y fecha nula) no es una huella: cualquier caso propio de ese tipo, en el formato
  exigido, la reproduce. Se reconoce por su estructura, nunca por el id del caso.
- `COINCIDENCIAS_AUTORIZADAS`: lista cerrada de (archivo, caso propio, caso DEV, campo). Solo vale si la
  huella aparece una única vez en ese archivo, exactamente en ese campo de ese caso propio, el resto de
  la respuesta difiere y los mensajes no comparten ninguna secuencia de 4 palabras.
"""

import json
import re
import subprocess
from pathlib import Path

from app.datos.normalizacion import normalizar_texto

RAIZ = Path(__file__).resolve().parents[2]
MIN_CARACTERES_MENSAJE = 20
MIN_CARACTERES_RESPUESTA = 40
CAMPOS_ESPERADO = frozenset({"estado", "lineas", "total", "fecha_entrega", "sustituciones", "pendientes", "motivos_revision"})
# A10 pide el mismo SKU y la misma cantidad que D016: su única línea se calcula igual con el catálogo
# (precio único, sin descuento), mientras su estado, pendientes y fecha difieren.
COINCIDENCIAS_AUTORIZADAS = frozenset({("evaluacion/casos/propios.jsonl", "A10", "D016", "lineas")})
PALABRAS_SOLAPE = 4


def _candidatos() -> dict[str, str]:
    def git(*args):
        salida = subprocess.run(["git", "-C", str(RAIZ), *args], check=True, capture_output=True, text=True).stdout
        return [l for l in salida.splitlines() if l]

    contenidos = {}
    for ruta in sorted(set(git("ls-files")) | set(git("ls-files", "--others", "--exclude-standard"))):
        archivo = RAIZ / ruta
        if not archivo.is_file():
            continue
        try:
            contenidos[ruta] = archivo.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue  # binario
    return contenidos


def test_sin_mensajes_publicados(casos_dev):
    archivos = {ruta: normalizar_texto(texto) for ruta, texto in _candidatos().items()}
    hallazgos = []
    for caso in casos_dev:
        for mensaje in caso["entrada"]["mensajes"]:
            huella = normalizar_texto(mensaje)
            if len(huella) < MIN_CARACTERES_MENSAJE:
                continue
            hallazgos += [(caso["id"], ruta) for ruta, texto in archivos.items() if huella in texto]
    assert hallazgos == []


def es_fuera_de_alcance_canonico(esperado: dict) -> bool:
    """La única respuesta posible del estado `fuera_de_alcance` según el contrato."""
    return (
        isinstance(esperado, dict) and set(esperado) == CAMPOS_ESPERADO and esperado["estado"] == "fuera_de_alcance"
        and esperado["lineas"] == [] and esperado["sustituciones"] == [] and esperado["pendientes"] == []
        and esperado["motivos_revision"] == [] and esperado["fecha_entrega"] is None
        and not isinstance(esperado["total"], bool) and esperado["total"] == 0
    )


def _ngramas(texto: str, n: int = PALABRAS_SOLAPE) -> set[tuple[str, ...]]:
    palabras = re.findall(r"\w+", normalizar_texto(texto))
    return {tuple(palabras[i : i + n]) for i in range(len(palabras) - n + 1)}


def _coincidencia_autorizada(ruta: str, texto: str, caso_dev: dict, campo: str, huella: str, autorizadas) -> bool:
    entradas = [a for a in autorizadas if a[0] == ruta and a[2] == caso_dev["id"] and a[3] == campo]
    if len(entradas) != 1 or texto.count(huella) != 1:
        return False
    propio_id = entradas[0][1]
    (linea,) = [l for l in texto.splitlines() if huella in l] or [""]
    try:
        propio = json.loads(linea)
    except ValueError:
        return False
    if not isinstance(propio, dict) or propio.get("id") != propio_id or not isinstance(propio.get("esperado"), dict):
        return False
    esperado = propio["esperado"]
    if campo != "lineas" or json.dumps(esperado.get("lineas"), ensure_ascii=False) != huella:
        return False
    if json.dumps(esperado, ensure_ascii=False) == json.dumps(caso_dev["esperado"], ensure_ascii=False):
        return False  # solo se admite la lista de líneas, nunca la respuesta completa
    try:
        mensajes_propio, mensajes_dev = " ".join(propio["entrada"]["mensajes"]), " ".join(caso_dev["entrada"]["mensajes"])
    except (KeyError, TypeError):
        return False
    return not (_ngramas(mensajes_propio) & _ngramas(mensajes_dev))


def hallazgos_respuestas(lineas_crudas, archivos: dict[str, str], autorizadas=COINCIDENCIAS_AUTORIZADAS) -> list[tuple[str, str, str]]:
    """(caso DEV, archivo, campo) por cada respuesta esperada (completa o su lista de líneas) copiada."""
    hallazgos = []
    for linea in lineas_crudas:
        caso = json.loads(linea)
        esperado = caso["esperado"]
        huellas = []
        if not es_fuera_de_alcance_canonico(esperado):
            huellas.append(("esperado", json.dumps(esperado, ensure_ascii=False)))
        if esperado["lineas"]:
            huellas.append(("lineas", json.dumps(esperado["lineas"], ensure_ascii=False)))
        for campo, huella in huellas:
            if len(huella) < MIN_CARACTERES_RESPUESTA:
                continue
            assert huella in linea, "la huella debe existir en el archivo publicado"
            hallazgos += [(caso["id"], ruta, campo) for ruta, texto in archivos.items()
                          if huella in texto and not _coincidencia_autorizada(ruta, texto, caso, campo, huella, autorizadas)]
    return hallazgos


def test_sin_respuestas_esperadas(lineas_crudas_dev):
    assert hallazgos_respuestas(lineas_crudas_dev, _candidatos()) == []
