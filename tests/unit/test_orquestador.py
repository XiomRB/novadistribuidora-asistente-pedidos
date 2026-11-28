"""Corrección de los controles del hito 4: orquestación A/B (`evaluacion_mlflow.orquestador`) con una
infraestructura y un evaluador falsos (sin Docker, MLflow ni red)."""

import json

import pytest

from evaluacion_mlflow.orquestador import Presupuesto, comparar_ab, entornos_equivalentes, variante_declarada

OK = {"estado": "degradado", "motivo": "conectividad_no_verificada"}
ERROR = {"estado": "degradado", "motivo": "error_al_invocar_modelo"}


class Infra:
    """`saludes`: respuestas de /health en orden (la última se repite)."""

    def __init__(self, saludes=None, imagen="sha256:i", variantes=None):
        self.saludes = list(saludes or [OK])
        self.imagen, self.recreadas, self.consultas = imagen, [], 0
        self.variantes = variantes or {"A": "base", "B": "catalogo"}
        self._actual = None

    def construir(self):
        return "sha256:i"

    def iniciar_mlflow(self):
        pass

    def recrear_api(self, env):
        self._actual = env.name
        self.recreadas.append(env.name)

    def imagen_api(self):
        return self.imagen

    def variante_api(self):
        return self.variantes[self._actual]

    def salud(self):
        self.consultas += 1
        return self.saludes.pop(0) if len(self.saludes) > 1 else self.saludes[0]


@pytest.fixture
def entornos(tmp_path):
    a, b = tmp_path / "A", tmp_path / "B"
    a.write_text("OPENROUTER_API_KEY=x\nLLM_MODELO=m\n", encoding="utf-8")
    b.write_text("OPENROUTER_API_KEY=x\nLLM_MODELO=m\nLLM_INSTRUCCIONES=catalogo\n", encoding="utf-8")
    return {"A": a, "B": b}


class Reloj:
    """Reloj simulado: `dormir` avanza el tiempo; nada espera de verdad."""

    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def dormir(self, dt):
        self.t += dt


class Almacen:
    """MLflow simulado: cada traza se vuelve visible `retraso` segundos después de su solicitud, y su
    coste, `retraso_coste` segundos después (antes se ve como None); `coste=None` = no informado."""

    def __init__(self, reloj):
        self.reloj, self.trazas = reloj, {}

    def registrar(self, eid, clave, coste, retraso=0.5, retraso_coste=0.0):
        self.trazas.setdefault(eid, {})[clave] = (self.reloj() + retraso, self.reloj() + retraso + retraso_coste, coste)

    def leer(self, eid):
        ahora = self.reloj()
        return {c: (coste if ahora >= t_coste else None) for c, (t_traza, t_coste, coste) in self.trazas.get(eid, {}).items() if ahora >= t_traza}


def meta(alt, rep, cid, completa=True, enviadas=10, interrupcion=None):
    m = {"ejecucion_id": f"{cid[:4]}{alt}{rep}", "completa": completa, "solicitudes_enviadas": enviadas, "comparacion_id": cid}
    if interrupcion:
        m["interrupcion"] = {"motivo": interrupcion}
    return m


