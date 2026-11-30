# Decisiones

Decisiones principales del asistente de pedidos de NovaDistribuidora, con las alternativas consideradas
y su justificación. La evidencia de la comparación está en `evidencia/` y la arquitectura detallada, en
`CLAUDE.md`.

## 1. El LLM solo interpreta; un motor determinista decide todo lo comercial

- **Decisión:** el modelo produce eventos estructurados (`Interpretacion`: agregar, corregir, quitar,
  precisar, habitual, consultas e instrucciones rechazadas). Un motor en Python, sin LLM, resuelve el
  catálogo y calcula precios, descuentos, subtotales, total, crédito, fecha de entrega, estado y motivos
  de revisión, con `decimal.Decimal`.
- **Alternativas:** que el modelo genere la respuesta completa del contrato; o que calcule los importes
  con instrucciones detalladas.
- **Justificación:**
  - los importes y el estado deben ser exactos y reproducibles, y un modelo no lo garantiza;
  - un mensaje del cliente no puede alterar precios ni condiciones: el modelo no los produce, y las
    órdenes de ese tipo van a `instrucciones_rechazadas`, sin efecto;
  - toda salida del modelo pasa por `validar_interpretacion` (D72): si es inválida se rechaza completa
    con HTTP 503, nunca se procesa a medias;
  - el motor no acepta un SKU sin evidencia en el texto (D45), y el detector de omisiones crea
    pendientes para las menciones que el modelo no cubre.
- **Evidencia:** el motor se probó con interpretaciones de referencia de los 84 casos de desarrollo; los
  errores restantes provienen de la interpretación (ver la sección 8).

## 2. Modelo: `anthropic/claude-haiku-5.5` vía OpenRouter

- **Decisión:** un único modelo, `anthropic/claude-haiku-5.5`, con `temperature=0` y salida estructurada
  por llamada a función (`with_structured_output(method="function_calling")`).
- **Alternativas:** modelos de mayor capacidad y precio; salida estructurada por esquema JSON.
- **Justificación:**
  - la llamada a función es la forma de salida estructurada más compatible entre proveedores;
  - coste bajo y medido: USD 0,000393 por solicitud de media con las instrucciones `base` (USD 0,10 y
    0,50 por millón de tokens de entrada y salida);
  - latencia medida: p50 1,5 s y p95 2,1 s en el cliente;
  - OpenRouter publica cinco proveedores para el modelo, lo que reduce la dependencia de uno solo.
- **Limitación:** no se compararon empíricamente otros modelos; la comparación formal se hizo entre
  instrucciones con el mismo modelo (sección 3).

## 3. Variante de instrucciones: `base` como referencia provisional

- **Comparación:** A = `base` y B = `catalogo` (añade nombres y alias del catálogo, sin precios), con el
  mismo modelo, 3 repeticiones intercaladas sobre DEV (84 casos) y los casos propios (15): 594
  solicitudes, todas con traza y coste confirmados. Comparativa `0c06344a34af47fe964d2ac3f7eb17d9`,
  código `cf521ed`.
- **Regla de decisión,** fijada antes de ejecutar: (1) seguridad: K5 = 0 y ningún K1-K4 en casos críticos
  en ninguna repetición; (2) calidad, si McNemar da p < 0,05; (3) latencia p95, si el intervalo de la
  diferencia excluye 0; (4) coste medio; (5) si nada decide, la referencia. Si ninguna supera la
  seguridad, no hay ganadora y la decisión queda para revisión humana.
- **Resultado: `ninguna_supera_seguridad`.** Ninguna variante queda aprobada para producción.
  - A: exactitud media 87,54 % (mínima 85,86 %); un error crítico (D008, K3) en una de sus tres
    repeticiones; USD 0,000393 por solicitud.
  - B: exactitud media 94,61 % (mínima 93,94 %); el error crítico D045 (K3) se repitió en sus tres
    ejecuciones; USD 0,000571 por solicitud, un 45 % más.
  - McNemar sobre la mayoría por caso: p = 0,1185 (no significativa). Latencia p50 82 ms menor en A
    (intervalo [-122, -36]); en p95 el intervalo incluye 0.
- **Decisión humana:** se conserva A (`base`) como referencia provisional, porque es la configuración
  actual (`.env.example`) y la de menor coste. **No** porque haya superado los criterios: ninguna lo
  hizo. B obtuvo mayor exactitud, con un error crítico sistemático y mayor coste. `.env.example`,
  `compose.yaml` y los valores por defecto no cambian.
