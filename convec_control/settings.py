import os
import tomllib
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured


# =============================================================================
# Project paths and environment configuration
# =============================================================================

BASE_DIR = Path(__file__).resolve().parent.parent

ENV = os.getenv("CONVEC_ENV", "local")
CONFIG_DIR = BASE_DIR / "conf"
CONFIG_PATH = CONFIG_DIR / f"{ENV}.toml"

if not CONFIG_PATH.is_file():
    raise ImproperlyConfigured(f"Configuration file does not exist: {CONFIG_PATH}")
with CONFIG_PATH.open("rb") as config_file:
    CONFIG = tomllib.load(config_file)

APP_CONFIG = CONFIG.get("app", {})
DB_CONFIG = CONFIG["database"]
REDIS_CONFIG = CONFIG["redis"]
SCHEDULER_CONFIG = CONFIG["scheduler"]
CONTROL_CONFIG = CONFIG["control"]
LOG_CONFIG = CONFIG.get("logging", {})
WS_CONFIG = CONFIG.get("websocket", {})


# =============================================================================
# Security
# =============================================================================

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", APP_CONFIG.get("secret_key", ""))
# if not SECRET_KEY:
#     raise ImproperlyConfigured("DJANGO_SECRET_KEY must be configured.")

DEBUG = APP_CONFIG.get("debug", False)

ALLOWED_HOSTS = APP_CONFIG.get("allowed_hosts", [])

CSRF_TRUSTED_ORIGINS = APP_CONFIG.get("csrf_trusted_origins", [])

CSRF_COOKIE_SECURE = APP_CONFIG.get("csrf_cookie_secure", not DEBUG)
SESSION_COOKIE_SECURE = APP_CONFIG.get("session_cookie_secure", not DEBUG)


# =============================================================================
# Applications
# =============================================================================

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",

    "corsheaders",
    "rest_framework",
    "drf_spectacular",
    "django_filters",
    "channels",
    "django_apscheduler",

    "apps.general",
    "apps.task_center",
]

# Keep development-only tools out of production.
if DEBUG:
    INSTALLED_APPS += [
        "django_extensions",
        "werkzeug_debugger_runserver",
    ]


# =============================================================================
# Middleware
# =============================================================================

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]


# =============================================================================
# CORS
# =============================================================================

CORS_ALLOW_ALL_ORIGINS = False
CORS_ALLOWED_ORIGINS = CONFIG.get("cors", {}).get("allowed_origins", [])
CORS_ALLOW_CREDENTIALS = CONFIG.get("cors", {}).get("allow_credentials", True)


# =============================================================================
# URL routing and application servers
# =============================================================================

ROOT_URLCONF = "convec_control.urls"

ASGI_APPLICATION = "convec_control.asgi.application"
WSGI_APPLICATION = "convec_control.wsgi.application"


# =============================================================================
# Templates
# =============================================================================

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]


# =============================================================================
# Database
# =============================================================================

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "convec_control",
        "USER": DB_CONFIG["user"],
        "PASSWORD": DB_CONFIG["password"],
        "HOST": DB_CONFIG["host"],
        "PORT": DB_CONFIG.get("port", 5432),
        "CONN_MAX_AGE": DB_CONFIG.get("conn_max_age", 0),
        "OPTIONS": {
            "connect_timeout": DB_CONFIG.get("connect_timeout", 5),
            "options": "-c search_path=public",
        },
    },
    # 'convec_admin': {
    #     'ENGINE': 'django.db.backends.postgresql',
    #     'NAME': "convec_admin",
    #     'USER': CONFIG["database"]["user"],
    #     'PASSWORD': CONFIG["database"]["password"],
    #     'HOST': CONFIG["database"]["host"],
    #     'PORT': CONFIG["database"]["port"],
    #     'ATOMIC_REQUESTS': True,
    #     'OPTIONS': {
    #         'connect_timeout': 5,
    #         'options': '-c search_path=public'
    #     },
    # },
}

# Enable per-request transactions only when explicitly required.
if DB_CONFIG.get("atomic_requests", False):
    DATABASES["default"]["ATOMIC_REQUESTS"] = True

# Enable this router only if the application uses database routing.
DATABASE_ROUTERS = ["convec_control.database_apps_router.DatabaseAppsRouter"]
DATABASE_APPS_MAPPING = {}  # {"convec_admin": "convec_admin"}


# =============================================================================
# Redis
# =============================================================================

from urllib.parse import quote

REDIS_HOST = REDIS_CONFIG["host"]
REDIS_PORT = int(REDIS_CONFIG.get("port", 6379))
REDIS_PASSWORD = REDIS_CONFIG.get("password") or None


