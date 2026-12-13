from .base import *  # noqa: F403

DEBUG = False

# Behind the host's HTTPS proxy, so links the API builds (such as image addresses) use https.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# Railway's own address, and the address it uses to check the service is up.
if env("RAILWAY_ENVIRONMENT", default=""):
    ALLOWED_HOSTS = list(dict.fromkeys([*ALLOWED_HOSTS, ".up.railway.app", ".railway.app"]))
