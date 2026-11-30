"""Intérprete con LangChain y modelos de OpenRouter (hito 1).

- `InterpreteLLM(cadena, instrucciones)`: la cadena es cualquier objeto con `invoke(mensajes)` que
  devuelve la interpretación estructurada (en producción, `ChatOpenAI(...).with_structured_output`;
  en las pruebas, un modelo falso). Su salida pasa en todos los casos por `validar_interpretacion` (D72): una
  estructura inválida o un índice de mensaje fuera de rango se rechaza completa (503), nunca se
  procesa parcialmente.
- Estados para `/health` (ver `base.py`): no verificado hasta la primera invocación exitosa;
  `error_al_invocar_modelo` si la última falló; operativo si la última produjo una interpretación
  válida. `/health` nunca llama al proveedor.
- `crear_interprete_openrouter(config, datos)`: `ChatOpenAI` con la URL de OpenRouter, el modelo y la
  clave del entorno, `temperature=0`, timeout y reintentos acotados, y salida estructurada por
  llamada a función (la forma más compatible entre proveedores).
- Privacidad: al modelo solo van las instrucciones y los mensajes delimitados (sin `cliente_id` ni
  fecha). Los errores nunca conservan el mensaje del proveedor, la clave ni la solicitud.
- Hito 4 (diagnóstico de errores): ante un fallo de invocación, `describir_error` extrae solo campos de
  una lista blanca (origen, tipo, código HTTP, código de OpenRouter, proveedor final, causa de red y su raíz,
  reintentos, `retry-after`, `x-should-retry`), cada uno validado por tipo, rango o lista cerrada. Se escriben en una
  línea WARNING y en el tramo `interprete` de la traza. Nunca el mensaje del proveedor, el cuerpo, las
  cabeceras de la solicitud, la clave ni contenido del cliente. Los códigos textuales y el proveedor
  final solo se conservan si están en una lista cerrada. Un fallo del diagnóstico (log o traza) se
  descarta: la respuesta (503) y los reintentos no cambian.
- Hito 2: se pide a OpenRouter el coste real (`usage: {include: true}`) y la salida cruda
  (`include_raw`). Tokens de entrada y salida y coste efectivo se anotan en la traza; si el proveedor
  no informa el coste, queda `None` (nunca una estimación).
"""

from __future__ import annotations

import logging
import numbers
import re
import threading
from typing import Any

from app.datos.modelos import Datos
from app.dominio.entrada import EntradaPedido
from app.dominio.esquema_eventos import Interpretacion
from app.dominio.limites import validar_interpretacion
from app.interprete.base import MOTIVO_ERROR_INVOCACION, MOTIVO_NO_VERIFICADO, InterpreteNoDisponible
from app.interprete.instrucciones import instrucciones_sistema, mensajes_usuario
from app.observabilidad import registro as traza

URL_OPENROUTER = "https://openrouter.ai/api/v1"
MOTIVO_SALIDA_INVALIDA = "interpretacion_invalida"
log = logging.getLogger("novadistribuidora.interprete")


class InterpreteLLM:
    def __init__(self, cadena: Any, instrucciones: str):
        self._cadena = cadena
        self._instrucciones = instrucciones
        self._candado = threading.Lock()
        self._operativo: bool | None = None  # None: conectividad no verificada

    def _registrar(self, operativo: bool) -> None:
        with self._candado:
            self._operativo = operativo

    def mensajes(self, entrada: EntradaPedido) -> list[tuple[str, str]]:
        return [("system", self._instrucciones), ("human", mensajes_usuario(entrada.mensajes))]

    def interpretar(self, entrada: EntradaPedido) -> Interpretacion:
        try:
            bruto = self._cadena.invoke(self.mensajes(entrada))
        except Exception as error:  # noqa: BLE001 - timeout, HTTP, autenticación o salida no estructurada
            self._registrar(False)
            _registrar_error(error)
            raise InterpreteNoDisponible(MOTIVO_ERROR_INVOCACION) from None
        bruto = _separar_uso(bruto)
        try:
            datos = bruto.model_dump() if hasattr(bruto, "model_dump") else bruto
            interpretacion = validar_interpretacion(datos, len(entrada.mensajes))
        except Exception:  # noqa: BLE001 - estructura inválida, índices fuera de rango o límites
            self._registrar(False)
            raise InterpreteNoDisponible(MOTIVO_SALIDA_INVALIDA) from None
        self._registrar(True)
        return interpretacion

    def estado(self) -> tuple[bool, str | None]:
        with self._candado:
            operativo = self._operativo
        if operativo is None:
            return False, MOTIVO_NO_VERIFICADO
        return (True, None) if operativo else (False, MOTIVO_ERROR_INVOCACION)


# ---------------------------------------------------------------------- diagnóstico seguro de errores

