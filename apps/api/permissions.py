from rest_framework.permissions import BasePermission


class IsCmsUser(BasePermission):
    """Signed-in staff only. Everything under /api/cms/ requires this."""

    message = "Sign in with a staff account to use the CMS."

    def has_permission(self, request, view) -> bool:
        user = request.user
        return bool(user and user.is_authenticated and user.is_active and user.is_staff)


def _requires(permission: str, message: str):
    class Permission(IsCmsUser):
        def has_permission(self, request, view) -> bool:
            if not super().has_permission(request, view):
                return False
            if not request.user.has_perm(permission):
                self.message = message
                return False
            return True

    return Permission


CanEdit = _requires("api.change_document", "Your account is not allowed to edit content.")
CanPublish = _requires("api.publish_document", "Your account is not allowed to publish content.")
CanUpload = _requires("api.add_mediaasset", "Your account is not allowed to upload files.")
CanEditMedia = _requires("api.change_mediaasset", "Your account is not allowed to change files in the media library.")
CanDeleteMedia = _requires("api.delete_mediaasset", "Your account is not allowed to delete files from the media library.")
CanManagePages = _requires("api.manage_pages", "Your account is not allowed to hide or show pages.")
CanManageNavigation = _requires("api.manage_navigation", "Your account is not allowed to change the navigation.")
CanManageSeo = _requires("api.manage_seo", "Your account is not allowed to change SEO settings.")
CanManageSettings = _requires("api.manage_settings", "Your account is not allowed to change settings.")
CanManageUsers = _requires("api.manage_users", "Your account is not allowed to manage users.")
CanViewSubmissions = _requires("api.view_submission", "Your account is not allowed to see form submissions.")
CanChangeSubmissions = _requires("api.change_submission", "Your account is not allowed to change form submissions.")
CanViewActivity = _requires("api.view_activity", "Your account is not allowed to see the activity log.")