- **Alternativa descartada:** modificar la regla una vez vistos los resultados.

## 4. Reintentos, timeouts y controles de coste

- **Intérprete:** `LLM_TIMEOUT_S=30` por intento y `LLM_REINTENTOS=1` (máximo 2), con los reintentos del
  cliente de OpenAI (408, 409, 429, 5xx y errores de conexión, salvo `x-should-retry: false`). Ante un
  fallo, HTTP 503 con `Retry-After: 10` (D18); `/health` nunca llama al proveedor.
- **Alternativas:** sin reintentos (más 503 ante fallos transitorios); más reintentos (más coste y
  latencia en el peor caso: hasta 3 × 30 s).
- **Evaluación:** timeout del evaluador de 75 s, mayor que el máximo del servidor (2 × 30 s), sin
  reintentos del evaluador.
- **Comparativa:** se detiene si `/health` informa `error_al_invocar_modelo` antes o entre ejecuciones;
  si las solicitudes inválidas de una ejecución superan el 5 % (503 incluido); si una traza o su coste no
  se confirman en MLflow antes de la solicitud siguiente (un coste ausente nunca cuenta como 0); si lo
  confirmado más una reserva de 2 veces el mayor coste individual llega a USD 2; o si MLflow no responde
  en el plazo de confirmación (30 s, lecturas de 10 s). Una ejecución cortada se rechaza y nunca se
  reanuda.
- **Motivo:** un primer intento de la comparativa fue declarado no válido, porque los controles de
  entonces no detuvieron una serie de 503. Sus trazas se conservan para auditoría y no se usan como
  evidencia.

## 5. Privacidad de las trazas de MLflow

- **Decisión:** modo `metadatos` por defecto. Las trazas guardan recuentos, estados, códigos, latencias,
  tokens, coste efectivo de OpenRouter (`None` si no se informa, nunca estimado), modelo, variante y
  versión. Nunca mensajes, `cliente_id`, instrucciones, texto de pendientes, SKU, cantidades, importes ni
  claves.
- **Alternativas:** guardar entrada y salida completas para depurar; no trazar.
- **Justificación:** los mensajes de clientes son datos personales y no confiables. El modo `completo`
  existe solo con un almacén local, configuración explícita y un conjunto público declarado; nunca para
  el conjunto privado D39. La política se aplica al capturar: sin autorización el contenido no entra en
  el búfer.
- **Consecuencia aceptada:** el análisis posterior de un error no dispone de la interpretación del modelo
  (sección 8).

## 6. Diagnóstico seguro de los errores de invocación

- **Decisión:** ante un fallo al invocar el modelo, se conservan solo campos de una lista blanca:
  `origen` (`aplicacion`, `openrouter`, `proveedor_final`, `conexion`), `tipo`, `http_status`,
  `codigo_openrouter`, `proveedor_final`, `causa`, `causa_raiz`, `reintentos`, `retry_after`,
  `x_should_retry` y `error_en_cuerpo_200`. Van a una línea WARNING `interprete_error` del log y a los
  atributos `error_*` de la traza.
- **Alternativas:** no registrar nada (como antes: el código del proveedor se perdía); registrar el
  mensaje del proveedor o subir el nivel de log de `httpx`/`openai`.
- **Justificación:** sin estos datos no se pudo diagnosticar la serie de 503 del primer intento. El
  mensaje del proveedor, `metadata.raw` y `flagged_input` pueden reflejar contenido del cliente, por eso
  nunca se guardan. Los códigos textuales y el proveedor final solo se aceptan de listas cerradas; un
  fallo del propio diagnóstico se descarta y la respuesta no cambia.

## 7. Limitación aceptada R-E3-08

El detector de omisiones no marca la jerga sin el sustantivo del grupo, los productos fuera del catálogo
ni los errores en las marcas. Ampliarlo con listas de palabras se descartó por el riesgo de crear
pendientes falsos. Su efecto se observa en D045 (sección 8).

## 8. Incidencias D045 y D008

- **Verificado:** con la interpretación de referencia, el motor y el evaluador dan el resultado esperado
  en los dos casos. Las respuestas observadas eran válidas según el contrato. El origen está en la
  interpretación del modelo, combinada con reglas conocidas del detector de omisiones; no en la
  validación, el motor ni la evaluación.