def evaluador(almacen, fallos=None, solicitudes=10, coste=0.001, retraso=0.5, retraso_coste=0.0, guion=None, comprobar=None):
    """Evaluador falso que llama al control antes de cada solicitud con las claves enviadas, como el real.
    `guion(nombre, i) -> dict` cambia coste / retrasos de la solicitud i. `comprobar(eid, enviadas)` se llama
    cuando el control deja pasar una solicitud."""
    llamadas = []

    def evaluar(alt, rep, cid, control):
        nombre = f"{alt}{rep}"
        llamadas.append(nombre)
        m = meta(alt, rep, cid)
        enviadas = []
        for i in range(solicitudes):
            try:
                motivo = control(m["ejecucion_id"], tuple(enviadas))
            except Exception:
                motivo = "CONTROL_NO_VERIFICABLE"  # como `Vigilancia.antes`
            if motivo:
                return 4, meta(alt, rep, cid, completa=False, enviadas=i, interrupcion=motivo)
            if comprobar:
                comprobar(m["ejecucion_id"], tuple(enviadas))
            clave = ("DEV", str(rep), f"D{i:03d}")
            opciones = {"coste": coste, "retraso": retraso, "retraso_coste": retraso_coste, **((guion or (lambda *_: {}))(nombre, i))}
            almacen.registrar(m["ejecucion_id"], clave, **opciones)
            enviadas.append(clave)
        if nombre in (fallos or {}):
            return 4, meta(alt, rep, cid, completa=False, enviadas=solicitudes, interrupcion=fallos[nombre])
        return 0, m

    return evaluar, llamadas


def entorno_de_prueba(limite=2.0, espera_s=30.0):
    reloj = Reloj()
    almacen = Almacen(reloj)
    presupuesto = Presupuesto(limite, almacen.leer, espera_s=espera_s, intervalo_s=0.5, reloj=reloj, dormir=reloj.dormir)
    return reloj, almacen, presupuesto


def correr(tmp_path, entornos, infra, evaluar, presupuesto, nombre="salida"):
    salida = tmp_path / nombre
    codigo = comparar_ab(infra, evaluar, presupuesto, salida, entornos, dormir=lambda _: None)
    estado = json.loads((salida / "estado.json").read_text(encoding="utf-8")) if (salida / "estado.json").exists() else None
    return codigo, estado, salida


def test_completa_en_orden_intercalado(tmp_path, entornos):
    _, almacen, presupuesto = entorno_de_prueba()
    evaluar, llamadas = evaluador(almacen)
    codigo, estado, salida = correr(tmp_path, entornos, Infra(), evaluar, presupuesto)
    assert codigo == 0 and estado["estado"] == "completa" and llamadas == ["A0", "B0", "A1", "B1", "A2", "B2"]
    assert all(e["completa"] and e["trazas_confirmadas"] == 10 for e in estado["ejecuciones"])
    assert estado["acumulado"]["coste_confirmado_usd"] == 0.06 and estado["acumulado"]["trazas_confirmadas"] == 60
    assert "DETENIDA" not in (salida / "registro_de_ejecucion.txt").read_text(encoding="utf-8")


def test_salud_con_error_al_invocar_modelo_bloquea_el_inicio(tmp_path, entornos):
    _, almacen, presupuesto = entorno_de_prueba()
    evaluar, llamadas = evaluador(almacen)
    codigo, estado, _ = correr(tmp_path, entornos, Infra(saludes=[ERROR]), evaluar, presupuesto)
    assert codigo == 4 and llamadas == [] and estado["motivo"] == "SALUD_ERROR_AL_INVOCAR_MODELO" and estado["ejecuciones"] == []


def test_error_persistente_tras_una_ejecucion_impide_la_siguiente_alternativa(tmp_path, entornos):
    # Antes de A0: lista. Tras A0, la API que terminó informa error_al_invocar_modelo: B0 no empieza.
    _, almacen, presupuesto = entorno_de_prueba()
    evaluar, llamadas = evaluador(almacen)
    infra = Infra(saludes=[OK, OK, ERROR])
    codigo, estado, _ = correr(tmp_path, entornos, infra, evaluar, presupuesto)
    assert codigo == 4 and llamadas == ["A0"] and estado["motivo"] == "SALUD_ERROR_AL_INVOCAR_MODELO"
    assert infra.recreadas == ["A"]  # ni siquiera se recrea la API de B
    assert estado["salud"][-1]["motivos"] == ["error_al_invocar_modelo"]


