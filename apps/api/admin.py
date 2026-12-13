from django.contrib import admin

from .models import Activity, Document, MediaAsset, Submission


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    """Read-only overview. Content is edited in the CMS panel, which validates it."""

    list_display = ("title", "key", "doc_type", "published_at", "has_draft", "draft_updated_by")
    search_fields = ("title", "key")
    readonly_fields = [field.name for field in Document._meta.fields]

    def has_add_permission(self, request) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False

    @admin.display(boolean=True, description="Unpublished changes")
    def has_draft(self, obj: Document) -> bool:
        return obj.has_draft


@admin.register(MediaAsset)
class MediaAssetAdmin(admin.ModelAdmin):
    list_display = ("name", "kind", "width", "height", "size", "uploaded_by", "created_at")
    search_fields = ("name",)
    readonly_fields = ("kind", "width", "height", "size", "uploaded_by", "created_at")


class ReadOnlyAdmin(admin.ModelAdmin):
    """Kept for looking things up. These are managed in the CMS panel."""

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False


@admin.register(Submission)
class SubmissionAdmin(ReadOnlyAdmin):
    list_display = ("name", "email", "form", "created_at", "read_at", "archived_at")
    list_filter = ("form",)
    search_fields = ("name", "email")


@admin.register(Activity)
class ActivityAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "actor_name", "action", "target_label")
    list_filter = ("target_type",)
    search_fields = ("actor_name", "target_label")

    def has_delete_permission(self, request, obj=None) -> bool:
        return False
