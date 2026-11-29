"""Hito 4: diagnóstico seguro de los errores de invocación (lista blanca), con `httpx.MockTransport`.

Distingue un error de la aplicación, un error HTTP de OpenRouter, uno del proveedor final y uno de
conexión (DNS, TLS, proxy o timeout). Solo se conservan los campos de la lista blanca; nunca el mensaje
del proveedor, el cuerpo, `metadata.raw`, `flagged_input`, cabeceras de la solicitud, la clave ni los
mensajes del cliente. Los códigos textuales y el proveedor final solo de listas cerradas. Un fallo del
diagnóstico (descripción, log o traza) se descarta: la respuesta (503 por `InterpreteNoDisponible`) y los
reintentos no cambian.
"""

import json
import logging
import socket
import ssl

import httpcore
import httpx
import openai
import pytest
from langchain_core.exceptions import LangChainException, ModelAPIError, ModelConnectionError

from app.config import Configuracion
from app.interprete.base import MOTIVO_ERROR_INVOCACION, InterpreteNoDisponible
from app.interprete import llm
from app.interprete.llm import (
    CODIGOS_TEXTO,
    ORIGEN_APLICACION,
    ORIGEN_CONEXION,
    ORIGEN_OPENROUTER,
    ORIGEN_PROVEEDOR_FINAL,
    PROVEEDORES_FINALES,
    InterpreteLLM,
    _cadena_causas,
    crear_interprete_openrouter,
    describir_error,
)
from app.observabilidad import registro as traza
from tests.fixtures.modelo_falso import SECRETO, Cadena
from tests.unit.test_interprete_llm import ENTRADA

CAMPOS = {"origen", "tipo", "http_status", "codigo_openrouter", "proveedor_final", "causa", "causa_raiz", "reintentos",
          "retry_after", "x_should_retry", "error_en_cuerpo_200"}
MENSAJE_PROVEEDOR = "zqxmensajeproveedor"  # texto libre del proveedor: nunca debe aparecer
TEXTO_CLIENTE = "frijol"  # parte del mensaje del cliente (ENTRADA)
PROHIBIDOS = (SECRETO, "Bearer", "authorization", MENSAJE_PROVEEDOR, TEXTO_CLIENTE, "zqx/modelo", "openrouter.ai", "K04")


def _openrouter(manejador, reintentos=0):
    config = Configuracion.desde_entorno({"OPENROUTER_API_KEY": SECRETO, "LLM_MODELO": "zqx/modelo",
                                          "LLM_REINTENTOS": str(reintentos), "LLM_TIMEOUT_S": "5"})
    return crear_interprete_openrouter(config, http_client=httpx.Client(transport=httpx.MockTransport(manejador)))


def _error(status, codigo=None, cabeceras=None, metadata=None):
    cuerpo = {"error": {"code": status if codigo is None else codigo, "message": f"{MENSAJE_PROVEEDOR} {SECRETO} {TEXTO_CLIENTE}"}}
    if metadata is not None:
        cuerpo["error"]["metadata"] = metadata
    return lambda p: httpx.Response(status, json=cuerpo, headers=cabeceras or {})


def _lanzar(excepcion):
    def manejador(peticion):
        raise excepcion(peticion)

    return manejador


def _fallar(interprete, caplog):
    """Invoca con un registro de traza abierto; devuelve (campos de la traza, texto del log)."""
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="novadistribuidora.interprete"), traza.abrir(traza.Correlacion()) as registro:
        with pytest.raises(InterpreteNoDisponible) as e:
            interprete.interpretar(ENTRADA)
    assert str(e.value) == MOTIVO_ERROR_INVOCACION and e.value.__cause__ is None  # comportamiento sin cambios
    assert interprete.estado() == (False, MOTIVO_ERROR_INVOCACION)
    atributos = registro.atributos["interprete"]
    campos = {k.removeprefix("error_"): v for k, v in atributos.items()}
    assert all(k.startswith("error_") for k in atributos) and set(campos) <= CAMPOS
    registros = [r for r in caplog.records if r.name == "novadistribuidora.interprete"]
    assert len(registros) == 1 and registros[0].levelno == logging.WARNING
    texto = registros[0].getMessage()
    for prohibido in PROHIBIDOS:
        assert prohibido not in texto and prohibido not in json.dumps(atributos)
    for k, v in campos.items():  # cada campo del log es exactamente el de la traza
        assert f"{k}={str(v).replace(' ', '_')}" in texto.split()
    return campos, texto


