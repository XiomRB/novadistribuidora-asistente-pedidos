# NovaDistribuidora: asistente de pedidos

Servicio que convierte los mensajes informales de WhatsApp de las tiendas de barrio en pedidos
estructurados. Un modelo de lenguaje (LangChain + OpenRouter) solo interpreta el lenguaje; un motor
determinista calcula precios, descuentos, totales, crédito, fecha de entrega, estado y motivos de
revisión. Las trazas y las evaluaciones se registran en MLflow.

Este README cubre los requisitos, la configuración, el arranque con Docker Compose, el uso de la API, la
comprobación del estado, el diagnóstico de errores, la persistencia, la parada, las pruebas públicas y la
evaluación de calidad con los casos propios.
Las decisiones de diseño y sus alternativas están en `DECISIONES.md`.

## Requisitos

- Docker Engine 23 o posterior (o Docker Desktop) con Docker Compose v2.24 o posterior.
- Conexión a Internet: OpenRouter para el modelo y, la primera vez, las imágenes base y las
  dependencias de Python.
- Los puertos `8000` (API) y `5000` (MLflow, solo en `127.0.0.1`) libres, o configure otros (ver más abajo).
- Una clave propia de OpenRouter.
- Los cinco archivos de datos del laboratorio (no forman parte del repositorio ni de las imágenes).

Las imágenes funcionan en `linux/amd64` y `linux/arm64`. Las dependencias están fijadas en
`requirements.txt` y las imágenes base, por digest.

## Configuración

1. **Credenciales.** Copie el ejemplo y complete la clave:

   ```bash
   cp .env.example .env
   ```

   - `OPENROUTER_API_KEY`: obligatoria.
   - `LLM_MODELO`: el modelo indicado en `.env.example` (`anthropic/claude-haiku-5.5`).
   - `LLM_INSTRUCCIONES`: variante de instrucciones del intérprete; use el valor de `.env.example` (`base`).

   El archivo `.env` está ignorado por Git y por Docker. Compose lo inyecta en el contenedor de la API
   al arrancar; nunca se copia en la imagen.

2. **Datos.** Coloque en la carpeta `datos/` del repositorio estos cinco archivos:

   ```text
   datos/
   ├── clientes.parquet
   ├── historial_pedidos.parquet
   ├── precios_escala.parquet
   ├── productos.parquet
   └── sinonimos.parquet
   ```

   La carpeta se monta en el contenedor en solo lectura. Los archivos deben ser legibles por cualquier
   usuario (`chmod 644 datos/*.parquet`), porque la API se ejecuta con un usuario sin privilegios.

3. **Opcionales.** Pueden agregarse a `.env`:

   | Variable | Para qué sirve | Valor por defecto |
   |---|---|---|
   | `DATOS_HOST` | otra carpeta de datos | `./datos` |
   | `API_PUERTO` | otro puerto para la API | `8000` |
   | `MLFLOW_PUERTO` | otro puerto para MLflow | `5000` |

   En `.env.example` están además las opciones del intérprete y de MLflow.

## Arranque

```bash
docker compose up -d --build
```

- La primera construcción descarga la imagen base y las dependencias; puede tardar varios minutos.
- La API arranca **sin esperar a MLflow** y responde en pocos segundos.
- MLflow tarda más la primera vez, porque crea su base de datos (hasta unos 2 minutos).
- Mientras tanto, `/health` informa `mlflow_no_disponible`.

## Comprobación

```bash
docker compose ps                     # api y mlflow: "healthy"
curl -s http://localhost:8000/health
```

`/health` responde 200 en todos los casos. El campo `estado` vale `ok`, o `degradado` con el `motivo`:

| Motivo | Significado |
|---|---|
| `conectividad_no_verificada` | Aún no hubo ninguna llamada al modelo. Es el estado normal justo después de arrancar: `/health` nunca llama al proveedor, para no generar coste. Pasa a `ok` con el primer pedido interpretado correctamente. |
| `interprete_no_configurado` | Falta `OPENROUTER_API_KEY` o `LLM_MODELO`. Los pedidos responden 503. |
| `error_al_invocar_modelo` | La última llamada al modelo falló; se recupera sola con la siguiente que funcione. |
| `mlflow_no_disponible` | MLflow no responde. La API sigue atendiendo pedidos; las trazas de ese periodo se descartan. |

