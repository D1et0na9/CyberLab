"""Публичный API ML-модуля: оценка прогресса одного пользователя.

Использование во вьюшке:
    from course.ml.progress import assess
    report = assess(request.user)
    # report.mastery_pct, report.top_drivers, report.daily_activity, report.ai_usage_weeks
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import joblib
import numpy as np

from .features import FEATURE_ORDER, extract_features, features_to_vector, load_user_data
from .train import MODEL_PATH, STATS_PATH


# --- русские названия метрик для UI ----------------------------------------
FEATURE_LABELS = {
    'avg_section_time':       'Время на разделах',
    'avg_scroll_depth':       'Глубина прочтения',
    'linearity_score':        'Последовательность изучения',
    'revisit_ratio':          'Повторные визиты',
    'playground_runs':        'Запуски playground',
    'mode_diversity':         'Разнообразие режимов',
    'key_change_rate':        'Эксперименты с ключом',
    'encrypt_decrypt_pairs':  'Циклы encrypt→decrypt',
    'question_count':         'Вопросы ассистенту',
    'question_context_rate':  'Привязка вопросов к теме',
    'question_depth':         'Глубина вопросов',
    'session_regularity':     'Регулярность сессий',
    'total_time_hours':       'Общее время на платформе',
}


@dataclass
class ProgressReport:
    mastery_pct: int                     # 0..100
    top_drivers: list[dict] = field(default_factory=list)
    daily_activity: list[dict] = field(default_factory=list)   # 84 дня
    ai_usage_weeks: list[dict] = field(default_factory=list)   # 12 недель
    feature_values: dict = field(default_factory=dict)
    model_available: bool = True


# Простой in-process кэш модели — sklearn-объект потокобезопасен на predict.
_MODEL = None
_STATS = None


def _load():
    global _MODEL, _STATS
    if _MODEL is None:
        if not Path(MODEL_PATH).exists() or not Path(STATS_PATH).exists():
            return None, None
        _MODEL = joblib.load(MODEL_PATH)
        _STATS = json.loads(Path(STATS_PATH).read_text(encoding='utf-8'))
    return _MODEL, _STATS


def assess(user, now: datetime | None = None) -> ProgressReport:
    """Главная функция: возвращает полный отчёт для отрисовки в UI."""
    from django.utils import timezone

    if now is None:
        now = timezone.now()

    data = load_user_data(user)
    features = extract_features(data)

    model, stats = _load()
    if model is None:
        return ProgressReport(
            mastery_pct=0,
            model_available=False,
            daily_activity=_daily_activity(data, now),
            ai_usage_weeks=_ai_usage_weeks(data, now),
            feature_values=features,
        )

    if not data.events:
        return ProgressReport(
            mastery_pct=0,
            daily_activity=_daily_activity(data, now),
            ai_usage_weeks=_ai_usage_weeks(data, now),
            feature_values=features,
        )

    X = np.array([features_to_vector(features)])
    raw = float(model.predict(X)[0])
    mastery_pct = int(round(max(0.0, min(1.0, raw)) * 100))

    return ProgressReport(
        mastery_pct=mastery_pct,
        top_drivers=_compute_top_drivers(features, stats),
        daily_activity=_daily_activity(data, now),
        ai_usage_weeks=_ai_usage_weeks(data, now),
        feature_values=features,
    )


def _compute_top_drivers(features: dict, stats: dict) -> list[dict]:
    """Топ-3 фичи по произведению global_importance × относительного отставания.
    Отставание = clamp((median - value) / scale, -1, 1). Знак показывает направление."""
    importances = stats['feature_importances']
    medians = stats['medians']
    scales = stats['scales']

    drivers = []
    for k in FEATURE_ORDER:
        scale = scales[k] or 1.0
        rel = (features[k] - medians[k]) / scale
        rel = max(-1.0, min(1.0, rel))
        impact = importances[k]
        drivers.append({
            'key': k,
            'label': FEATURE_LABELS[k],
            'importance': impact,
            'relative_position': rel,         # >0 — выше медианы, <0 — ниже
            'value': features[k],
            'median': medians[k],
        })

    # Сначала — что сильнее всего тянет ВНИЗ (большая важность × отрицательная позиция).
    # Это акционабельный фидбек: «над чем поработать».
    drivers.sort(key=lambda d: d['importance'] * (1.0 - max(0.0, d['relative_position'])),
                 reverse=True)
    return drivers[:3]


def _daily_activity(data, now: datetime) -> list[dict]:
    """Активность за 12 полных недель: 84 ячейки, начиная с понедельника
    11 недель назад. Уровень = время в сессиях за день."""
    today = now.date()
    monday_this = today - timedelta(days=today.weekday())
    start = monday_this - timedelta(weeks=11)

    buckets: dict[str, float] = {}
    for e in data.events:
        if e.event_type != 'session_end':
            continue
        d = e.created_at.date()
        if d < start or d > today:
            continue
        secs = e.payload.get('duration_seconds', 0) if isinstance(e.payload, dict) else 0
        buckets[d.isoformat()] = buckets.get(d.isoformat(), 0.0) + secs

    out = []
    for i in range(84):
        d = start + timedelta(days=i)
        secs = buckets.get(d.isoformat(), 0.0)
        out.append({
            'date': d.isoformat(),
            'seconds': int(secs),
            'level': _activity_level(secs) if d <= today else -1,
        })
    return out


def _activity_level(seconds: float) -> int:
    if seconds <= 0:
        return 0
    if seconds < 60:
        return 1
    if seconds < 300:
        return 2
    if seconds < 900:
        return 3
    return 4


def _ai_usage_weeks(data, now: datetime) -> list[dict]:
    """Кол-во вопросов ассистенту по неделям (12 точек, ISO-неделя «понедельник—воскресенье»)."""
    today = now.date()
    monday_this = today - timedelta(days=today.weekday())
    weeks_start = [monday_this - timedelta(weeks=(11 - i)) for i in range(12)]

    counts = [0] * 12
    for e in data.events:
        if e.event_type != 'assistant_question':
            continue
        d = e.created_at.date()
        # бинарный поиск по weeks_start не нужен — диапазон фиксированный 12
        for i in range(11, -1, -1):
            if d >= weeks_start[i]:
                if (d - weeks_start[i]).days < 7:
                    counts[i] += 1
                break

    return [
        {'week_start': weeks_start[i].isoformat(), 'questions': counts[i]}
        for i in range(12)
    ]
