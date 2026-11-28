#!/usr/bin/env bash
# Comparación A/B del hito 4: 3 repeticiones intercaladas (A0, B0, A1, B1, A2, B2) contra la pila de Compose.
#
# Uso: scripts/comparativa_ab.sh ENV_A ENV_B SALIDA
#   ENV_A, ENV_B: archivos de entorno de la API (como `.env`), idénticos salvo `LLM_INSTRUCCIONES`.
#   SALIDA: carpeta fuera del repositorio para los reportes (se crea con permisos 700).
# Requiere: árbol de Git limpio, `datos/` con los cinco parquet, EVAL_DEV_PATH y EVAL_DEV_ANOTACIONES_PATH.
#
# Misma imagen para todas las ejecuciones (se construye una vez; cada ejecución se comprueba contra su id),
# el mismo MLflow, el mismo registro de conjuntos, timeout de 75 s y peticiones secuenciales.
# Se detiene (código 4) si el coste informado acumulado alcanza PRESUPUESTO_USD (2 por defecto) o si una
# ejecución supera el 5 % de errores de infraestructura (conexión, timeout o HTTP 5xx distinto de 503).
# Nunca muestra el contenido de los archivos de entorno.
set -euo pipefail
ENV_A=$1; ENV_B=$2; SALIDA=$3
PRESUPUESTO_USD=${PRESUPUESTO_USD:-2}
RAIZ=$(cd "$(dirname "$0")/.." && pwd)
PY="$RAIZ/.venv/bin/python"
cd "$RAIZ"
[ -z "$(git status --porcelain)" ] || { echo "ARBOL_NO_LIMPIO"; exit 3; }
: "${EVAL_DEV_PATH:?}" "${EVAL_DEV_ANOTACIONES_PATH:?}"
export MLFLOW_TRACKING_URI="${MLFLOW_TRACKING_URI:-http://localhost:${MLFLOW_PUERTO:-5000}}"
sin_variante() { grep -v '^[[:space:]]*LLM_INSTRUCCIONES=' "$1" | grep -v '^[[:space:]]*#' | grep -v '^[[:space:]]*$' | sort; }
cmp -s <(sin_variante "$ENV_A") <(sin_variante "$ENV_B") || { echo "ENTORNOS_DISTINTOS_ADEMAS_DE_LA_VARIANTE"; exit 2; }
mkdir -p -m 700 "$SALIDA/ejecuciones"
REGISTRO="$SALIDA/registro_de_ejecucion.txt"
{
  echo "git=$(git rev-parse HEAD)"
  echo "inicio=$(date -Iseconds)"
  sha256sum evaluacion/registro_comparativa.json evaluacion/casos/* "$EVAL_DEV_PATH" "$EVAL_DEV_ANOTACIONES_PATH" datos/*.parquet
} >> "$REGISTRO"
API_ENV_FILE="$ENV_A" docker compose build api
IMAGEN=$(docker image inspect --format '{{.Id}}' "${API_IMAGEN:-novadistribuidora-api:local}")
echo "imagen=$IMAGEN" >> "$REGISTRO"
API_ENV_FILE="$ENV_A" docker compose up -d --no-build mlflow
esperar_salud() {
  for _ in $(seq 1 120); do
    salud=$(curl -s --max-time 2 "http://localhost:${API_PUERTO:-8000}/health" || true)
    if [ -n "$salud" ] && ! grep -q 'mlflow_no_disponible\|mlflow_no_configurado\|interprete_no_configurado' <<<"$salud"; then return 0; fi
    sleep 2
  done
  echo "SALUD_NO_DISPONIBLE"; exit 4
}
for rep in 0 1 2; do
  for alt in A B; do
    env_file=$ENV_A; [ "$alt" = B ] && env_file=$ENV_B
    API_ENV_FILE="$env_file" docker compose up -d --no-build --force-recreate api
    esperar_salud
    contenedor=$(docker compose ps -q api)
    [ "$(docker inspect --format '{{.Image}}' "$contenedor")" = "$IMAGEN" ] || { echo "IMAGEN_DISTINTA"; exit 4; }
    variante=$(docker exec "$contenedor" sh -c 'printf %s "${LLM_INSTRUCCIONES:-base}"')
    echo "ejecucion=$alt$rep variante=$variante inicio=$(date -Iseconds)" >> "$REGISTRO"
    "$PY" -m evaluacion --modo comparacion --alternativa "$alt" --repeticion "$rep" --registro evaluacion/registro_comparativa.json \
      --base-url "http://localhost:${API_PUERTO:-8000}" --timeout 75 --salida-privada "$SALIDA/ejecuciones"
    echo "ejecucion=$alt$rep fin=$(date -Iseconds)" >> "$REGISTRO"
    "$PY" - "$SALIDA/ejecuciones" "$PRESUPUESTO_USD" <<'PYEOF'
import json, sys
from pathlib import Path
from evaluacion_mlflow.comparativa import costes
rutas = sorted(Path(sys.argv[1]).glob("*/resumen_publico.json"))
ultimo = json.loads(rutas[-1].read_text(encoding="utf-8")) if rutas else None
c = costes(rutas, espera_s=30)
gastado = sum((a["coste_total_usd"] if a["coste_total_usd"] is not None else a["coste_parcial_usd"]) or 0 for a in c["alternativas"].values())
infra = sum(n for b in ultimo["conjuntos"].values() for r in b["resumenes"] for k, n in r["invalidos"].items()
            if k in ("CONEXION", "TIMEOUT") or (k.startswith("HTTP_5") and k != "HTTP_503"))
casos = sum(r["casos"] for b in ultimo["conjuntos"].values() for r in b["resumenes"])
print(f"control: coste_informado_acumulado_usd={gastado:.6f} errores_infraestructura={infra}/{casos} incidencias={c['incidencias']}")
sys.exit(4 if gastado >= float(sys.argv[2]) or infra * 20 > casos else 0)
PYEOF
  done
done
echo "fin=$(date -Iseconds)" >> "$REGISTRO"
echo "COMPLETA"
