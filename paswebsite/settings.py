import os
from pathlib import Path
import environ
import dj_database_url
import pymysql
import cloudinary
import cloudinary.uploader
import cloudinary.api

# -------------------------------------------------
# Base directory and environment setup
# -------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(
    DEBUG=(bool, False)
)
environ.Env.read_env(BASE_DIR / ".env")

pymysql.install_as_MySQLdb()

# -------------------------------------------------
# Basic Project Settings 
# -------------------------------------------------
SECRET_KEY = env("DJANGO_SECRET_KEY")
DEBUG = env("DEBUG")

# Hosts are environment-driven so a deploy does not require a code change.
# Getting this wrong returns HTTP 400 for EVERY request, with a message that
# does not obviously point at ALLOWED_HOSTS. 
ALLOWED_HOSTS = env.list(
    "ALLOWED_HOSTS",
    default=["pass247.net", "www.pass247.net", "localhost", "127.0.0.1"],
)

# Render injects the service's public hostname at runtime. Adding it
# automatically means the app works on the first deploy, before you know the
# generated *.onrender.com address.
RENDER_EXTERNAL_HOSTNAME = env("RENDER_EXTERNAL_HOSTNAME", default="")
if RENDER_EXTERNAL_HOSTNAME:
    ALLOWED_HOSTS.append(RENDER_EXTERNAL_HOSTNAME)

# -------------------------------------------------
# Installed Apps src/components/Interview/InterviewLevels.jsx

# src/components/pages/Careers.jsx
# -------------------------------------------------
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",

    # Your apps
    "pasApp",
    "users",
    "Blog",
    "payments",
    "quiz",
    "untimed_quiz",
    "exams",
    "result_checker",

    # Third-party apps
    "rest_framework",
    "rest_framework.authtoken",  # For token authentication
    "drf_yasg",
    "django_filters",
    "corsheaders",

    # UI/UX helpers
    "crispy_forms",
    "crispy_bootstrap5",
    "bootstrap5",
    "widget_tweaks",
    "import_export",

    # Cloudinary
    "cloudinary",
    "cloudinary_storage",
]

# -------------------------------------------------
# Middleware
# -------------------------------------------------
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",  # CORS middleware at the top
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "middleware.admin_bypass_middleware.AdminBypassMiddleware",
]

# -------------------------------------------------
# CORS Settings for React Development
# -------------------------------------------------
# Local dev origins are always allowed; production origins come from the
# environment so a new deploy URL does not require a code change.
# NOTE: this is the origin the BROWSER loads the app from (the Vite dev
# server, or the deployed frontend) — not the port Django itself runs on.
_LOCAL_ORIGINS = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:5173",   # Vite dev server
    "http://127.0.0.1:5173",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
    "http://localhost:8080",
    "http://127.0.0.1:8080",
]

CORS_ALLOWED_ORIGINS = env.list(
    "CORS_ALLOWED_ORIGINS",
    default=["https://pass247.net", "https://www.pass247.net"],
) + (_LOCAL_ORIGINS if DEBUG else [])

# Allow credentials (cookies, authorization headers)
CORS_ALLOW_CREDENTIALS = True

# Allow all necessary methods
CORS_ALLOW_METHODS = [
    'DELETE',
    'GET',
    'OPTIONS',
    'PATCH',
    'POST',
    'PUT',
]

# Allow these additional headers if needed
CORS_ALLOW_HEADERS = [
    'accept',
    'accept-encoding',
    'authorization',
    'content-type',
    'dnt',
    'origin',
    'user-agent',
    'x-csrftoken',
    'x-requested-with',
]

# Preflight request cache duration (in seconds)
CORS_PREFLIGHT_MAX_AGE = 86400

# -------------------------------------------------
# CSRF Settings for React Integration
# -------------------------------------------------
CSRF_COOKIE_NAME = 'csrftoken'
CSRF_COOKIE_HTTPONLY = False  # Allow JavaScript to read the token (CRITICAL for React)
CSRF_COOKIE_SAMESITE = 'Lax'  # Required for cross-origin requests
# CSRF_COOKIE_SECURE is set conditionally below, in the Security Settings section
CSRF_COOKIE_PATH = '/'
CSRF_USE_SESSIONS = False  # Store CSRF token in cookie, not session
# Must include every origin that submits forms/POSTs, or Django rejects them
# with 403. On Render the *.onrender.com host is added automatically below.
CSRF_TRUSTED_ORIGINS = env.list(
    "CSRF_TRUSTED_ORIGINS",
    default=["https://pass247.net", "https://www.pass247.net"],
) + (_LOCAL_ORIGINS if DEBUG else [])

