"""Estadística mínima para la calibración (Python puro, sin dependencias).

* :func:`auc` — área bajo la curva ROC como estadístico U de Mann-Whitney:
  la probabilidad de que un positivo puntúe más que un negativo (los empates
  cuentan 1/2).
* :func:`cluster_bootstrap` — intervalos por remuestreo de conglomerados. Los
  puntos cercanos no son independientes (las plantas se agrupan alrededor de
  las mismas subestaciones), así que se remuestrean celdas espaciales enteras
  en lugar de puntos sueltos: el intervalo sale más ancho y más honesto.
* :func:`auc_replicas` — las mismas réplicas, para la AUC, sin reordenar en cada una.
* :func:`fit_nonneg_logistic` — regresión logística con coeficientes no
  negativos: cada criterio solo puede sumar a favor de la parcela, como en el
  motor, y los coeficientes normalizados son directamente pesos.
"""

from __future__ import annotations

import math
import random
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Sequence
from functools import lru_cache
from itertools import accumulate
from operator import mul


def auc(pos: Sequence[float], neg: Sequence[float]) -> float:
    """AUC de Mann-Whitney (empates = 1/2). ``nan`` si falta alguna clase."""
    n1, n0 = len(pos), len(neg)
    if not n1 or not n0:
        return math.nan
    values = sorted([(v, 1) for v in pos] + [(v, 0) for v in neg], key=lambda t: t[0])
    rank_sum_pos = 0.0
    i, n = 0, len(values)
    while i < n:
        j = i
        while j + 1 < n and values[j + 1][0] == values[i][0]:
            j += 1
        avg_rank = (i + j) / 2.0 + 1.0  # rangos desde 1; empates = rango medio
        rank_sum_pos += avg_rank * sum(values[k][1] for k in range(i, j + 1))
        i = j + 1
    return (rank_sum_pos - n1 * (n1 + 1) / 2.0) / (n1 * n0)


def auc_labels(scores: Sequence[float], labels: Sequence[int]) -> float:
    """AUC a partir de puntuaciones y etiquetas 1/0 paralelas."""
    pos = [s for s, y in zip(scores, labels, strict=True) if y]
    neg = [s for s, y in zip(scores, labels, strict=True) if not y]
    return auc(pos, neg)


