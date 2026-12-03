import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "convec_control.settings",)

from django.core.asgi import get_asgi_application

django_asgi_app = get_asgi_application()

from channels.auth import AuthMiddlewareStack
from channels.routing import ProtocolTypeRouter, URLRouter
from channels.security.websocket import OriginValidator
from django.conf import settings

from apps.task_center.routing import websocket_urlpatterns

application = ProtocolTypeRouter(
    {
        "http": django_asgi_app,
        "websocket": OriginValidator(
            AuthMiddlewareStack(
                URLRouter(websocket_urlpatterns),
            ),
            settings.WEBSOCKET_ALLOWED_ORIGINS,
        ),
    }
)
