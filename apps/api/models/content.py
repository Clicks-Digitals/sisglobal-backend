from django.conf import settings
from django.db import models


class Document(models.Model):
    """One editable unit of website content: a page, or a collection such as news.

    Content is an ordered list of sections, ``{"sections": [{"uid": ..., "type": ..., ...}]}``.
    ``published`` is what the public website shows. ``draft`` holds saved edits that
    have not been published yet, and is ``None`` when there are none.
    """

    key = models.SlugField(max_length=120, unique=True)
    doc_type = models.CharField(max_length=60)
    title = models.CharField(max_length=200)

    published = models.JSONField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    draft = models.JSONField(null=True, blank=True)
    draft_updated_at = models.DateTimeField(null=True, blank=True)
    draft_updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    # Goes up on every saved change. Editors send the revision they started from,
    # so a save cannot silently overwrite somebody else's newer draft.
    revision = models.PositiveIntegerField(default=0)

    # Hash of the built-in content this document was last synced from. Lets a
    # re-sync update documents nobody has edited, and leave edited ones alone.
    seed_hash = models.CharField(max_length=64, blank=True)

    class Meta:
        ordering = ["key"]
        permissions = [("publish_document", "Can publish website content")]

    def __str__(self) -> str:
        return self.title

    @property
    def has_draft(self) -> bool:
        return self.draft is not None

    @property
    def working_content(self):
        """What an editor sees: the draft if there is one, otherwise the live content."""
        return self.draft if self.draft is not None else self.published


def media_path(instance: "MediaAsset", filename: str) -> str:
    return f"cms/{filename}"


class MediaAsset(models.Model):
    """A file uploaded through the CMS: a picture, or a document such as a PDF.

    Content refers to pictures by id, so replacing the file updates every place it is used.
    """

    IMAGE = "image"
    DOCUMENT = "document"

    file = models.FileField(upload_to=media_path)
    kind = models.CharField(max_length=20, default=IMAGE)
    name = models.CharField(max_length=200)
    # The description offered when this picture is placed on a page.
    alt = models.CharField(max_length=300, blank=True)
    width = models.PositiveIntegerField(default=0)
    height = models.PositiveIntegerField(default=0)
    size = models.PositiveIntegerField(default=0)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return self.name
