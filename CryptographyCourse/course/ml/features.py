"""Извлечение 13 метрик прогресса из событий пользователя.

Каждая функция принимает список событий (объекты LearningEvent или dict с теми же
ключами) + LearnerProfile-агрегаты и возвращает число. Структура такая, чтобы при
переносе в другой проект достаточно было адаптировать `load_user_data()` —
остальная математика останется неизменной.
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass


# Порядок фичей фиксирован — обучение и инференс используют один и тот же.
FEATURE_ORDER = [
    'avg_section_time',       # M1: среднее время на разделе, сек
    'avg_scroll_depth',       # M2: средняя глубина прокрутки, 0..100
    'linearity_score',        # M3: насколько линейно проходит, 0..1
    'revisit_ratio',          # M4: доля повторных просмотров, 0..1
    'playground_runs',        # M5: всего запусков playground
    'mode_diversity',         # M6: уникальных режимов (0..3)
    'key_change_rate',        # M7: доля запусков с изменённым ключом, 0..1
    'encrypt_decrypt_pairs',  # M8: число пар encrypt->decrypt в одном режиме
    'question_count',         # M9: всего вопросов ассистенту
    'question_context_rate',  # M10: доля вопросов привязанных к разделу, 0..1
    'question_depth',         # M11: средняя «глубина» формулировки вопросов, 0..1
    'session_regularity',     # M12: регулярность визитов, 0..1
    'total_time_hours',       # M13: общее время на платформе, часы
]


@dataclass
class UserData:
    """Сырые данные одного пользователя для feature-extraction."""
    events: list  # objects with .event_type / .section_id / .payload / .created_at
    total_time_seconds: int
    total_sessions: int
    leaf_section_ids: list[str]


# --- слова-признаки глубины вопроса (для M11) ------------------------------
# Подбор не научный — эвристика. Цель: отличить «что такое» от «почему» / «как
# именно». Веса намеренно простые: 0 — поверхностный, 0.5 — средний, 1 — глубокий.
SHALLOW_MARKERS = ('что такое', 'как работает', 'зачем', 'это безопасно', 'объясни проще')
DEEP_MARKERS = ('почему', 'в чём разница', 'как именно', 'каковы', 'покажи как меняется',
                'диффузи', 'pattern analysis', 'фейстеля', 'недостатки', 'требования')


def question_depth_score(text: str) -> float:
    if not text:
        return 0.0
    t = text.lower().strip()
    deep_hits = sum(1 for m in DEEP_MARKERS if m in t)
    shallow_hits = sum(1 for m in SHALLOW_MARKERS if m in t)
    length_bonus = min(len(t) / 120.0, 1.0)  # длинные вопросы ~ обдуманные
    if deep_hits and not shallow_hits:
        return min(1.0, 0.7 + 0.15 * deep_hits + 0.15 * length_bonus)
    if shallow_hits and not deep_hits:
        return max(0.0, 0.2 - 0.05 * shallow_hits + 0.1 * length_bonus)
    return 0.4 + 0.2 * length_bonus


def extract_features(data: UserData) -> dict[str, float]:
    """Возвращает dict со всеми 13 фичами. Ключи — из FEATURE_ORDER."""
    section_views = [e for e in data.events if e.event_type == 'section_view']
    playground_runs = [e for e in data.events if e.event_type == 'playground_run']
    questions = [e for e in data.events if e.event_type == 'assistant_question']
    session_starts = sorted(
        [e for e in data.events if e.event_type == 'session_start'],
        key=lambda e: e.created_at,
    )

    # --- M1: среднее время на разделе ---
    durations = [e.payload.get('duration_seconds', 0) for e in section_views]
    avg_section_time = (sum(durations) / len(durations)) if durations else 0.0

    # --- M2: средняя глубина прокрутки ---
    scrolls = [e.payload.get('scroll_depth', 0) for e in section_views]
    avg_scroll_depth = (sum(scrolls) / len(scrolls)) if scrolls else 0.0

    # --- M3: линейность прохождения ---
    # Сравниваем порядок посещений leaf-секций с каноническим порядком из контента.
    # Метрика: доля пар (i, i+1) в визитах, где i+1 идёт после i в каноне.
    canonical_index = {sid: i for i, sid in enumerate(data.leaf_section_ids)}
    visited_sequence = [e.section_id for e in section_views
                        if e.section_id in canonical_index]
    if len(visited_sequence) < 2:
        linearity_score = 1.0 if visited_sequence else 0.0
    else:
        ordered_pairs = sum(
            1 for a, b in zip(visited_sequence, visited_sequence[1:])
            if canonical_index[b] >= canonical_index[a]
        )
        linearity_score = ordered_pairs / (len(visited_sequence) - 1)

    # --- M4: повторные визиты ---
    if section_views:
        view_counts = Counter(e.section_id for e in section_views if e.section_id)
        repeats = sum(c - 1 for c in view_counts.values() if c > 1)
        revisit_ratio = repeats / len(section_views)
    else:
        revisit_ratio = 0.0

    # --- M5: запуски playground ---
    pg_count = len(playground_runs)

    # --- M6: разнообразие режимов ---
    modes = {e.payload.get('mode') for e in playground_runs if e.payload.get('mode')}
    mode_diversity = len(modes)

    # --- M7: эксперименты с ключом ---
    if playground_runs:
        key_changes = sum(1 for e in playground_runs if e.payload.get('key_changed'))
        key_change_rate = key_changes / len(playground_runs)
    else:
        key_change_rate = 0.0

    # --- M8: пары encrypt -> decrypt в одном режиме ---
    # Считаем последовательно: для каждого режима смотрим переходы encrypt->decrypt.
    pairs = 0
    by_mode_seq: dict[str, list[str]] = {}
    for e in sorted(playground_runs, key=lambda x: x.created_at):
        mode = e.payload.get('mode') or '_'
        action = e.payload.get('action') or ''
        by_mode_seq.setdefault(mode, []).append(action)
    for seq in by_mode_seq.values():
        for a, b in zip(seq, seq[1:]):
            if a == 'encrypt' and b == 'decrypt':
                pairs += 1

    # --- M9: вопросы ассистенту ---
    q_count = len(questions)

    # --- M10: доля вопросов с привязкой к разделу ---
    if questions:
        with_ctx = sum(1 for e in questions if e.section_id)
        question_context_rate = with_ctx / len(questions)
    else:
        question_context_rate = 0.0

    # --- M11: средняя глубина вопросов ---
    if questions:
        depths = [question_depth_score(e.payload.get('question', '')) for e in questions]
        question_depth_avg = sum(depths) / len(depths)
    else:
        question_depth_avg = 0.0

    # --- M12: регулярность сессий ---
    # 1 - std(межсессионных интервалов в днях) / mean. Ограничено в [0, 1].
    # Маленький разброс интервалов = регулярно ходит.
    if len(session_starts) >= 3:
        gaps_days = []
        for a, b in zip(session_starts, session_starts[1:]):
            delta = (b.created_at - a.created_at).total_seconds() / 86400.0
            if delta > 0:
                gaps_days.append(delta)
        if gaps_days:
            mean_gap = sum(gaps_days) / len(gaps_days)
            variance = sum((g - mean_gap) ** 2 for g in gaps_days) / len(gaps_days)
            std_gap = math.sqrt(variance)
            cv = std_gap / mean_gap if mean_gap > 0 else 1.0
            session_regularity = max(0.0, min(1.0, 1.0 - cv))
        else:
            session_regularity = 0.0
    else:
        session_regularity = 0.0

    # --- M13: общее время в часах ---
    total_time_hours = data.total_time_seconds / 3600.0

    return {
        'avg_section_time': avg_section_time,
        'avg_scroll_depth': avg_scroll_depth,
        'linearity_score': linearity_score,
        'revisit_ratio': revisit_ratio,
        'playground_runs': float(pg_count),
        'mode_diversity': float(mode_diversity),
        'key_change_rate': key_change_rate,
        'encrypt_decrypt_pairs': float(pairs),
        'question_count': float(q_count),
        'question_context_rate': question_context_rate,
        'question_depth': question_depth_avg,
        'session_regularity': session_regularity,
        'total_time_hours': total_time_hours,
    }


def features_to_vector(features: dict[str, float]) -> list[float]:
    return [features[k] for k in FEATURE_ORDER]


# --- Загрузка данных одного пользователя из Django -------------------------
def load_user_data(user) -> UserData:
    """Тонкий адаптер к Django-моделям. Только это место зависит от Django."""
    from course.content import SECTIONS
    from course.models import LearnerProfile, LearningEvent

    leaves: list[str] = []
    for s in SECTIONS:
        children = s.get('children') or []
        if children:
            for c in children:
                leaves.append(c['id'])
        else:
            leaves.append(s['id'])

    profile = LearnerProfile.objects.filter(user=user).first()
    events = list(
        LearningEvent.objects
        .filter(user=user)
        .order_by('created_at')
        .only('event_type', 'section_id', 'payload', 'created_at')
    )
    return UserData(
        events=events,
        total_time_seconds=profile.total_time_seconds if profile else 0,
        total_sessions=profile.total_sessions if profile else 0,
        leaf_section_ids=leaves,
    )
