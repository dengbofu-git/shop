"""
Django settings for tea_saas project.

Runtime baseline: Python 3.13 / Django 5.2 LTS.

For more information on this file, see
https://docs.djangoproject.com/en/5.2/topics/settings/

For the full list of settings and their values, see
https://docs.djangoproject.com/en/5.2/ref/settings/
"""

import os
from pathlib import Path

from dotenv import load_dotenv

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(os.getenv('DJANGO_ENV_FILE', BASE_DIR / '.env'), override=False)
load_dotenv(os.getenv('DJANGO_POSTGRES_ENV_FILE', BASE_DIR / '.env.postgres'), override=False)
load_dotenv(os.getenv('DJANGO_PADDLEOCR_ENV_FILE', BASE_DIR / (
    '.scratch/paddleocr/client.env' if os.getenv('DJANGO_ENV_FILE') == '/run/secrets/app.env'
    else '.scratch/runtime/ocr-host.env')), override=False)

# Quick-start development settings - unsuitable for production
# See https://docs.djangoproject.com/en/3.2/howto/deployment/checklist/

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = os.environ['DJANGO_SECRET_KEY']

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = os.getenv('DJANGO_DEBUG', 'false').lower() == 'true'

ALLOWED_HOSTS = [host.strip() for host in os.getenv('DJANGO_ALLOWED_HOSTS', '').split(',') if host.strip()]

# Bound one atomic checkout by distinct SKU rows, never by total purchased units.
RESERVATION_MAX_SKUS_PER_CHECKOUT = int(os.getenv('RESERVATION_MAX_SKUS_PER_CHECKOUT', '20'))
if RESERVATION_MAX_SKUS_PER_CHECKOUT < 1:
    raise ValueError('RESERVATION_MAX_SKUS_PER_CHECKOUT must be a positive integer')

# Count checkout groups, never the number of merchant child orders or summed TTL.
for _reservation_setting, _reservation_default in {
    'RESERVATION_MAX_UNPAID_CHECKOUTS': 3,
    'RESERVATION_TIMEOUT_GROUPS_PER_HOUR': 3,
    'RESERVATION_TIMEOUT_COOLDOWN_SECONDS': 1800,
    'RESERVATION_CANCEL_GROUPS_PER_HOUR': 5,
    'RESERVATION_CANCEL_COOLDOWN_SECONDS': 600,
    'RESERVATION_REPEAT_CANCEL_COOLDOWN_SECONDS': 1800,
    'RESERVATION_CANCEL_ESCALATION_WINDOW_SECONDS': 86400,
}.items():
    _reservation_value = int(os.getenv(_reservation_setting, str(_reservation_default)))
    if _reservation_value < 1:
        raise ValueError(_reservation_setting + ' must be a positive integer')
    globals()[_reservation_setting] = _reservation_value

# 允许同源 iframe 嵌入（供应商工作台内嵌子页面）
X_FRAME_OPTIONS = 'SAMEORIGIN'

# Application definition

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'corsheaders',
    'goods',
    'users',
    'carts',
    'orders',
    'engagement.apps.EngagementConfig',
    'pays',
    'news',
    'inventory',
    'logistics',
    'supplier',
    'admin_panel',
    'support_ai',
    'ai_storage',
]
MIDDLEWARE = [
    'tea_saas.request_logging.RequestLoggingMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.common.CommonMiddleware',
    # 'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'tea_saas.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates', BASE_DIR / 'client' / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'tea_saas.currency.template_context',
            ],
        },
    },
]

WSGI_APPLICATION = 'tea_saas.wsgi.application'

# Database
# https://docs.djangoproject.com/en/3.2/ref/settings/#databases

from tea_saas.database import database_config
DATABASES, AI_STORAGE_DB_ALIAS = database_config(os.environ)
DATABASE_ROUTERS = ['ai_storage.router.AiStorageRouter']
AI_OLLAMA_BASE_URL = os.getenv('AI_OLLAMA_BASE_URL', 'http://127.0.0.1:11434').rstrip('/')
AI_OLLAMA_MODEL = os.getenv('AI_OLLAMA_MODEL', 'bge-m3')
AI_OLLAMA_REVISION = os.getenv('AI_OLLAMA_REVISION', 'latest')
AI_EMBEDDING_SPACE_KEY = os.getenv('AI_EMBEDDING_SPACE_KEY', 'bge-m3-1024-v1')
AI_RERANK_BASE_URL = os.getenv('AI_RERANK_BASE_URL', 'http://127.0.0.1:18081').rstrip('/')
AI_RERANK_MODELS = ('BAAI/bge-reranker-v2-m3',)
AI_RERANK_REVISION = os.getenv('AI_RERANK_REVISION', '953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e')