if RENDER_EXTERNAL_HOSTNAME:
    CSRF_TRUSTED_ORIGINS.append(f"https://{RENDER_EXTERNAL_HOSTNAME}")
    CORS_ALLOWED_ORIGINS.append(f"https://{RENDER_EXTERNAL_HOSTNAME}")

# -------------------------------------------------
# Session Settings
# -------------------------------------------------
SESSION_COOKIE_NAME = 'sessionid'
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
# SESSION_COOKIE_SECURE is set conditionally below, in the Security Settings section
SESSION_COOKIE_PATH = '/'
SESSION_COOKIE_AGE = 1209600  # 2 weeks in seconds
SESSION_ENGINE = 'django.contrib.sessions.backends.db'
SESSION_SAVE_EVERY_REQUEST = True  # Refresh session on each request
SESSION_EXPIRE_AT_BROWSER_CLOSE = False

# -------------------------------------------------
# URL & WSGI Configuration
# -------------------------------------------------
ROOT_URLCONF = "paswebsite.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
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

WSGI_APPLICATION = "paswebsite.wsgi.application"

# -------------------------------------------------
# REST Framework settings
# -------------------------------------------------
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework.authentication.SessionAuthentication',
        'rest_framework.authentication.TokenAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticatedOrReadOnly',
    ],
    'DEFAULT_FILTER_BACKENDS': [
        'django_filters.rest_framework.DjangoFilterBackend',
        'rest_framework.filters.SearchFilter',
        'rest_framework.filters.OrderingFilter',
    ],
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 20,
    'DEFAULT_SCHEMA_CLASS': 'rest_framework.schemas.coreapi.AutoSchema',
    'DATETIME_FORMAT': '%Y-%m-%d %H:%M:%S',
    # NOTE: do NOT set UNAUTHENTICATED_USER / UNAUTHENTICATED_TOKEN to None.
    # DRF's Request._not_authenticated() does:
    #     if api_settings.UNAUTHENTICATED_USER:
    #         self.user = api_settings.UNAUTHENTICATED_USER()
    #     else:
    #         self.user = None
    # so overriding these with None makes request.user None (instead of
    # AnonymousUser) for every anonymous request. Any view that then calls
    # request.user.is_authenticated - which includes is_admin() and most of
    # the quiz/interview viewsets - raises AttributeError and returns a 500.
    # Because IsAuthenticatedOrReadOnly permits anonymous GETs, this broke
    # public pages (e.g. /interview/<slug>) for every logged-out visitor.
    # Leaving these unset keeps DRF's default AnonymousUser behaviour.
    # Rate limiting: this covers every ViewSet/@api_view-based endpoint
    # (exam sessions, question banks, quiz submit endpoints, etc.) with no
    # per-view code needed. Plain Django JsonResponse views (login/register/
    # forgot-password) aren't APIViews, so they're rate-limited separately -
    # see utils/rate_limit.py.
    'DEFAULT_THROTTLE_CLASSES': [
        'rest_framework.throttling.AnonRateThrottle',
        'rest_framework.throttling.UserRateThrottle',
    ],
    'DEFAULT_THROTTLE_RATES': {
        'anon': '100/hour',
        'user': '2000/hour',
    },
}

# -------------------------------------------------
# Database - Use local database for development
# -------------------------------------------------
# Using SQLite for local development
DATABASES = {
    # Driven by DATABASE_URL, falling back to SQLite for local development.
    #
    # This matters on any platform with an ephemeral filesystem (Render,
    # Heroku, Fly, most containers): a SQLite file lives on disk, and that
    # disk is recreated on every deploy and every restart. Users, payments,
    # questions and exam sessions would silently vanish each time you push.
    #
    # SQLite also serialises writes, so concurrent submissions during a timed
    # exam produce "database is locked" errors even before deploys wipe it.
    #
    # On Render: create a Postgres instance and set DATABASE_URL to its
    # Internal Database URL. conn_max_age reuses connections across requests;
    # ssl_require is on whenever a real DATABASE_URL is supplied.
    'default': dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=600,
        conn_health_checks=True,
        ssl_require=bool(env('DATABASE_URL', default='')),
    )
}

