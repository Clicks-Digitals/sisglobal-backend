from datetime import timedelta

from django.utils import timezone
from rest_framework.authentication import TokenAuthentication
from rest_framework.exceptions import AuthenticationFailed

from .services import siteconfig


class CmsTokenAuthentication(TokenAuthentication):
    """Token sign-in that ends after the number of days set under Settings, Security (0 means it does not end)."""

    def authenticate_credentials(self, key):
        user, token = super().authenticate_credentials(key)
        days = siteconfig.current(siteconfig.SETTINGS).get("security", {}).get("sessionDays", 0)
        if days and token.created < timezone.now() - timedelta(days=days):
            token.delete()
            raise AuthenticationFailed("Your sign-in has ended. Sign in again to continue.")
        return user, token
