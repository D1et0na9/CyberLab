"""Обучение модели оценки прогресса на synthetic-юзерах.

    python manage.py train_progress_model

После seed_users эта команда строит progress_model.pkl и feature_stats.json
в course/ml/artifacts/. Команда read-only по БД — ничего не пишет.
"""
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand

from course.ml.train import train_and_save


class Command(BaseCommand):
    help = 'Обучает модель оценки прогресса на пользователях с префиксом synth_.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--include-real',
            action='store_true',
            help='Обучать на всех пользователях, а не только synth_*.',
        )

    def handle(self, *args, **opts):
        qs = User.objects.all()
        if not opts['include_real']:
            qs = qs.filter(username__startswith='synth_')

        users = list(qs)
        if not users:
            self.stdout.write(self.style.ERROR(
                'Нет пользователей для обучения. Запусти: python manage.py seed_users'))
            return

        self.stdout.write(f'Training on {len(users)} users...')
        try:
            train_and_save(users, log=lambda m: self.stdout.write(m))
        except Exception as e:
            self.stdout.write(self.style.ERROR(f'FAILED: {e}'))
            raise
        self.stdout.write(self.style.SUCCESS('Done.'))