Si hay varios problemas a la vez, los motivos aparecen juntos, separados por `; `.

### Diagnóstico de los errores del intérprete

Cuando el modelo no se puede invocar (error HTTP de OpenRouter o del proveedor final, red, DNS, TLS,
timeout) el pedido responde 503 con `Retry-After: 10` y `/health` pasa a `error_al_invocar_modelo`. Una
salida del modelo que no supera la validación también responde 503, con el resultado
`interpretacion_invalida` en la traza.

Para cada error de invocación, la API escribe una línea con campos de una lista blanca:

```bash
docker compose logs api | grep interprete_error
# interprete_error codigo_openrouter=402 http_status=402 origen=openrouter reintentos=0 tipo=APIStatusError
```

| Campo | Significado |
|---|---|
| `origen` | `openrouter`, `proveedor_final` (el error lo informó el proveedor que atendió), `conexion` o `aplicacion` |
| `tipo` | Clase del error del cliente de OpenAI (por ejemplo, `RateLimitError`, `APITimeoutError`) |
| `http_status`, `codigo_openrouter` | Código HTTP y código de error de OpenRouter |
| `proveedor_final` | Proveedor que atendió la solicitud, solo de la lista publicada para el modelo |
| `causa`, `causa_raiz` | En errores de conexión: por ejemplo, `ConnectError` y `gaierror` (DNS) |
| `reintentos`, `retry_after`, `x_should_retry` | Reintentos hechos por el cliente y cabeceras de reintento |

Los mismos campos quedan como atributos `error_*` del tramo `interprete` de la traza en MLflow. Nunca
se registran el mensaje del proveedor, cuerpos, cabeceras de la solicitud, la clave ni contenido del cliente.

Ejemplo de pedido (use un `cliente_id` de sus datos):

```bash
curl -s -X POST http://localhost:8000/v1/pedidos/interpretar \
  -H 'Content-Type: application/json' \
  -d '{"cliente_id": "<cliente_id>", "fecha_hora": "2026-12-07T10:00", "mensajes": ["Buenas, le encargo 2 fardos de frijol negro"]}'
```

### MLflow

- **Interfaz:** `http://localhost:5000`. Solo es accesible desde este equipo.
- **Trazas** (experimento `lab3-api`):
  - Cada pedido deja una traza con los tramos `pedido`, `interprete` y `motor`.
  - Incluye latencias, tokens, el coste informado por OpenRouter, el modelo, la variante y la versión
    del código (el SHA de Git de la construcción).
  - Por defecto solo contiene metadatos: nunca mensajes, `cliente_id`, SKU, cantidades ni importes.
- **Evaluaciones:** experimento `lab3-evaluaciones`, con los runs de las evaluaciones registradas.
- **Confirmación de las trazas:**
  - La API comprueba en segundo plano que cada traza quedó guardada con sus tramos y etiquetas; nunca
    la reenvía, para no duplicarla.
  - Al detenerse registra un resumen: `docker compose logs api | grep "trazas al cerrar"`.
  - `no_confirmadas` indica que la traza no se pudo confirmar a tiempo (por ejemplo, porque MLflow
    acababa de arrancar), no necesariamente que se perdiera.

### Si MLflow se detiene

```bash
docker compose stop mlflow    # la API sigue respondiendo; /health: mlflow_no_disponible
docker compose start mlflow   # /health se recupera solo en unos segundos
```

### Versión registrada

- La construcción guarda el SHA de Git del repositorio (sin copiar `.git` a la imagen), y las trazas lo
  registran como `version`.
- Si el código no proviene de un clon de Git (por ejemplo, una descarga en `.zip`) o `.git` es un
  archivo (worktree o submódulo), la versión es `unknown`.
- Un `APP_VERSION` no vacío en `.env` prevalece sobre el SHA.

### Si faltan los datos

- La API no arranca y el log indica qué archivos faltan: `docker compose logs api`.
- Docker la reinicia con esperas cada vez más largas (hasta un minuto) y `docker compose ps` la
  muestra como `restarting`.
- Basta con colocar los archivos en `datos/`: el siguiente reinicio arranca sin más intervención.

## Persistencia