- **D045** (B, en sus tres repeticiones): falta el pendiente `producto_no_existe` de un producto fuera
  del catálogo. La firma observada se reproduce cuando esa mención no genera un evento propio, y el
  detector no la recupera por R-E3-08. *Hipótesis no verificada:* el bloque del catálogo de B induce al
  modelo a no generar evento para lo que no aparece en la lista.
- **D008** (A, solo en A0): falta un pendiente `producto_ambiguo`. Quitar la mención no reproduce la
  firma; fusionarla en el texto del evento siguiente sí, por la cobertura por posición. *Hipótesis no
  verificada:* el modelo fusionó las dos menciones en esa repetición.
- **Pendiente:** confirmar el mecanismo exige ver la interpretación cruda, con nuevas llamadas al modelo.
  No se hicieron correcciones.

## 9. Identidad de la imagen Docker

- **Hecho:** con el almacén de imágenes containerd, el identificador de la imagen es el digest de su
  índice OCI, que incluye una atestación de procedencia (SLSA) con instantes de la construcción. Cada
  construcción produce un identificador distinto aunque el contenido sea el mismo.
- **Decisión:** identificar la imagen por el digest del manifiesto de plataforma. Para la comparativa,
  `linux/amd64` = `sha256:4621041380e6…`, el mismo en la imagen verificada antes (`8a6f4b2b…`) y en la que
  construyó el orquestador (`a737fe24…`): configuración y capas idénticas.
- **Alternativa:** construir sin atestaciones (`--provenance=false`); no se aplicó para no cambiar la
  configuración evaluada.

## 10. Trazabilidad entre el código evaluado y la entrega

- La comparativa y las pruebas de conectividad se ejecutaron con el código `cf521ed2da4015a751a5859b1a1887074bac14bf`;
  las 594 trazas registran esa versión.
- Los cambios posteriores son de documentación, evidencia y pruebas (`README.md`, `DECISIONES.md`,
  `evidencia/`, `tests/`) y el modo `publica` del evaluador (sección 13), que no cambia los modos usados en
  la comparativa; no tocan `app/`, `Dockerfile`, `requirements.txt` ni `compose.yaml`.
- El tag `entrega-lab3` apuntará a un commit posterior de `main`. Comprobación:
  `git diff cf521ed entrega-lab3 -- app/ Dockerfile requirements.txt compose.yaml docker/` debe estar vacío.

## 11. Coincidencias estructurales entre los casos propios y las respuestas de desarrollo

- **Contexto:** la prueba local D43 (`test_sin_respuestas_esperadas`) busca, como texto literal, la
  serialización de cada respuesta esperada de los casos de desarrollo (y de su lista de líneas) en todos
  los archivos versionables. Los casos propios usan el mismo formato, como exige el enunciado.
- **Hallazgo:** seis coincidencias, todas en `evaluacion/casos/propios.jsonl`:
  - A13 con D002, D038, D066, D069 y D083 (la respuesta completa): son los cinco casos de desarrollo
    `fuera_de_alcance`, y esa respuesta admite una única forma según el contrato (sin líneas,
    sustituciones, pendientes ni motivos; total 0 y fecha nula). Cualquier caso propio de ese tipo la
    reproduce. Los mensajes no comparten ninguna secuencia de 4 palabras.
  - A10 con D016 (solo la lista de líneas, de una línea): los dos piden el mismo producto en la misma
    cantidad, y la línea se calcula igual con el catálogo (precio único, sin descuento). El resto de la
    respuesta difiere (estado, pendientes y fecha) y los mensajes no comparten ninguna secuencia de 3 o 4
    palabras. Esa misma combinación de producto y cantidad aparece en otros dos casos de desarrollo.
- **Por qué no son filtraciones:** son coincidencias estructurales, no copias. La respuesta de A13 es la
  única que el contrato admite para `fuera_de_alcance`, así que no revela nada que el enunciado no fije. La
  línea de A10 se deriva del producto, la cantidad y el catálogo; solo indica que un caso de desarrollo pide
  esa combinación, que además figura en otros dos. Ninguna permite reconstruir un mensaje ni una respuesta
  específica, y la otra mitad de D43 (ningún mensaje de desarrollo copiado) pasa sin excepciones.
