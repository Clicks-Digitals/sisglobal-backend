from django.apps import AppConfig
from django.db.models.signals import post_migrate


def _sync_roles(sender, **kwargs):
    # Permissions are created after migrating, so this is the first moment the roles can be given theirs.
    from .services.roles import sync_roles

    sync_roles()


class ApiConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.api"
    label = "api"
    verbose_name = "API"

    def ready(self):
        post_migrate.connect(_sync_roles, sender=self)