- Las trazas, los runs y los artefactos de MLflow se guardan en el volumen `novadistribuidora_mlflow_datos`.
- Sobreviven a `docker compose restart`, `stop`/`start`, `down`/`up` y a una nueva construcción.
- **Solo** `docker compose down -v` borra el volumen.

## Parada

```bash
docker compose down        # detiene y elimina los contenedores; conserva MLflow
docker compose down -v     # además borra el volumen de MLflow (trazas y evaluaciones)
```

## Pruebas

Las pruebas públicas no necesitan la clave de OpenRouter, no llaman al modelo y usan datos sintéticos.

1. **Entorno de Python 3.12 con las dependencias fijadas:**

   ```bash
   python3.12 -m venv .venv
   .venv/bin/python -m pip install pip==26.0.1
   .venv/bin/pip install --no-deps -r requirements-dev.txt
   ```

2. **Ejecución:**

   ```bash
   .venv/bin/python -m pytest -q                                      # suite de la CI
   DOCKER_PRUEBAS=1 .venv/bin/python -m pytest -q -m docker tests/docker  # humo con Docker Compose
   ```

La prueba de humo construye la imagen y levanta la API y MLflow en contenedores reales:
- usa datos sintéticos generados en la prueba y no la clave de OpenRouter;
- usa un proyecto de Compose, una imagen y unos puertos propios;
- no toca la pila ni el `.env` del usuario.

## Evaluación de calidad con los casos propios

Reproduce la evaluación de calidad sobre los 15 casos propios públicos (`evaluacion/casos/`), en 3
repeticiones, contra el producto levantado. Usa solo archivos del repositorio y su configuración: no
requiere ningún conjunto privado. No reproduce la comparación histórica de alternativas ni la validación
privada, cuyos resultados y límites están en `evidencia/` y `DECISIONES.md`.

**Requisitos:**

- el producto levantado (`docker compose up -d --build`) con su `.env` y los datos en `datos/` (si están
  en otra carpeta, indíquela también al evaluador con `DATA_DIR`, porque recalcula los importes con ellos);
- el entorno de Python de la sección «Pruebas»;
- el clon sin cambios (el evaluador exige el árbol de Git limpio);
- una carpeta de salida fuera del repositorio.

Envía 45 solicitudes (15 casos x 3 repeticiones) al modelo con su clave de OpenRouter, con un coste por
token (del orden de USD 0,02 con el modelo de `.env.example`). Desde la raíz del repositorio:

```bash
.venv/bin/python -m evaluacion --modo publica --registro evaluacion/registro_publico.json \
  --base-url http://localhost:8000 --timeout 75 --salida-privada ../salida_evaluacion
```

- Antes de enviar nada verifica los hashes de los casos propios y de sus anotaciones (`evaluacion/registro_publico.json`).
- Resultado en una carpeta nueva dentro de `../salida_evaluacion/`, con la fecha y hora de la ejecución,
  el modo y los 7 primeros caracteres del commit (por ejemplo, `20261201-101500_publica_1a2b3c4`):
  - `resumen_publico.json`: por repetición, exactitud, errores críticos K1-K5, inválidos y latencia
    (media, p50 y p95), y el veredicto: cada repetición con al menos 90 % de casos correctos, sin K5 y sin
    K1-K4 en casos críticos;
  - `reporte_privado.json`: el detalle por caso (solo códigos y campos que difieren, sin mensajes ni
    respuestas).
- Termina con el código 0 (aprobado), 1 (no aprobado), 2 (registro, hashes, datos o salida inválidos; sin
  enviar solicitudes) o 3 (árbol de Git con cambios).

**Registro en MLflow** (tokens, coste informado y latencia del servidor, tomados de las trazas de esa
ejecución), con la pila aún en marcha:

```bash
MLFLOW_TRACKING_URI=http://localhost:5000 .venv/bin/python -m evaluacion_mlflow \
  --resumen "$(ls -d ../salida_evaluacion/*_publica_* | sort | tail -n 1)/resumen_publico.json"
```

La expresión entre comillas elige la ejecución más reciente (los nombres empiezan por la fecha y hora).

Crea en el experimento `lab3-evaluaciones` un run llamado `publica-` más los 8 primeros caracteres del id
de la ejecución. Si falta alguna traza o algún coste, lo indica (`costes_completos=false`) y no informa un
coste total.

`CLAUDE.md` describe la arquitectura y las reglas del repositorio.
