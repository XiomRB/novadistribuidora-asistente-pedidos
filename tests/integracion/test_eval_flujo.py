"""E2c-1: flujo completo del evaluador contra la aplicación en proceso (datos sintéticos).

- Con el intérprete de referencia (solo en las pruebas) los conjuntos dan 100 %; con la producción
  (503) dan 0 %, con exactamente una petición por caso y sin reintentos.
- Timeout, JSON inválido y respuestas fuera del contrato son incorrectos y siguen en el
  denominador; solo la respuesta fuera del contrato es K5.
- Fase 1: un byte alterado, un archivo o una variable faltantes, un registro incompleto, datos
  inválidos o una salida dentro del repositorio terminan con el código 2 y 0 peticiones; un árbol de
  Git no limpio, con el código 3.
"""

import copy
import hashlib
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import crear_app
from evaluacion.__main__ import ejecutar
from evaluacion.cliente import ClienteEvaluacion
from tests.fixtures.evaluacion_e2c import anotacion_json, escribir_conjunto
from tests.fixtures.historial_e1b2 import escribir as escribir_datos
from tests.fixtures.historial_e1b2 import ev
from tests.fixtures.interprete_falso import InterpretePorFuncion

RAIZ = Path(__file__).resolve().parents[2]
CID = "c" * 32  # comparacion_id de las pruebas del modo comparacion

# Mensaje sintético -> (eventos de referencia, claves de cada producto esperado, en orden)
MENSAJES = {
    "2 fardos de frijol negro": ([ev(1, 0, "agregar", "2 fardos de frijol negro", producto="frijol negro", cantidad="2", unidad="venta", unidad_texto="fardos")],
                                 [[["frijol", "negro"]]]),
    "zqxpido zqxtortas": ([ev(1, 0, "agregar", "zqxtortas", producto="zqxtortas")], [[["zqxtortas"]]]),
    "3 fardos de frijol rojo y zqxpastel": ([ev(1, 0, "agregar", "3 fardos de frijol rojo", producto="frijol rojo", cantidad="3", unidad="venta", unidad_texto="fardos"),
                                             ev(2, 0, "agregar", "zqxpastel", producto="zqxpastel")], [[["frijol", "rojo"]], [["zqxpastel"]]]),
}


def interpretar(entrada):
    return {"eventos": MENSAJES[entrada.mensajes[0]][0], "consultas": [], "instrucciones_rechazadas": []}


@pytest.fixture(scope="module")
def datos_dir(tmp_path_factory):
    return escribir_datos(tmp_path_factory.mktemp("datos_eval"))


@pytest.fixture(scope="module")
def app_referencia(datos_dir):
    from app.datos.carga import cargar_datos

    return crear_app(datos=cargar_datos(datos_dir), interprete=InterpretePorFuncion(interpretar))


def esperados_de_referencia(app):
    """Respuestas que produce el motor con la interpretación de referencia (sin `cliente_id` ni `mensaje_cliente`)."""
    with TestClient(app) as tc:
        resultado = {}
        for mensaje in MENSAJES:
            r = tc.post("/v1/pedidos/interpretar", json={"cliente_id": "K04", "fecha_hora": "2026-12-01T10:00", "mensajes": [mensaje]})
            cuerpo = json.loads(r.text, parse_float=Decimal, parse_int=Decimal)
            resultado[mensaje] = {k: v for k, v in cuerpo.items() if k not in ("cliente_id", "mensaje_cliente")}
    return resultado


def preparar(tmp_path, app, roles, privado_rol="validacion_privada", alterar=None, copias=1):
    """Escribe un conjunto por rol y el registro; devuelve (registro, entorno, número de casos por rol).
    `copias`: repite los mensajes sintéticos (3 casos por copia) para tener conjuntos más grandes."""
    esperados = esperados_de_referencia(app)
    entradas, entorno = [], {}
    for rol in roles:
        casos, anot = [], {}
        for copia, (i, (mensaje, (_, claves))) in ((c, par) for c in range(copias) for par in enumerate(MENSAJES.items())):
            cid = f"{rol[:3].upper()}{i}" + (f"c{copia}" if copia else "")
            esp = copy.deepcopy(esperados[mensaje])
            if alterar and alterar[0] == rol and alterar[1] == i and not copia:
                esp["estado"] = "confirmado" if esp["estado"] != "confirmado" else "requiere_revision"
            casos.append({"id": cid, "tipo": "sintetico", "entrada": {"cliente_id": "K04", "fecha_hora": "2026-12-01T10:00", "mensajes": [mensaje]}, "esperado": esp})
            anot[cid] = anotacion_json(claves)
        d, rutas = escribir_conjunto(tmp_path / rol, casos, anot, rol=rol, id=f"sint_{rol}", privado=(rol == privado_rol))
        archivos = {}
        for nombre, ruta in rutas.items():
            variable = f"EVAL_SINT_{rol.upper()}_{nombre.upper()}"
            entorno[variable] = str(ruta)
            archivos[nombre] = {"sha256": d.sha256[nombre], "variable": variable}
        entradas.append({"id": d.id, "rol": rol, "n_casos": d.n_casos, "n_mensajes": d.n_mensajes, "privado": d.privado, "archivos": archivos})
    registro = tmp_path / "registro.json"
    registro.write_text(json.dumps(entradas), encoding="utf-8")
    return registro, entorno