# ====================================================================== errores HTTP de OpenRouter


@pytest.mark.parametrize(
    ("status", "tipo"),
    [(400, "BadRequestError"), (401, "AuthenticationError"), (402, "APIStatusError"), (403, "PermissionDeniedError"),
     (404, "NotFoundError"), (422, "UnprocessableEntityError")],
)
def test_errores_http_no_reintentables_de_openrouter(caplog, status, tipo):
    llamadas = []

    def manejador(p):
        llamadas.append(1)
        return _error(status)(p)

    campos, _ = _fallar(_openrouter(manejador, reintentos=1), caplog)
    assert campos == {"origen": ORIGEN_OPENROUTER, "tipo": tipo, "http_status": status, "codigo_openrouter": status, "reintentos": 0}
    assert len(llamadas) == 1  # el cliente no reintenta estos códigos (sin cambios)


def test_429_con_x_should_retry_false_no_se_reintenta_y_se_registra(caplog):
    llamadas = []

    def manejador(p):
        llamadas.append(1)
        return _error(429, cabeceras={"x-should-retry": "false", "retry-after": "7"})(p)

    campos, _ = _fallar(_openrouter(manejador, reintentos=1), caplog)
    assert campos == {"origen": ORIGEN_OPENROUTER, "tipo": "RateLimitError", "http_status": 429, "codigo_openrouter": 429,
                      "reintentos": 0, "retry_after": 7, "x_should_retry": "false"}
    assert len(llamadas) == 1


def test_5xx_reintentado_registra_el_numero_de_reintentos(caplog):
    llamadas = []

    def manejador(p):
        llamadas.append(1)
        return _error(502, cabeceras={"retry-after": "0"})(p)

    campos, _ = _fallar(_openrouter(manejador, reintentos=1), caplog)
    assert len(llamadas) == 2 and campos["reintentos"] == 1 and campos["http_status"] == 502  # 1 intento + 1 reintento


def test_cabeceras_y_codigos_no_validos_se_omiten(caplog):
    manejador = _error(429, codigo="zqx con espacios", cabeceras={"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT", "x-should-retry": "quizas"})
    campos, _ = _fallar(_openrouter(manejador), caplog)
    assert "retry_after" not in campos and "x_should_retry" not in campos and "codigo_openrouter" not in campos
    assert campos["http_status"] == 429


def test_cuerpo_no_json_solo_conserva_el_codigo(caplog):
    campos, _ = _fallar(_openrouter(lambda p: httpx.Response(402, content=f"{MENSAJE_PROVEEDOR} {SECRETO}".encode())), caplog)
    assert campos == {"origen": ORIGEN_OPENROUTER, "tipo": "APIStatusError", "http_status": 402, "reintentos": 0}


# ====================================================================== proveedor final


def test_error_del_proveedor_final_sin_raw_ni_mensaje(caplog):
    metadata = {"provider_name": "Amazon Bedrock", "raw": f"{MENSAJE_PROVEEDOR} {TEXTO_CLIENTE} {SECRETO}"}
    campos, texto = _fallar(_openrouter(_error(503, metadata=metadata)), caplog)
    assert campos == {"origen": ORIGEN_PROVEEDOR_FINAL, "tipo": "InternalServerError", "http_status": 503, "codigo_openrouter": 503,
                      "proveedor_final": "Amazon Bedrock", "reintentos": 0}
    assert "proveedor_final=Amazon_Bedrock" in texto.split()


def test_moderacion_nunca_conserva_flagged_input_ni_motivos(caplog):
    metadata = {"provider_name": "Anthropic", "reasons": [MENSAJE_PROVEEDOR], "flagged_input": f"{TEXTO_CLIENTE} {SECRETO}"}
    campos, _ = _fallar(_openrouter(_error(403, metadata=metadata)), caplog)
    assert campos["origen"] == ORIGEN_PROVEEDOR_FINAL and campos["http_status"] == 403 and campos["proveedor_final"] == "Anthropic"


