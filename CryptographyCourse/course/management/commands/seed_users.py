"""
Заполняет БД синтетическими, но правдоподобными данными для обучения нейросети
оценки прогресса. Покрывает все 13 метрик из CyberLab_Метрики_обучения.txt.

Запуск:
    python manage.py seed_users                    # 167 пользователей по дефолту
    python manage.py seed_users --count 50         # другое число
    python manage.py seed_users --dry-run          # только посчитать, без записи
    python manage.py seed_users --wipe-synthetic   # удалить ранее созданных synthetic-пользователей и пересоздать

Архитектура:
- 4 архетипа поведения (dropout / casual / engaged / excellent) с разными
  распределениями параметров. Архетип фиксируется в LearnerProfile через related
  объекты (поведение реконструируется из событий — отдельно его не храним).
- Все пользователи отмечаются префиксом username "synth_" — чтобы их можно
  было удалить и пересоздать без ущерба для реальных аккаунтов.
- Таймстемпы реалистичные: вечерний пик активности, чаще выходные, ретеншн
  падает с течением времени, сессии лог-нормально распределены по длительности.
- Все события сохраняются в одной транзакции — при ошибке откат полный.
"""
import math
import random
from datetime import datetime, timedelta, timezone as dt_timezone

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from course.content import SECTIONS
from course.models import LearningEvent, LearnerProfile


SYNTH_PREFIX = 'synth_'

# --- архетипы ---------------------------------------------------------------
# Веса должны давать ~167 = 25 + 84 + 42 + 16 при count=167.
ARCHETYPES = [
    ('dropout',   0.15),
    ('casual',    0.50),
    ('engaged',   0.25),
    ('excellent', 0.10),
]

# Параметры архетипов калиброваны под профиль реального пользователя N0th
# за 20 дней: 36 сессий, ~121с/сессия, 0.9 разделов/сессия, 0.4 pg/сессия,
# 1.1 вопроса/сессия. engaged ≈ N0th (норма), casual ниже, excellent выше,
# dropout сильно ниже. Все pg_lambda/q_lambda — суммарно за всё окно.
ARCHETYPE_PARAMS = {
    'dropout':   {'sessions': (1, 4),   'weeks': (1, 3),  'scroll': (25, 18),
                  'session_median_sec': 60,
                  'pg_lambda': 1.5,  'q_lambda': 1.0,  'modes_max': 1,
                  'pair_prob': 0.05, 'key_change_prob': 0.05},
    'casual':    {'sessions': (8, 20),  'weeks': (2, 4),  'scroll': (50, 22),
                  'session_median_sec': 95,
                  'pg_lambda': 12.0,  'q_lambda': 18.0, 'modes_max': 2,
                  'pair_prob': 0.25, 'key_change_prob': 0.20},
    'engaged':   {'sessions': (28, 44), 'weeks': (3, 4),  'scroll': (70, 18),
                  'session_median_sec': 120,
                  'pg_lambda': 70.0,  'q_lambda': 50.0, 'modes_max': 3,
                  'pair_prob': 0.45, 'key_change_prob': 0.40},
    'excellent': {'sessions': (50, 80), 'weeks': (3, 5),  'scroll': (88, 10),
                  'session_median_sec': 180,
                  'pg_lambda': 160.0, 'q_lambda': 100.0, 'modes_max': 3,
                  'pair_prob': 0.70, 'key_change_prob': 0.60},
}

# --- листовые секции --------------------------------------------------------
def collect_leaf_sections():
    leaves = []
    for section in SECTIONS:
        children = section.get('children') or []
        if children:
            for child in children:
                leaves.append({
                    'id': child['id'],
                    'has_playground': bool(child.get('has_playground')),
                })
        else:
            leaves.append({
                'id': section['id'],
                'has_playground': bool(section.get('has_playground')),
            })
    return leaves


LEAF_SECTIONS = collect_leaf_sections()
SECTIONS_WITH_PLAYGROUND = [s['id'] for s in LEAF_SECTIONS if s['has_playground']]


# --- банк вопросов ассистенту (метрика 11: глубина формулировки) -----------
SHALLOW_QUESTIONS = [
    'что такое шифрование',
    'как работает магма',
    'зачем нужен ключ',
    'что значит ECB',
    'объясни проще',
    'как зашифровать',
    'что такое блочный шифр',
    'это безопасно?',
]

MEDIUM_QUESTIONS = [
    'чем CBC отличается от ECB',
    'почему ключ должен быть 256 бит',
    'покажи пример шифрования слова "тест"',
    'как использовать режим CTR',
    'что произойдёт если потерять ключ',
    'зашифруй "привет" в режиме CBC',
    'почему блок именно 64 бита',
    'расшифруй то что я только что зашифровал',
]

