from django.urls import path
from . import views
from . import api

urlpatterns = [
    path('', views.course_page, name='course_page'),
    path('api/magma/', api.magma_api, name='magma_api'),
    path('api/cipher/', api.cipher_api, name='cipher_api'),
    path('api/events/', api.events_api, name='events_api'),
    path('api/chat/', api.chat_api, name='chat_api'),
    path('register/', views.register_view, name='register'),
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
    path('profile/', views.profile_view, name='profile'),
]