@pytest.mark.parametrize("proveedor", ["Google", "Claude Platform on AWS", "Azure", "Anthropic", "Amazon Bedrock"])
def test_los_cinco_proveedores_publicados_se_conservan(caplog, proveedor):
    campos, _ = _fallar(_openrouter(_error(503, metadata={"provider_name": proveedor})), caplog)
    assert campos["origen"] == ORIGEN_PROVEEDOR_FINAL and campos["proveedor_final"] == proveedor and proveedor in PROVEEDORES_FINALES


def test_lista_cerrada_de_proveedores_exacta():
    assert PROVEEDORES_FINALES == {"Google", "Claude Platform on AWS", "Azure", "Anthropic", "Amazon Bedrock"}


@pytest.mark.parametrize("proveedor", [f"{TEXTO_CLIENTE}<script>{SECRETO}", "Google Vertex", "Bedrock", "anthropic", "Anthropic ", "Proveedor Nuevo",
                                       TEXTO_CLIENTE, 42, None, ["Azure"]])
def test_proveedor_fuera_de_la_lista_cerrada_se_omite(caplog, proveedor):
    campos, _ = _fallar(_openrouter(_error(503, metadata={"provider_name": proveedor})), caplog)
    assert campos["origen"] == ORIGEN_OPENROUTER and "proveedor_final" not in campos and campos["http_status"] == 503


@pytest.mark.parametrize("codigo", sorted(CODIGOS_TEXTO))
def test_codigos_textuales_de_la_lista_cerrada_se_conservan(caplog, codigo):
    campos, _ = _fallar(_openrouter(_error(429, codigo=codigo)), caplog)
    assert campos["codigo_openrouter"] == codigo


@pytest.mark.parametrize("codigo", ["codigo_nuevo", TEXTO_CLIENTE, SECRETO, "Insufficient_Quota", "", 3.5, True, -1, {"x": 1}])
def test_codigos_fuera_de_la_lista_cerrada_se_omiten(caplog, codigo):
    campos, _ = _fallar(_openrouter(_error(429, codigo=codigo)), caplog)
    assert "codigo_openrouter" not in campos and campos["http_status"] == 429


def test_error_en_el_cuerpo_de_un_200(caplog):
    cuerpo = {"id": "zqx", "object": "chat.completion", "created": 0, "model": "zqx/modelo", "choices": [],
              "error": {"code": 502, "message": f"{MENSAJE_PROVEEDOR} {TEXTO_CLIENTE}", "metadata": {"provider_name": "Azure"}}}
    campos, _ = _fallar(_openrouter(lambda p: httpx.Response(200, json=cuerpo)), caplog)
    assert campos == {"origen": ORIGEN_PROVEEDOR_FINAL, "tipo": "ValueError", "codigo_openrouter": 502, "proveedor_final": "Azure",
                      "error_en_cuerpo_200": True}


# ====================================================================== conexión: DNS, TLS, proxy y timeout


def _con_raiz(clase_httpx, raiz):
    def manejador(peticion):
        try:
            raise raiz
        except type(raiz) as e:
            raise clase_httpx(f"{SECRETO} {TEXTO_CLIENTE}", request=peticion) from e

    return manejador


@pytest.mark.parametrize(
    ("manejador", "tipo", "causa", "raiz"),
    [(_con_raiz(httpx.ConnectError, socket.gaierror(-2, "Name or service not known")), "APIConnectionError", "ConnectError", "gaierror"),
     (_con_raiz(httpx.ConnectError, ssl.SSLCertVerificationError(1, "certificate verify failed")), "APIConnectionError", "ConnectError",
      "SSLCertVerificationError"),
     (_lanzar(lambda p: httpx.ProxyError(SECRETO, request=p)), "APIConnectionError", "ProxyError", None),
     (_lanzar(lambda p: httpx.ConnectTimeout(SECRETO, request=p)), "APITimeoutError", "ConnectTimeout", None),
     (_lanzar(lambda p: httpx.ReadTimeout(SECRETO, request=p)), "APITimeoutError", "ReadTimeout", None)],
    ids=["dns", "tls", "proxy", "timeout_conexion", "timeout_lectura"],
)
def test_errores_de_conexion(caplog, manejador, tipo, causa, raiz):  # el tipo es el del cliente, bajo el envoltorio de LangChain
    campos, _ = _fallar(_openrouter(manejador), caplog)
    esperado = {"origen": ORIGEN_CONEXION, "tipo": tipo, "causa": causa, "reintentos": 0}
    if raiz:
        esperado["causa_raiz"] = raiz
    assert campos == esperado


