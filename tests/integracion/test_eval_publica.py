"""Hito 4: modo `publica` del evaluador (solo la Validación pública: los casos propios versionados).

Sin red ni modelo: la aplicación corre en proceso con un intérprete de prueba y datos sintéticos.
- Funciona con el único conjunto `validacion_publica`, en 3 repeticiones, con el veredicto por conjunto
  de E6 (`reporte.veredicto_e6`) y las métricas existentes (exactitud, K1-K5, latencia).
- Rechaza registros incompletos, con otros roles o con hashes alterados, antes de cualquier petición.
- `evaluacion/registro_publico.json` apunta exactamente a los casos propios aprobados.
- Se registra en MLflow con `evaluacion_mlflow` (run propio, etiqueta `modo=publica`), sin contenido en las trazas.
- E3, E6 y `comparacion` conservan sus roles.
"""

import json

import pytest
from fastapi.testclient import TestClient

from app.main import crear_app
from evaluacion.__main__ import RAIZ, ROLES_POR_MODO, ejecutar, leer_registro
from evaluacion.cliente import ClienteEvaluacion
from evaluacion.conjuntos import cargar_todos
from tests.fixtures.interprete_falso import InterpretePorFuncion
from tests.integracion.test_casos_propios import ANOTACIONES, CASOS, HASHES_APROBADOS
from tests.integracion.test_eval_flujo import MENSAJES, app_referencia, correr, datos_dir, interpretar, leer, preparar  # noqa: F401

REPETICIONES = 3


def _evaluar(tmp_path, app, registro, entorno, datos):
    with TestClient(app, raise_server_exceptions=False) as tc:
        cliente = ClienteEvaluacion(cliente=tc)
        codigo, lineas = correr("publica", registro, entorno, datos, tmp_path / "salida", cliente)
    return codigo, lineas, cliente.peticiones


# ====================================================================== ejecución


def test_publica_con_el_unico_conjunto_publico_y_tres_repeticiones(tmp_path, app_referencia, datos_dir):
    registro, entorno = preparar(tmp_path, app_referencia, ["validacion_publica"])
    codigo, lineas, peticiones = _evaluar(tmp_path, app_referencia, registro, entorno, datos_dir)
    privado, publico = leer(tmp_path / "salida")
    assert codigo == 0 and peticiones == REPETICIONES * len(MENSAJES)
    m = publico["metadatos"]
    assert m["modo"] == "publica" and m["repeticiones"] == REPETICIONES and m["indices_repeticion"] == [0, 1, 2]
    assert m["privados"] == [] and list(m["casos_por_conjunto"]) == ["sint_validacion_publica"]
    bloque = publico["conjuntos"]["sint_validacion_publica"]
    assert len(bloque["resumenes"]) == REPETICIONES
    assert all(r["exactitud"] == "100.00 %" and r["k_casos"] == dict.fromkeys(("k1", "k2", "k3", "k4", "k5"), 0)
               and r["latencia_p95_ms"] is not None for r in bloque["resumenes"])
    v = bloque["veredicto"]
    assert v["aprobado"] and v["media"] == v["minimo"] == "100.00 %" and len(v["repeticiones"]) == REPETICIONES
    assert "veredicto" not in publico and "ponderado" not in publico  # ni E3 ni la comparación
    assert any(l.startswith("sint_validacion_publica veredicto:") for l in lineas)
    assert len(privado["conjuntos"]["sint_validacion_publica"]["casos"]) == REPETICIONES


def test_publica_un_caso_alterado_no_aprueba_y_calcula_la_exactitud(tmp_path, app_referencia, datos_dir):
    registro, entorno = preparar(tmp_path, app_referencia, ["validacion_publica"], alterar=("validacion_publica", 1))
    codigo, _, _ = _evaluar(tmp_path, app_referencia, registro, entorno, datos_dir)
    _, publico = leer(tmp_path / "salida")
    resumenes = publico["conjuntos"]["sint_validacion_publica"]["resumenes"]
    assert codigo == 1 and not publico["conjuntos"]["sint_validacion_publica"]["veredicto"]["aprobado"]
    assert [(r["correctos"], r["casos"]) for r in resumenes] == [(len(MENSAJES) - 1, len(MENSAJES))] * REPETICIONES


