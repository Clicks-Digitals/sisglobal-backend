import copy
import os

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from apps.api.services import siteconfig
from apps.api.services.roles import ROLE_BY_ID, set_role, sync_roles


class Command(BaseCommand):
    help = (
        "Create or update one CMS account from CMS_ADMIN_USERNAME and CMS_ADMIN_PASSWORD. "
        "Does nothing when either is unset, so a normal deploy leaves accounts alone. "
        "Remove those variables after the first deploy."
    )

    def handle(self, *args, **options):
        username = os.environ.get("CMS_ADMIN_USERNAME", "").strip()
        password = os.environ.get("CMS_ADMIN_PASSWORD", "")
        user = None
        if username and password:
            role = os.environ.get("CMS_ADMIN_ROLE", "admin").strip() or "admin"
            if role not in ROLE_BY_ID:
                role = "admin"
            sync_roles()
            user_model = get_user_model()
            user = user_model.objects.filter(username=username).first() or user_model(username=username)
            email = os.environ.get("CMS_ADMIN_EMAIL", "").strip()
            if email:
                user.email = email
            user.is_active = True
            user.set_password(password)
            user.save()
            set_role(user, role)
            self.stdout.write(self.style.SUCCESS(f"Bootstrap account {username} is ready."))
        else:
            self.stdout.write("No bootstrap account requested.")
            user = get_user_model().objects.filter(is_staff=True).order_by("id").first()
        self._publish_site_url(user)

    def _publish_site_url(self, user):
        """Record the public address so the sitemap and canonical links point at the live site."""
        site_url = os.environ.get("CMS_SITE_URL", "").strip().rstrip("/")
        if not site_url or user is None:
            return
        seo = copy.deepcopy(siteconfig.current(siteconfig.SEO))
        if seo.get("global", {}).get("siteUrl") == site_url:
            return
        seo.setdefault("global", {})["siteUrl"] = site_url
        siteconfig.save(siteconfig.SEO, seo, user)
        self.stdout.write(self.style.SUCCESS(f"Website address set to {site_url}."))