def test_ejecucion_interrumpida_detiene_la_comparacion_y_no_cuenta_como_completa(tmp_path, entornos):
    _, almacen, presupuesto = entorno_de_prueba()
    evaluar, llamadas = evaluador(almacen, fallos={"B0": "UMBRAL_INVALIDAS"})
    codigo, estado, salida = correr(tmp_path, entornos, Infra(), evaluar, presupuesto)
    assert codigo == 4 and llamadas == ["A0", "B0"] and estado["motivo"] == "EJECUCION_INTERRUMPIDA:B0:UMBRAL_INVALIDAS"
    b0 = estado["ejecuciones"][-1]
    assert (b0["completa"], b0["codigo"], b0["interrupcion"]) == (False, 4, {"motivo": "UMBRAL_INVALIDAS"})
    assert "DETENIDA motivo=EJECUCION_INTERRUMPIDA:B0:UMBRAL_INVALIDAS" in (salida / "registro_de_ejecucion.txt").read_text(encoding="utf-8")


# ====================================================================== presupuesto con exportación asíncrona


def test_cada_solicitud_espera_la_confirmacion_de_las_anteriores(tmp_path, entornos):
    # Cada traza tarda 3 s en verse: el control espera (reloj simulado) y nunca deja pasar una solicitud
    # con una anterior sin confirmar.
    reloj, almacen, presupuesto = entorno_de_prueba()
    vistas = []

    def comprobar(eid, enviadas):
        vistas.append(len(enviadas))
        assert set(presupuesto.confirmadas.get(eid, {})) == set(enviadas)

    evaluar, llamadas = evaluador(almacen, retraso=3.0, comprobar=comprobar)
    codigo, estado, _ = correr(tmp_path, entornos, Infra(), evaluar, presupuesto)
    assert codigo == 0 and len(vistas) == 60 and reloj.t >= 3.0 * 60  # una espera por solicitud (incluida la última de cada una)
    assert estado["acumulado"]["trazas_confirmadas"] == 60


def test_coste_visible_despues_que_la_traza_se_sigue_esperando(tmp_path, entornos):
    _, almacen, presupuesto = entorno_de_prueba()
    evaluar, _ = evaluador(almacen, retraso=1.0, retraso_coste=2.0)  # la traza aparece primero sin coste
    codigo, estado, _ = correr(tmp_path, entornos, Infra(), evaluar, presupuesto)
    assert codigo == 0 and estado["acumulado"]["coste_confirmado_usd"] == 0.06


def test_traza_no_visible_en_el_plazo_detiene_antes_de_la_siguiente(tmp_path, entornos):
    _, almacen, presupuesto = entorno_de_prueba(espera_s=30.0)
    evaluar, llamadas = evaluador(almacen, guion=lambda nombre, i: {"retraso": 45.0} if (nombre, i) == ("A0", 3) else {})
    codigo, estado, _ = correr(tmp_path, entornos, Infra(), evaluar, presupuesto)
    a0 = estado["ejecuciones"][0]
    assert codigo == 4 and llamadas == ["A0"] and estado["motivo"] == "EJECUCION_INTERRUMPIDA:A0:TRAZA_NO_CONFIRMADA"
    assert a0["solicitudes_enviadas"] == 4 and not a0["completa"] and a0["trazas_confirmadas"] == 3


def test_coste_ausente_detiene_y_nunca_cuenta_como_cero(tmp_path, entornos):
    _, almacen, presupuesto = entorno_de_prueba()
    evaluar, llamadas = evaluador(almacen, guion=lambda nombre, i: {"coste": None} if (nombre, i) == ("A0", 2) else {})
    codigo, estado, _ = correr(tmp_path, entornos, Infra(), evaluar, presupuesto)
    a0 = estado["ejecuciones"][0]
    assert codigo == 4 and estado["motivo"] == "EJECUCION_INTERRUMPIDA:A0:COSTE_NO_DETERMINADO"
    assert a0["solicitudes_enviadas"] == 3 and (a0["coste_confirmado_usd"], a0["trazas_confirmadas"]) == (0.002, 2)  # la ausente no suma 0


