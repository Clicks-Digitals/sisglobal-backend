from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env(
    DJANGO_DEBUG=(bool, False),
    DJANGO_ALLOWED_HOSTS=(list, ["localhost", "127.0.0.1"]),
    CORS_ALLOWED_ORIGINS=(list, []),
)

environ.Env.read_env(BASE_DIR / ".env", overwrite=False)

SECRET_KEY = env("DJANGO_SECRET_KEY")
DEBUG = env("DJANGO_DEBUG")
ALLOWED_HOSTS = env("DJANGO_ALLOWED_HOSTS")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework",
    "rest_framework.authtoken",
    "apps.api.apps.ApiConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # The website's content is one sizeable JSON response; compressed it is a fraction of the size.
    "django.middleware.gzip.GZipMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# A single DATABASE_URL (as Railway provides) takes precedence over the separate DB_* settings.
if env("DATABASE_URL", default=""):
    DATABASES = {"default": env.db("DATABASE_URL")}
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": env("DB_NAME"),
            "USER": env("DB_USER"),
            "PASSWORD": env("DB_PASSWORD"),
            "HOST": env("DB_HOST"),
            "PORT": env("DB_PORT"),
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

# Images uploaded through the CMS. In production point MEDIA_ROOT at storage that
# survives deploys (on Railway, a mounted volume).
MEDIA_URL = "media/"
MEDIA_ROOT = env("MEDIA_ROOT", default=str(BASE_DIR / "media"))

# Files visitors attach to forms (CVs). Never served by a public address: the API
# hands them only to signed-in CMS users. In production this needs storage that
# survives deploys too.
PRIVATE_ROOT = env("PRIVATE_ROOT", default=str(BASE_DIR / "private"))

# How many published versions of each page are kept for restoring. The version from before the
# CMS first changed a page is kept on top of these.
CMS_VERSIONS_KEPT = env.int("CMS_VERSIONS_KEPT", default=30)

# Set on a copy of the CMS that exists for testing. The CMS shows a “Test copy” mark, and the
# automated audit refuses to run against an API that does not say it is one.
CMS_SANDBOX = env.bool("CMS_SANDBOX", default=False)

# Where “manage.py cms_backup” writes its dated backups. In production point this at storage
# that outlives a deployment, away from MEDIA_ROOT and PRIVATE_ROOT.
CMS_BACKUP_DIR = env("CMS_BACKUP_DIR", default=str(BASE_DIR / "backups"))

# Email: invitations and form notifications, sent from info@sisglobal.net through
# Microsoft 365 (the Graph API, see apps/api/mail.py). Everything is set here, so the
# server needs no mail settings; any of these can still be overridden from the environment.
# The client secret is committed at the owner's request. If Microsoft revokes it, create a
# new one in Azure and replace it here (or set MS_GRAPH_CLIENT_SECRET on the server).
MS_GRAPH_TENANT_ID = env("MS_GRAPH_TENANT_ID", default="3e60a9a6-1830-47d4-b994-19fdd4e5d6ff")
MS_GRAPH_CLIENT_ID = env("MS_GRAPH_CLIENT_ID", default="b2f81adf-bcf6-41ca-8629-6d24b76be372")
MS_GRAPH_CLIENT_SECRET = env("MS_GRAPH_CLIENT_SECRET", default="bsU8Q~i_wCiEGQM~M-1E2UcwZVmO5iRAzuD1ybos")
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="SIS Global <info@sisglobal.net>")

# Another transport can still be chosen, e.g. SMTP (EMAIL_HOST=…) or, for local testing,
#   EMAIL_BACKEND=django.core.mail.backends.filebased.EmailBackend  EMAIL_FILE_PATH=/some/folder
EMAIL_HOST = env("EMAIL_HOST", default="")
EMAIL_BACKEND = env(
    "EMAIL_BACKEND",
    default="apps.api.mail.GraphEmailBackend" if MS_GRAPH_CLIENT_SECRET else "django.core.mail.backends.smtp.EmailBackend",
)
EMAIL_FILE_PATH = env("EMAIL_FILE_PATH", default="")
EMAIL_HOST_CONFIGURED = bool(EMAIL_HOST) or not EMAIL_BACKEND.endswith("smtp.EmailBackend")
EMAIL_PORT = env.int("EMAIL_PORT", default=587)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=True)
EMAIL_TIMEOUT = 10

# The address of the CMS panel, used for links in invitation emails.
CMS_URL = env("CMS_URL", default="").rstrip("/")

# How long an invitation or password link stays valid.
PASSWORD_RESET_TIMEOUT = 60 * 60 * 24 * 7

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "DEFAULT_PARSER_CLASSES": [
        "rest_framework.parsers.JSONParser",
    ],
    # The CMS panel runs on another domain, so it signs in with a token rather than a cookie.
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "apps.api.authentication.CmsTokenAuthentication",
    ],
    # Closed by default: a view is public only if it says so itself.
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "login": "10/min",
        # Per visitor address, for the website's public forms.
        "forms": "6/min",
    },
}

CORS_ALLOWED_ORIGINS = env("CORS_ALLOWED_ORIGINS")
