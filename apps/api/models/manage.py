import os

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.db import models

from .content import Document


class SiteConfig(models.Model):
    """Site-wide settings that are not page content: navigation, SEO, general settings, hidden pages.

    One row per kind, holding its value as JSON. A kind with no row uses the
    website's built-in default, so the public site is unchanged until someone saves.
    """

    key = models.SlugField(max_length=40, unique=True)
    value = models.JSONField()
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["key"]
        # What a CMS role may manage, beyond editing and publishing content.
        permissions = [
            ("manage_pages", "Can hide and show website pages"),
            ("manage_navigation", "Can change the website's menus"),
            ("manage_seo", "Can change search engine settings"),
            ("manage_settings", "Can change global website settings"),
            ("manage_users", "Can manage CMS users"),
        ]

    def __str__(self) -> str:
        return self.key


class DocumentVersion(models.Model):
    """What a page looked like each time it was published, so an earlier version can be brought back."""

    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="versions")
    content = models.JSONField()
    note = models.CharField(max_length=120, blank=True)
    # Never removed to make room for newer versions: the page as it was before the CMS first changed it.
    pinned = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-created_at", "-id"]


class PrivateStorage(FileSystemStorage):
    """Files only signed-in CMS users may read. Nothing here is served by a public address."""

    # Read from the settings each time, so the folder in force is always the one used.
    @property
    def base_location(self):
        return settings.PRIVATE_ROOT

    @property
    def location(self):
        return os.path.abspath(settings.PRIVATE_ROOT)

    @property
    def base_url(self):
        return None


def private_storage() -> FileSystemStorage:
    return PrivateStorage()


def attachment_path(instance: "Submission", filename: str) -> str:
    return f"forms/{filename}"


class Submission(models.Model):
    """Something a visitor sent through one of the website's forms."""

    form = models.CharField(max_length=40, db_index=True)
    name = models.CharField(max_length=200)
    email = models.CharField(max_length=254)
    # Every answer, in the order of the form: [{"label": ..., "value": ...}].
    fields = models.JSONField(default=list)
    # The website address the form was sent from.
    page = models.CharField(max_length=300, blank=True)

    attachment = models.FileField(upload_to=attachment_path, storage=private_storage, blank=True)
    attachment_name = models.CharField(max_length=200, blank=True)
    attachment_size = models.PositiveIntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)
    archived_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.form}: {self.name}"


class Activity(models.Model):
    """One thing that happened in the CMS, and who did it."""

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # Kept as text too, so the log still reads properly after an account is removed.
    actor_name = models.CharField(max_length=200, blank=True)
    action = models.CharField(max_length=60, db_index=True)
    target_type = models.CharField(max_length=30, blank=True)
    target_key = models.CharField(max_length=200, blank=True)
    target_label = models.CharField(max_length=200, blank=True)
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name_plural = "activity"

    def __str__(self) -> str:
        return f"{self.actor_name} {self.action}"