# Password validation
# https://docs.djangoproject.com/en/3.2/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# Internationalization
# https://docs.djangoproject.com/en/3.2/topics/i18n/

LANGUAGE_CODE = 'zh-Hans'

TIME_ZONE = 'Asia/Shanghai'

USE_I18N = True

USE_TZ = True

# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/3.2/howto/static-files/

STATIC_URL = '/static/'
STATICFILES_DIRS = [
    BASE_DIR / 'client' / 'static',
]

# Default primary key field type
# https://docs.djangoproject.com/en/3.2/ref/settings/#default-auto-field

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
###################CORS配置开始#######################

CORS_ALLOW_ALL_ORIGINS = False

CORS_ALLOWED_ORIGINS = [
    'http://127.0.0.1:8000',
    'http://localhost:8000',
    'http://127.0.0.1:8081',
    'http://localhost:8081',
]

CORS_ALLOW_METHODS = (
    "DELETE",
    "GET",
    "OPTIONS",
    "PATCH",
    "POST",
    "PUT",
)

CORS_ALLOW_HEADERS = (
    "accept",
    "authorization",
    "content-type",
    "user-agent",
    "x-csrftoken",
    "x-requested-with",
)
###################CORS配置结束#######################
####################JWT配置开始#######################
JWT_SECRET_KEY = os.environ['JWT_SECRET_KEY']
SUPPORT_API_KEY = os.environ['SUPPORT_API_KEY']
SUPPORT_MODEL = os.environ['SUPPORT_MODEL']
SUPPORT_BASE_URL = os.environ['SUPPORT_BASE_URL']
SUPPORT_THINKING = os.environ.get('SUPPORT_THINKING', '')

