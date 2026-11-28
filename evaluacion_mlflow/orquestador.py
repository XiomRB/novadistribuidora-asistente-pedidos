"""Orquestación de la comparación A/B del hito 4 contra la pila de Compose, con controles de parada.

`python -m evaluacion_mlflow.orquestador --env-a ENV_A --env-b ENV_B --salida SALIDA [--presupuesto-usd 2]`
(`scripts/comparativa_ab.sh` lo invoca). Requiere el árbol de Git limpio, `datos/` con los cinco parquet y
`EVAL_DEV_PATH` / `EVAL_DEV_ANOTACIONES_PATH`. Nunca muestra el contenido de los archivos de entorno.

Orden: A0, B0, A1, B1, A2, B2, con la misma imagen (se construye una vez y cada ejecución se comprueba
contra su id), el mismo MLflow, el registro `evaluacion/registro_comparativa.json` y timeout de 75 s.
Cada comparación lleva un `comparacion_id` nuevo y una carpeta de salida nueva (si existe, no empieza):
nunca se reanuda ni se mezcla con intentos anteriores.

Controles (corrección tras el intento fallido; ninguno cambia los reintentos ni el logging de la API):
1. Salud: `/health` se consulta antes de A0 (tras crear la API) y entre ejecuciones (en la API que
   acaba de terminar y otra vez en la recreada). Con `error_al_invocar_modelo` no se inicia la
   siguiente ejecución y la comparación se detiene sin enviar solicitudes. Un `/health` satisfactorio
   no garantiza que el proveedor siga disponible: `/health` nunca llama al modelo (tras recrear la API
   informa `conectividad_no_verificada`); durante la ejecución protege el umbral de inválidas.
2. Inválidas: el evaluador se detiene en cuanto las inválidas (cualquier respuesta que no sea HTTP 200
   con un JSON conforme al contrato, 503 incluido) superan el 5 % de las solicitudes planificadas; la
   comparación se detiene entonces sin iniciar la siguiente alternativa ni repetición.
3. Presupuesto: antes de **cada** solicitud se suma el coste informado por OpenRouter en las trazas de
   esta comparación (ejecuciones anteriores + la actual). Los costes ausentes nunca cuentan como 0:
   se informa la suma parcial y la cobertura por separado. Con la suma >= el límite (USD 2), se detiene.
   Límite conocido: las trazas se exportan en segundo plano, así que la última solicitud puede no estar
   aún en la suma (del orden de una solicitud, unas milésimas de dólar). Si la suma no puede
   comprobarse, también se detiene.
4. Una ejecución detenida queda marcada como incompleta (`completa: false`) y el análisis la rechaza.

Salida: `registro_de_ejecucion.txt` (hashes, imagen, orden, salud, contadores y motivo de parada) y
`estado.json` (lo mismo en JSON); los reportes, en `SALIDA/ejecuciones/`. Códigos: 0 completa,
2 argumentos o salida, 3 árbol no limpio, 4 detenida por un control.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from evaluacion_mlflow.registro import ETIQUETA, _atributo, _mlflow, costes_de_ejecucion

RAIZ = Path(__file__).resolve().parents[1]
REGISTRO_CONJUNTOS = Path("evaluacion/registro_comparativa.json")
TIMEOUT_S = 75
REPETICIONES = 3
PRESUPUESTO_USD = 2.0
MOTIVO_BLOQUEANTE = "error_al_invocar_modelo"
MOTIVOS_NO_LISTA = ("mlflow_no_disponible", "mlflow_no_configurado", "interprete_no_configurado")


def motivos(salud: Mapping[str, Any] | None) -> list[str]:
    if not salud:
        return []
    return [m.strip() for m in str(salud.get("motivo") or "").split(";") if m.strip()]


def ahora() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


# ====================================================================== presupuesto


@dataclass
class CosteInformado:
    """Coste informado de las trazas de una ejecución. `suma_usd` es None si ninguna lo informa (nunca 0)."""

    suma_usd: float | None
    con_coste: int
    trazas: int


@dataclass
class Presupuesto:
    """Control que el evaluador consulta antes de cada solicitud (`control(ejecucion_id)`)."""

    limite_usd: float
    informado: Callable[[str], CosteInformado]  # coste informado hasta ahora de una ejecución
    previas: dict[str, CosteInformado] = field(default_factory=dict)
    ultimo: dict[str, Any] = field(default_factory=dict)

    def estado(self, actual: str | None = None) -> dict[str, Any]:
        partes = list(self.previas.values())
        if actual is not None and actual not in self.previas:
            partes.append(self.informado(actual))
        numericas = [p.suma_usd for p in partes if p.suma_usd is not None]
        self.ultimo = {"coste_informado_usd": round(sum(numericas), 8) if numericas else None,
                       "trazas_con_coste": sum(p.con_coste for p in partes), "trazas": sum(p.trazas for p in partes)}
        return self.ultimo

    def __call__(self, ejecucion_id: str | None) -> str | None:
        informado = self.estado(ejecucion_id)["coste_informado_usd"]  # None: ninguna traza informó coste hasta ahora
        return "PRESUPUESTO_ALCANZADO" if informado is not None and informado >= self.limite_usd else None

    def cerrar(self, ejecucion_id: str, coste: CosteInformado) -> None:
        self.previas[ejecucion_id] = coste


def coste_informado_mlflow(experimento_trazas: str = "lab3-api") -> Callable[[str], CosteInformado]:
    """Lectura inmediata (sin esperar) de las trazas de una ejecución por `evaluacion.ejecucion`."""
    mlflow = _mlflow()

    def informado(ejecucion_id: str) -> CosteInformado:
        experimento = mlflow.get_experiment_by_name(experimento_trazas)
        if experimento is None:
            return CosteInformado(None, 0, 0)
        filtro = f"tags.`{ETIQUETA}.ejecucion` = '{ejecucion_id}'"
        unicas = {}
        for t in mlflow.search_traces(locations=[experimento.experiment_id], filter_string=filtro, return_type="list", max_results=10_000):
            e = t.info.tags
            if e.get(f"{ETIQUETA}.ejecucion") == ejecucion_id:
                unicas[(e.get(f"{ETIQUETA}.conjunto"), e.get(f"{ETIQUETA}.repeticion"), e.get(f"{ETIQUETA}.caso"))] = t
        costes = [_atributo(t, "interprete", "coste_usd") for t in unicas.values()]
        numericos = [c for c in costes if isinstance(c, (int, float)) and not isinstance(c, bool)]
        return CosteInformado(round(sum(numericos), 8) if numericos else None, len(numericos), len(unicas))

    return informado


# ====================================================================== infraestructura


def variante_declarada(env: Path) -> str:
    valor = "base"
    for linea in Path(env).read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if linea.startswith("LLM_INSTRUCCIONES="):
            valor = linea.split("=", 1)[1].strip().strip("'\"") or "base"
    return valor


def entornos_equivalentes(env_a: Path, env_b: Path) -> bool:
    """Idénticos salvo `LLM_INSTRUCCIONES` (sin comentarios ni líneas vacías). Nunca muestra su contenido."""
    def normal(ruta: Path) -> list[str]:
        lineas = [linea.strip() for linea in Path(ruta).read_text(encoding="utf-8").splitlines()]
        return sorted(linea for linea in lineas if linea and not linea.startswith("#") and not linea.startswith("LLM_INSTRUCCIONES="))
    return normal(env_a) == normal(env_b)


class Compose:
    """La pila real (`docker compose`). Solo se usan identificadores, nunca el contenido de los entornos."""

    def __init__(self, raiz: Path, env_inicial: Path, api_puerto: str, imagen: str):
        self.raiz, self.env, self.api_puerto, self.imagen = raiz, env_inicial, api_puerto, imagen

    def _compose(self, *args: str, env: Path | None = None) -> str:
        entorno = {**os.environ, "API_ENV_FILE": str(env or self.env)}
        return subprocess.run(["docker", "compose", *args], cwd=self.raiz, env=entorno, check=True, capture_output=True, text=True).stdout.strip()

    def construir(self) -> str:
        self._compose("build", "api")
        return subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", self.imagen], check=True, capture_output=True, text=True).stdout.strip()

    def iniciar_mlflow(self) -> None:
        self._compose("up", "-d", "--no-build", "mlflow")

    def recrear_api(self, env: Path) -> None:
        self.env = env
        self._compose("up", "-d", "--no-build", "--force-recreate", "api", env=env)

    def imagen_api(self) -> str:
        contenedor = self._compose("ps", "-q", "api")
        return subprocess.run(["docker", "inspect", "--format", "{{.Image}}", contenedor], check=True, capture_output=True, text=True).stdout.strip()

    def variante_api(self) -> str:
        contenedor = self._compose("ps", "-q", "api")
        return subprocess.run(["docker", "exec", contenedor, "sh", "-c", 'printf %s "${LLM_INSTRUCCIONES:-base}"'],
                              check=True, capture_output=True, text=True).stdout.strip()

    def salud(self) -> dict[str, Any] | None:
        import httpx

        try:
            r = httpx.get(f"http://localhost:{self.api_puerto}/health", timeout=2)
            return r.json() if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None


# ====================================================================== orquestación


class Detencion(Exception):
    def __init__(self, motivo: str):
        super().__init__(motivo)
        self.motivo = motivo


@dataclass
class Bitacora:
    ruta: Path
    estado: dict[str, Any]

    def linea(self, texto: str) -> None:
        with self.ruta.open("a", encoding="utf-8") as f:
            f.write(texto + "\n")

    def guardar(self) -> None:
        (self.ruta.parent / "estado.json").write_text(json.dumps(self.estado, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def esperar_lista(infra: Any, intentos: int = 120, dormir: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """Espera a que la API responda con MLflow disponible e intérprete configurado. Se detiene en cuanto ve
    `error_al_invocar_modelo` (no espera a que se recupere)."""
    for _ in range(intentos):
        salud = infra.salud()
        if MOTIVO_BLOQUEANTE in motivos(salud):
            raise Detencion("SALUD_ERROR_AL_INVOCAR_MODELO")
        if salud is not None and not set(motivos(salud)) & set(MOTIVOS_NO_LISTA):
            return salud
        dormir(2)
    raise Detencion("SALUD_NO_DISPONIBLE")


def controlar(presupuesto: Presupuesto, ejecucion_id: str | None) -> None:
    try:
        motivo = presupuesto(ejecucion_id)
    except Exception:
        motivo = "CONTROL_NO_VERIFICABLE"
    if motivo:
        raise Detencion(motivo)


def comparar_ab(infra: Any, evaluar: Callable[..., tuple[int, dict[str, Any] | None]], presupuesto: Presupuesto, salida: Path,
                entornos: Mapping[str, Path], coste_final: Callable[[Mapping[str, Any]], CosteInformado],
                cabecera: Mapping[str, Any] | None = None, repeticiones: int = REPETICIONES,
                dormir: Callable[[float], None] = time.sleep) -> int:
    """`evaluar(alternativa, repeticion, comparacion_id, control) -> (código, metadatos públicos o None)`."""
    salida = Path(salida)
    if salida.exists():
        print("SALIDA_EXISTENTE")
        return 2
    (salida / "ejecuciones").mkdir(parents=True, mode=0o700)
    salida.chmod(0o700)
    comparacion_id = uuid.uuid4().hex
    variantes = {alt: variante_declarada(env) for alt, env in entornos.items()}
    b = Bitacora(salida / "registro_de_ejecucion.txt", {"comparacion_id": comparacion_id, "inicio": ahora(), "estado": "en_curso",
                                                        "motivo": None, "presupuesto_usd": presupuesto.limite_usd, "variantes": variantes,
                                                        "ejecuciones": [], "salud": [], **(cabecera or {})})
    b.linea(f"comparacion_id={comparacion_id}")
    b.linea(f"inicio={b.estado['inicio']}")
    for clave, valor in (cabecera or {}).items():
        b.linea(f"{clave}={json.dumps(valor, ensure_ascii=False, sort_keys=True)}")

    def salud(momento: str) -> None:
        s = infra.salud()
        b.estado["salud"].append({"momento": momento, "instante": ahora(), "estado": (s or {}).get("estado"), "motivos": motivos(s)})
        b.linea(f"salud {momento}: estado={(s or {}).get('estado')} motivos={motivos(s)}")
        if MOTIVO_BLOQUEANTE in motivos(s):
            raise Detencion("SALUD_ERROR_AL_INVOCAR_MODELO")

    codigo = 0
    try:
        if len(set(variantes.values())) != 2:
            raise Detencion("VARIANTES_IGUALES")
        imagen = infra.construir()
        b.estado["imagen"] = imagen
        b.linea(f"imagen={imagen}")
        infra.iniciar_mlflow()
        anterior = False
        for rep in range(repeticiones):
            for alt in ("A", "B"):
                nombre = f"{alt}{rep}"
                if anterior:
                    salud(f"antes de {nombre}, API anterior")  # su estado refleja la última llamada al modelo
                infra.recrear_api(entornos[alt])
                try:
                    esperar_lista(infra, dormir=dormir)
                finally:
                    salud(f"antes de {nombre}, API recreada")
                if infra.imagen_api() != imagen:
                    raise Detencion("IMAGEN_DISTINTA")
                variante = infra.variante_api()
                if variante != variantes[alt]:
                    raise Detencion("VARIANTE_DISTINTA")
                controlar(presupuesto, None)
                registro = {"ejecucion": nombre, "alternativa": alt, "repeticion": rep, "variante": variante, "inicio": ahora()}
                b.estado["ejecuciones"].append(registro)
                b.linea(f"ejecucion={nombre} variante={variante} inicio={registro['inicio']}")
                anterior = True
                resultado, meta = evaluar(alt, rep, comparacion_id, presupuesto)
                registro.update({"fin": ahora(), "codigo": resultado, "ejecucion_id": (meta or {}).get("ejecucion_id"),
                                 "completa": bool(meta and meta.get("completa") is True and resultado == 0),
                                 "solicitudes_enviadas": (meta or {}).get("solicitudes_enviadas"), "interrupcion": (meta or {}).get("interrupcion")})
                if meta:
                    try:
                        coste = coste_final(meta)
                    except Exception:
                        raise Detencion("CONTROL_NO_VERIFICABLE") from None
                    presupuesto.cerrar(meta["ejecucion_id"], coste)
                    registro.update({"coste_informado_usd": coste.suma_usd, "trazas_con_coste": coste.con_coste, "trazas": coste.trazas})
                registro["acumulado"] = presupuesto.estado()
                b.linea(f"ejecucion={nombre} fin={registro['fin']} codigo={resultado} completa={registro['completa']} "
                        f"solicitudes={registro['solicitudes_enviadas']} interrupcion={json.dumps(registro['interrupcion'], ensure_ascii=False)} "
                        f"coste_informado_usd={registro.get('coste_informado_usd')} cobertura_coste={registro.get('trazas_con_coste')}/{registro.get('solicitudes_enviadas')}")
                b.linea(f"acumulado: {json.dumps(registro['acumulado'], ensure_ascii=False)}")
                if not registro["completa"]:
                    raise Detencion(f"EJECUCION_INTERRUMPIDA:{nombre}:{((meta or {}).get('interrupcion') or {}).get('motivo') or f'CODIGO_{resultado}'}")
                controlar(presupuesto, None)
        salud("al terminar")
        b.estado["estado"] = "completa"
    except Detencion as d:
        b.estado.update({"estado": "detenida", "motivo": d.motivo})
        b.linea(f"DETENIDA motivo={d.motivo}")
        print(f"DETENIDA {d.motivo}")
        codigo = 4
    b.estado["fin"] = ahora()
    b.estado["acumulado"] = presupuesto.estado()
    b.linea(f"fin={b.estado['fin']} estado={b.estado['estado']} acumulado={json.dumps(b.estado['acumulado'], ensure_ascii=False)}")
    b.guardar()
    if codigo == 0:
        print("COMPLETA")
    return codigo


# ====================================================================== línea de comandos


def _hashes(rutas: list[Path]) -> dict[str, str]:
    return {str(r): hashlib.sha256(Path(r).read_bytes()).hexdigest() for r in rutas}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m evaluacion_mlflow.orquestador")
    p.add_argument("--env-a", type=Path, required=True)
    p.add_argument("--env-b", type=Path, required=True)
    p.add_argument("--salida", type=Path, required=True)
    p.add_argument("--presupuesto-usd", type=float, default=PRESUPUESTO_USD)
    a = p.parse_args(argv)
    from evaluacion.__main__ import _arbol_limpio, _sha_git, ejecutar  # el evaluador sigue sin depender de MLflow

    if not _arbol_limpio(RAIZ):
        print("ARBOL_NO_LIMPIO")
        return 3
    if not (os.environ.get("EVAL_DEV_PATH") and os.environ.get("EVAL_DEV_ANOTACIONES_PATH")):
        print("FALTAN_EVAL_DEV_PATH_O_ANOTACIONES")
        return 2
    if not entornos_equivalentes(a.env_a, a.env_b):
        print("ENTORNOS_DISTINTOS_ADEMAS_DE_LA_VARIANTE")
        return 2
    if RAIZ in Path(a.salida).resolve().parents:
        print("SALIDA_EN_REPOSITORIO")
        return 2
    os.environ.setdefault("MLFLOW_TRACKING_URI", f"http://localhost:{os.environ.get('MLFLOW_PUERTO', '5000')}")
    puerto = os.environ.get("API_PUERTO", "8000")
    infra = Compose(RAIZ, a.env_a, puerto, os.environ.get("API_IMAGEN", "novadistribuidora-api:local"))
    ejecuciones = a.salida / "ejecuciones"

    def evaluar(alt: str, rep: int, comparacion_id: str, control: Presupuesto) -> tuple[int, dict[str, Any] | None]:
        antes = set(ejecuciones.iterdir())
        codigo = ejecutar("comparacion", RAIZ / REGISTRO_CONJUNTOS, f"http://localhost:{puerto}", TIMEOUT_S, ejecuciones,
                          alternativa=alt, repeticion=rep, comparacion_id=comparacion_id, control=control)
        nuevas = sorted(set(ejecuciones.iterdir()) - antes)
        meta = json.loads((nuevas[-1] / "resumen_publico.json").read_text(encoding="utf-8"))["metadatos"] if len(nuevas) == 1 else None
        return codigo, meta

    archivos = [RAIZ / REGISTRO_CONJUNTOS, *sorted((RAIZ / "evaluacion" / "casos").iterdir()), Path(os.environ["EVAL_DEV_PATH"]),
                Path(os.environ["EVAL_DEV_ANOTACIONES_PATH"]), *sorted((RAIZ / "datos").glob("*.parquet"))]
    cabecera = {"git": _sha_git(RAIZ), "timeout": TIMEOUT_S, "orden": [f"{alt}{r}" for r in range(REPETICIONES) for alt in "AB"],
                "umbral_invalidas_pct": 5, "hashes": {Path(k).name: v for k, v in _hashes(archivos).items()}}
    presupuesto = Presupuesto(a.presupuesto_usd, coste_informado_mlflow())

    def coste_final(meta: Mapping[str, Any]) -> CosteInformado:
        c = costes_de_ejecucion(meta, "lab3-api", espera_s=30)  # espera a las trazas que aún se exportan
        return CosteInformado(c.suma_informada_usd, c.con_coste, c.trazas_encontradas)

    return comparar_ab(infra, evaluar, presupuesto, a.salida, {"A": a.env_a, "B": a.env_b}, coste_final, cabecera)


if __name__ == "__main__":
    sys.exit(main())