def correr(modo, registro, entorno, datos_dir, salida, cliente, verificar_arbol=False, raiz=RAIZ):
    lineas = []
    codigo = ejecutar(modo, registro, "http://testserver", 5, salida, {**entorno, "DATA_DIR": str(datos_dir)}, cliente=cliente,
                      raiz=raiz, verificar_arbol=verificar_arbol, salida_texto=lineas.append)
    return codigo, lineas


def leer(salida):
    (carpeta,) = list(Path(salida).iterdir())
    return json.loads((carpeta / "reporte_privado.json").read_text()), json.loads((carpeta / "resumen_publico.json").read_text())


# ====================================================================== resultados


def test_e3_con_intérprete_de_referencia_da_100(tmp_path, app_referencia, datos_dir):
    registro, entorno = preparar(tmp_path, app_referencia, ["desarrollo", "ajuste"])
    with TestClient(app_referencia, raise_server_exceptions=False) as tc:
        cliente = ClienteEvaluacion(cliente=tc)
        codigo, lineas = correr("e3", registro, entorno, datos_dir, tmp_path / "salida", cliente)
    privado, publico = leer(tmp_path / "salida")
    assert codigo == 0 and cliente.peticiones == 2 * len(MENSAJES)
    assert publico["veredicto"] == {**publico["veredicto"], "exactitud": "100.00 %", "aprobado": True}
    assert all(r["k_casos"] == {k: 0 for k in ("k1", "k2", "k3", "k4", "k5")} for c in privado["conjuntos"].values() for r in c["resumenes"])


def test_e3_un_caso_alterado_baja_la_exactitud(tmp_path, app_referencia, datos_dir):
    registro, entorno = preparar(tmp_path, app_referencia, ["desarrollo", "ajuste"], alterar=("ajuste", 1))
    with TestClient(app_referencia, raise_server_exceptions=False) as tc:
        codigo, _ = correr("e3", registro, entorno, datos_dir, tmp_path / "salida", ClienteEvaluacion(cliente=tc))
    _, publico = leer(tmp_path / "salida")
    assert codigo == 1 and publico["veredicto"]["correctos"] == 2 * len(MENSAJES) - 1


def test_e6_tres_repeticiones_y_validacion_privada_sin_detalle_publico(tmp_path, app_referencia, datos_dir):
    registro, entorno = preparar(tmp_path, app_referencia, ["validacion_publica", "validacion_privada"])
    with TestClient(app_referencia, raise_server_exceptions=False) as tc:
        cliente = ClienteEvaluacion(cliente=tc)
        codigo, lineas = correr("e6", registro, entorno, datos_dir, tmp_path / "salida", cliente)
    privado, publico = leer(tmp_path / "salida")
    assert codigo == 0 and cliente.peticiones == 3 * 2 * len(MENSAJES)
    assert set(publico["conjuntos"]["sint_validacion_privada"]) == {"sha256", "aprobado"}
    assert len(privado["conjuntos"]["sint_validacion_privada"]["resumenes"]) == 3
    assert publico["conjuntos"]["sint_validacion_publica"]["veredicto"]["minimo"] == "100.00 %"
    assert "sint_validacion_privada: APROBADO" in lineas