# MySQL configuration (commented out for now)
# DATABASES = {
#     "default": {
#         "ENGINE": "django.db.backends.mysql",
#         "NAME": env("DB_NAME", default="pas_local_db"),
#         "USER": env("DB_USER", default="root"),
#         "PASSWORD": env("DB_PASSWORD", default=""),
#         "HOST": env("DB_HOST", default="localhost"),
#         "PORT": env("DB_PORT", default="3306"),
#         "OPTIONS": {
#             "init_command": "SET sql_mode='STRICT_TRANS_TABLES'",
#         },
#     }
# }

# Production database config (commented out for now)
# DATABASES = {
#     "default": dj_database_url.config(
#         default=env("DATABASE_URL"),
#         conn_max_age=600,
#         ssl_require=True,
#     )
# }

# -------------------------------------------------
# Password Validators
# -------------------------------------------------
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# -------------------------------------------------
# Internationalization
# -------------------------------------------------
LANGUAGE_CODE = "en-us"
TIME_ZONE = "Africa/Lagos"
USE_I18N = True
USE_TZ = True

# -------------------------------------------------
# Static & Media Files
# -------------------------------------------------
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

# For development, use local static files
STATICFILES_DIRS = [
    BASE_DIR / "static",
]

# React build files location (for production)
REACT_APP_DIR = BASE_DIR / "frontend" / "build"
if REACT_APP_DIR.exists():
    STATICFILES_DIRS.append(REACT_APP_DIR / "static")

# Static files storage
# WhiteNoise is already in MIDDLEWARE, but was paired with Django's plain
# storage backend — so static files were served uncompressed and without
# cache-busting hashes. CompressedManifestStaticFilesStorage adds both.
#
# Kept off in DEBUG: the manifest backend raises if a referenced file is
# missing from the manifest, which breaks the dev server before you have run
# collectstatic.
if DEBUG:
    STATICFILES_STORAGE = "django.contrib.staticfiles.storage.StaticFilesStorage"
else:
    STATICFILES_STORAGE = "whitenoise.storage.CompressedManifestStaticFilesStorage"

# Cloudinary for media uploads
CLOUDINARY_STORAGE = {
    "CLOUD_NAME": env("CLOUDINARY_CLOUD_NAME"),
    "API_KEY": env("CLOUDINARY_API_KEY"),
    "API_SECRET": env("CLOUDINARY_API_SECRET"),
}

DEFAULT_FILE_STORAGE = "cloudinary_storage.storage.MediaCloudinaryStorage"

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

# -------------------------------------------------
# Crispy Forms
# -------------------------------------------------
CRISPY_ALLOWED_TEMPLATE_PACKS = "bootstrap5"
CRISPY_TEMPLATE_PACK = "bootstrap5"

# -------------------------------------------------
# Authentication
# -------------------------------------------------
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
# Must be a literal path, not a URL name. This was "login", but the only
# urlpattern named 'login' lives in users/urls.py, which is never include()d
# in paswebsite/urls.py. @login_required reverses LOGIN_URL to build its
# redirect, so an unauthenticated request to any plain-Django @login_required
# view raised NoReverseMatch -> HTTP 500 instead of redirecting. That affected
# 12 live endpoints, including every payment endpoint. '/login/' is the React
# route that actually serves the login page.
LOGIN_URL = "/login"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/"

# -------------------------------------------------
# Paystack Configuration
# -------------------------------------------------
# All Paystack credentials are read from the environment (.env locally,
# platform env vars in production) — NEVER hard-code keys here.
#
# ┌─────────────────────────────────────────────────────────────────────────┐
# │ TO PLUG IN A NEW PAYSTACK ACCOUNT (when O.A.M / client provides keys):   │
# │   1. Log in to https://dashboard.paystack.com                            │
# │   2. Settings ▸ API Keys & Webhooks ▸ copy the LIVE Secret & Public keys │
# │   3. Set these in the deployment environment (or .env):                  │
# │        PAYSTACK_LIVE_SECRET_KEY = sk_live_YOUR_SECRET_HERE        │
# │        PAYSTACK_LIVE_PUBLIC_KEY = pk_live_YOUR_PUBLIC_HERE        │
# │   4. On the same page, set the webhook URL to:                           │
# │        https://<your-domain>/api/payments/webhook/                       │
# │   5. Redeploy / restart — no code change is required.                    │
# │                                                                          │
# │   The two *_URL values below are Paystack's standard, stable endpoints   │
# │   and rarely change; they default correctly if left unset.               │
# └─────────────────────────────────────────────────────────────────────────┘
PAYSTACK_LIVE_SECRET_KEY = env("PAYSTACK_LIVE_SECRET_KEY", default="")
PAYSTACK_LIVE_PUBLIC_KEY = env("PAYSTACK_LIVE_PUBLIC_KEY", default="")
PAYSTACK_INITIALIZE_PAYMENT_URL = env(
    "PAYSTACK_INITIALIZE_PAYMENT_URL",
    default="https://api.paystack.co/transaction/initialize",
)
PAYSTACK_VERIFY_URL = env(
    "PAYSTACK_VERIFY_URL",
    default="https://api.paystack.co/transaction/verify/",
)

