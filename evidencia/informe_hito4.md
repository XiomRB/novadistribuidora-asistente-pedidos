# Hito 4: comparación de alternativas (informe)

Comparativa válida `0c06344a34af47fe964d2ac3f7eb17d9`, ejecutada el 2026-11-29 entre las 18:51 y las
19:46 (hora de Guatemala) con el código `cf521ed2da4015a751a5859b1a1887074bac14bf`. Todos los archivos de
esta carpeta contienen solo códigos, identificadores de casos, agregados y hashes de archivos: ningún
mensaje de cliente, cuerpo de solicitud o respuesta, texto de pendiente ni esperada.

## Archivos

| Archivo | Contenido |
|---|---|
| `comparativa_ab/comparativa.md` | Resumen de la comparación generado por `evaluacion.comparativa` |
| `comparativa_ab/comparativa_publica.json` | Métricas completas, McNemar, bootstrap y la decisión de la regla |
| `comparativa_ab/costes.json` | Trazas, tokens, costes y latencias del servidor por ejecución y alternativa (MLflow) |
| `comparativa_ab/ejecuciones/*/resumen_publico.json` | Resumen público de cada una de las seis ejecuciones |
| `comparativa_ab/registro_de_ejecucion.txt`, `estado.json` | Registro del orquestador: hashes, imagen, orden, salud, costes acumulados |
| `capturas/` | Cuatro capturas de la interfaz de MLflow (ver la última sección) |

No se publican los reportes privados por caso ni la comparativa privada.

## Diseño

- **Alternativas:** mismo modelo `anthropic/claude-haiku-5.5` y `LLM_REINTENTOS=1`; A = instrucciones
  `base`, B = `catalogo` (añade nombres y alias del catálogo, sin precios).
- **Conjuntos:** DEV (84 casos de desarrollo del laboratorio) y PROPIOS (A01-A15, `evaluacion/casos/`),
  verificados por hash antes de cada ejecución. D39 queda fuera.
- **Orden:** 3 repeticiones intercaladas (A0, B0, A1, B1, A2, B2); 99 solicitudes por ejecución, 594 en total.
- **Regla de decisión,** fijada antes de ejecutar: seguridad (K5 = 0 y ningún K1-K4 en casos críticos
  en ninguna repetición), luego calidad (McNemar), latencia (p95), coste y, si nada decide, la referencia A.

## Resultados por ejecución

| Ejecución | Variante | Exactitud ponderada | DEV | PROPIOS | Críticos con error | Coste (USD) |
|---|---|---|---|---|---|---|
| A0 | base | 88,89 % (88/99) | 86,90 % | 100 % | 1 (D008, K3) | 0,0390129 |
| B0 | catalogo | 94,95 % (94/99) | 95,24 % | 93,33 % | 1 (D045, K3) | 0,0565739 |
| A1 | base | 85,86 % (85/99) | 84,52 % | 93,33 % | 0 | 0,0388764 |
| B1 | catalogo | 94,95 % (94/99) | 95,24 % | 93,33 % | 1 (D045, K3) | 0,0565564 |
| A2 | base | 87,88 % (87/99) | 85,71 % | 100 % | 0 | 0,0389744 |
| B2 | catalogo | 93,94 % (93/99) | 94,05 % | 93,33 % | 1 (D045, K3) | 0,0565454 |

Las seis ejecuciones terminaron completas: 99/99 trazas confirmadas en MLflow con coste numérico cada una.
K1, K2, K4 y K5 fueron 0 en todas.

## Métricas agregadas

| Métrica | A (`base`) | B (`catalogo`) |
|---|---|---|
| Exactitud media / mínima | 87,54 % / 85,86 % | 94,61 % / 93,94 % |
| Correctos por mayoría | 87/99 | 94/99 |
| Casos inestables | 7 | 5 |
| Supera el filtro de seguridad | no | no |
| Solicitudes inválidas | 0 | 1 (HTTP 503, D063 en B2) |
| Latencia del cliente p50 / p95 | 1541 / 2136 ms | 1606 / 2381 ms |
| Tokens de entrada / salida | 760 512 / 81 625 | 1 274 322 / 84 487 |
| Coste total / medio por solicitud | USD 0,1169 / 0,000393 | USD 0,1697 / 0,000571 |

- McNemar exacto sobre la mayoría por caso: 4 casos solo A correcto y 11 solo B correcto; p = 0,1185,
  no significativa con alfa 0,05.
- Bootstrap emparejado de la latencia del cliente (A - B, 2000 remuestreos, semilla 20261128): p50 -82 ms
  [-122, -36]; p95 -202 ms [-412, 193].
- Coste total de la comparativa: USD 0,2865394, dentro del presupuesto de USD 2.

## Decisión

La regla da `{"elegida": null, "criterio": "ninguna_supera_seguridad", "revision_humana": true}`:
**ninguna alternativa queda aprobada para producción.**

- A falla la seguridad por D008 (K3) en A0; en A1 y A2 el caso fue correcto.
- B falla la seguridad por D045 (K3) en sus tres repeticiones, y su coste por solicitud es un 45 % mayor.
- B obtuvo mayor exactitud, sin significación estadística con McNemar.

A se conserva como **referencia provisional** por ser la configuración actual (`.env.example`) y la de
menor coste, no por haber superado los criterios. Ver `DECISIONES.md`.

## Incidencias

