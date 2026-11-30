# Comparación A frente a B

Orden de ejecución: A0, B0, A1, B1, A2, B2. Repeticiones por alternativa: 3.

| Métrica | A | B |
|---|---|---|
| Exactitud ponderada media | 87.54 % | 94.61 % |
| Exactitud ponderada mínima | 85.86 % | 93.94 % |
| Exactitud por repetición | 88.89 % · 85.86 % · 87.88 % | 94.95 % · 94.95 % · 93.94 % |
| Correctos por mayoría | 87/99 | 94/99 |
| Casos inestables | 7 | 5 |
| Casos con K1/K2/K3/K4/K5 (suma de repeticiones) | 0/0/1/0/0 | 0/0/3/0/0 |
| Casos críticos con error | 1 | 3 |
| Supera el filtro de seguridad | no | no |
| Inválidos (por código) | ninguno | {"HTTP_503": 1} |
| Latencia cliente p50 / p95 (ms) | 1541 / 2136 | 1606 / 2381 |
| Latencia cliente p50 / p95, solo válidas (ms) | 1541 / 2136 | 1606 / 2381 |
| Latencia servidor p50 / p95 (ms) | 1530 / 2131 | 1602 / 2376 |
| Trazas encontradas / esperadas | 297/297 | 297/297 |
| Trazas con coste informado (de ellas, coste 0) | 297 (0) | 297 (0) |
| Tokens de entrada / salida | 760512 / 81625 | 1274322 / 84487 |
| Coste total (USD) | 0.116864 | 0.169676 |
| Coste medio por solicitud (USD) | 0.000393 | 0.000571 |

McNemar exacto (mayoría de las repeticiones): solo A correcto = 4, solo B correcto = 11, p = 0.1185 (no significativa con alfa 0,05).
Por repetición: r0: 5/11, p = 0.2102; r1: 3/12, p = 0.0352; r2: 5/11, p = 0.2102.
Diferencia de latencia del cliente (A - B), bootstrap emparejado por caso, 2000 remuestreos, semilla 20261128: p50 -82 ms [-122, -36], p95 -202 ms [-412, 193].

Decisión según la regla fijada antes de ejecutar: {"elegida": null, "criterio": "ninguna_supera_seguridad", "revision_humana": true}.

