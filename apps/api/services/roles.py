"""CMS roles.

A role is a Django group with a fixed set of permissions; the Super
Administrator role is Django's superuser flag. Every check in the API goes
through ``user.has_perm``, so what a role may do is decided here and nowhere else.
"""

from django.contrib.auth.models import Group, Permission

VIEW = ["view_document", "view_mediaasset"]
EDIT = [*VIEW, "change_document", "add_mediaasset", "change_mediaasset"]
PUBLISH = [
    *EDIT,
    "publish_document",
    "delete_mediaasset",
    "manage_pages",
    "manage_navigation",
    "manage_seo",
    "view_submission",
    "change_submission",
    "view_activity",
]
ADMIN = [*PUBLISH, "manage_users", "manage_settings"]

SUPER = "super"

# Lowest first. A user's role is the highest one they hold.
ROLES = [
    {
        "id": "viewer",
        "label": "Viewer",
        "description": "Can open the editor, the page list and the media library, without changing anything.",
        "permissions": VIEW,
    },
    {
        "id": "editor",
        "label": "Content Editor",
        "description": "Can edit pages and save drafts, and upload media. Cannot publish.",
        "permissions": EDIT,
    },
    {
        "id": "publisher",
        "label": "Publisher",
        "description": "Can also publish, manage pages, navigation, SEO and form submissions, and see the activity log.",
        "permissions": PUBLISH,
    },
    {
        "id": "admin",
        "label": "Administrator",
        "description": "Can also manage users below Administrator and change global settings.",
        "permissions": ADMIN,
    },
    {
        "id": SUPER,
        "label": "Super Administrator",
        "description": "Can do everything, including managing Administrators and removing users.",
        "permissions": None,
    },
]

ROLE_BY_ID = {role["id"]: role for role in ROLES}
RANK = {role["id"]: rank for rank, role in enumerate(ROLES)}
GROUP_ROLES = [role for role in ROLES if role["permissions"] is not None]

# The names the two original groups had before roles were introduced.
LEGACY_GROUPS = {"CMS editors": "Content Editor", "CMS publishers": "Publisher"}


def sync_roles() -> None:
    """Create the role groups and give each exactly its permissions. Safe to run any number of times."""
    for old, new in LEGACY_GROUPS.items():
        legacy = Group.objects.filter(name=old).first()
        if legacy is None:
            continue
        current, _ = Group.objects.get_or_create(name=new)
        for user in legacy.user_set.all():
            user.groups.add(current)
        legacy.delete()
    for role in GROUP_ROLES:
        group, _ = Group.objects.get_or_create(name=role["label"])
        group.permissions.set(
            Permission.objects.filter(content_type__app_label="api", codename__in=role["permissions"])
        )


def role_of(user) -> str:
    if user.is_superuser:
        return SUPER
    held = set(user.groups.values_list("name", flat=True))
    for role in reversed(GROUP_ROLES):
        if role["label"] in held:
            return role["id"]
    return "viewer"


def set_role(user, role_id: str) -> None:
    role = ROLE_BY_ID[role_id]
    user.is_staff = True
    user.is_superuser = role_id == SUPER
    user.save()
    user.groups.remove(*Group.objects.filter(name__in=[item["label"] for item in GROUP_ROLES]))
    if role_id != SUPER:
        user.groups.add(Group.objects.get(name=role["label"]))


def assignable_roles(actor) -> list[str]:
    """The roles ``actor`` may give to, or take from, another user."""
    if actor.is_superuser:
        return [role["id"] for role in ROLES]
    if actor.has_perm("api.manage_users"):
        return [role["id"] for role in ROLES if RANK[role["id"]] < RANK["admin"]]
    return []


def capabilities(user) -> dict:
    """What the panel shows this user. The API checks the same permissions again on every request."""
    return {
        "edit": user.has_perm("api.change_document"),
        "publish": user.has_perm("api.publish_document"),
        "upload": user.has_perm("api.add_mediaasset"),
        "editMedia": user.has_perm("api.change_mediaasset"),
        "deleteMedia": user.has_perm("api.delete_mediaasset"),
        "pages": user.has_perm("api.manage_pages"),
        "navigation": user.has_perm("api.manage_navigation"),
        "seo": user.has_perm("api.manage_seo"),
        "forms": user.has_perm("api.view_submission"),
        "activity": user.has_perm("api.view_activity"),
        "users": user.has_perm("api.manage_users"),
        "settings": user.has_perm("api.manage_settings"),
        "removeUsers": bool(user.is_superuser),
    }