def test_error_de_conexion_reintentado(caplog):
    llamadas = []

    def manejador(p):
        llamadas.append(1)
        raise httpx.ConnectError("x", request=p)

    campos, _ = _fallar(_openrouter(manejador, reintentos=1), caplog)
    assert len(llamadas) == 2 and campos["reintentos"] == 1 and campos["origen"] == ORIGEN_CONEXION


# ====================================================================== aplicación y robustez


class ErrorPropio(Exception):
    pass


@pytest.mark.parametrize(("excepcion", "tipo"), [(RuntimeError(f"{SECRETO} {TEXTO_CLIENTE}"), "RuntimeError"),
                                                 (ErrorPropio(SECRETO), "otra"), (ValueError(TEXTO_CLIENTE), "ValueError"),
                                                 (ValueError({"message": TEXTO_CLIENTE}), "ValueError")])
def test_errores_de_la_aplicacion(caplog, excepcion, tipo):
    campos, _ = _fallar(InterpreteLLM(Cadena(excepcion), "x"), caplog)
    assert campos == {"origen": ORIGEN_APLICACION, "tipo": tipo}


def test_describir_error_nunca_lanza():
    class Rota(openai.APIStatusError):
        def __init__(self):  # sin respuesta ni cuerpo: cualquier acceso falla
            pass

        @property
        def response(self):
            raise RuntimeError(SECRETO)

    assert describir_error(Rota()) == {"origen": "desconocido", "tipo": "otra"}


def test_sin_registro_de_traza_solo_escribe_el_log(caplog):
    with caplog.at_level(logging.WARNING, logger="novadistribuidora.interprete"), pytest.raises(InterpreteNoDisponible):
        _openrouter(_error(402)).interpretar(ENTRADA)
    (registro,) = [r for r in caplog.records if r.name == "novadistribuidora.interprete"]
    assert registro.getMessage().split() == ["interprete_error", "codigo_openrouter=402", "http_status=402", "origen=openrouter",
                                             "reintentos=0", "tipo=APIStatusError"]


def test_las_invocaciones_exitosas_no_registran_errores(caplog):
    from tests.unit.test_interprete_llm import VALIDA

    with caplog.at_level(logging.WARNING, logger="novadistribuidora.interprete"), traza.abrir(traza.Correlacion()) as registro:
        InterpreteLLM(Cadena(VALIDA), "x").interpretar(ENTRADA)
    assert not [r for r in caplog.records if r.name == "novadistribuidora.interprete"]
    assert not [k for k in registro.atributos["interprete"] if k.startswith("error_")]


# ====================================================================== aislamiento del diagnóstico


class _Roto:
    """Sustituto del logger o del registro de traza que falla en cada llamada."""

    def warning(self, *a, **k):
        raise RuntimeError(SECRETO)

    def anotar(self, *a, **k):
        raise RuntimeError(SECRETO)


def _sin_diagnostico(monkeypatch, que):
    if "log" in que:
        monkeypatch.setattr(llm, "log", _Roto())
    if "traza" in que:
        monkeypatch.setattr(llm, "traza", _Roto())
    if "describir" in que:
        monkeypatch.setattr(llm, "describir_error", lambda e: (_ for _ in ()).throw(RuntimeError(SECRETO)))


FALLOS_DIAGNOSTICO = [("log",), ("traza",), ("log", "traza"), ("describir",)]


@pytest.mark.parametrize("que", FALLOS_DIAGNOSTICO, ids=["log", "traza", "log_y_traza", "describir"])
def test_un_fallo_del_diagnostico_no_altera_el_resultado(monkeypatch, que):
    _sin_diagnostico(monkeypatch, que)
    llamadas = []

    def manejador(p):
        llamadas.append(1)
        return _error(402)(p)

    interprete = _openrouter(manejador, reintentos=1)
    with traza.abrir(traza.Correlacion()), pytest.raises(InterpreteNoDisponible) as e:
        interprete.interpretar(ENTRADA)
    assert type(e.value) is InterpreteNoDisponible and str(e.value) == MOTIVO_ERROR_INVOCACION
    assert e.value.__cause__ is None and e.value.__suppress_context__  # `from None`, como antes
    assert not isinstance(e.value.__context__, RuntimeError)  # el fallo del diagnóstico no queda encadenado
    assert interprete.estado() == (False, MOTIVO_ERROR_INVOCACION) and len(llamadas) == 1


