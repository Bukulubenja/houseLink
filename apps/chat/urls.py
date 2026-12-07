from django.urls import path

from . import views

app_name = "chat"

urlpatterns = [
    path("", views.inbox, name="inbox"),
    path("new/", views.new, name="new"),
    path("<uuid:pk>/", views.thread, name="thread"),
    path("<uuid:pk>/poll/", views.poll, name="poll"),
    path("support/", views.ops_inbox, name="ops_inbox"),
    path("support/<uuid:pk>/", views.ops_thread, name="ops_thread"),
    path("support/<uuid:pk>/close/", views.ops_close, name="ops_close"),
]