# -------------------------------------------------
# WAEC / JAMB result checker PINs (vtu.ng Partner API)
# -------------------------------------------------
# VTU_SECRET_KEY: the vtu_sk_live_... key from vtu.ng (Render > Environment).
#   Never commit it. Without it the Result Checker page shows "unavailable".
# VTU_BASE_URL: https://sandbox.vtu.ng/v1 for testing with a sandbox key.
# RESULT_CHECKER_SERVICE_FEE: Naira added to each PIN on top of the vtu.ng
#   price (covers Paystack charges). Set to 0 to sell at cost.
VTU_SECRET_KEY = env("VTU_SECRET_KEY", default="")
VTU_BASE_URL = env("VTU_BASE_URL", default="https://api.vtu.ng/v1")
RESULT_CHECKER_SERVICE_FEE = env.int("RESULT_CHECKER_SERVICE_FEE", default=200)

# -------------------------------------------------
# Email Configuration - environment driven
# -------------------------------------------------
APP_DISPLAY_NAME = env("APP_DISPLAY_NAME", default="PAS")

# NOTE ON EMAIL_HOST: this must match a name on the mail server's TLS
# certificate, or Python rejects the connection with
# SSLCertVerificationError: Hostname mismatch.
# mail.pass247.net presents a certificate for da34.host-ww.net ONLY (no
# wildcard), so EMAIL_HOST must be the server hostname even though the
# mailbox is @pass247.net. That combination is normal on shared hosting.
# Verify with:
#   openssl s_client -connect <host>:465 </dev/null 2>/dev/null \
#     | openssl x509 -noout -subject -ext subjectAltName
EMAIL_HOST = env("EMAIL_HOST", default="da34.host-ww.net")
EMAIL_PORT = env.int("EMAIL_PORT", default=465)
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=False)
EMAIL_USE_SSL = env.bool("EMAIL_USE_SSL", default=True)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="noreply@pass247.net")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
DEFAULT_FROM_EMAIL = env(
    "DEFAULT_FROM_EMAIL",
    default=f"{APP_DISPLAY_NAME} <{EMAIL_HOST_USER or 'noreply@pass247.net'}>",
)
SERVER_EMAIL = EMAIL_HOST_USER or "noreply@pass247.net"
# Kept well below a request-timeout budget: a hung mail server should not
# hold a worker open on every signup.
EMAIL_TIMEOUT = env.int("EMAIL_TIMEOUT", default=20)

# Falls back to the console backend when no password is configured, so a
# fresh checkout without credentials still runs - the mail prints to the
# terminal instead of erroring. With EMAIL_HOST_PASSWORD set (as in .env),
# real SMTP is used in every environment, including local development.
#
# Production (DEBUG=False) always uses a real backend: silently printing
# signup codes to the log meant new users never received their OTP and no
# error was reported anywhere.
# HTTPS email APIs, for hosts that block outbound SMTP ports (Render free
# instances block 25/465/587):
#   RESEND_API_KEY=<key from resend.com > API Keys>   (used automatically)
#   EMAIL_BACKEND=utils.email_backends.BrevoEmailBackend + BREVO_API_KEY
# DEFAULT_FROM_EMAIL must use a domain verified with the provider.
RESEND_API_KEY = env("RESEND_API_KEY", default="")
BREVO_API_KEY = env("BREVO_API_KEY", default="")

if RESEND_API_KEY:
    _DEFAULT_EMAIL_BACKEND = "utils.email_backends.ResendEmailBackend"
elif EMAIL_HOST_PASSWORD or not DEBUG:
    _DEFAULT_EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
else:
    _DEFAULT_EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
EMAIL_BACKEND = env("EMAIL_BACKEND", default=_DEFAULT_EMAIL_BACKEND)

