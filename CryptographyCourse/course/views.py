from django.shortcuts import render, redirect
from django.contrib.auth import login, authenticate, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm

from .content import SECTIONS
from .forms import RegisterForm
from .models import LearnerProfile
from .ml.progress import assess


def course_page(request):
    return render(request, 'course/page.html', {'sections': SECTIONS})


def register_view(request):
    if request.user.is_authenticated:
        return redirect('course_page')
    if request.method == 'POST':
        form = RegisterForm(request.POST)
        if form.is_valid():
            user = form.save()
            LearnerProfile.objects.create(user=user)
            login(request, user)
            return redirect('course_page')
    else:
        form = RegisterForm()
    return render(request, 'course/register.html', {'form': form})


def login_view(request):
    if request.user.is_authenticated:
        return redirect('course_page')
    if request.method == 'POST':
        form = AuthenticationForm(request, data=request.POST)
        if form.is_valid():
            user = form.get_user()
            login(request, user)
            return redirect('course_page')
    else:
        form = AuthenticationForm()
    return render(request, 'course/login.html', {'form': form})


def logout_view(request):
    if request.method == 'POST':
        logout(request)
    return redirect('course_page')


@login_required
def profile_view(request):
    profile, _ = LearnerProfile.objects.get_or_create(user=request.user)
    report = assess(request.user)
    context = {
        'profile': profile,
        'mastery_pct': report.mastery_pct,
        'top_drivers': report.top_drivers,
        'model_available': report.model_available,
        'daily_activity': report.daily_activity,
        'ai_usage': report.ai_usage_weeks,
        'category_scores': report.category_scores,
        'activity_stats': report.activity_stats,
        'dow_distribution': report.dow_distribution,
    }
    return render(request, 'course/profile.html', context)