def test_produccion_503_da_0_con_una_peticion_por_caso(tmp_path, app_referencia, datos_dir):
    from app.datos.carga import cargar_datos

    registro, entorno = preparar(tmp_path, app_referencia, ["desarrollo", "ajuste"])
    with TestClient(crear_app(datos=cargar_datos(datos_dir)), raise_server_exceptions=False) as tc:
        cliente = ClienteEvaluacion(cliente=tc)
        codigo, _ = correr("e3", registro, entorno, datos_dir, tmp_path / "salida", cliente)
    privado, publico = leer(tmp_path / "salida")
    assert codigo == 1 and cliente.peticiones == 2 * len(MENSAJES) and publico["veredicto"]["exactitud"] == "0.00 %"
    assert privado["conjuntos"]["sint_desarrollo"]["resumenes"][0]["invalidos"] == {"HTTP_503": len(MENSAJES)}


@pytest.mark.parametrize(
    ("respuesta", "codigo_caso", "k5"),
    [
        (lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("t", request=request)), "TIMEOUT", 0),
        (lambda request: httpx.Response(200, content=b"no es json"), "JSON_INVALIDO", 0),
        (lambda request: httpx.Response(200, json={"estado": "confirmado"}), "CONTRATO", 1),
        (lambda request: httpx.Response(500, json={"detail": "x"}), "HTTP_500", 0),
    ],
    ids=["timeout", "json_invalido", "contrato", "http_500"],
)
def test_invalidos_cuentan_como_incorrectos_y_sin_reintentos(tmp_path, app_referencia, datos_dir, respuesta, codigo_caso, k5):
    registro, entorno = preparar(tmp_path, app_referencia, ["desarrollo", "ajuste"])
    llamadas = []

    def manejador(request):
        llamadas.append(1)
        return respuesta(request)

    cliente = ClienteEvaluacion(cliente=httpx.Client(transport=httpx.MockTransport(manejador), base_url="http://x"))
    codigo, _ = correr("e3", registro, entorno, datos_dir, tmp_path / "salida", cliente)
    privado, publico = leer(tmp_path / "salida")
    casos = privado["conjuntos"]["sint_desarrollo"]["casos"][0]
    assert codigo == 1 and len(llamadas) == 2 * len(MENSAJES) and publico["veredicto"]["casos"] == 2 * len(MENSAJES)
    assert all(c["codigo"] == codigo_caso and c["k5"] == k5 and not c["correcto"] for c in casos)


# ====================================================================== fase 1: código 2 y 0 peticiones


def _cliente_contador():
    llamadas = []
    cliente = ClienteEvaluacion(cliente=httpx.Client(transport=httpx.MockTransport(lambda r: llamadas.append(1) or httpx.Response(500)), base_url="http://x"))
    return cliente, llamadas


@pytest.mark.parametrize("rol", ["desarrollo", "ajuste"])
@pytest.mark.parametrize("archivo", ["casos", "anotaciones"])
def test_un_byte_alterado_en_cualquier_conjunto_detiene_antes_de_pedir(tmp_path, app_referencia, datos_dir, rol, archivo):
    registro, entorno = preparar(tmp_path, app_referencia, ["desarrollo", "ajuste"])
    ruta = Path(entorno[f"EVAL_SINT_{rol.upper()}_{archivo.upper()}"])
    contenido = bytearray(ruta.read_bytes())
    contenido[-1] ^= 1
    ruta.write_bytes(bytes(contenido))
    cliente, llamadas = _cliente_contador()
    codigo, lineas = correr("e3", registro, entorno, datos_dir, tmp_path / "salida", cliente)
    assert (codigo, lineas, llamadas) == (2, ["HASH_DISTINTO"], []) and not (tmp_path / "salida").exists()


@pytest.mark.parametrize(
    ("romper", "codigo_esperado"),
    [
        (lambda registro, entorno, tmp: entorno.pop("EVAL_SINT_AJUSTE_CASOS"), "ARCHIVO_FALTANTE"),
        (lambda registro, entorno, tmp: registro.write_text(json.dumps([e for e in json.loads(registro.read_text()) if e["rol"] != "ajuste"])), "REGISTRO_INCOMPLETO"),
        (lambda registro, entorno, tmp: registro.write_text("no es json"), "REGISTRO_INVALIDO"),
        (lambda registro, entorno, tmp: entorno.update(DATA_DIR_ROTO=True), "DATOS_INVALIDOS"),
    ],
    ids=["variable_faltante", "registro_incompleto", "registro_invalido", "datos_invalidos"],
)
def test_otros_fallos_de_fase_1(tmp_path, app_referencia, datos_dir, romper, codigo_esperado):
    registro, entorno = preparar(tmp_path, app_referencia, ["desarrollo", "ajuste"])
    romper(registro, entorno, tmp_path)
    directorio = tmp_path / "no_existe" if entorno.pop("DATA_DIR_ROTO", False) else datos_dir
    cliente, llamadas = _cliente_contador()
    codigo, lineas = correr("e3", registro, entorno, directorio, tmp_path / "salida", cliente)
    assert (codigo, lineas, llamadas) == (2, [codigo_esperado], [])