# ====================================================================== rechazos antes de cualquier petición


@pytest.mark.parametrize("roles", [["desarrollo"], ["validacion_publica", "validacion_privada"], ["validacion_publica", "desarrollo"]],
                         ids=["sin_validacion_publica", "con_validacion_privada", "con_desarrollo"])
def test_publica_rechaza_registros_incompletos_o_con_otros_roles(tmp_path, app_referencia, datos_dir, roles):
    registro, entorno = preparar(tmp_path, app_referencia, roles)
    codigo, lineas, peticiones = _evaluar(tmp_path, app_referencia, registro, entorno, datos_dir)
    assert codigo == 2 and peticiones == 0 and lineas[-1] in ("REGISTRO_INCOMPLETO", "REGISTRO_INVALIDO")
    assert not (tmp_path / "salida").exists()


def test_publica_rechaza_dos_conjuntos_publicos(tmp_path, app_referencia, datos_dir):
    registro, entorno = preparar(tmp_path, app_referencia, ["validacion_publica"])
    entradas = json.loads(registro.read_text())
    registro.write_text(json.dumps(entradas + [dict(entradas[0], id="otro")]), encoding="utf-8")
    codigo, lineas, peticiones = _evaluar(tmp_path, app_referencia, registro, entorno, datos_dir)
    assert (codigo, lineas[-1], peticiones) == (2, "REGISTRO_INCOMPLETO", 0)


def test_publica_rechaza_un_hash_incorrecto(tmp_path, app_referencia, datos_dir):
    registro, entorno = preparar(tmp_path, app_referencia, ["validacion_publica"])
    casos = next(v for k, v in entorno.items() if k.endswith("_CASOS"))
    with open(casos, "a", encoding="utf-8") as f:
        f.write(" ")
    codigo, _, peticiones = _evaluar(tmp_path, app_referencia, registro, entorno, datos_dir)
    assert codigo == 2 and peticiones == 0


def test_publica_no_admite_los_argumentos_del_modo_comparacion(tmp_path):
    lineas = []
    codigo = ejecutar("publica", RAIZ / "evaluacion" / "registro_publico.json", "http://x", 5, tmp_path / "s", {}, raiz=RAIZ,
                      verificar_arbol=False, alternativa="A", repeticion=0, salida_texto=lineas.append)
    assert (codigo, lineas) == (2, ["ARGUMENTOS_INVALIDOS"])


# ====================================================================== registro versionado y modos existentes


def test_registro_publico_apunta_solo_a_los_casos_propios_aprobados():
    ((descriptor, rutas),) = leer_registro(RAIZ / "evaluacion" / "registro_publico.json", "publica", {}, RAIZ)
    assert (descriptor.id, descriptor.rol, descriptor.n_casos, descriptor.n_mensajes, descriptor.privado, descriptor.todos_criticos) == (
        "PROPIOS", "validacion_publica", 15, 17, False, True)
    assert dict(descriptor.sha256) == HASHES_APROBADOS and rutas == {"casos": CASOS, "anotaciones": ANOTACIONES}
    (conjunto,) = cargar_todos([(descriptor, rutas)])  # verifica hashes, formato y anotaciones
    assert [c.id for c in conjunto.casos] == [f"A{i:02d}" for i in range(1, 16)]
    comparativa = json.loads((RAIZ / "evaluacion" / "registro_comparativa.json").read_text(encoding="utf-8"))
    assert json.loads((RAIZ / "evaluacion" / "registro_publico.json").read_text(encoding="utf-8")) == [
        e for e in comparativa if e["id"] == "PROPIOS"]


