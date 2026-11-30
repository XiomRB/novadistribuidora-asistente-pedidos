"""D43 con datos sintéticos: la detección de respuestas esperadas copiadas (`hallazgos_respuestas`).

Comprueba que las dos coincidencias estructurales admitidas (la respuesta canónica `fuera_de_alcance` y la
lista cerrada `COINCIDENCIAS_AUTORIZADAS`) no ocultan copias reales. Todo el contenido es inventado.
"""

import json

import pytest

from tests.referencia.test_sin_material_publicado import (
    COINCIDENCIAS_AUTORIZADAS,
    es_fuera_de_alcance_canonico,
    hallazgos_respuestas,
)

PROPIOS = "evaluacion/casos/propios.jsonl"
LINEA_A = {"sku": "ZQ01", "cantidad": 3, "precio_unitario": 41.5, "descuento_pct": 0, "subtotal": 124.5}
LINEA_B = {"sku": "ZQ02", "cantidad": 12, "precio_unitario": 9.25, "descuento_pct": 5, "subtotal": 105.45}


def _esperado(estado="confirmado", lineas=(LINEA_A,), total=124.5, fecha="2027-03-15", pendientes=(), motivos=()):
    return {"estado": estado, "lineas": list(lineas), "total": total, "fecha_entrega": fecha, "sustituciones": [],
            "pendientes": list(pendientes), "motivos_revision": list(motivos)}


def _caso(id_, esperado, mensajes=("zqx necesito tres cajas de zqxproducto para el viernes",), cliente="ZQC1"):
    return json.dumps({"id": id_, "tipo": "zqx", "entrada": {"cliente_id": cliente, "fecha_hora": "2026-12-02T09:30",
                                                                "mensajes": list(mensajes)}, "esperado": esperado}, ensure_ascii=False)


CANONICO = _esperado("fuera_de_alcance", lineas=(), total=0.0, fecha=None)
REVISION = _esperado("requiere_revision", lineas=(LINEA_B,), total=105.45, pendientes=({"motivo": "producto_ambiguo", "texto": "zqxmarca", "opciones": ["ZQ03", "ZQ04"]},),
                     motivos=("producto_ambiguo",))
VARIAS = _esperado(lineas=(LINEA_A, LINEA_B), total=229.95)


# ====================================================================== copias reales: siguen fallando


@pytest.mark.parametrize("esperado", [_esperado(), REVISION], ids=["confirmado", "requiere_revision"])
def test_copia_literal_de_una_respuesta_completa(esperado):
    dev = _caso("D901", esperado)
    archivo = "zqx/copia.json"
    hallazgos = hallazgos_respuestas([dev], {archivo: "prefijo " + json.dumps(esperado, ensure_ascii=False) + " sufijo"})
    assert (("D901", archivo, "esperado") in hallazgos)


def test_copia_de_una_lista_de_varias_lineas():
    dev = _caso("D902", VARIAS)
    archivo = "zqx/lineas.txt"
    hallazgos = hallazgos_respuestas([dev], {archivo: json.dumps(VARIAS["lineas"], ensure_ascii=False)})
    assert hallazgos == [("D902", archivo, "lineas")]


def test_fuera_de_alcance_no_canonico_sigue_siendo_huella():
    no_canonico = dict(CANONICO, motivos_revision=["producto_no_existe"])
    assert not es_fuera_de_alcance_canonico(no_canonico)
    dev = _caso("D903", no_canonico)
    assert hallazgos_respuestas([dev], {"zqx/a.json": json.dumps(no_canonico, ensure_ascii=False)}) == [("D903", "zqx/a.json", "esperado")]


# ====================================================================== excepción A13: respuesta canónica


def test_respuesta_canonica_fuera_de_alcance_no_es_huella():
    assert es_fuera_de_alcance_canonico(CANONICO)
    dev = _caso("D904", CANONICO)
    propio = _caso("A901", CANONICO, mensajes=("zqx una pregunta sin pedido",))
    assert hallazgos_respuestas([dev], {PROPIOS: propio, "zqx/b.json": json.dumps(CANONICO, ensure_ascii=False)}) == []