def test_salida_dentro_del_repositorio_se_rechaza_antes_de_pedir(tmp_path, app_referencia, datos_dir):
    registro, entorno = preparar(tmp_path, app_referencia, ["desarrollo", "ajuste"])
    cliente, llamadas = _cliente_contador()
    codigo, lineas = correr("e3", registro, entorno, datos_dir, RAIZ / "evaluacion" / "salida_no_permitida", cliente)
    assert (codigo, lineas, llamadas) == (2, ["SALIDA_EN_REPOSITORIO"], []) and not (RAIZ / "evaluacion" / "salida_no_permitida").exists()


def test_arbol_no_limpio_da_codigo_3_sin_pedir(tmp_path, app_referencia, datos_dir):
    registro, entorno = preparar(tmp_path, app_referencia, ["desarrollo", "ajuste"])
    cliente, llamadas = _cliente_contador()
    codigo, lineas = correr("e3", registro, entorno, datos_dir, tmp_path / "salida", cliente, verificar_arbol=True, raiz=tmp_path)  # no es un repositorio
    assert (codigo, lineas, llamadas) == (3, ["ARBOL_NO_LIMPIO"], [])


# ====================================================================== EX-8: excepción de clave genérica, antes de pedir
# Datos propios y autocontenidos: mensajes inventados, su interpretación y sus respuestas esperadas
# escritas a mano. No reutiliza MENSAJES ni las respuestas de referencia de las otras pruebas.


def _no_existe(texto):
    return {"estado": "requiere_revision", "lineas": [], "total": Decimal("0.00"), "fecha_entrega": None, "sustituciones": [],
            "pendientes": [{"motivo": "producto_no_existe", "texto": texto, "opciones": []}], "motivos_revision": ["producto_no_existe"]}


# conjunto -> [(caso, mensaje, producto interpretado, claves, clave genérica)]
EX8 = {
    "PUB8": [("V01", "zqxpido zqxmerengue", "zqxmerengue", [["zqxmerengue"]], None),
             ("V02", "zqxpido zqxturron", "zqxturron", [["zqxturron"]], None)],
    "D39": [("U01", "zqxpido zqxalfajor", "zqxalfajor", [["zqxalfajor"]], None),
            ("U02", "zqxpido zqxbizcocho", "zqxbizcocho", [["zqxbizcocho"]], None),
            ("U03", "zqxpido seis sobres", "seis sobres", [["zqxsobre", "lacteo"]], ["seis", "sobres"])],
}
INTERPRETACION_EX8 = {m: p for casos in EX8.values() for _, m, p, _, _ in casos}


@pytest.fixture(scope="module")
def app_ex8(datos_dir):
    from app.datos.carga import cargar_datos

    def interpretar_ex8(entrada):
        producto = INTERPRETACION_EX8[entrada.mensajes[0]]
        return {"eventos": [ev(1, 0, "agregar", producto, producto=producto)], "consultas": [], "instrucciones_rechazadas": []}

    return crear_app(datos=cargar_datos(datos_dir), interprete=InterpretePorFuncion(interpretar_ex8))


def preparar_d39(tmp_path):
    entradas, entorno, autorizados = [], {}, {}
    for id_, rol, privado in (("PUB8", "validacion_publica", False), ("D39", "validacion_privada", True)):
        casos, anot = [], {}
        for cid, mensaje, producto, claves, generica in EX8[id_]:
            esperado = _no_existe(producto)
            casos.append({"id": cid, "tipo": "sintetico", "entrada": {"cliente_id": "K04", "fecha_hora": "2026-12-01T10:00", "mensajes": [mensaje]},
                          "esperado": esperado})
            anot[cid] = anotacion_json([claves])
            if generica is not None:
                assert esperado["lineas"] == [] and esperado["pendientes"][0]["opciones"] == []  # pendiente sin opciones
                anot[cid]["productos"][0]["clave_generica"] = generica
        esperadas = {"version": "sintetica", "casos": {c["id"]: {"esperado": c["esperado"]} for c in casos}}
        d, rutas = escribir_conjunto(tmp_path / id_, casos, anot, esperadas=esperadas, rol=rol, id=id_, privado=privado)
        for nombre, ruta in rutas.items():
            entorno[f"EVAL_EX8_{id_}_{nombre.upper()}"] = str(ruta)
        entrada = {"id": id_, "rol": rol, "n_casos": d.n_casos, "n_mensajes": d.n_mensajes, "privado": privado,
                   "archivos": {k: {"sha256": v, "variable": f"EVAL_EX8_{id_}_{k.upper()}"} for k, v in d.sha256.items()}}
        if id_ == "D39":
            entrada["excepciones_clave_generica"] = ["U03"]
            autorizados["D39"] = dict(d.sha256)
        entradas.append(entrada)
    registro = tmp_path / "registro.json"
    registro.write_text(json.dumps(entradas), encoding="utf-8")
    return registro, entorno, autorizados


