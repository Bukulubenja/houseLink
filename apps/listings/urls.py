from django.urls import path

from . import views

app_name = "listings"

urlpatterns = [
    path("", views.property_list, name="list"),
    path("saved/", views.saved_list, name="saved"),
    path("map/", views.property_map, name="map"),
    path("<uuid:pk>/", views.property_detail, name="detail"),
    path("<uuid:pk>/save/", views.toggle_saved, name="toggle_saved"),
]
