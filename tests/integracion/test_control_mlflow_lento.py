"""Control del presupuesto con un servidor MLflow real y lecturas lentas (corrección del timeout, hito 4).

Un `mlflow server` local (sqlite, carpeta temporal; sin red externa) recibe 99 trazas reales de la API
(intérprete falso, coste informado de 0.001 por solicitud). El control lee a través de un proxy HTTP
que retrasa solo la búsqueda de trazas:
- entre 2 y 10 s, la lectura se completa (timeout de 10 s) y las 99 trazas quedan confirmadas;
- por encima de 10 s, la lectura falla y, agotado el plazo, el control se detiene con
  CONTROL_NO_VERIFICABLE: una lectura lenta nunca cuenta como traza ausente ni como coste 0.
"""

import http.client
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from fastapi.testclient import TestClient

from app.interprete.llm import InterpreteLLM
from app.main import crear_app
from evaluacion_mlflow.orquestador import TIMEOUT_LECTURA_MLFLOW_S, Presupuesto, leer_costes_mlflow
from tests.fixtures.historial_e1b2 import cargar_contexto
from tests.fixtures.modelo_falso import Cadena
from tests.integracion.test_mlflow_local import con_uso, observabilidad, pedir

mlflow = pytest.importorskip("mlflow")
EJECUCION = "lenta99"
CLAVES = tuple(("PUB", "0", f"C{i:02d}") for i in range(99))


def _puerto_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Proxy:
    """Proxy HTTP hacia MLflow que retrasa `retraso` segundos solo la búsqueda de trazas."""

    def __init__(self, destino_puerto: int):
        proxy = self
        self.retraso = 0.0

        class Manejador(BaseHTTPRequestHandler):
            def _reenviar(self):
                cuerpo = self.rfile.read(int(self.headers.get("content-length") or 0))
                if self.command == "POST" and self.path.split("?")[0].endswith("/traces/search"):
                    time.sleep(proxy.retraso)
                conexion = http.client.HTTPConnection("127.0.0.1", destino_puerto, timeout=60)
                encabezados = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "content-length")}
                conexion.request(self.command, self.path, body=cuerpo or None, headers=encabezados)
                r = conexion.getresponse()
                datos = r.read()
                try:
                    self.send_response(r.status)
                    for k, v in r.getheaders():
                        if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                            self.send_header(k, v)
                    self.send_header("content-length", str(len(datos)))
                    self.end_headers()
                    self.wfile.write(datos)
                except OSError:  # el cliente ya abandonó por timeout
                    pass

            do_GET = do_POST = _reenviar

            def log_message(self, *args):
                pass

        self.servidor = ThreadingHTTPServer(("127.0.0.1", 0), Manejador)
        self.servidor.daemon_threads = True
        self.uri = f"http://127.0.0.1:{self.servidor.server_port}"
        threading.Thread(target=self.servidor.serve_forever, daemon=True).start()

    def cerrar(self):
        self.servidor.shutdown()


@pytest.fixture(scope="module")
def entorno(tmp_path_factory):
    carpeta = tmp_path_factory.mktemp("mlflow_lento")
    original = os.environ.get("MLFLOW_TRACKING_URI")
    puerto = _puerto_libre()
    servidor = subprocess.Popen(
        [sys.executable, "-m", "mlflow", "server", "--host", "127.0.0.1", "--port", str(puerto), "--workers", "1",
         f"--backend-store-uri=sqlite:///{carpeta / 'mlflow.db'}", "--serve-artifacts", f"--artifacts-destination={carpeta / 'artefactos'}"],
        cwd=carpeta, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={**os.environ, "MLFLOW_DISABLE_AGENT_HINT": "1"})
    directo = f"http://127.0.0.1:{puerto}"
    proxy = None
    try:
        limite = time.monotonic() + 120
        while True:
            try:
                if httpx.get(f"{directo}/health", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            assert time.monotonic() < limite and servidor.poll() is None, "mlflow server no arrancó"
            time.sleep(0.5)
        datos = cargar_contexto(carpeta / "datos").datos
        with TestClient(crear_app(datos=datos, interprete=InterpreteLLM(Cadena(con_uso(0.001)), "x"), observabilidad=observabilidad(directo))) as cliente:
            mlflow.set_tracking_uri(directo)
            control = Presupuesto(2.0, leer_costes_mlflow(), espera_s=60, intervalo_s=0.2)
            for i, (_, _, caso) in enumerate(CLAVES):
                if i % 10 == 0:  # por tandas, para que el búfer de exportación de la API no descarte trazas al cerrar
                    assert control(EJECUCION, CLAVES[:i]) is None
                assert pedir(cliente, ejecucion=EJECUCION, caso=caso, conjunto="PUB", repeticion="0", privado="0").status_code == 200
            assert control.cerrar(EJECUCION, 99) is None  # las 99 ya están en el servidor
        proxy = Proxy(puerto)
        yield proxy
    finally:
        if proxy:
            proxy.cerrar()
        servidor.terminate()
        servidor.wait(timeout=30)
        if original is None:
            os.environ.pop("MLFLOW_TRACKING_URI", None)
        else:
            os.environ["MLFLOW_TRACKING_URI"] = original


def test_lectura_de_99_trazas_entre_2_y_10_segundos_se_confirma(entorno):
    mlflow.set_tracking_uri(entorno.uri)
    entorno.retraso = 3.5
    with pytest.raises(Exception):  # con el timeout anterior (2 s) esta misma lectura fallaba
        leer_costes_mlflow(timeout_s=2)(EJECUCION)
    p = Presupuesto(2.0, leer_costes_mlflow(), espera_s=30)
    inicio = time.monotonic()
    assert p(EJECUCION, CLAVES) is None
    duracion = time.monotonic() - inicio
    assert 2 < duracion < TIMEOUT_LECTURA_MLFLOW_S
    assert p.estado()["trazas_confirmadas"] == 99 and p.estado()["coste_confirmado_usd"] == 0.099
    assert os.environ.get("MLFLOW_HTTP_REQUEST_TIMEOUT") != "10"  # el timeout de 10 s solo rige durante la lectura


def test_lectura_que_supera_10_segundos_detiene_sin_contar_ausencias_ni_ceros(entorno):
    mlflow.set_tracking_uri(entorno.uri)
    entorno.retraso = TIMEOUT_LECTURA_MLFLOW_S + 2
    p = Presupuesto(2.0, leer_costes_mlflow(), espera_s=5)
    inicio = time.monotonic()
    assert p(EJECUCION, CLAVES[:1]) == "CONTROL_NO_VERIFICABLE"
    assert TIMEOUT_LECTURA_MLFLOW_S <= time.monotonic() - inicio < TIMEOUT_LECTURA_MLFLOW_S + 5
    e = p.estado()
    assert e["coste_confirmado_usd"] is None and e["trazas_confirmadas"] == 0  # nada confirmado: ni ausente ni 0
    assert p.incidencia["lectura"] == "sin_respuesta"