def correr_ex(registro, entorno, datos_dir, salida, cliente, autorizados):
    lineas = []
    codigo = ejecutar("e6", registro, "http://testserver", 5, salida, {**entorno, "DATA_DIR": str(datos_dir)}, cliente=cliente,
                      raiz=RAIZ, verificar_arbol=False, salida_texto=lineas.append, _hashes_autorizados=autorizados)
    return codigo, lineas


def test_ex8_con_hashes_vinculados_se_evalua(tmp_path, app_ex8, datos_dir):
    registro, entorno, autorizados = preparar_d39(tmp_path)
    with TestClient(app_ex8, raise_server_exceptions=False) as tc:
        cliente = ClienteEvaluacion(cliente=tc)
        codigo, lineas = correr_ex(registro, entorno, datos_dir, tmp_path / "salida", cliente, autorizados)
    privado, _ = leer(tmp_path / "salida")
    assert codigo == 0 and cliente.peticiones == 3 * (len(EX8["PUB8"]) + len(EX8["D39"])) and "D39: APROBADO" in lineas
    assert all(c["k3"] == 0 and c["correcto"] for repeticion in privado["conjuntos"]["D39"]["casos"] for c in repeticion)


def _editar_registro(cambio):
    def aplicar(registro, entorno, autorizados):
        entradas = json.loads(registro.read_text())
        cambio(entradas)
        registro.write_text(json.dumps(entradas), encoding="utf-8")
    return aplicar


def _reescribir_anotaciones(cambio):
    """Cambia las anotaciones de D39 y actualiza sus hashes en el registro y en los autorizados."""
    def aplicar(registro, entorno, autorizados):
        ruta = Path(entorno["EVAL_EX8_D39_ANOTACIONES"])
        documento = json.loads(ruta.read_text())
        cambio(documento["casos"])
        ruta.write_text(json.dumps(documento), encoding="utf-8")
        nuevo = hashlib.sha256(ruta.read_bytes()).hexdigest()
        _editar_registro(lambda es: es[1]["archivos"]["anotaciones"].update(sha256=nuevo))(registro, entorno, autorizados)
        autorizados["D39"]["anotaciones"] = nuevo
    return aplicar


@pytest.mark.parametrize(
    ("romper", "codigo_esperado"),
    [
        (lambda registro, entorno, autorizados: autorizados.clear(), "REGISTRO_INVALIDO"),  # producción: sin hashes autorizados
        (lambda registro, entorno, autorizados: autorizados["D39"].update(casos="0" * 64), "REGISTRO_INVALIDO"),
        (_editar_registro(lambda es: es[0].update(id="D39")), "REGISTRO_INVALIDO"),
        (_editar_registro(lambda es: es[0].update(id="")), "REGISTRO_INVALIDO"),
        (_editar_registro(lambda es: es[0].update(id=7)), "REGISTRO_INVALIDO"),
        (_editar_registro(lambda es: es[1].update(hashes_autorizados={})), "REGISTRO_INVALIDO"),
        (_editar_registro(lambda es: es[1].update(excepciones_clave_generica=["U02"])), "REGISTRO_INVALIDO"),
        (_editar_registro(lambda es: es[0].update(excepciones_clave_generica=["U03"])), "REGISTRO_INVALIDO"),
        (lambda registro, entorno, autorizados: _alterar_byte(Path(entorno["EVAL_EX8_D39_ANOTACIONES"])), "HASH_DISTINTO"),
        (lambda registro, entorno, autorizados: _alterar_byte(Path(entorno["EVAL_EX8_D39_ESPERADAS"])), "HASH_DISTINTO"),
        (_reescribir_anotaciones(lambda casos: casos["U03"]["productos"][0].pop("clave_generica")), "EXCEPCION_SIN_USO"),
        (_reescribir_anotaciones(lambda casos: casos["U01"]["productos"][0].update(clave_generica=["tres", "kilos"])), "CLAVE_GENERICA_NO_AUTORIZADA"),
        (_reescribir_anotaciones(lambda casos: casos["U03"]["productos"][0].update(clave_generica=["kilos"])), "CLAVE_GENERICA_NO_AUTORIZADA"),
        (_reescribir_anotaciones(lambda casos: casos["U03"]["productos"].append({"claves": [["zqxextra"]]})), "ANOTACION_INCOMPLETA"),
    ],
    ids=["sin_hashes", "hash_distinto_del_autorizado", "id_duplicado", "id_vacio", "id_no_texto", "campo_no_documentado",
         "par_no_autorizado", "excepcion_en_conjunto_publico", "byte_en_anotaciones", "byte_en_esperadas", "excepcion_sin_uso",
         "clave_generica_en_otro_caso", "clave_generica_de_una_palabra", "productos_de_mas"],
)
def test_ex8_fallos_de_la_excepcion_detienen_antes_de_pedir(tmp_path, app_ex8, datos_dir, romper, codigo_esperado):
    registro, entorno, autorizados = preparar_d39(tmp_path)
    romper(registro, entorno, autorizados)
    cliente, llamadas = _cliente_contador()
    codigo, lineas = correr_ex(registro, entorno, datos_dir, tmp_path / "salida", cliente, autorizados)
    assert (codigo, lineas, llamadas) == (2, [codigo_esperado], []) and not (tmp_path / "salida").exists()


