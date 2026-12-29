from django.urls import path
from . import views

urlpatterns = [
    path('', views.home, name='home'),
    path('history/', views.history, name='history'),
    path('statistics/', views.statistics, name='statistics'),
    path('settings/api-key/', views.api_key_settings, name='api_key_settings'),
    path('take_test/<int:test_id>/', views.take_test, name='take_test'),
    path('tests/<int:test_id>/export.docx', views.export_test_docx, name='export_test_docx'),
    path('tests/<int:test_id>/print/', views.print_test, name='print_test'),
    path('retry-missed/<int:result_id>/', views.retry_missed, name='retry_missed'),
    path('practice/missed/', views.practice_missed, name='practice_missed'),
    path('practice/due/', views.practice_due, name='practice_due'),
    path('review-lesson/<int:test_id>/', views.review_lesson, name='review_lesson'),
    path('tutor/<int:result_id>/<int:question_id>/', views.tutor_chat, name='tutor_chat'),
    path('test_result/<int:result_id>/', views.test_result, name='test_result'),
]