def test_los_modos_existentes_conservan_sus_roles():
    assert ROLES_POR_MODO == {"e3": ("desarrollo", "ajuste"), "e6": ("validacion_publica", "validacion_privada"),
                              "comparacion": ("desarrollo", "validacion_publica"), "publica": ("validacion_publica",)}


def test_e6_sigue_exigiendo_la_validacion_privada(tmp_path, app_referencia, datos_dir):
    registro, entorno = preparar(tmp_path, app_referencia, ["validacion_publica"])
    with TestClient(app_referencia, raise_server_exceptions=False) as tc:
        cliente = ClienteEvaluacion(cliente=tc)
        codigo, lineas = correr("e6", registro, entorno, datos_dir, tmp_path / "salida", cliente)
    assert (codigo, lineas[-1], cliente.peticiones) == (2, "REGISTRO_INCOMPLETO", 0)


def test_la_linea_de_comandos_admite_el_modo_publica(tmp_path):
    from evaluacion import __main__ as cli

    salida = tmp_path / "salida"
    # Sin servidor: la fase 1 (registro, hashes y datos) termina antes de cualquier petición si faltan los datos.
    codigo = cli.main(["--modo", "publica", "--registro", str(RAIZ / "evaluacion" / "registro_publico.json"),
                       "--base-url", "http://127.0.0.1:9", "--salida-privada", str(salida)])
    assert codigo in (2, 3)  # nunca un error de argumentos de argparse (SystemExit)


# ====================================================================== MLflow


def test_publica_se_registra_en_mlflow_sin_contenido_en_las_trazas(tmp_path, monkeypatch, app_referencia, datos_dir):
    mlflow = pytest.importorskip("mlflow")
    from app.datos.carga import cargar_datos
    from evaluacion_mlflow.registro import registrar
    from tests.integracion.test_mlflow_local import observabilidad, trazas

    monkeypatch.chdir(tmp_path)
    almacen = f"sqlite:///{tmp_path / 'mlflow.db'}"
    original = __import__("os").environ.get("MLFLOW_TRACKING_URI")
    try:
        registro, entorno = preparar(tmp_path, app_referencia, ["validacion_publica"])  # esperados sin trazas
        # Misma interpretación de referencia, ahora con trazas reales (el trazador se cierra con su app).
        app = crear_app(datos=cargar_datos(datos_dir), interprete=InterpretePorFuncion(interpretar), observabilidad=observabilidad(almacen))
        codigo, _, peticiones = _evaluar(tmp_path, app, registro, entorno, datos_dir)
        assert codigo == 0
        (carpeta,) = list((tmp_path / "salida").iterdir())
        mlflow.set_tracking_uri(almacen)
        run_id, costes = registrar(carpeta / "resumen_publico.json", espera_s=10)
        run = mlflow.get_run(run_id)
        assert run.data.tags["modo"] == "publica" and run.info.run_name.startswith("publica-")
        assert "mlflow.parentRunId" not in run.data.tags  # separada de la comparativa A/B
        assert costes.trazas_esperadas == costes.trazas_encontradas == peticiones == REPETICIONES * len(MENSAJES)
        metricas = run.data.metrics
        assert all(metricas[f"sint_validacion_publica.r{i}.exactitud"] == 1.0 for i in range(REPETICIONES))
        assert "coste_total_usd" not in metricas  # el intérprete de prueba no informa coste: nunca se presenta como 0
        ejecucion = json.loads((carpeta / "resumen_publico.json").read_text())["metadatos"]["ejecucion_id"]
        for t in trazas(filtro=f"tags.`evaluacion.ejecucion` = '{ejecucion}'"):
            contenido = t.to_json()
            assert not any(mensaje in contenido for mensaje in MENSAJES) and "K04" not in contenido
    finally:
        env = __import__("os").environ
        if original is None:
            env.pop("MLFLOW_TRACKING_URI", None)
        else:
            env["MLFLOW_TRACKING_URI"] = original