DEEP_QUESTIONS = [
    'почему ECB уязвим к pattern analysis и в каких сценариях это критично',
    'как именно построена сеть Фейстеля в Магме и зачем 32 раунда',
    'в чём разница CTR и OFB по требованиям к IV и параллелизуемости',
    'почему S-блоки в ГОСТ 34.12-2015 отличаются от ГОСТ 28147-89',
    'каковы криптографические недостатки 64-битного блока в современных условиях',
    'как режим CBC обеспечивает диффузию по сравнению с ECB',
    'покажи как меняется шифротекст в CBC если поменять один бит открытого текста',
    'какие требования к качеству ключа и почему недостаточно просто текстового пароля',
]


def pick_question(archetype: str) -> str:
    if archetype == 'dropout':
        return random.choice(SHALLOW_QUESTIONS)
    if archetype == 'casual':
        return random.choice(SHALLOW_QUESTIONS + MEDIUM_QUESTIONS)
    if archetype == 'engaged':
        return random.choice(MEDIUM_QUESTIONS + DEEP_QUESTIONS)
    return random.choice(DEEP_QUESTIONS + MEDIUM_QUESTIONS[:3])


# --- таймстемпы -------------------------------------------------------------
def random_session_start(window_start: datetime, window_end: datetime) -> datetime:
    """Случайный момент в окне со смещением: вечером и в выходные чаще."""
    total_days = max(1, (window_end - window_start).days)
    day_offset = random.randint(0, total_days - 1)
    base_day = window_start + timedelta(days=day_offset)

    # Час: пик 20:00, нормальное распределение, отсекаем в [7, 23]
    hour = int(round(random.gauss(20, 3)))
    hour = max(7, min(23, hour))
    minute = random.randint(0, 59)
    second = random.randint(0, 59)

    candidate = base_day.replace(hour=hour, minute=minute, second=second)

    # Выходные более вероятны: 30% шанс «подтянуть» к ближайшим выходным
    if candidate.weekday() < 5 and random.random() < 0.30:
        delta_to_saturday = (5 - candidate.weekday()) % 7
        candidate = candidate + timedelta(days=delta_to_saturday)
        if candidate > window_end:
            candidate -= timedelta(days=7)
    return candidate


def lognormal_seconds(median_sec: float, sigma: float = 0.7,
                      cap_sec: float = 3600.0) -> int:
    """Лог-нормально распределённая длительность с медианой median_sec."""
    mu = math.log(median_sec)
    val = math.exp(random.gauss(mu, sigma))
    return int(min(cap_sec, max(5, val)))