def test_la_ultima_solicitud_de_una_ejecucion_se_confirma_antes_de_la_siguiente(tmp_path, entornos):
    _, almacen, presupuesto = entorno_de_prueba()
    evaluar, llamadas = evaluador(almacen, guion=lambda nombre, i: {"coste": None} if (nombre, i) == ("A0", 9) else {})
    codigo, estado, _ = correr(tmp_path, entornos, Infra(), evaluar, presupuesto)
    assert codigo == 4 and llamadas == ["A0"] and estado["motivo"] == "CIERRE_NO_CONFIRMADO:A0:COSTE_NO_DETERMINADO"
    assert estado["ejecuciones"][0]["confirmacion"]["sin_coste"] == 1


def test_el_presupuesto_con_reserva_se_aplica_antes_de_la_siguiente_solicitud(tmp_path, entornos):
    # 0.3 USD por solicitud, límite 2, reserva 2 x 0.3: con 1.5 confirmados (5 solicitudes), 1.5 + 0.6 >= 2.
    _, almacen, presupuesto = entorno_de_prueba()
    evaluar, llamadas = evaluador(almacen, coste=0.3)
    codigo, estado, _ = correr(tmp_path, entornos, Infra(), evaluar, presupuesto)
    assert codigo == 4 and llamadas == ["A0"] and estado["motivo"] == "EJECUCION_INTERRUMPIDA:A0:PRESUPUESTO_ALCANZADO"
    assert estado["ejecuciones"][0]["solicitudes_enviadas"] == 5 and estado["acumulado"]["coste_confirmado_usd"] == 1.5
    assert estado["acumulado"]["coste_confirmado_usd"] + 0.3 <= 2  # ni una solicitud más del mismo coste lo supera


def test_el_presupuesto_suma_las_ejecuciones_anteriores(tmp_path, entornos):
    # 0.05 por solicitud: A0 0.5, B0 1.0; con límite 1.23 y reserva 0.1, A1 se corta tras 3 (1.15 + 0.1 >= 1.23).
    _, almacen, presupuesto = entorno_de_prueba(limite=1.23)
    evaluar, llamadas = evaluador(almacen, coste=0.05)
    codigo, estado, _ = correr(tmp_path, entornos, Infra(), evaluar, presupuesto)
    assert codigo == 4 and llamadas == ["A0", "B0", "A1"] and estado["ejecuciones"][-1]["solicitudes_enviadas"] == 3
    assert estado["acumulado"]["ejecuciones"] == 3 and estado["acumulado"]["coste_confirmado_usd"] == 1.15


def test_estado_sin_trazas_es_none_y_el_cero_informado_se_distingue():
    reloj = Reloj()
    almacen = Almacen(reloj)
    p = Presupuesto(2.0, almacen.leer, reloj=reloj, dormir=reloj.dormir)
    assert p.estado()["coste_confirmado_usd"] is None and p(None) is None  # sin datos: None, no 0
    almacen.registrar("e", ("DEV", "0", "D000"), 0.0, retraso=0)
    assert p("e", (("DEV", "0", "D000"),)) is None and p.estado()["coste_confirmado_usd"] == 0.0  # 0 informado sí es 0


def test_un_control_que_falla_detiene(tmp_path, entornos):
    reloj = Reloj()

    def roto(_):
        raise RuntimeError("mlflow caído")

    presupuesto = Presupuesto(2.0, roto, reloj=reloj, dormir=reloj.dormir)
    evaluar, llamadas = evaluador(Almacen(reloj))
    codigo, estado, _ = correr(tmp_path, entornos, Infra(), evaluar, presupuesto)
    # Antes de la 1.ª solicitud no hay anteriores que confirmar; antes de la 2.ª, la lectura falla y se detiene.
    assert codigo == 4 and llamadas == ["A0"] and estado["motivo"] == "EJECUCION_INTERRUMPIDA:A0:CONTROL_NO_VERIFICABLE"
    assert estado["ejecuciones"][0]["solicitudes_enviadas"] == 1