ORIGEN_APLICACION = "aplicacion"  # excepción ajena al cliente de OpenAI (código propio o de LangChain)
ORIGEN_OPENROUTER = "openrouter"  # error HTTP (o en el cuerpo de un 200) sin datos de un proveedor final
ORIGEN_PROVEEDOR_FINAL = "proveedor_final"  # OpenRouter informa `error.metadata.provider_name`
ORIGEN_CONEXION = "conexion"  # sin respuesta HTTP: conexión, DNS, TLS, proxy o timeout
_IDENTIFICADOR = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
# Listas cerradas: un valor externo fuera de ellas se omite (nunca se conserva una cadena arbitraria del proveedor).
CODIGOS_TEXTO = frozenset({"invalid_api_key", "insufficient_quota", "rate_limit_exceeded", "model_not_found",
                           "context_length_exceeded", "invalid_request_error", "server_error", "timeout"})
# Exactamente los `provider_name` publicados por OpenRouter para el modelo (consulta pública de endpoints del 29-11-2026).
PROVEEDORES_FINALES = frozenset({"Google", "Claude Platform on AWS", "Azure", "Anthropic", "Amazon Bedrock"})
_MODULOS_CONOCIDOS = ("openai", "langchain_openai", "langchain_core", "httpx", "httpcore", "ssl", "socket", "builtins", "pydantic")


def _nombre_tipo(objeto: Any) -> str:
    """Nombre de la clase de una excepción de una biblioteca conocida (un identificador de código, nunca datos)."""
    tipo = type(objeto)
    modulo = (getattr(tipo, "__module__", "") or "").split(".")[0]
    nombre = getattr(tipo, "__name__", "")
    if modulo in _MODULOS_CONOCIDOS and isinstance(nombre, str) and _IDENTIFICADOR.fullmatch(nombre):
        return nombre
    return "otra"


def _entero(valor: Any, minimo: int, maximo: int) -> int | None:
    if isinstance(valor, bool):
        return None
    if isinstance(valor, str) and valor.strip().isdigit():
        valor = int(valor.strip())
    return valor if isinstance(valor, int) and minimo <= valor <= maximo else None


def _codigo(valor: Any) -> int | str | None:
    entero = _entero(valor, 0, 99999)
    if entero is not None:
        return entero
    return valor if isinstance(valor, str) and valor in CODIGOS_TEXTO else None


def _de_cuerpo(cuerpo: Any) -> dict[str, Any]:
    """Del cuerpo de error de OpenRouter (`{code, message, metadata}`) solo el código y el proveedor final."""
    if not isinstance(cuerpo, dict):
        return {}
    campos: dict[str, Any] = {"codigo_openrouter": _codigo(cuerpo.get("code"))}
    metadatos = cuerpo.get("metadata")
    proveedor = metadatos.get("provider_name") if isinstance(metadatos, dict) else None
    campos["proveedor_final"] = proveedor if isinstance(proveedor, str) and proveedor in PROVEEDORES_FINALES else None
    return campos


def _cadena_causas(error: BaseException, maximo: int = 16) -> list[BaseException]:
    """Excepciones encadenadas, de la externa hacia las internas (`__cause__` o, si no hay, `__context__`):
    envoltorio de LangChain -> cliente de OpenAI -> httpx -> httpcore -> socket/ssl (DNS, TLS, proxy).
    Sin ciclos ni repeticiones (por identidad, incluida la propia `error`) y con un límite de profundidad."""
    causas: list[BaseException] = []
    vistas = {id(error)}
    actual = error.__cause__ or error.__context__
    while actual is not None and len(causas) < maximo and id(actual) not in vistas:
        vistas.add(id(actual))
        causas.append(actual)
        actual = actual.__cause__ or actual.__context__
    return causas