def test_si_falla_el_log_la_traza_conserva_el_diagnostico(monkeypatch):
    _sin_diagnostico(monkeypatch, ("log",))
    with traza.abrir(traza.Correlacion()) as registro, pytest.raises(InterpreteNoDisponible):
        _openrouter(_error(402)).interpretar(ENTRADA)
    assert registro.atributos["interprete"]["error_http_status"] == 402


def test_si_falla_la_traza_el_log_conserva_el_diagnostico(monkeypatch, caplog):
    _sin_diagnostico(monkeypatch, ("traza",))
    with caplog.at_level(logging.WARNING, logger="novadistribuidora.interprete"), pytest.raises(InterpreteNoDisponible):
        _openrouter(_error(402)).interpretar(ENTRADA)
    assert "http_status=402" in caplog.text and SECRETO not in caplog.text


@pytest.fixture(scope="module")
def datos(tmp_path_factory):
    from tests.fixtures.historial_e1b2 import cargar_contexto

    return cargar_contexto(tmp_path_factory.mktemp("errores")).datos


@pytest.mark.parametrize("que", FALLOS_DIAGNOSTICO, ids=["log", "traza", "log_y_traza", "describir"])
def test_un_fallo_del_diagnostico_mantiene_el_mismo_503_http(monkeypatch, datos, que):
    from fastapi.testclient import TestClient

    from app.api.errores import cuerpo_503
    from app.main import crear_app
    from tests.fixtures.observabilidad_falsa import observabilidad_ok

    _sin_diagnostico(monkeypatch, que)
    with TestClient(crear_app(datos=datos, interprete=_openrouter(_error(402)), observabilidad=observabilidad_ok())) as cliente:
        r = cliente.post("/v1/pedidos/interpretar", json={"cliente_id": "K04", "fecha_hora": "2026-12-02T09:30", "mensajes": ["zqx 3 zqxproducto"]})
        salud = cliente.get("/health").json()
    assert r.status_code == 503 and r.json() == cuerpo_503() and r.headers["retry-after"] == "10"
    assert SECRETO not in r.text and salud["motivo"].split(";")[0].strip() == "error_al_invocar_modelo"


# ====================================================================== excepción de LangChain que envuelve la del cliente


def _api_status_error(status=402, proveedor="Anthropic"):
    peticion = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions",
                             headers={"authorization": f"Bearer {SECRETO}", "x-stainless-retry-count": "1"})
    respuesta = httpx.Response(status, request=peticion, headers={"retry-after": "5", "x-should-retry": "false", "set-cookie": SECRETO},
                               json={"error": {"code": status, "message": MENSAJE_PROVEEDOR}})
    cuerpo = {"code": status, "message": f"{MENSAJE_PROVEEDOR} {SECRETO} {TEXTO_CLIENTE}",
              "metadata": {"provider_name": proveedor, "raw": f"{TEXTO_CLIENTE} {SECRETO}"}}
    return openai.APIStatusError(f"{MENSAJE_PROVEEDOR} {SECRETO}", response=respuesta, body=cuerpo)


def _envolver(externa, interna, encadenar="cause"):
    if encadenar == "cause":
        externa.__cause__ = interna
    else:
        externa.__context__ = interna
    return externa


@pytest.mark.parametrize(
    "envoltura",
    [lambda i: _envolver(ModelAPIError(f"{MENSAJE_PROVEEDOR} {SECRETO}"), i),
     lambda i: _envolver(LangChainException(TEXTO_CLIENTE), i, "context"),
     lambda i: _envolver(RuntimeError(SECRETO), _envolver(ModelAPIError("x"), i))],
    ids=["model_api_error_cause", "langchain_exception_context", "dos_niveles"],
)
def test_excepcion_de_langchain_que_envuelve_un_api_status_error(caplog, envoltura):
    error = envoltura(_api_status_error())
    assert not isinstance(error, openai.APIStatusError)  # la externa no es del cliente
    campos, texto = _fallar(InterpreteLLM(Cadena(error), "x"), caplog)  # mismo log, traza y 503 que en los demás casos
    assert campos == {"origen": ORIGEN_PROVEEDOR_FINAL, "tipo": "APIStatusError", "http_status": 402, "codigo_openrouter": 402,
                      "proveedor_final": "Anthropic", "reintentos": 1, "retry_after": 5, "x_should_retry": "false"}
    assert "set-cookie" not in texto and "raw" not in texto