# Application Agent data access is MCP-only. SDK stays in its Python 3.12 env.
SUPPORT_MCP_TRANSPORT = os.getenv('SUPPORT_MCP_TRANSPORT', 'http')
SUPPORT_MCP_URL = os.getenv('SUPPORT_MCP_URL', 'http://127.0.0.1:18082/mcp')
SUPPORT_MCP_SERVICE_TOKEN = os.getenv('SUPPORT_MCP_SERVICE_TOKEN', '')
SUPPORT_MCP_PYTHON = os.getenv('SUPPORT_MCP_PYTHON', str(BASE_DIR / 'tools' / 'tea_saas_mcp' / '.venv' /
                               ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')))
SUPPORT_MCP_CALL_TIMEOUT = float(os.getenv('SUPPORT_MCP_CALL_TIMEOUT', '40'))
SUPPORT_MCP_REQUEST_TIMEOUT = float(os.getenv('SUPPORT_MCP_REQUEST_TIMEOUT', '120'))
SUPPORT_MCP_PRIVATE_ROOT = BASE_DIR / '.scratch' / 'agent-mcp'

# Request-local RAG expansion. Operational model/reranker settings still come
# from AgentConfiguration; these bounded pipeline switches need no DB migration.
SUPPORT_RAG_QUERY_ENABLED = os.getenv('SUPPORT_RAG_QUERY_ENABLED', 'true').lower() == 'true'
SUPPORT_TASK_STATE_ENABLED = os.getenv('SUPPORT_TASK_STATE_ENABLED', 'false').lower() == 'true'
# Automatic account preference updates require the new schema and a worker.
# Never opt a running environment into model calls through a code update.
SUPPORT_AUTO_PROFILE_ENABLED = os.getenv('SUPPORT_AUTO_PROFILE_ENABLED', 'false').lower() == 'true'
SUPPORT_RAG_QUERY_LANGUAGES = tuple(v.strip() for v in os.getenv('SUPPORT_RAG_QUERY_LANGUAGES', 'zh,en').split(',') if v.strip())
SUPPORT_RAG_MAX_QUERIES = int(os.getenv('SUPPORT_RAG_MAX_QUERIES', '4'))
SUPPORT_RAG_REWRITE_CALLS = int(os.getenv('SUPPORT_RAG_REWRITE_CALLS', '1'))
SUPPORT_RAG_REWRITE_TIMEOUT = float(os.getenv('SUPPORT_RAG_REWRITE_TIMEOUT', '5'))
SUPPORT_RAG_RETRY_ENABLED = os.getenv('SUPPORT_RAG_RETRY_ENABLED', 'true').lower() == 'true'
SUPPORT_RAG_BUDGET_SECONDS = float(os.getenv('SUPPORT_RAG_BUDGET_SECONDS', '25'))
SUPPORT_RAG_WEAK_SCORE = float(os.getenv('SUPPORT_RAG_WEAK_SCORE', '0.1'))
SUPPORT_RAG_HYBRID_ENABLED = os.getenv('SUPPORT_RAG_HYBRID_ENABLED', 'true').lower() == 'true'
SUPPORT_RAG_RERANK_CANDIDATES = int(os.getenv('SUPPORT_RAG_RERANK_CANDIDATES', '20'))
SUPPORT_RAG_CACHE_ENABLED = os.getenv('SUPPORT_RAG_CACHE_ENABLED', 'true').lower() == 'true'
SUPPORT_RAG_CACHE_TTL = int(os.getenv('SUPPORT_RAG_CACHE_TTL', '300'))
SUPPORT_RAG_SINGLE_CONTEXT_CHARS = int(os.getenv('SUPPORT_RAG_SINGLE_CONTEXT_CHARS', '3000'))
SUPPORT_RAG_MULTI_CONTEXT_CHARS = int(os.getenv('SUPPORT_RAG_MULTI_CONTEXT_CHARS', '8000'))
ADMIN_INITIAL_PASSWORD = os.environ['ADMIN_INITIAL_PASSWORD']
# Compatibility only for the immutable users/0007 data migration; no active feature.
CUSTOMS_INITIAL_PASSWORD = os.environ.get('CUSTOMS_INITIAL_PASSWORD', ADMIN_INITIAL_PASSWORD)
####################JWT配置结束#######################
####################Redis服务器########################
CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": os.getenv('REDIS_CACHE_URL', 'redis://127.0.0.1:6379/0'),
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
            "PASSWORD": os.getenv('REDIS_PASSWORD') or None,
            "CONNECTION_POOL_KWARGS": {
                "max_connections": 100,
                "decode_responses": True
            }
        }
    },
    "carts": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": os.getenv('REDIS_CARTS_URL', 'redis://127.0.0.1:6379/1'),
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
            "PASSWORD": os.getenv('REDIS_PASSWORD') or None,
            "CONNECTION_POOL_KWARGS": {
                "max_connections": 100,
                "decode_responses": True
            }
        }
    },
}
####################Redis服务器#######################


#####################媒体文件配置#######################
MEDIA_URL = '/media/'
MEDIA_ROOT = Path(os.getenv('DJANGO_MEDIA_ROOT', str(BASE_DIR / 'media')))
TEA_SAAS_MEDIA = "http://127.0.0.1:8000/media/"
#####################媒体文件配置######################


####################支付宝配置开始#####################


ALIPAY_SALLER_NAME = 'tea_saas'
ALIPAY_PAY_URL = os.environ['ALIPAY_PAY_URL']
ALIPAY_APP_ID = os.environ['ALIPAY_APP_ID']
ALIPAY_APP_PRIVATE_KEY = os.environ['ALIPAY_APP_PRIVATE_KEY']
ALIPAY_APP_NOTIFY_URL = os.environ['ALIPAY_APP_NOTIFY_URL']
ALIPAY_SELLER_ID = os.getenv('ALIPAY_SELLER_ID', '').strip()
# 支付完成后跳转的前端页面地址（pays/notify 已改为动态获取，此配置作为备用）
FRONTEND_BASE_URL = os.environ['FRONTEND_BASE_URL']


####################支付宝配置结束#####################

# Runtime logs never serialize request/response bodies or raw exception messages.
from tea_saas.runtime_logging import build_logging_config
LOGGING = build_logging_config(BASE_DIR)
LOGGING_CONFIG = 'tea_saas.runtime_logging.configure_logging'
