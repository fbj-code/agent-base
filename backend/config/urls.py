from django.urls import path

from api import views

urlpatterns = [
    path("api/sessions", views.sessions),
    path("api/sessions/<uuid:session_id>", views.session_detail),
    path("api/sessions/<uuid:session_id>/messages", views.messages),
    path("api/sessions/<uuid:session_id>/compact", views.compact),
    path("api/sessions/<uuid:session_id>/restore", views.restore),
    path("api/runs/<uuid:run_id>", views.run_detail),
    path("api/runs/<uuid:run_id>/content", views.run_content),
    path("api/runs/<uuid:run_id>/events", views.events),
    path("api/runs/<uuid:run_id>/cancel", views.cancel),
    path("internal/tools/execute", views.execute_tool),
]