@pytest.mark.parametrize("cambio", [{"total": 1}, {"fecha_entrega": "2027-03-15"}, {"lineas": [LINEA_A]}, {"pendientes": [{"motivo": "x"}]},
                                    {"estado": "confirmado"}, {"extra": 1}, {"total": False}],
                         ids=["total", "fecha", "lineas", "pendientes", "estado", "campo_extra", "total_bool"])
def test_la_excepcion_canonica_es_estructural_y_exacta(cambio):
    assert not es_fuera_de_alcance_canonico(dict(CANONICO, **cambio))


# ====================================================================== excepción A10: lista cerrada exacta


def _par_autorizado(mensajes_propio=("zqx quisiera tres cajas de zqxproducto",), propio_id="A10", dev_id="D016",
                    esperado_propio=None):
    dev = _caso(dev_id, _esperado(), mensajes=("hola mándeme 3 cajitas del zqxproducto porfa",))
    esperado_propio = esperado_propio or _esperado("requiere_revision", pendientes=({"motivo": "producto_no_existe", "texto": "zqxotro",
                                                                                    "opciones": []},), motivos=("producto_no_existe",))
    propio = _caso(propio_id, esperado_propio, mensajes=mensajes_propio, cliente="ZQC2")
    return dev, propio


def test_la_coincidencia_autorizada_se_admite_solo_en_su_archivo_caso_y_campo():
    assert COINCIDENCIAS_AUTORIZADAS == {(PROPIOS, "A10", "D016", "lineas")}
    dev, propio = _par_autorizado()
    assert hallazgos_respuestas([dev], {PROPIOS: propio}) == []


def test_la_excepcion_no_vale_en_otro_archivo():
    dev, propio = _par_autorizado()
    assert hallazgos_respuestas([dev], {PROPIOS: propio, "zqx/otro.jsonl": propio}) == [("D016", "zqx/otro.jsonl", "lineas")]


def test_la_excepcion_no_vale_para_otro_caso_propio():
    dev, propio = _par_autorizado(propio_id="A11")
    assert hallazgos_respuestas([dev], {PROPIOS: propio}) == [("D016", PROPIOS, "lineas")]


def test_la_excepcion_no_vale_para_otro_caso_dev():
    dev, propio = _par_autorizado(dev_id="D017")
    assert hallazgos_respuestas([dev], {PROPIOS: propio}) == [("D017", PROPIOS, "lineas")]


def test_la_excepcion_no_vale_si_la_huella_aparece_dos_veces():
    dev, propio = _par_autorizado()
    otro = _caso("A12", _esperado(total=1.0, fecha="2027-03-22"), mensajes=("zqx algo distinto",))
    assert hallazgos_respuestas([dev], {PROPIOS: propio + "\n" + otro}) == [("D016", PROPIOS, "lineas")]


def test_la_excepcion_no_vale_si_los_mensajes_comparten_cuatro_palabras():
    dev, propio = _par_autorizado(mensajes_propio=("buenas mándeme 3 cajitas del zqxproducto",))
    assert hallazgos_respuestas([dev], {PROPIOS: propio}) == [("D016", PROPIOS, "lineas")]


def test_la_excepcion_nunca_cubre_la_respuesta_completa():
    dev, propio = _par_autorizado(esperado_propio=_esperado())  # la respuesta completa del caso DEV, copiada
    hallazgos = hallazgos_respuestas([dev], {PROPIOS: propio})
    assert ("D016", PROPIOS, "esperado") in hallazgos and ("D016", PROPIOS, "lineas") in hallazgos


def test_las_excepciones_no_ocultan_otras_coincidencias_del_mismo_archivo():
    dev_a10, propio_a10 = _par_autorizado()
    dev_canonico, propio_canonico = _caso("D904", CANONICO), _caso("A13", CANONICO, mensajes=("zqx una pregunta sin pedido",))
    dev_copiado = _caso("D905", REVISION, mensajes=("zqx otro pedido inventado de prueba",))
    copia = _caso("A14", REVISION, mensajes=("zqx un caso propio distinto",))
    archivo = "\n".join([propio_a10, propio_canonico, copia])
    hallazgos = hallazgos_respuestas([dev_a10, dev_canonico, dev_copiado], {PROPIOS: archivo})
    assert hallazgos == [("D905", PROPIOS, "esperado"), ("D905", PROPIOS, "lineas")]