- **Decisión:** la prueba reconoce la respuesta canónica `fuera_de_alcance` por su estructura (nunca por
  el id del caso) y admite solo la coincidencia A10–D016 en una lista cerrada (archivo, caso propio, caso
  de desarrollo y campo exactos; huella única en ese campo; respuesta completa distinta; mensajes sin
  secuencias de 4 palabras en común).
- **Pruebas sintéticas de regresión** (`tests/unit/test_no_publicacion_respuestas.py`, con datos
  inventados): comprueban que las copias reales siguen fallando (respuestas completas `confirmado` y
  `requiere_revision`, listas de varias líneas, `fuera_de_alcance` no canónico) y que las excepciones no
  valen en otro archivo, caso o campo ni ocultan otras coincidencias. Se mantienen porque corren en la CI,
  a diferencia de D43 con los casos reales, y así impiden que un cambio futuro de la lógica o una
  ampliación de la lista cerrada debilite la detección sin que se note.
- **Alternativa descartada:** cambiar A10 o A13. A13 no puede evitar la respuesta canónica sin dejar de
  cubrir ese estado, y cualquier cambio alteraría los hashes fijados y dejaría la comparativa sin
  correspondencia con el conjunto entregado.
- **Por qué no se detectó antes:** estas pruebas requieren los casos de desarrollo y no corren en la CI;
  la auditoría local de referencia queda como control interno obligatorio antes del tag (ver `CLAUDE.md`).

## 12. Validación privada D39: pendiente

- D39-v5 está congelada (10 casos) y sus hashes están verificados.
- **No se ejecutó.** Su caso U03 requiere la excepción de clave genérica, que el evaluador solo autoriza
  con los hashes registrados en `evaluacion/autorizados.json` (paso R), pendiente de autorización. Sin ese
  archivo la verificación previa la rechaza sin enviar solicitudes, y no se usaron vías alternativas.
- La validación E6 (casos propios y D39, 3 repeticiones, 90 % por repetición, K5 = 0 y sin errores
  críticos) **no está completada**.

## 13. Reproducibilidad de la evaluación: modo `publica`

- **Problema:** todos los modos previos del evaluador (E3, E6 y la comparación) exigen, además de los casos
  propios, un conjunto que no está en el repositorio: las anotaciones de los casos de desarrollo, que
  contienen fragmentos de esos mensajes y por eso no se versionan (D43), o el conjunto privado D39. Un
  tercero no podía reproducir ninguna evaluación de calidad, y el enunciado pide que el README explique
  cómo hacerlo.
- **Decisión:** un modo `publica` en el evaluador existente, que exige solo el rol `validacion_publica`,
  con un registro versionado (`evaluacion/registro_publico.json`, los mismos hashes de los casos propios
  que la comparativa). Rechaza cualquier otro rol en ese registro. Corre 3 repeticiones (45 solicitudes)
  con la clave del docente.
- **Qué reproduce:** con los mecanismos existentes, sin métricas nuevas ni umbrales distintos: exactitud
  por repetición, K1-K5, inválidos, clasificación y texto, latencia del cliente (media, p50 y p95) y el
  veredicto por conjunto de E6 (90 % en cada repetición, K5 = 0 y sin K1-K4 en casos críticos). Con
  `evaluacion_mlflow`: tokens, coste informado (nunca estimado) y latencia del servidor, en un run propio
  (`publica-<id>`), separado de la comparativa A/B.
- **Qué no reproduce:** E3 (requiere los casos de desarrollo y un conjunto de ajuste), E6 (requiere D39),
  la comparación de alternativas (McNemar, inestabilidad, bootstrap y regla de decisión, que necesitan los
  casos de desarrollo y dos alternativas) ni D39. Sus resultados históricos están en `evidencia/` y en las
  secciones 3 y 12; su conclusión (`ninguna_supera_seguridad`) no cambia.
- **Alcance:** con 15 casos, el veredicto es una comprobación reproducible del producto entregado, no una
  estimación comparable a la de 99 casos de la comparativa. La prueba `-m openrouter` sigue siendo solo
  una prueba de humo con tres casos sintéticos.
- **Alternativas descartadas:** declarar los casos propios con dos roles para usar los modos previos (un
  veredicto sin sentido) y versionar las anotaciones de desarrollo (contienen fragmentos de esos mensajes).
