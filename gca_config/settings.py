import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Chargement automatique des variables secrètes depuis .env (si présent)
_env_file = BASE_DIR / '.env'
if _env_file.exists():
    with open(_env_file, 'r', encoding='utf-8') as _f:
        for _line in _f:
            _line = _line.strip()
            if not _line or _line.startswith('#') or '=' not in _line:
                continue
            _k, _v = _line.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

SECRET_KEY = os.getenv('DJANGO_SECRET_KEY', 'gca-dev-fallback-secret-key-2026')

DEBUG = os.getenv('DJANGO_DEBUG', 'True').lower() in ('1', 'true', 'yes')

ALLOWED_HOSTS = [
    h.strip() for h in os.getenv('DJANGO_ALLOWED_HOSTS', '*').split(',') if h.strip()
]

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    
    # Genius Chess Academy Apps
    'core',
    'academy',
    'finance',
    'portal',
]

AUTH_USER_MODEL = 'academy.User'

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    
    # GCA Bilingual RTL/LTR Engine
    'core.middleware.BilingualMiddleware',
]

ROOT_URLCONF = 'gca_config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                
                # GCA Bilingual Context (CURRENT_LANG, IS_RTL, translations, formatters)
                'core.context_processors.bilingual_context',
            ],
        },
    },
]

WSGI_APPLICATION = 'gca_config.wsgi.application'

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'fr'
TIME_ZONE = 'Africa/Casablanca'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

LOGIN_URL = 'portal:login'
LOGIN_REDIRECT_URL = 'portal:dashboard'
LOGOUT_REDIRECT_URL = 'portal:login'

CSRF_TRUSTED_ORIGINS = [
    'https://app.geniuschessacademy.ma',
    'http://app.geniuschessacademy.ma',
    'https://geniuschess.ma',
    'https://www.geniuschess.ma',
    'http://geniuschess.ma',
    'http://www.geniuschess.ma',
    'http://127.0.0.1:8000',
    'http://localhost:8000',
    'http://127.0.0.1',
    'http://localhost',
]

CSRF_FAILURE_VIEW = 'portal.views.csrf_failure_view'

# Sécurisation des cookies et détection HTTPS derrière Nginx en production
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

# Code de sécurité financier (configuré via .env en production)
ADMIN_FINANCIAL_SECURITY_CODE = os.getenv('ADMIN_FINANCIAL_SECURITY_CODE', '8081')

# Configuration Mode WhatsApp Automatique
# Fournisseur actif : 'auto' (Meta Cloud API si configurée, sinon UltraMsg, sinon WAHA), 'meta', 'waha', 'ultramsg'
WHATSAPP_PROVIDER = os.getenv('WHATSAPP_PROVIDER', 'auto')

# 1. Meta WhatsApp Business Cloud API (Officiel - Recommandé 99.9% fiabilité)
WHATSAPP_META_ACCESS_TOKEN = os.getenv('WHATSAPP_META_ACCESS_TOKEN', '')
WHATSAPP_META_PHONE_NUMBER_ID = os.getenv('WHATSAPP_META_PHONE_NUMBER_ID', '')
WHATSAPP_META_API_VERSION = os.getenv('WHATSAPP_META_API_VERSION', 'v21.0')
WHATSAPP_META_USE_TEMPLATES = os.getenv('WHATSAPP_META_USE_TEMPLATES', 'false').lower() in ('1', 'true', 'yes')
WHATSAPP_META_TEMPLATE_REMINDER_FR = os.getenv('WHATSAPP_META_TEMPLATE_REMINDER_FR', 'rappel_seance_fr')
WHATSAPP_META_TEMPLATE_REMINDER_AR = os.getenv('WHATSAPP_META_TEMPLATE_REMINDER_AR', 'rappel_seance_ar')

# 2. Passerelle WAHA (WhatsApp HTTP API locale) ou UltraMsg
WHATSAPP_GATEWAY_URL = os.getenv('WHATSAPP_GATEWAY_URL', 'http://127.0.0.1:3000/api/sendText')
WHATSAPP_TOKEN = os.getenv('WHATSAPP_TOKEN', '')
WHATSAPP_SESSION_NAME = os.getenv('WHATSAPP_SESSION_NAME', 'default')
WHATSAPP_INSTANCE_ID = os.getenv('WHATSAPP_INSTANCE_ID', '')

# Configuration Google Drive (Stockage Cloud 5 To pour Photos & Vidéos via OAuth2 Personnel)
GOOGLE_DRIVE_FOLDER_ID = os.getenv('GOOGLE_DRIVE_FOLDER_ID', '1MwD-jVDclNwRSjtFr9UbnUWOM-TvwKTh')
GOOGLE_DRIVE_OAUTH_FILE = os.getenv(
    'GOOGLE_DRIVE_OAUTH_FILE',
    os.path.join(BASE_DIR, 'google_drive_oauth.json')
)
GOOGLE_DRIVE_CREDENTIALS_FILE = os.getenv(
    'GOOGLE_DRIVE_CREDENTIALS_FILE',
    os.path.join(BASE_DIR, 'google_drive_credentials.json')
)


