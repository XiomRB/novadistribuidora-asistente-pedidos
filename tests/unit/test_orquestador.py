"""Corrección de los controles del hito 4: orquestación A/B (`evaluacion_mlflow.orquestador`) con una
infraestructura y un evaluador falsos (sin Docker, MLflow ni red)."""

import json

import pytest

from evaluacion_mlflow.orquestador import CosteInformado, Presupuesto, comparar_ab, entornos_equivalentes, variante_declarada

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


def meta(alt, rep, cid, completa=True, enviadas=10, interrupcion=None):
    m = {"ejecucion_id": f"{cid[:4]}{alt}{rep}", "completa": completa, "solicitudes_enviadas": enviadas, "comparacion_id": cid}
    if interrupcion:
        m["interrupcion"] = {"motivo": interrupcion}
    return m


def evaluador(fallos=None, solicitudes=10, coste_por_solicitud=0.001, gasto=None):
    """Evaluador falso: llama al control antes de cada solicitud, como el real. `fallos`: {nombre: motivo}."""
    llamadas = []
    gasto = {} if gasto is None else gasto

    def evaluar(alt, rep, cid, control):
        nombre = f"{alt}{rep}"
        llamadas.append(nombre)
        m = meta(alt, rep, cid)
        for i in range(solicitudes):
            try:
                motivo = control(m["ejecucion_id"])
            except Exception:
                motivo = "CONTROL_NO_VERIFICABLE"  # como el evaluador real (`Vigilancia.antes`)
            if motivo:
                return 4, meta(alt, rep, cid, completa=False, enviadas=i, interrupcion=motivo)
            gasto[m["ejecucion_id"]] = gasto.get(m["ejecucion_id"], 0) + coste_por_solicitud
        if nombre in (fallos or {}):
            return 4, meta(alt, rep, cid, completa=False, enviadas=5, interrupcion=fallos[nombre])
        return 0, m

    return evaluar, llamadas, gasto


def presupuesto_de(gasto, limite=2.0):
    return Presupuesto(limite, lambda e: CosteInformado(round(gasto[e], 8) if e in gasto else None, 10 if e in gasto else 0, 10))


def coste_final_de(gasto):
    return lambda m: CosteInformado(round(gasto[m["ejecucion_id"]], 8) if m["ejecucion_id"] in gasto else None, 10, 10)


def correr(tmp_path, entornos, infra, evaluar, gasto, limite=2.0, nombre="salida"):
    salida = tmp_path / nombre
    codigo = comparar_ab(infra, evaluar, presupuesto_de(gasto, limite), salida, entornos, coste_final_de(gasto), dormir=lambda _: None)
    estado = json.loads((salida / "estado.json").read_text(encoding="utf-8")) if (salida / "estado.json").exists() else None
    return codigo, estado, salida


def test_completa_en_orden_intercalado(tmp_path, entornos):
    evaluar, llamadas, gasto = evaluador()
    codigo, estado, salida = correr(tmp_path, entornos, Infra(), evaluar, gasto)
    assert codigo == 0 and estado["estado"] == "completa" and llamadas == ["A0", "B0", "A1", "B1", "A2", "B2"]
    assert all(e["completa"] for e in estado["ejecuciones"]) and estado["acumulado"]["coste_informado_usd"] == 0.06
    assert "DETENIDA" not in (salida / "registro_de_ejecucion.txt").read_text(encoding="utf-8")


def test_salud_con_error_al_invocar_modelo_bloquea_el_inicio(tmp_path, entornos):
    evaluar, llamadas, gasto = evaluador()
    codigo, estado, _ = correr(tmp_path, entornos, Infra(saludes=[ERROR]), evaluar, gasto)
    assert codigo == 4 and llamadas == [] and estado["motivo"] == "SALUD_ERROR_AL_INVOCAR_MODELO" and estado["ejecuciones"] == []


def test_error_persistente_tras_una_ejecucion_impide_la_siguiente_alternativa(tmp_path, entornos):
    # Antes de A0: lista. Tras A0, la API que terminó informa error_al_invocar_modelo: B0 no empieza.
    evaluar, llamadas, gasto = evaluador()
    infra = Infra(saludes=[OK, OK, ERROR])
    codigo, estado, _ = correr(tmp_path, entornos, infra, evaluar, gasto)
    assert codigo == 4 and llamadas == ["A0"] and estado["motivo"] == "SALUD_ERROR_AL_INVOCAR_MODELO"
    assert infra.recreadas == ["A"]  # ni siquiera se recrea la API de B
    assert estado["salud"][-1]["motivos"] == ["error_al_invocar_modelo"]


def test_ejecucion_interrumpida_detiene_la_comparacion_y_no_cuenta_como_completa(tmp_path, entornos):
    evaluar, llamadas, gasto = evaluador(fallos={"B0": "UMBRAL_INVALIDAS"})
    codigo, estado, salida = correr(tmp_path, entornos, Infra(), evaluar, gasto)
    assert codigo == 4 and llamadas == ["A0", "B0"] and estado["motivo"] == "EJECUCION_INTERRUMPIDA:B0:UMBRAL_INVALIDAS"
    b0 = estado["ejecuciones"][-1]
    assert (b0["completa"], b0["codigo"], b0["interrupcion"], b0["solicitudes_enviadas"]) == (False, 4, {"motivo": "UMBRAL_INVALIDAS"}, 5)
    assert "DETENIDA motivo=EJECUCION_INTERRUMPIDA:B0:UMBRAL_INVALIDAS" in (salida / "registro_de_ejecucion.txt").read_text(encoding="utf-8")


