#!/usr/bin/env bash
# Comparación A/B del hito 4 (A0, B0, A1, B1, A2, B2) contra la pila de Compose, con controles de parada.
#
# Uso: scripts/comparativa_ab.sh ENV_A ENV_B SALIDA
#   ENV_A, ENV_B: archivos de entorno de la API (como `.env`), idénticos salvo `LLM_INSTRUCCIONES`.
#   SALIDA: carpeta nueva, fuera del repositorio (si existe, no empieza; nunca se reanuda).
# Requiere: árbol de Git limpio, `datos/` con los cinco parquet, EVAL_DEV_PATH y EVAL_DEV_ANOTACIONES_PATH.
#
# La lógica y los controles (salud antes de cada ejecución, umbral del 5 % de inválidas con el 503 incluido,
# presupuesto de USD 2 con cada traza confirmada antes de la siguiente solicitud) están en `evaluacion_mlflow/orquestador.py`.
# Códigos: 0 completa, 2 argumentos o salida, 3 árbol no limpio, 4 detenida por un control.
set -euo pipefail
[ $# -eq 3 ] || { echo "uso: scripts/comparativa_ab.sh ENV_A ENV_B SALIDA"; exit 2; }
RAIZ=$(cd "$(dirname "$0")/.." && pwd)
cd "$RAIZ"
exec "$RAIZ/.venv/bin/python" -m evaluacion_mlflow.orquestador --env-a "$1" --env-b "$2" --salida "$3" \
  --presupuesto-usd "${PRESUPUESTO_USD:-2}"