def test_excepcion_de_langchain_que_envuelve_un_error_de_conexion(caplog):
    peticion = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions", headers={"x-stainless-retry-count": "0"})
    interna = _envolver(openai.APIConnectionError(request=peticion), _envolver(httpx.ConnectError(SECRETO), socket.gaierror(-2, SECRETO)))
    campos, _ = _fallar(InterpreteLLM(Cadena(_envolver(ModelConnectionError(SECRETO), interna)), "x"), caplog)
    assert campos == {"origen": ORIGEN_CONEXION, "tipo": "APIConnectionError", "causa": "ConnectError", "causa_raiz": "gaierror",
                      "reintentos": 0}


# ====================================================================== recorrido de la cadena de causas


def _encadenar(*errores, por="cause"):
    """errores[0] es la externa; la causa (o el contexto) de cada uno es el siguiente."""
    for externa, interna in zip(errores, errores[1:]):
        setattr(externa, f"__{por}__", interna)
    return errores[0]


@pytest.mark.parametrize("por", ["cause", "context"])
def test_la_cadena_va_de_la_externa_a_la_mas_interna(por):
    e = [ModelAPIError("a"), RuntimeError("b"), ValueError("c"), OSError("d")]
    assert _cadena_causas(_encadenar(*e, por=por)) == e[1:]


def test_cause_tiene_prioridad_sobre_context():
    externa, causa, contexto = RuntimeError("a"), ValueError("b"), OSError("c")
    externa.__cause__, externa.__context__ = causa, contexto
    assert _cadena_causas(externa) == [causa]


def test_ciclos_y_repeticiones_no_se_recorren_dos_veces():
    a, b, c = RuntimeError("a"), ValueError("b"), OSError("c")
    _encadenar(a, b, c)
    c.__cause__ = b  # ciclo interno
    assert _cadena_causas(a) == [b, c]
    c.__cause__ = a  # vuelta a la externa
    assert _cadena_causas(a) == [b, c]
    a.__cause__ = a  # autorreferencia
    assert _cadena_causas(a) == []


def test_ciclo_con_errores_del_cliente_no_falla_ni_duplica(caplog):
    peticion = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions", headers={"x-stainless-retry-count": "0"})
    externa, cliente, red = ModelConnectionError("x"), openai.APIConnectionError(request=peticion), httpx.ConnectError("y")
    _encadenar(externa, cliente, red)
    red.__context__ = externa  # ciclo de vuelta a la externa
    campos, _ = _fallar(InterpreteLLM(Cadena(externa), "x"), caplog)
    assert campos == {"origen": ORIGEN_CONEXION, "tipo": "APIConnectionError", "causa": "ConnectError", "reintentos": 0}


def test_el_cliente_mas_interno_y_las_causas_de_red_debajo_de_el(caplog):
    """Varias capas de envoltorios (incluidos errores del cliente) sobre el error del cliente que se usa, y
    toda la pila de red debajo: ninguna causa de red se pierde y la raíz es la más interna."""
    peticion = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions", headers={"x-stainless-retry-count": "2"})
    otra_peticion = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions", headers={"x-stainless-retry-count": "9"})
    externa = _encadenar(RuntimeError(SECRETO), ModelConnectionError("x"), ModelAPIError("y"),
                         openai.APIConnectionError(request=otra_peticion),  # error del cliente externo (no es el más interno)
                         LangChainException("z"),
                         openai.APITimeoutError(request=peticion),  # el más interno del cliente
                         httpx.ConnectTimeout(SECRETO), httpcore.ConnectTimeout(SECRETO), TimeoutError(SECRETO))
    campos, _ = _fallar(InterpreteLLM(Cadena(externa), "x"), caplog)
    assert campos == {"origen": ORIGEN_CONEXION, "tipo": "APITimeoutError", "causa": "ConnectTimeout", "causa_raiz": "TimeoutError",
                      "reintentos": 2}
