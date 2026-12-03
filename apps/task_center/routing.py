from django.urls import path

from apps.task_center.consumers import TaskInstanceConsumer

websocket_urlpatterns = [
    path("ws/tasks/<str:task_instance_id>/", TaskInstanceConsumer.as_asgi(), name="task-instance-ws"),
]
