from django.contrib import admin
from django.contrib.auth import views
from django.urls import include, path

urlpatterns = [
    path("login/", views.LoginView.as_view(template_name="housing/login.html"), name="login"),
    path("logout/", views.LogoutView.as_view(), name="logout"),
    path("system/", admin.site.urls),
    path("", include("housing.urls")),
]