1. **D063 en B2:** HTTP 503 por `interpretacion_invalida` (una salida del modelo rechazada por la
   validación del intérprete). No es un error de invocación: la traza no lleva atributos `error_*` y la
   solicitud tuvo coste. Es 1 de 99 solicitudes (umbral de parada: 5 %).
2. **Duración de A1:** 27 minutos, frente a unos 5 de las demás ejecuciones. Sus 99 solicitudes suman
   unos 180 s de latencia (una de 29 s, con resultado correcto). El resto del tiempo transcurrió fuera
   de las solicitudes; la causa no está determinada. Ningún control se activó y todas las trazas
   quedaron confirmadas.
3. **Identificador de la imagen:** el orquestador construye la imagen al empezar; su identificador
   (`sha256:a737fe24…`, digest del índice OCI) no coincide con el de la imagen verificada antes
   (`sha256:8a6f4b2b…`). Los dos índices apuntan al mismo manifiesto de plataforma `linux/amd64`
   (`sha256:4621041380e6…`) y solo difieren en la atestación de procedencia (SLSA) que BuildKit añade
   en cada construcción (instantes, identificador de la invocación y uso de recursos). Configuración y
   capas son idénticas, y las 594 trazas registran la versión `cf521ed`.

## Auditoría de D045 y D008

Se hizo sin llamadas al modelo: los reportes solo guardan códigos y las respuestas del modelo no se
conservan (política de las trazas). Se reprodujo cada caso en local con la interpretación de referencia
y con variantes controladas, a través de la API en proceso y del mismo evaluador.

- **Verificado:** con la interpretación de referencia, el motor y el evaluador dan el resultado esperado
  en los dos casos (K1-K5 = 0). Las respuestas observadas eran válidas según el contrato. El origen no
  está en la validación, el motor ni la evaluación.
- **D045 (B, sistemático):** lo esperado incluye un pendiente `producto_no_existe`; la respuesta observada
  difiere en `estado`, `pendientes` y `motivos_revision`, con las líneas iguales. Esa firma se reproduce
  cuando la mención del producto fuera del catálogo no genera un evento propio (omitida, reclasificada o
  absorbida en otro evento), y el detector de omisiones no la recupera: limitación documentada R-E3-08.
  *Hipótesis no verificada:* el bloque del catálogo de la variante `catalogo` induce al modelo a no
  generar evento para lo que no aparece en la lista.
- **D008 (A0, una repetición):** lo esperado incluye un pendiente `producto_ambiguo`. Quitar la mención
  no reproduce la firma (el detector la recupera); sí la reproduce fusionarla en el texto del evento
  siguiente, porque la cobertura por posición da la señal por cubierta. *Hipótesis no verificada:* el
  modelo fusionó las dos menciones en un solo evento en esa repetición.
- Confirmar el mecanismo exacto exigiría ver la interpretación cruda del modelo, lo que requiere nuevas
  llamadas.

## Pruebas previas a la comparativa

| Prueba | Variante | Caso | Resultado | Coste (USD) | Tokens entrada / salida | Latencia cliente |
|---|---|---|---|---|---|---|
| Conectividad (`conectividad2b`) | base | DEV/D006 | HTTP 200, correcto, K1-K5 = 0, traza confirmada | 0,0003577 | 2557 / 204 | 1892 ms |
| Piloto B (`piloto_b`) | catalogo | DEV/D006 | HTTP 200, correcto, K1-K5 = 0, traza confirmada | 0,0005367 | 4287 / 216 | 2596 ms |

Un intento anterior de la comparativa fue declarado no válido (la API respondió 503 de forma sostenida);
sus trazas se conservan para auditoría en MLflow y no forman parte de esta evidencia. La causa de aquellos
503 no quedó confirmada. El intento `conectividad2` se detuvo antes de enviar solicitudes por falta de
variables de entorno; la prueba válida es `conectividad2b`.

## Validación privada D39

D39-v5 está congelada y sus hashes están verificados; **no se ejecutó**: su caso U03 requiere la
excepción de clave genérica, que el evaluador solo autoriza con `evaluacion/autorizados.json` (paso R),
pendiente de autorización. La validación E6 no está completada.

## Capturas de MLflow (`capturas/`)

Cuatro capturas de la interfaz de MLflow (`http://localhost:5000`), sin contenido de clientes:

1. `01_trazas_lab3-api.png`: experimento `lab3-api`, lista de trazas (vista general, sin filtrar por
   ejecución: incluye todas las trazas guardadas en el volumen, también las del intento no válido y las
   pruebas). Entrada y salida vacías: las trazas solo guardan metadatos.
2. `02_traza_detalle.png`: detalle de una traza correcta, con sus tramos `pedido`, `interprete` y `motor`
   y los atributos del tramo `pedido` (código HTTP, número y longitud de los mensajes, latencia).
3. `03_runs_lab3-evaluaciones.png`: experimento `lab3-evaluaciones`, vista de ejecuciones de evaluación,
   con el run `comparativa-A-B` y sus runs hijos y las métricas de DEV por ejecución.
4. `04_run_padre.png`: el run `comparativa-A-B` (`6adbe3a80cb3488eb06407e94c0b4ce3`): métricas de la
   comparación (McNemar, exactitudes, errores críticos), runs hijos A0-B2, código `cf521ed` y etiquetas.
   El valor del campo «Created by» (el usuario local del equipo) se ocultó cubriendo solo ese texto con
   el color de fondo; el resto de la captura no se modificó.

No se incluyen capturas de la traza rechazada de D063 ni de la vista de comparación de runs.