def build_redis_url(db: int) -> str:
    if REDIS_PASSWORD:
        password = quote(REDIS_PASSWORD, safe="")
        return f"redis://:{password}@{REDIS_HOST}:{REDIS_PORT}/{db}"
    return f"redis://{REDIS_HOST}:{REDIS_PORT}/{db}"


TASK_REDIS_CONFIG = REDIS_CONFIG.get("task", {})
TASK_REDIS_DB = int(TASK_REDIS_CONFIG.get("db", 0))
TASK_REDIS_URL = build_redis_url(TASK_REDIS_DB)


# =============================================================================
# WebSocket
# =============================================================================

WS_CONFIG = CONFIG.get("websocket", {})

WEBSOCKET_ALLOWED_ORIGINS = WS_CONFIG.get("allowed_origins", [])

CHANNEL_REDIS_DB = int(WS_CONFIG.get("redis_db", 1))
CHANNEL_REDIS_URL = build_redis_url(CHANNEL_REDIS_DB)

if WS_CONFIG.get("channel_layer", "memory") == "redis":
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {
                "hosts": [CHANNEL_REDIS_URL],
                "prefix": WS_CONFIG.get("prefix", "convec"),
                "expiry": int(WS_CONFIG.get("expiry", 60)),
                "capacity": int(WS_CONFIG.get("capacity", 100)),
            },
        },
    }
else:
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels.layers.InMemoryChannelLayer",
        },
    }


# =============================================================================
# Django REST Framework
# =============================================================================

REST_FRAMEWORK = {
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    # "DEFAULT_FILTER_BACKENDS": [
    #     "convec_control.services.filters.AutoFilterBackend",
    #     "rest_framework.filters.OrderingFilter",
    # ],
    "EXCEPTION_HANDLER": (
        "convec_control.common.exception_handler.custom_exception_handler"
    ),
}

SPECTACULAR_SETTINGS = {
    "TITLE": "CloudConvection API",
    "DESCRIPTION": "Cloud infrastructure orchestration API",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
}


# =============================================================================
# Internationalization and time zone
# =============================================================================

LANGUAGE_CODE = APP_CONFIG.get("language", "en")
LANGUAGES = [
    ("en", "English"),
    ("zh-hans", "Simplified Chinese"),
]

TIME_ZONE = APP_CONFIG.get("timezone", "Asia/Shanghai")
USE_TZ = APP_CONFIG.get("use_tz", True)
USE_I18N = True

LOCALE_PATHS = [
    BASE_DIR / "locale",
]


# =============================================================================
# Static files and model defaults
# =============================================================================

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# =============================================================================
# Logging
# =============================================================================

LOGS_DIR = BASE_DIR / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)

LOG_LEVEL = LOG_CONFIG.get("level", "INFO").upper()
LOG_TO_FILE = LOG_CONFIG.get("to_file", True)
LOG_FILE_MAX_BYTES = int(LOG_CONFIG.get("max_bytes", 10 * 1024 * 1024))
LOG_FILE_BACKUP_COUNT = int(LOG_CONFIG.get("backup_count", 5))

LOG_HANDLERS = {
    "console": {
        "class": "logging.StreamHandler",
        "level": LOG_LEVEL,
        "formatter": "standard",
    },
}

if LOG_TO_FILE:
    LOG_HANDLERS["file"] = {
        "class": "logging.handlers.RotatingFileHandler",
        "filename": str(LOGS_DIR / "server.log"),
        "maxBytes": LOG_FILE_MAX_BYTES,
        "backupCount": LOG_FILE_BACKUP_COUNT,
        "encoding": "utf-8",
        "level": LOG_LEVEL,
        "formatter": "standard",
    }

ACTIVE_HANDLERS = list(LOG_HANDLERS)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,

    "formatters": {
        "standard": {
            "format": (
                "%(asctime)s [%(levelname)s] "
                "[%(name)s] %(message)s"
            ),
            "datefmt": "%Y-%m-%d %H:%M:%S",
        },
    },

    "handlers": LOG_HANDLERS,

    "root": {
        "handlers": ACTIVE_HANDLERS,
        "level": "WARNING",
    },

    "loggers": {
        # Application lifecycle and business events.
        "apps": {
            "level": LOG_LEVEL,
            "propagate": True,
        },
        "convec_control": {
            "level": LOG_LEVEL,
            "propagate": True,
        },

        # Django framework events.
        "django": {
            "level": "INFO",
            "propagate": True,
        },
        "django.request": {
            "level": "WARNING",
            "propagate": True,
        },

        # SQL details are disabled by default.
        "django.db.backends": {
            "level": "WARNING",
            "propagate": True,
        },

        # Avoid logging every HTTP access by default.
        "uvicorn.access": {
            "level": "WARNING",
            "propagate": True,
        },
        "uvicorn.error": {
            "level": "INFO",
            "propagate": True,
        },
    },
}