def test_nueva_comparacion_con_identificadores_nuevos_y_sin_reanudar(tmp_path, entornos):
    _, almacen, presupuesto = entorno_de_prueba()
    evaluar, _ = evaluador(almacen, fallos={"A0": "UMBRAL_INVALIDAS"})
    _, primero, salida = correr(tmp_path, entornos, Infra(), evaluar, presupuesto, nombre="s1")
    _, almacen2, presupuesto2 = entorno_de_prueba()
    evaluar2, llamadas2 = evaluador(almacen2)
    assert comparar_ab(Infra(), evaluar2, presupuesto2, salida, entornos) == 2  # misma salida: no empieza
    assert llamadas2 == []
    codigo, segundo, _ = correr(tmp_path, entornos, Infra(), evaluar2, presupuesto2, nombre="s2")
    assert codigo == 0 and segundo["comparacion_id"] != primero["comparacion_id"]
    ids1 = {e["ejecucion_id"] for e in primero["ejecuciones"]}
    ids2 = {e["ejecucion_id"] for e in segundo["ejecuciones"]}
    assert not ids1 & ids2 and segundo["ejecuciones"][0]["ejecucion"] == "A0"  # empieza desde A0, sin reanudar
    assert segundo["acumulado"]["coste_confirmado_usd"] == 0.06  # el gasto de la comparación anterior no se mezcla


def test_imagen_o_variante_distintas_detienen(tmp_path, entornos):
    _, almacen, presupuesto = entorno_de_prueba()
    evaluar, llamadas = evaluador(almacen)
    codigo, estado, _ = correr(tmp_path, entornos, Infra(imagen="sha256:otra"), evaluar, presupuesto, nombre="i")
    assert codigo == 4 and estado["motivo"] == "IMAGEN_DISTINTA" and llamadas == []
    codigo, estado, _ = correr(tmp_path, entornos, Infra(variantes={"A": "base", "B": "base"}), evaluar, presupuesto, nombre="v")
    assert codigo == 4 and estado["motivo"] == "VARIANTE_DISTINTA" and llamadas == ["A0"]


def test_entornos_y_variantes(entornos, tmp_path):
    assert entornos_equivalentes(entornos["A"], entornos["B"])
    assert (variante_declarada(entornos["A"]), variante_declarada(entornos["B"])) == ("base", "catalogo")
    otro = tmp_path / "C"
    otro.write_text("OPENROUTER_API_KEY=x\nLLM_MODELO=otro\n", encoding="utf-8")
    assert not entornos_equivalentes(entornos["A"], otro)


# ====================================================================== lecturas lentas de MLflow (timeout de 10 s)


class LecturaLenta:
    """`leer` que tarda `duracion` s (reloj simulado) y, si supera el timeout de 10 s, falla como el cliente HTTP."""

    def __init__(self, reloj, almacen, duraciones):
        self.reloj, self.almacen, self.duraciones, self.lecturas = reloj, almacen, list(duraciones), 0

    def __call__(self, eid):
        self.lecturas += 1
        duracion = self.duraciones.pop(0) if len(self.duraciones) > 1 else self.duraciones[0]
        if duracion > 10:
            self.reloj.dormir(10)
            raise TimeoutError("lectura de MLflow sin respuesta en 10 s")
        self.reloj.dormir(duracion)
        return self.almacen.leer(eid)


