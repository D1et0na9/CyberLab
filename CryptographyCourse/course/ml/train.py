"""Обучение модели прогресса на synthetic-юзерах.

Алгоритм: GradientBoostingRegressor. Выбран потому что:
  - 13 фичей × ~167 примеров — масштаб, где бустинг бьёт нейросети;
  - на выходе есть feature_importances_ (нужно для UI «что влияет на оценку»);
  - инференс <1мс, файл ~100КБ, без зависимостей рантайма (только sklearn);
  - детерминированный — у одних и тех же метрик одинаковый процент.
"""
from __future__ import annotations

import json
from pathlib import Path

import joblib
import numpy as np
from sklearn.ensemble import GradientBoostingRegressor

from .features import FEATURE_ORDER, extract_features, features_to_vector, load_user_data
from .targets import (
    compute_excellent_medians,
    compute_feature_scales,
    compute_target,
)


ARTIFACTS_DIR = Path(__file__).resolve().parent / 'artifacts'
MODEL_PATH = ARTIFACTS_DIR / 'progress_model.pkl'
STATS_PATH = ARTIFACTS_DIR / 'feature_stats.json'


def _archetype_of(username: str) -> str | None:
    """synth_<archetype>_NNN -> archetype, иначе None."""
    if not username.startswith('synth_'):
        return None
    rest = username[len('synth_'):]
    return rest.split('_', 1)[0] if '_' in rest else None


def collect_training_data(users):
    """Извлекаем фичи + UserData для всех юзеров."""
    feats: list[dict] = []
    user_datas = []
    archetypes = []
    for u in users:
        data = load_user_data(u)
        if not data.events:
            continue
        f = extract_features(data)
        f['_archetype'] = _archetype_of(u.username) or 'unknown'
        feats.append(f)
        user_datas.append(data)
        archetypes.append(f['_archetype'])
    return feats, user_datas, archetypes


def train_and_save(users, log=print) -> dict:
    feats, user_datas, archetypes = collect_training_data(users)
    if not feats:
        raise RuntimeError('Нет данных для обучения. Запусти seed_users.')

    medians = compute_excellent_medians(feats)
    scales = compute_feature_scales(feats)

    y = np.array([
        compute_target(f, d, medians, scales)
        for f, d in zip(feats, user_datas)
    ])
    X = np.array([features_to_vector(f) for f in feats])

    model = GradientBoostingRegressor(
        n_estimators=200,
        max_depth=4,
        learning_rate=0.05,
        subsample=0.8,
        random_state=42,
    )
    model.fit(X, y)

    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    joblib.dump(model, MODEL_PATH)

    importances = dict(zip(FEATURE_ORDER, [float(v) for v in model.feature_importances_]))
    stats = {
        'feature_order': FEATURE_ORDER,
        'medians': {k: float(medians[k]) for k in FEATURE_ORDER},
        'scales': {k: float(scales[k]) for k in FEATURE_ORDER},
        'feature_importances': importances,
        'training_size': int(len(y)),
        'archetype_counts': {a: archetypes.count(a) for a in set(archetypes)},
        'target_mean': float(y.mean()),
        'target_std': float(y.std()),
        'train_r2': float(model.score(X, y)),
    }
    STATS_PATH.write_text(json.dumps(stats, indent=2, ensure_ascii=False),
                          encoding='utf-8')

    log(f'Trained on {len(y)} users. R2={stats["train_r2"]:.3f}, '
        f'mean target={stats["target_mean"]:.3f}')
    log('Top-5 feature importances:')
    top = sorted(importances.items(), key=lambda x: -x[1])[:5]
    for k, v in top:
        log(f'  {k:>24}: {v:.3f}')
    log(f'Saved: {MODEL_PATH}')
    log(f'Saved: {STATS_PATH}')
    return stats
