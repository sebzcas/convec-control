from django.urls import path
from apps.general.views import RedisMessageViews

urlpatterns = [
    path("redis-messages/", RedisMessageViews.as_view(), name="redis-messages"),
]