def _alterar_byte(ruta):
    contenido = bytearray(ruta.read_bytes())
    contenido[len(contenido) // 2] ^= 1
    ruta.write_bytes(bytes(contenido))


def test_ex8_cli_sin_autorizacion_da_codigo_2_sin_crear_el_cliente(tmp_path, datos_dir, monkeypatch, capsys):
    """`main()` real: la única fuente es la de producción (vacía hasta E2c-2); nada se inyecta."""
    import evaluacion.__main__ as cli

    registro, entorno, _ = preparar_d39(tmp_path)
    for variable, valor in {**entorno, "DATA_DIR": str(datos_dir)}.items():
        monkeypatch.setenv(variable, valor)
    clientes = []
    monkeypatch.setattr(cli, "ClienteEvaluacion", lambda *a, **k: clientes.append(1))  # ninguna petición posible
    monkeypatch.setattr(cli, "_arbol_limpio", lambda raiz: True)
    codigo = cli.main(["--modo", "e6", "--registro", str(registro), "--base-url", "http://127.0.0.1:9", "--salida-privada", str(tmp_path / "salida")])
    assert (codigo, capsys.readouterr().out.split(), clientes) == (2, ["REGISTRO_INVALIDO"], []) and not (tmp_path / "salida").exists()


# ====================================================================== hito 4: modo comparacion


def test_comparacion_una_repeticion_con_alternativa_y_correlacion(tmp_path, app_referencia, datos_dir):
    registro, entorno = preparar(tmp_path, app_referencia, ["desarrollo", "validacion_publica"], privado_rol=None)
    encabezados = []
    with TestClient(app_referencia, raise_server_exceptions=False) as tc:
        def manejador(request):
            encabezados.append(request.headers.get("x-evaluacion-repeticion"))
            r = tc.post(request.url.path, content=request.content, headers={"content-type": "application/json"})
            return httpx.Response(r.status_code, content=r.content)

        cliente = ClienteEvaluacion(cliente=httpx.Client(transport=httpx.MockTransport(manejador), base_url="http://x"))
        lineas = []
        codigo = ejecutar("comparacion", registro, "http://x", 5, tmp_path / "salida", {**entorno, "DATA_DIR": str(datos_dir)}, cliente=cliente,
                          raiz=RAIZ, verificar_arbol=False, salida_texto=lineas.append, alternativa="B", repeticion=2, comparacion_id=CID)
    privado, publico = leer(tmp_path / "salida")
    assert codigo == 0 and encabezados == ["2"] * (2 * len(MENSAJES))
    assert publico["metadatos"]["completa"] is True and publico["metadatos"]["comparacion_id"] == CID and "interrupcion" not in publico["metadatos"]
    assert publico["metadatos"]["alternativa"] == "B" and publico["metadatos"]["indices_repeticion"] == [2] and publico["metadatos"]["repeticiones"] == 1
    assert publico["ponderado"] == {"exactitud": "100.00 %", "correctos": 2 * len(MENSAJES), "casos": 2 * len(MENSAJES)}
    assert publico["metadatos"]["inicio"] <= publico["metadatos"]["fin"] and "veredicto" not in publico
    assert all(len(b["casos"]) == 1 for b in privado["conjuntos"].values())
    assert any(linea.startswith("comparacion B2 ponderado") for linea in lineas)
    assert (tmp_path / "salida").iterdir().__next__().name.split("_")[2] == "B2"


@pytest.mark.parametrize(("modo", "alternativa", "repeticion", "cid"), [
    ("comparacion", None, 0, "c" * 32), ("comparacion", "A", None, "c" * 32), ("comparacion", "A B", 0, "c" * 32), ("comparacion", "A", -1, "c" * 32),
    ("comparacion", "A", True, "c" * 32), ("comparacion", "A" * 17, 0, "c" * 32), ("e3", "A", 0, None), ("e3", None, 1, None),
    ("comparacion", "A", 0, None), ("comparacion", "A", 0, "C" * 32), ("comparacion", "A", 0, "c" * 31), ("e3", None, None, "c" * 32),
])
def test_comparacion_argumentos_invalidos_sin_peticiones(tmp_path, app_referencia, datos_dir, modo, alternativa, repeticion, cid):
    registro, entorno = preparar(tmp_path, app_referencia, ["desarrollo", "validacion_publica", "ajuste"], privado_rol=None)
    cliente, llamadas = _cliente_contador()
    lineas = []
    codigo = ejecutar(modo, registro, "http://x", 5, tmp_path / "salida", {**entorno, "DATA_DIR": str(datos_dir)}, cliente=cliente, raiz=RAIZ,
                      verificar_arbol=False, salida_texto=lineas.append, alternativa=alternativa, repeticion=repeticion, comparacion_id=cid)
    assert (codigo, lineas, llamadas) == (2, ["ARGUMENTOS_INVALIDOS"], []) and not (tmp_path / "salida").exists()


# ====================================================================== corrección de los controles (modo comparacion)


def _cliente_guion(tc, guion):
    """Cliente cuyo n-ésimo envío responde `guion(n)` (un httpx.Response) o, si devuelve None, el de la API de referencia."""
    enviados = []

    def manejador(request):
        enviados.append(request.headers.get("x-evaluacion-caso"))
        r = guion(len(enviados))
        if r is not None:
            return r
        ref = tc.post(request.url.path, content=request.content, headers={"content-type": "application/json"})
        return httpx.Response(ref.status_code, content=ref.content)

    return ClienteEvaluacion(cliente=httpx.Client(transport=httpx.MockTransport(manejador), base_url="http://x")), enviados


def correr_comparacion(tmp_path, app, datos_dir, guion, copias=7, control=None):
    """copias=7: 21 casos por conjunto, 42 solicitudes; el 5 % son 2,1: la 3.ª inválida detiene."""
    registro, entorno = preparar(tmp_path, app, ["desarrollo", "validacion_publica"], privado_rol=None, copias=copias)
    lineas = []
    with TestClient(app, raise_server_exceptions=False) as tc:
        cliente, enviados = _cliente_guion(tc, guion)
        codigo = ejecutar("comparacion", registro, "http://x", 5, tmp_path / "salida", {**entorno, "DATA_DIR": str(datos_dir)}, cliente=cliente,
                          raiz=RAIZ, verificar_arbol=False, salida_texto=lineas.append, alternativa="A", repeticion=0, comparacion_id=CID, control=control)
    privado, publico = leer(tmp_path / "salida")
    return codigo, enviados, privado, publico, lineas


def test_un_503_cuenta_como_invalida(tmp_path, app_referencia, datos_dir):
    codigo, enviados, privado, publico, _ = correr_comparacion(tmp_path, app_referencia, datos_dir, lambda n: httpx.Response(503) if n == 4 else None)
    assert codigo == 0 and len(enviados) == 42 and publico["metadatos"]["completa"] is True  # 1 de 42 no supera el 5 %
    assert privado["conjuntos"]["sint_desarrollo"]["resumenes"][0]["invalidos"] == {"HTTP_503": 1}
    assert publico["ponderado"]["correctos"] == 41


@pytest.mark.parametrize("respuesta", [
    lambda: httpx.Response(503), lambda: httpx.Response(500), lambda: httpx.Response(429),
    lambda: httpx.Response(200, content=b"no es json"), lambda: httpx.Response(200, json={"estado": "confirmado"}),
], ids=["http_503", "http_500", "http_429", "json_invalido", "contrato"])
def test_el_umbral_del_5_por_ciento_detiene_la_ejecucion(tmp_path, app_referencia, datos_dir, respuesta):
    # Inválidas en las solicitudes 2, 5 y 9: con 2 sigue (2/42 <= 5 %); la 3.ª (3/42 > 5 %) detiene en el acto.
    codigo, enviados, privado, publico, lineas = correr_comparacion(tmp_path, app_referencia, datos_dir,
                                                                    lambda n: respuesta() if n in (2, 5, 9) else None)
    m = publico["metadatos"]
    assert codigo == 4 and len(enviados) == 9 and m["completa"] is False and m["solicitudes_enviadas"] == 9
    assert m["interrupcion"]["motivo"] == "UMBRAL_INVALIDAS" and m["interrupcion"]["invalidas"] == 3
    assert m["interrupcion"]["solicitudes_planificadas"] == 42 and m["interrupcion"]["umbral_invalidas_pct"] == 5
    # Nunca se presenta como una repetición completa: sin ponderado ni resúmenes completos.
    assert "ponderado" not in publico and all("resumenes" not in b and "resumenes_parciales" in b for b in publico["conjuntos"].values())
    assert all("casos" not in b for b in privado["conjuntos"].values())
    assert [len(x) for x in privado["conjuntos"]["sint_desarrollo"]["casos_parciales"]] == [9]
    assert privado["conjuntos"]["sint_validacion_publica"]["casos_parciales"] == []  # el segundo conjunto ni empieza
    assert any("INTERRUMPIDA" in linea for linea in lineas)
    assert (tmp_path / "salida").iterdir().__next__().name.split("_")[2:4] == ["A0", "INTERRUMPIDA"]


def test_timeout_y_conexion_cuentan_como_invalidas(tmp_path, app_referencia, datos_dir):
    def guion(n):
        if n in (1, 2):
            raise httpx.ReadTimeout("t")
        if n == 3:
            raise httpx.ConnectError("c")
        return None

    codigo, enviados, _, publico, _ = correr_comparacion(tmp_path, app_referencia, datos_dir, guion)
    assert codigo == 4 and len(enviados) == 3 and publico["metadatos"]["interrupcion"]["invalidas_por_codigo"] == {"CONEXION": 1, "TIMEOUT": 2}


def test_el_control_se_consulta_antes_de_cada_solicitud(tmp_path, app_referencia, datos_dir):
    consultas = []

    def control(ejecucion_id, enviadas):
        consultas.append((ejecucion_id, enviadas))
        return "PRESUPUESTO_ALCANZADO" if len(consultas) == 6 else None

    codigo, enviados, _, publico, _ = correr_comparacion(tmp_path, app_referencia, datos_dir, lambda n: None, control=control)
    m = publico["metadatos"]
    assert codigo == 4 and len(enviados) == 5 and len(consultas) == 6  # la 6.ª solicitud no se envía
    assert {e for e, _ in consultas} == {m["ejecucion_id"]} and m["interrupcion"]["motivo"] == "PRESUPUESTO_ALCANZADO" and m["completa"] is False
    # Cada consulta lleva las claves de las solicitudes ya enviadas, como las etiquetas de sus trazas.
    assert [len(e) for _, e in consultas] == [0, 1, 2, 3, 4, 5]
    assert consultas[-1][1] == tuple(("sint_desarrollo", "0", caso) for caso in enviados)


def test_un_control_que_falla_detiene_sin_enviar(tmp_path, app_referencia, datos_dir):
    def control(*_):
        raise RuntimeError("sin MLflow")

    codigo, enviados, _, publico, _ = correr_comparacion(tmp_path, app_referencia, datos_dir, lambda n: None, control=control)
    assert codigo == 4 and enviados == [] and publico["metadatos"]["interrupcion"]["motivo"] == "CONTROL_NO_VERIFICABLE"


def test_la_ejecucion_interrumpida_no_entra_en_la_comparacion_ni_se_mezcla(tmp_path, app_referencia, datos_dir):
    from evaluacion.comparativa import ErrorComparacion, comparar

    codigo, _, privado, _, _ = correr_comparacion(tmp_path, app_referencia, datos_dir, lambda n: httpx.Response(503))
    assert codigo == 4
    with pytest.raises(ErrorComparacion) as error:
        comparar([privado], "A")
    assert error.value.codigo == "EJECUCION_INCOMPLETA"