def describir_error(error: BaseException) -> dict[str, Any]:
    """Campos de la lista blanca, sin valores ausentes. Nunca lanza: ante cualquier duda, solo origen y tipo."""
    try:
        import openai  # solo aquí y en `crear_cadena_openrouter`

        cadena = [error, *_cadena_causas(error)]
        # LangChain puede envolver el error del cliente de OpenAI, ya sea con una subclase (OpenAIAPIError sobre
        # InternalServerError) o con una excepción propia (`ModelAPIError ... from e`). Se busca en toda la cadena
        # y se usa el error más interno del cliente: de él salen el estado HTTP, el cuerpo y las cabeceras; las
        # causas son lo que hay debajo (httpx, httpcore, socket, ssl).
        del_cliente = [e for e in cadena if isinstance(e, openai.OpenAIError)]
        cliente = del_cliente[-1] if del_cliente else None
        causas = [e for e in cadena[cadena.index(cliente) + 1:] if not isinstance(e, openai.OpenAIError)] if cliente is not None else []
        en_cuerpo_200 = next((e for e in cadena if type(e) is ValueError and len(e.args) == 1 and isinstance(e.args[0], dict)
                              and "code" in e.args[0]), None)
        campos: dict[str, Any] = {"tipo": _nombre_tipo(cliente if cliente is not None else error)}
        if isinstance(cliente, openai.APIStatusError):
            respuesta = cliente.response
            cabeceras = respuesta.headers
            campos.update(http_status=_entero(cliente.status_code, 100, 599), **_de_cuerpo(cliente.body),
                          reintentos=_entero(respuesta.request.headers.get("x-stainless-retry-count"), 0, 99),
                          retry_after=_entero(cabeceras.get("retry-after"), 0, 86400),
                          x_should_retry=v if (v := cabeceras.get("x-should-retry")) in ("true", "false") else None)
            campos["origen"] = ORIGEN_PROVEEDOR_FINAL if campos.get("proveedor_final") else ORIGEN_OPENROUTER
        elif isinstance(cliente, openai.APIConnectionError):  # incluye APITimeoutError
            campos.update(origen=ORIGEN_CONEXION, causa=_nombre_tipo(causas[0]) if causas else None,
                          causa_raiz=_nombre_tipo(causas[-1]) if len(causas) > 1 else None,
                          reintentos=_entero(cliente.request.headers.get("x-stainless-retry-count"), 0, 99))
        elif cliente is not None:  # respuesta HTTP no conforme u otro error del cliente
            campos["origen"] = ORIGEN_OPENROUTER
        elif en_cuerpo_200 is not None:
            # LangChain convierte un 200 con `{"error": {...}}` en ValueError(dict): se toman solo los campos seguros
            campos.update(**_de_cuerpo(en_cuerpo_200.args[0]), error_en_cuerpo_200=True)
            campos["origen"] = ORIGEN_PROVEEDOR_FINAL if campos.get("proveedor_final") else ORIGEN_OPENROUTER
        else:
            campos["origen"] = ORIGEN_APLICACION
        return {k: v for k, v in campos.items() if v is not None}
    except Exception:  # noqa: BLE001 - el diagnóstico nunca cambia la respuesta
        return {"origen": "desconocido", "tipo": _nombre_tipo(error)}


def _registrar_error(error: BaseException) -> None:
    """Diagnóstico aislado: un fallo al describir, al escribir el log o al anotar la traza se descarta y nunca
    altera el resultado de la invocación (`InterpreteNoDisponible(MOTIVO_ERROR_INVOCACION)`, 503)."""
    try:
        campos = describir_error(error)
    except Exception:  # noqa: BLE001
        return
    try:
        log.warning("interprete_error %s", " ".join(f"{k}={v!s}".replace(" ", "_") for k, v in sorted(campos.items())))
    except Exception:  # noqa: BLE001 - el log no es parte de la respuesta
        pass
    try:
        traza.anotar("interprete", **{f"error_{k}": v for k, v in campos.items()})
    except Exception:  # noqa: BLE001 - la traza no es parte de la respuesta
        pass


def _uso(mensaje: Any) -> dict[str, Any]:
    uso = getattr(mensaje, "usage_metadata", None) or {}
    tokens = (getattr(mensaje, "response_metadata", None) or {}).get("token_usage") or {}
    coste = tokens.get("cost")
    return {
        "tokens_entrada": uso.get("input_tokens", tokens.get("prompt_tokens")),
        "tokens_salida": uso.get("output_tokens", tokens.get("completion_tokens")),
        "coste_usd": coste if isinstance(coste, numbers.Real) and not isinstance(coste, bool) else None,
        "modelo_respuesta": (getattr(mensaje, "response_metadata", None) or {}).get("model_name"),
    }


def _separar_uso(bruto: Any) -> Any:
    """Con `include_raw`, la cadena devuelve {raw, parsed, parsing_error}: anota el uso y devuelve lo analizado."""
    if isinstance(bruto, dict) and set(bruto) == {"raw", "parsed", "parsing_error"}:
        traza.anotar("interprete", **{k: v for k, v in _uso(bruto["raw"]).items() if k != "modelo_respuesta" or v})
        if bruto["parsing_error"] is not None:
            return None  # salida no estructurada: se rechaza en la validación
        return bruto["parsed"]
    return bruto


def crear_cadena_openrouter(modelo: str, clave: str, timeout_s: int, reintentos: int, http_client: Any = None) -> Any:
    from langchain_openai import ChatOpenAI  # solo aquí: el resto de la aplicación no depende de LangChain

    chat = ChatOpenAI(
        model=modelo,
        api_key=clave,
        base_url=URL_OPENROUTER,
        temperature=0,
        timeout=timeout_s,
        max_retries=reintentos,
        http_client=http_client,
        extra_body={"usage": {"include": True}},  # OpenRouter informa el coste efectivo
    )
    return chat.with_structured_output(Interpretacion, method="function_calling", include_raw=True)


def crear_interprete_openrouter(config: Any, datos: Datos | None = None, http_client: Any = None) -> InterpreteLLM:
    cadena = crear_cadena_openrouter(config.llm_modelo, config.openrouter_api_key, config.llm_timeout_s, config.llm_reintentos, http_client)
    return InterpreteLLM(cadena, instrucciones_sistema(config.llm_instrucciones, datos))