def test_el_presupuesto_se_aplica_antes_de_la_siguiente_solicitud(tmp_path, entornos):
    # 0.3 USD por solicitud con un límite de 2: tras la 7.ª (2.1 informado) la 8.ª ya no se envía.
    evaluar, llamadas, gasto = evaluador(coste_por_solicitud=0.3)
    codigo, estado, _ = correr(tmp_path, entornos, Infra(), evaluar, gasto)
    assert codigo == 4 and llamadas == ["A0"] and estado["motivo"] == "EJECUCION_INTERRUMPIDA:A0:PRESUPUESTO_ALCANZADO"
    assert estado["ejecuciones"][0]["solicitudes_enviadas"] == 7 and not estado["ejecuciones"][0]["completa"]


def test_el_presupuesto_suma_las_ejecuciones_anteriores(tmp_path, entornos):
    # 0.04 por solicitud, 10 solicitudes: 0.4 por ejecución. Con límite 1, A1 se corta al llegar a 1 (0.8 + 5 x 0.04).
    evaluar, llamadas, gasto = evaluador(coste_por_solicitud=0.04)
    codigo, estado, _ = correr(tmp_path, entornos, Infra(), evaluar, gasto, limite=1.0)
    assert codigo == 4 and llamadas == ["A0", "B0", "A1"] and estado["ejecuciones"][-1]["solicitudes_enviadas"] == 5


def test_presupuesto_parcial_sin_convertir_ausentes_en_cero():
    actual = {"e2": CosteInformado(None, 0, 3)}
    p = Presupuesto(2.0, lambda e: actual[e])
    p.cerrar("e1", CosteInformado(0.5, 8, 10))  # parcial: 8 de 10 trazas con coste
    assert p("e2") is None and p.ultimo == {"coste_informado_usd": 0.5, "trazas_con_coste": 8, "trazas": 13}
    vacio = Presupuesto(2.0, lambda e: CosteInformado(None, 0, 4))
    assert vacio("e3") is None and vacio.ultimo["coste_informado_usd"] is None  # ausente, no 0
    p.cerrar("e3", CosteInformado(1.5, 1, 1))
    assert p("e2") == "PRESUPUESTO_ALCANZADO"  # 0.5 + 1.5 >= 2


def test_un_control_que_falla_detiene(tmp_path, entornos):
    evaluar, llamadas, gasto = evaluador()

    def roto(_):
        raise RuntimeError("mlflow caído")

    salida = tmp_path / "s"
    codigo = comparar_ab(Infra(), evaluar, Presupuesto(2.0, roto), salida, entornos, coste_final_de(gasto), dormir=lambda _: None)
    estado = json.loads((salida / "estado.json").read_text(encoding="utf-8"))
    assert codigo == 4 and llamadas == ["A0"] and estado["motivo"] == "EJECUCION_INTERRUMPIDA:A0:CONTROL_NO_VERIFICABLE"
    assert estado["ejecuciones"][0]["solicitudes_enviadas"] == 0


def test_nueva_comparacion_con_identificadores_nuevos_y_sin_reanudar(tmp_path, entornos):
    evaluar, _, gasto = evaluador(fallos={"A0": "UMBRAL_INVALIDAS"})
    _, primero, salida = correr(tmp_path, entornos, Infra(), evaluar, gasto, nombre="s1")
    evaluar2, llamadas2, gasto2 = evaluador()
    assert comparar_ab(Infra(), evaluar2, presupuesto_de(gasto2), salida, entornos, coste_final_de(gasto2)) == 2  # misma salida: no empieza
    assert llamadas2 == []
    codigo, segundo, _ = correr(tmp_path, entornos, Infra(), evaluar2, gasto2, nombre="s2")
    assert codigo == 0 and segundo["comparacion_id"] != primero["comparacion_id"]
    ids1 = {e["ejecucion_id"] for e in primero["ejecuciones"]}
    ids2 = {e["ejecucion_id"] for e in segundo["ejecuciones"]}
    assert not ids1 & ids2 and segundo["ejecuciones"][0]["ejecucion"] == "A0"  # empieza desde A0, sin reanudar
    assert segundo["acumulado"]["coste_informado_usd"] == 0.06  # el gasto de la comparación anterior no se mezcla


def test_imagen_o_variante_distintas_detienen(tmp_path, entornos):
    evaluar, llamadas, gasto = evaluador()
    codigo, estado, _ = correr(tmp_path, entornos, Infra(imagen="sha256:otra"), evaluar, gasto, nombre="i")
    assert codigo == 4 and estado["motivo"] == "IMAGEN_DISTINTA" and llamadas == []
    codigo, estado, _ = correr(tmp_path, entornos, Infra(variantes={"A": "base", "B": "base"}), evaluar, gasto, nombre="v")
    assert codigo == 4 and estado["motivo"] == "VARIANTE_DISTINTA" and llamadas == ["A0"]


def test_entornos_y_variantes(entornos, tmp_path):
    assert entornos_equivalentes(entornos["A"], entornos["B"])
    assert (variante_declarada(entornos["A"]), variante_declarada(entornos["B"])) == ("base", "catalogo")
    otro = tmp_path / "C"
    otro.write_text("OPENROUTER_API_KEY=x\nLLM_MODELO=otro\n", encoding="utf-8")
    assert not entornos_equivalentes(entornos["A"], otro)