def test_lectura_de_99_trazas_lenta_dentro_del_timeout_se_confirma():
    reloj = Reloj()
    almacen = Almacen(reloj)
    claves = tuple(("DEV", "0", f"D{i:03d}") for i in range(99))
    for clave in claves:
        almacen.registrar("e", clave, 0.001, retraso=0)
    lenta = LecturaLenta(reloj, almacen, [6.0])  # más de 2 s, menos de 10
    p = Presupuesto(2.0, lenta, reloj=reloj, dormir=reloj.dormir)
    assert p("e", claves) is None and lenta.lecturas == 1 and p.estado()["trazas_confirmadas"] == 99


def test_lectura_que_supera_10_s_se_reintenta_y_luego_detiene_sin_ausencias_ni_ceros():
    reloj = Reloj()
    almacen = Almacen(reloj)
    almacen.registrar("e", ("DEV", "0", "D000"), 0.001, retraso=0)
    lenta = LecturaLenta(reloj, almacen, [12.0])
    p = Presupuesto(2.0, lenta, espera_s=30, reloj=reloj, dormir=reloj.dormir)
    assert p("e", (("DEV", "0", "D000"),)) == "CONTROL_NO_VERIFICABLE"
    assert lenta.lecturas >= 3 and 30 <= reloj.t < 45  # reintentos dentro del plazo de 30 s, no una sola lectura
    assert p.estado()["coste_confirmado_usd"] is None and p.estado()["trazas_confirmadas"] == 0
    assert p.incidencia["lectura"] == "sin_respuesta"


def test_una_lectura_lenta_aislada_no_se_toma_como_ausencia():
    reloj = Reloj()
    almacen = Almacen(reloj)
    almacen.registrar("e", ("DEV", "0", "D000"), 0.002, retraso=0)
    p = Presupuesto(2.0, LecturaLenta(reloj, almacen, [12.0, 1.0]), reloj=reloj, dormir=reloj.dormir)
    assert p("e", (("DEV", "0", "D000"),)) is None and p.estado()["coste_confirmado_usd"] == 0.002


def test_una_lectura_lenta_no_permite_enviar_solicitudes_sin_verificar(tmp_path, entornos):
    # Solicitud 1 (sin anteriores): sale. Antes de la 2.ª, MLflow no responde en 10 s en ninguna lectura:
    # ninguna solicitud más sale y la comparación se detiene.
    reloj = Reloj()
    almacen = Almacen(reloj)
    presupuesto = Presupuesto(2.0, LecturaLenta(reloj, almacen, [12.0]), reloj=reloj, dormir=reloj.dormir)
    enviadas_sin_confirmar = []

    def comprobar(eid, enviadas):
        enviadas_sin_confirmar.append(len(set(enviadas) - set(presupuesto.confirmadas.get(eid, {}))))

    evaluar, llamadas = evaluador(almacen, comprobar=comprobar)
    codigo, estado, _ = correr(tmp_path, entornos, Infra(), evaluar, presupuesto)
    assert codigo == 4 and llamadas == ["A0"] and estado["motivo"] == "EJECUCION_INTERRUMPIDA:A0:CONTROL_NO_VERIFICABLE"
    assert estado["ejecuciones"][0]["solicitudes_enviadas"] == 1 and enviadas_sin_confirmar == [0]


def test_lecturas_lentas_y_validas_siguen_verificando_cada_solicitud(tmp_path, entornos):
    reloj = Reloj()
    almacen = Almacen(reloj)
    presupuesto = Presupuesto(2.0, LecturaLenta(reloj, almacen, [6.0]), reloj=reloj, dormir=reloj.dormir)
    sin_confirmar = []

    def comprobar(eid, enviadas):
        sin_confirmar.append(len(set(enviadas) - set(presupuesto.confirmadas.get(eid, {}))))

    evaluar, _ = evaluador(almacen, comprobar=comprobar)
    codigo, estado, _ = correr(tmp_path, entornos, Infra(), evaluar, presupuesto)
    assert codigo == 0 and len(sin_confirmar) == 60 and set(sin_confirmar) == {0}
    assert estado["acumulado"]["trazas_confirmadas"] == 60