# --- генерация одной сессии -------------------------------------------------
def generate_session(user: User, start_at: datetime, archetype: str,
                     params: dict, events_buffer: list) -> int:
    """Генерирует события одной сессии, возвращает duration_seconds."""
    session_duration = lognormal_seconds(
        median_sec=params['session_median_sec'],
        sigma=0.6,
        cap_sec=900,  # длина одной сессии у N0th не превышала ~10 мин
    )
    cursor = start_at
    events_buffer.append(LearningEvent(
        user=user, event_type='session_start', section_id='',
        payload={}, created_at=cursor,
    ))

    # Сколько разделов посетит за сессию. У N0th 0.89 раздела/сессия —
    # значит много сессий без перехода в раздел вообще.
    if archetype == 'dropout':
        sections_visited = random.choices([0, 1, 2], weights=[0.55, 0.40, 0.05])[0]
    elif archetype == 'casual':
        sections_visited = random.choices([0, 1, 2], weights=[0.40, 0.50, 0.10])[0]
    elif archetype == 'engaged':
        sections_visited = random.choices([0, 1, 2, 3], weights=[0.30, 0.55, 0.13, 0.02])[0]
    else:
        sections_visited = random.choices([0, 1, 2, 3], weights=[0.15, 0.50, 0.30, 0.05])[0]

    # Метрика 3: порядок прохождения. excellent/engaged идут чаще линейно,
    # casual/dropout — хаотично.
    if archetype in ('excellent', 'engaged') and random.random() < 0.7:
        order = list(LEAF_SECTIONS)[:sections_visited]
    else:
        order = random.sample(LEAF_SECTIONS, k=min(sections_visited, len(LEAF_SECTIONS)))

    if order:
        section_time_budget = max(30, session_duration - 30)
        per_section = max(20, section_time_budget // len(order))
    else:
        per_section = 0

    visited_section_ids = [s['id'] for s in order]

    for section in order:
        section_id = section['id']
        # Метрика 1: время на разделе (лог-нормально вокруг per_section)
        section_dur = lognormal_seconds(median_sec=per_section, sigma=0.5,
                                        cap_sec=session_duration)
        # Метрика 2: глубина прокрутки (нормальное распределение архетипа)
        scroll_mean, scroll_std = params['scroll']
        scroll = int(round(random.gauss(scroll_mean, scroll_std)))
        scroll = max(0, min(100, scroll))

        # section_view фиксируется в момент ухода с раздела
        leave_at = cursor + timedelta(seconds=section_dur)
        events_buffer.append(LearningEvent(
            user=user, event_type='section_view',
            section_id=section_id,
            payload={'duration_seconds': section_dur, 'scroll_depth': scroll},
            created_at=leave_at,
        ))
        cursor = leave_at

    # Playground и вопросы ассистенту делаются на уровне сессии,
    # не раздела — реальный пользователь может спросить и без открытия раздела,
    # а виджет открыт тому, кто хоть раз зашёл в intro-theory.
    visited_theory = any(sid in SECTIONS_WITH_PLAYGROUND for sid in visited_section_ids)
    pg_runs = poisson(params['pg_lambda']) if visited_theory else 0
    if pg_runs > 0 and SECTIONS_WITH_PLAYGROUND:
        target_section = random.choice(SECTIONS_WITH_PLAYGROUND)
        generate_playground_runs(user, target_section, start_at,
                                 session_duration, pg_runs, params,
                                 events_buffer)

    q_count = poisson(params['q_lambda'])
    for _ in range(q_count):
        # Привязываем вопрос к одному из посещённых разделов
        # (метрика 10 — контекст вопроса). Если раздел не открыт,
        # привязываем к последнему посещённому за всю историю или к пустому.
        section_for_q = (random.choice(visited_section_ids)
                         if visited_section_ids else '')
        offset = random.randint(5, max(6, session_duration - 5))
        ts = start_at + timedelta(seconds=offset)
        events_buffer.append(LearningEvent(
            user=user, event_type='assistant_question',
            section_id=section_for_q,
            payload={'question': pick_question(archetype)},
            created_at=ts,
        ))

    end_at = start_at + timedelta(seconds=session_duration)
    events_buffer.append(LearningEvent(
        user=user, event_type='session_end', section_id='',
        payload={'duration_seconds': session_duration},
        created_at=end_at,
    ))
    return session_duration


def poisson(lam: float) -> int:
    """Простая выборка из распределения Пуассона (Knuth)."""
    if lam <= 0:
        return 0
    L = math.exp(-lam)
    k = 0
    p = 1.0
    while True:
        k += 1
        p *= random.random()
        if p <= L:
            return k - 1


# --- playground (метрики 5–8) ----------------------------------------------
def generate_playground_runs(user: User, section_id: str,
                             session_cursor: datetime, section_dur: int,
                             total_runs: int, params: dict,
                             events_buffer: list) -> None:
    if total_runs <= 0:
        return

    modes_pool = ['ECB', 'CBC', 'CTR']
    modes_used = random.sample(modes_pool, k=min(params['modes_max'], 3))
    if not modes_used:
        modes_used = ['ECB']

    last_action_per_mode: dict[str, str] = {}
    pair_prob = params['pair_prob']
    key_change_prob = params['key_change_prob']

    for i in range(total_runs):
        mode = random.choice(modes_used)
        # Метрика 8: цикл encrypt → decrypt
        if mode in last_action_per_mode and last_action_per_mode[mode] == 'encrypt' \
                and random.random() < pair_prob:
            action = 'decrypt'
        else:
            action = 'encrypt' if random.random() < 0.65 else 'decrypt'

        # Метрика 7: эксперименты с ключом
        key_changed = random.random() < key_change_prob

        offset = random.randint(0, max(1, section_dur - 1))
        ts = session_cursor + timedelta(seconds=offset)
        events_buffer.append(LearningEvent(
            user=user, event_type='playground_run',
            section_id=section_id,
            payload={'action': action, 'mode': mode, 'key_changed': key_changed},
            created_at=ts,
        ))
        last_action_per_mode[mode] = action


# --- генерация пользователя -------------------------------------------------
def generate_user(index: int, archetype: str, now: datetime) -> tuple[User, list, int, int]:
    username = f'{SYNTH_PREFIX}{archetype}_{index:03d}'
    email = f'{username}@example.local'
    user = User(username=username, email=email,
                first_name=archetype.capitalize(), last_name=f'Synth{index:03d}')
    user.set_unusable_password()

    params = ARCHETYPE_PARAMS[archetype]
    sessions_count = random.randint(*params['sessions'])
    weeks_window = random.randint(*params['weeks'])
    window_start = now - timedelta(weeks=weeks_window)
    window_end = now - timedelta(hours=2)  # последняя сессия — не в будущем

    return user, [params, sessions_count, window_start, window_end], 0, 0


def archetype_distribution(count: int) -> list[str]:
    """Детерминированное распределение архетипов по доле."""
    out: list[str] = []
    for name, share in ARCHETYPES:
        out.extend([name] * round(count * share))
    # Подгонка под точный count
    while len(out) < count:
        out.append('casual')
    while len(out) > count:
        out.pop()
    random.shuffle(out)
    return out


# --- команда ----------------------------------------------------------------
class Command(BaseCommand):
    help = 'Генерирует синтетических пользователей с реалистичным поведением для обучения нейросети.'

    def add_arguments(self, parser):
        parser.add_argument('--count', type=int, default=167,
                            help='Сколько пользователей создать (по умолчанию 167)')
        parser.add_argument('--seed', type=int, default=42,
                            help='Seed для random — гарантирует воспроизводимость')
        parser.add_argument('--dry-run', action='store_true',
                            help='Не пишет в БД, только показывает статистику')
        parser.add_argument('--wipe-synthetic', action='store_true',
                            help=f'Перед заполнением удалить всех пользователей с префиксом {SYNTH_PREFIX!r}')

    def handle(self, *args, **opts):
        count = opts['count']
        random.seed(opts['seed'])
        dry_run = opts['dry_run']
        wipe = opts['wipe_synthetic']

        if wipe and not dry_run:
            deleted, _ = User.objects.filter(username__startswith=SYNTH_PREFIX).delete()
            self.stdout.write(self.style.WARNING(
                f'Удалено {deleted} объектов (synthetic-пользователи и связанные записи)'))

        archetypes = archetype_distribution(count)
        now = timezone.now()

        # Считаем суммарную статистику для отчёта
        total_events = 0
        total_sessions = 0
        total_seconds = 0
        archetype_counts = {a: 0 for a, _ in ARCHETYPES}

        with transaction.atomic():
            for i, archetype in enumerate(archetypes, start=1):
                archetype_counts[archetype] += 1
                user, plan, _, _ = generate_user(i, archetype, now)
                params, sessions_count, window_start, window_end = plan

                # pg_lambda и q_lambda — суммарные значения за всё окно.
                # Делим их на число сессий, чтобы внутри сессии распределить.
                params_per_session = dict(params)
                params_per_session['pg_lambda'] = params['pg_lambda'] / max(1, sessions_count)
                params_per_session['q_lambda'] = params['q_lambda'] / max(1, sessions_count)

                if not dry_run:
                    user.save()

                events_buffer: list[LearningEvent] = []
                user_total_seconds = 0
                last_visit = None

                # Раскидываем сессии по окну со смещением плотности к последним 2/3 окна
                # (early dropout = bail в первую неделю реалистичен только для dropout-архетипа)
                session_starts = sorted(
                    random_session_start(window_start, window_end)
                    for _ in range(sessions_count)
                )

                for start_at in session_starts:
                    duration = generate_session(
                        user=user, start_at=start_at, archetype=archetype,
                        params=params_per_session, events_buffer=events_buffer,
                    )
                    user_total_seconds += duration
                    last_visit = max(last_visit or start_at, start_at + timedelta(seconds=duration))

                if not dry_run:
                    LearningEvent.objects.bulk_create(events_buffer, batch_size=500)
                    LearnerProfile.objects.create(
                        user=user,
                        total_time_seconds=user_total_seconds,
                        total_sessions=sessions_count,
                        last_visit=last_visit,
                    )

                total_events += len(events_buffer)
                total_sessions += sessions_count
                total_seconds += user_total_seconds

                if i % 25 == 0 or i == count:
                    self.stdout.write(
                        f'  [{i:>3}/{count}] {archetype:>9} -> '
                        f'{sessions_count:>2} sessions, {len(events_buffer):>4} events')

            if dry_run:
                self.stdout.write(self.style.WARNING('DRY-RUN: транзакция откатывается'))
                transaction.set_rollback(True)

        # --- отчёт ---
        self.stdout.write('')
        self.stdout.write(self.style.SUCCESS('=== DONE ==='))
        self.stdout.write(f'Users:           {count}')
        for a, c in archetype_counts.items():
            self.stdout.write(f'  {a:>9}: {c}')
        self.stdout.write(f'Sessions total:  {total_sessions}')
        self.stdout.write(f'Events total:    {total_events}')
        self.stdout.write(f'Hours total:     {total_seconds / 3600:.1f}')
        if dry_run:
            self.stdout.write(self.style.WARNING('Dry-run: data not saved.'))
