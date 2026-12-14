from django.urls import path
from . import views

urlpatterns = [
    path("", views.home, name="home"),
    path("student/services/", views.student_services, name="student_services"),
    path("student/<int:pk>/survey/", views.survey, name="survey"),
    path("student/<int:pk>/choose/", views.choose, name="choose"),
    path("student/<int:pk>/room/<int:room_id>/", views.room, name="room"),
    path("student/<int:pk>/confirm/<int:bed_id>/", views.confirm_bed, name="confirm_bed"),
    path("staff/batches/<int:pk>/schedule/", views.schedule, name="schedule"),
    path("staff/<str:section>/", views.staff, name="staff"),
    path("staff/action/<str:action>/", views.staff_action, name="staff_action"),
]
