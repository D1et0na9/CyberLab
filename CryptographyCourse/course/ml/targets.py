"""Генерация y-таргета для обучения модели прогресса.

Гибрид трёх сигналов:
  - similarity: насколько фичи пользователя похожи на медианы excellent-архетипа
  - coverage:   доля leaf-секций, которые пользователь хоть раз посмотрел
  - engagement: нормализованная сумма глубины (scroll + playground + questions)

Веса: 0.5 / 0.3 / 0.2. Итог в [0, 1].

Это «слабая разметка» (weak supervision) — таргет вычислен по правилам,
а градиентный бустинг учится сглаживать его и подтягивать веса фичей.
"""
from __future__ import annotations

import math
import statistics

from .features import FEATURE_ORDER, UserData, extract_features


W_SIMILARITY = 0.5
W_COVERAGE = 0.3
W_ENGAGEMENT = 0.2


def compute_excellent_medians(all_features: list[dict]) -> dict[str, float]:
    """Медианы фичей по excellent-юзерам."""
    medians = {}
    for k in FEATURE_ORDER:
        vals = [f[k] for f in all_features if f.get('_archetype') == 'excellent']
        medians[k] = statistics.median(vals) if vals else 1.0
    return medians


def compute_feature_scales(all_features: list[dict]) -> dict[str, float]:
    """Робастный масштаб (90-й перцентиль) — для нормализации similarity."""
    scales = {}
    for k in FEATURE_ORDER:
        vals = sorted(f[k] for f in all_features)
        if not vals:
            scales[k] = 1.0
            continue
        idx = max(0, int(len(vals) * 0.9) - 1)
        p90 = vals[idx]
        scales[k] = p90 if p90 > 1e-6 else 1.0
    return scales


def similarity_to_excellent(features: dict, medians: dict, scales: dict) -> float:
    """1 - нормализованное евклидово расстояние до медиан excellent.
    Клипаем разницу: если юзер ВЫШЕ медианы по фиче, считаем это бонусом
    (расстояние 0), иначе штрафом."""
    squared = 0.0
    for k in FEATURE_ORDER:
        diff = max(0.0, medians[k] - features[k])
        normalized = diff / scales[k] if scales[k] else 0.0
        squared += normalized * normalized
    dist = math.sqrt(squared / len(FEATURE_ORDER))
    return max(0.0, min(1.0, 1.0 - dist))


def coverage_score(data: UserData) -> float:
    """Доля уникальных leaf-секций, которые юзер хоть раз открыл."""
    if not data.leaf_section_ids:
        return 0.0
    visited = {e.section_id for e in data.events
               if e.event_type == 'section_view' and e.section_id}
    return len(visited & set(data.leaf_section_ids)) / len(data.leaf_section_ids)


def engagement_score(features: dict, scales: dict) -> float:
    """Нормализованная композиция глубины: scroll * (playground+questions+pairs).
    Делает разницу между «прошёл по верхам» и «реально работал»."""
    scroll_norm = features['avg_scroll_depth'] / 100.0
    pg_norm = min(features['playground_runs'] / max(scales['playground_runs'], 1), 1.0)
    q_norm = min(features['question_count'] / max(scales['question_count'], 1), 1.0)
    pairs_norm = min(features['encrypt_decrypt_pairs'] / max(scales['encrypt_decrypt_pairs'], 1), 1.0)
    depth_factor = (pg_norm + q_norm + pairs_norm) / 3.0
    return max(0.0, min(1.0, 0.5 * scroll_norm + 0.5 * depth_factor))


def compute_target(features: dict, data: UserData,
                   medians: dict, scales: dict) -> float:
    sim = similarity_to_excellent(features, medians, scales)
    cov = coverage_score(data)
    eng = engagement_score(features, scales)
    target = W_SIMILARITY * sim + W_COVERAGE * cov + W_ENGAGEMENT * eng
    return max(0.0, min(1.0, target))
