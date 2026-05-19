from django.db import models
from django.contrib.auth.models import User


class LearnerProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    total_time_seconds = models.PositiveIntegerField(default=0)
    total_sessions = models.PositiveIntegerField(default=0)
    last_visit = models.DateTimeField(null=True, blank=True)

    @property
    def total_time_display(self):
        s = self.total_time_seconds
        if s < 60:
            return f'{s} сек'
        if s < 3600:
            return f'{s // 60} мин'
        hours = s // 3600
        minutes = (s % 3600) // 60
        return f'{hours} ч {minutes} мин'

    def __str__(self):
        return self.user.username


class LearningEvent(models.Model):
    EVENT_TYPES = [
        ('section_view', 'Просмотр раздела'),
        ('scroll_depth', 'Глубина прокрутки'),
        ('playground_run', 'Запуск playground'),
        ('assistant_question', 'Вопрос ассистенту'),
        ('session_start', 'Начало сессии'),
        ('session_end', 'Конец сессии'),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='learning_events')
    event_type = models.CharField(max_length=30, choices=EVENT_TYPES)
    section_id = models.CharField(max_length=100, blank=True, default='')
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['user', 'event_type']),
            models.Index(fields=['user', 'created_at']),
        ]

    def __str__(self):
        return f'{self.user.username} — {self.event_type} — {self.created_at}'
