import json
import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

from agent.config import AgentConfig
from services.config import ServiceConfig

BASE_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BASE_DIR.parent
PI_RUNTIME_DIR = PROJECT_ROOT / "pi_runtime"
_API_TOKENS_FROM_ENV = "API_TOKENS_JSON" in os.environ
load_dotenv(PROJECT_ROOT / "settings/.env", override=False)


def data_path(value):
    path = Path(value).expanduser()
    return (path if path.is_absolute() else PROJECT_ROOT / path).resolve()


SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "local-development-only-change-me")
DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost").split(",")
INSTALLED_APPS = ["storage"]
MIDDLEWARE = []
ROOT_URLCONF = "config.urls"
ASGI_APPLICATION = "config.asgi.application"
DATA_DIR = data_path(os.environ.get("AGENT_DATA_DIR", PROJECT_ROOT / "var"))
PI_SESSION_DIR = data_path(os.environ.get("PI_SESSION_DIR", DATA_DIR / "pi-sessions"))
DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": os.environ.get("DB_HOST", "127.0.0.1"),
        "PORT": os.environ.get("DB_PORT", "5432"),
        "NAME": os.environ.get("DB_NAME", "agent_db"),
        "USER": os.environ.get("DB_USER", "agent_user"),
        "PASSWORD": os.environ.get("DB_PASSWORD", ""),
        "CONN_MAX_AGE": 0,
        "OPTIONS": {"connect_timeout": 10},
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "UTC"
DATA_UPLOAD_MAX_MEMORY_SIZE = 64 * 1024
try:
    API_TOKENS = json.loads(os.environ.get("API_TOKENS_JSON", "{}"))
except json.JSONDecodeError:
    source = "环境变量" if _API_TOKENS_FROM_ENV else "settings/.env"
    hint = "；如需使用 settings/.env 中的配置，请先执行 unset API_TOKENS_JSON" if _API_TOKENS_FROM_ENV else ""
    raise ImproperlyConfigured(
        f"API_TOKENS_JSON 不是有效 JSON（来源：{source}）{hint}。"
        '格式示例：{"your-api-token":{"user_id":"demo"}}'
    ) from None
# One composition point: modules own their defaults and receive resolved objects.
try:
    AGENT_CONFIG = AgentConfig.from_env(os.environ)
    SERVICE_CONFIG = ServiceConfig.from_env(os.environ)
except ValueError as exc:
    raise ImproperlyConfigured(str(exc)) from exc

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}