def quantile(sorted_values: Sequence[float], q: float) -> float:
    """Cuantil con interpolación lineal sobre una lista ya ordenada."""
    if not sorted_values:
        return math.nan
    pos = (len(sorted_values) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    if lo == hi:
        return float(sorted_values[lo])
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def cluster_bootstrap(
    items: Sequence,
    clusters: Sequence,
    statistic: Callable[[list], float],
    n_boot: int = 1000,
    seed: int = 0,
    alpha: float = 0.05,
) -> tuple[float, float]:
    """Intervalo percentil ``(1 - alpha)`` de ``statistic`` remuestreando
    conglomerados completos con reemplazo. Las réplicas que dan ``nan`` (p. ej.
    sin positivos) se descartan."""
    groups: dict = defaultdict(list)
    for item, c in zip(items, clusters, strict=True):
        groups[c].append(item)
    keys = sorted(groups, key=str)
    if not keys:
        return math.nan, math.nan
    rng = random.Random(seed)
    stats: list[float] = []
    for _ in range(n_boot):
        sample: list = []
        for _k in keys:
            sample.extend(groups[keys[rng.randrange(len(keys))]])
        s = statistic(sample)
        if not math.isnan(s):
            stats.append(s)
    return interval(stats, alpha)


def interval(replicas: Sequence[float], alpha: float = 0.05) -> tuple[float, float]:
    """Intervalo percentil de unas réplicas; las que dan ``nan`` no cuentan."""
    values = sorted(v for v in replicas if not math.isnan(v))
    return quantile(values, alpha / 2.0), quantile(values, 1.0 - alpha / 2.0)


@lru_cache(maxsize=8)
def _resamples(n: int, n_boot: int, seed: int) -> list[list[int]]:
    """Cuántas veces sale cada celda en cada réplica: los sorteos de :func:`cluster_bootstrap`."""
    rng = random.Random(seed)
    out = []
    for _ in range(n_boot):
        times = [0] * n
        for _k in range(n):
            times[rng.randrange(n)] += 1
        out.append(times)
    return out


def auc_replicas(
    scores: Sequence[float],
    labels: Sequence[int],
    clusters: Sequence,
    n_boot: int = 1000,
    seed: int = 0,
) -> list[float]:
    """AUC de cada réplica de :func:`cluster_bootstrap`: mismos sorteos y mismos valores.

    Se ordena una sola vez. Una réplica repite celdas enteras, así que basta con contar
    cuántos negativos, con sus repeticiones, quedan por debajo de cada positivo. Dos
    puntuaciones de los mismos puntos dan réplicas emparejadas, que se pueden restar.
    """
    index = {c: i for i, c in enumerate(sorted(set(clusters), key=str))}
    items = list(zip(scores, labels, (index[c] for c in clusters), strict=True))
    neg = sorted((s, c) for s, y, c in items if not y)
    pos = [(s, c) for s, y, c in items if y]
    ordered = [s for s, _ in neg]
    below = [bisect_left(ordered, s) for s, _ in pos]  # negativos por debajo…
    upto = [bisect_right(ordered, s) for s, _ in pos]  # … y también los que empatan
    neg_cells, pos_cells = [c for _, c in neg], [c for _, c in pos]
    out = []
    for times in _resamples(len(index), n_boot, seed):
        total = [0, *accumulate(map(times.__getitem__, neg_cells))]
        weight = list(map(times.__getitem__, pos_cells))
        n1, n0 = sum(weight), total[-1]
        if not n1 or not n0:
            out.append(math.nan)
            continue
        twice = sum(map(mul, weight, map(total.__getitem__, below)))  # 2·victorias + empates
        twice += sum(map(mul, weight, map(total.__getitem__, upto)))
        out.append(twice / 2 / (n1 * n0))
    return out


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


def fit_nonneg_logistic(
    X: Sequence[Sequence[float]],
    y: Sequence[int],
    l2: float = 1e-3,
    max_epochs: int = 3000,
    tol: float = 1e-7,
) -> tuple[float, list[float]]:
    """Regresión logística ``p = σ(b0 + Σ βk·xk)`` con ``βk ≥ 0``.

    Descenso por coordenadas con pasos de mayorización (la curvatura de la
    logística está acotada por 1/4), que garantiza que la pérdida no sube en
    ningún paso; el término ``l2`` (sin penalizar el intercepto) estabiliza el
    ajuste cuando dos criterios están muy correlacionados. Devuelve
    ``(intercepto, coeficientes)``.
    """
    n = len(y)
    if n == 0:
        raise ValueError("sin datos")
    d = len(X[0])
    beta = [0.0] * d
    prev = sum(y) / n
    b0 = math.log(prev / (1 - prev)) if 0 < prev < 1 else 0.0
    eta = [b0] * n
    cols = [[row[k] for row in X] for k in range(d)]
    # Cotas de curvatura por coordenada (constantes): Σx²/(4n) + l2.
    h = [sum(x**2 for x in col) / (4.0 * n) + l2 for col in cols]
    h0 = 0.25

    def residuals(eta: list[float]) -> list[float]:  # σ(e) − t, sin llamar por fila
        exp = math.exp
        return [
            (1.0 / (1.0 + exp(-e)) if e >= 0 else (z := exp(e)) / (1.0 + z)) - t
            for e, t in zip(eta, y, strict=True)
        ]

    for _ in range(max_epochs):
        resid = residuals(eta)
        step0 = -(sum(resid) / n) / h0
        if step0:
            b0 += step0
            eta = [e + step0 for e in eta]
            resid = residuals(eta)
        max_step = abs(step0)
        for k in range(d):
            g = sum(map(mul, resid, cols[k])) / n + l2 * beta[k]
            new = max(0.0, beta[k] - g / h[k])
            delta = new - beta[k]
            if delta:
                beta[k] = new
                eta = [e + delta * x for e, x in zip(eta, cols[k], strict=True)]
                resid = residuals(eta)
                max_step = max(max_step, abs(delta))
        if max_step < tol:
            break
    return b0, beta


def log_loss(X: Sequence[Sequence[float]], y: Sequence[int], b0: float, beta: Sequence[float]):
    """Pérdida logística media (útil en tests y diagnósticos)."""
    total = 0.0
    for row, t in zip(X, y, strict=True):
        p = _sigmoid(b0 + sum(b * x for b, x in zip(beta, row, strict=True)))
        p = min(max(p, 1e-12), 1 - 1e-12)
        total -= t * math.log(p) + (1 - t) * math.log(1 - p)
    return total / len(y)