# -------------------------------------------------
# Celery (optional) - Disable for development if not needed
# -------------------------------------------------
# CELERY_BROKER_URL = "redis://localhost:6379/0"
# CELERY_ACCEPT_CONTENT = ["json"]
# CELERY_TASK_SERIALIZER = "json"

# -------------------------------------------------
# Security Settings - environment-conditional
# -------------------------------------------------
# Previously these were hardcoded to False/0 with a "disable for development"
# comment, but nothing actually varied them by environment - meaning a
# production deployment of this exact settings.py would have served
# session/CSRF cookies over plain HTTP with no HSTS. DEBUG should always be
# False in production (see README/deployment docs), so we key off it here.
if DEBUG:
    SECURE_SSL_REDIRECT = False
    SESSION_COOKIE_SECURE = False
    CSRF_COOKIE_SECURE = False
    SECURE_HSTS_SECONDS = 0
    SECURE_HSTS_INCLUDE_SUBDOMAINS = False
    SECURE_HSTS_PRELOAD = False
    SECURE_CONTENT_TYPE_NOSNIFF = False
    SECURE_BROWSER_XSS_FILTER = False
else:
    SECURE_SSL_REDIRECT = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31536000  # 1 year
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_BROWSER_XSS_FILTER = True
    # If you deploy behind a reverse proxy/load balancer that terminates TLS
    # (nginx, Render, Railway, Heroku-style platforms) and forwards plain HTTP
    # to gunicorn, Django needs this to correctly detect the original request
    # was HTTPS - without it, SECURE_SSL_REDIRECT can cause a redirect loop.
    # Remove this line if you terminate TLS directly in front of gunicorn
    # without a proxy setting this header.
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SESSION_COOKIE_SAMESITE = 'None'
    CSRF_COOKIE_SAMESITE = 'None'

# `manage.py test` uses Django's plain-HTTP test client. With DEBUG=False
# (e.g. running the suite in the Render shell) SECURE_SSL_REDIRECT would turn
# every test request into a 301 to https://, so no view is ever reached.
# Only the test runner is affected; the live site keeps the HTTPS redirect.
import sys as _sys
if len(_sys.argv) > 1 and _sys.argv[1] == 'test':
    SECURE_SSL_REDIRECT = False
    # The manifest storage needs `collectstatic` output; admin pages rendered
    # in tests would otherwise fail with "Missing staticfiles manifest entry".
    STATICFILES_STORAGE = "django.contrib.staticfiles.storage.StaticFilesStorage"

# -------------------------------------------------
# Django Debug Toolbar (optional - for development)
# -------------------------------------------------
if DEBUG:
    try:
        import debug_toolbar
        INSTALLED_APPS.append('debug_toolbar')
        MIDDLEWARE.append('debug_toolbar.middleware.DebugToolbarMiddleware')
        INTERNAL_IPS = ['127.0.0.1']
    except ImportError:
        pass

# -------------------------------------------------
# Logging Configuration
# -------------------------------------------------
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {module} {process:d} {thread:d} {message}',
            'style': '{',
        },
        'simple': {
            'format': '{levelname} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'verbose',
        },
        'file': {
            'class': 'logging.FileHandler',
            'filename': BASE_DIR / 'logs' / 'django.log',
            'formatter': 'verbose',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': 'INFO',
    },
    'loggers': {
        'django': {
            'handlers': ['console'],
            'level': 'INFO',
            'propagate': False,
        },
        'exams': {
            'handlers': ['console'],
            'level': 'DEBUG' if DEBUG else 'INFO',
            'propagate': False,
        },
    },
}

# Create logs directory if it doesn't exist
LOGS_DIR = BASE_DIR / 'logs'
if not LOGS_DIR.exists():
    LOGS_DIR.mkdir(parents=True, exist_ok=True)

# -------------------------------------------------
# Custom Settings for React Integration
# -------------------------------------------------
# Base URL for API (useful for React environment variables)
API_BASE_URL = '/api'

# Frontend URL — used to build password-reset links in emails.
# Wrong value here sends users to a dead link, and the failure is invisible
# server-side. The dev default matches the Vite dev server port, not 3000.
FRONTEND_URL = env(
    "FRONTEND_URL",
    default="http://localhost:5173" if DEBUG else "https://pass247.net",
)

# -------------------------------------------------
# Cache settings (optional)
# -------------------------------------------------
if DEBUG:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        }
    }
else:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        }
    }