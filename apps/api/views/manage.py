"""The management screens around the editor: pages, navigation, SEO, settings, users and activity."""

from django.conf import settings as django_settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Max, Q
from django.http import Http404
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.response import Response
from rest_framework.views import APIView

from ..models import Activity, Document, DocumentVersion, SiteConfig
from ..permissions import (
    CanEdit,
    CanManageNavigation,
    CanManagePages,
    CanManageSeo,
    CanManageSettings,
    CanManageUsers,
    CanViewActivity,
    IsCmsUser,
)
from ..services import activity, content, roles, siteconfig
from ..services import pages as pages_service
from .auth import invite_for
from .cms import document_state

NO_STORE = {"Cache-Control": "private, no-store"}


def _refused(error: siteconfig.ConfigError) -> Response:
    return Response(
        {"detail": "Some settings need attention before they can be saved.", "problems": error.issues},
        status=status.HTTP_422_UNPROCESSABLE_ENTITY,
        headers=NO_STORE,
    )


def _saved_by(key: str) -> dict:
    row = SiteConfig.objects.select_related("updated_by").filter(key=key).first()
    return {
        "savedAt": row.updated_at if row else None,
        "savedBy": activity.display_name(row.updated_by) or None if row else None,
    }


class PagesView(APIView):
    """Every address of the website, with where it stands."""

    permission_classes = [IsCmsUser]

    def get(self, request):
        return Response({"pages": pages_service.page_rows(siteconfig.hidden_paths())}, headers=NO_STORE)


class PageVisibilityView(APIView):
    """Hide a page from visitors, or show it again. Takes effect on the website straight away."""

    permission_classes = [CanManagePages]

    def post(self, request):
        path, hide = request.data.get("path"), request.data.get("hidden")
        rows = {row["path"]: row for row in pages_service.page_rows(set()) if row["path"]}
        row = rows.get(path)
        if row is None or not isinstance(hide, bool):
            return Response({"detail": "That page could not be found."}, status=status.HTTP_400_BAD_REQUEST)
        if hide and not row["canHide"]:
            return Response(
                {"detail": "This page is needed by the website and cannot be hidden."}, status=status.HTTP_400_BAD_REQUEST
            )
        if not hide and path not in siteconfig.hidden_paths():
            return Response(
                {"detail": "This page is hidden because the page above it is. Show that page instead."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        hidden = siteconfig.hidden_paths()
        if hide:
            hidden.add(path)
        else:
            hidden.discard(path)
        # Addresses that no longer exist are dropped along the way.
        siteconfig.save(siteconfig.VISIBILITY, {"hidden": sorted(hidden & set(rows))}, request.user)
        activity.record(request.user, "page.hidden" if hide else "page.shown", "page", path, row["title"])
        return Response({"pages": pages_service.page_rows(siteconfig.hidden_paths())}, headers=NO_STORE)

    def delete(self, request):
        """Show every hidden page again."""
        shown = sorted(siteconfig.hidden_paths())
        if siteconfig.reset(siteconfig.VISIBILITY) and shown:
            activity.record(request.user, "pages.shown_all", "page", "visibility", "Pages", count=len(shown), paths=shown[:20])
        return Response({"pages": pages_service.page_rows(set()), "shown": shown}, headers=NO_STORE)


def sitemap_status() -> dict:
    """Where the sitemap stands, in terms an editor can act on before the website goes live."""
    seo = siteconfig.current(siteconfig.SEO)
    general = seo["global"]
    site_url = general["siteUrl"]
    hidden = siteconfig.hidden_paths()
    redirected = {item["from"] for item in seo["redirects"]}
    rows = pages_service.public_paths()
    listed = [
        row
        for row in rows
        if pages_service.hidden_by(row["path"], hidden) is None
        and row["path"] not in redirected
        and not seo["pages"].get(row["path"], {}).get("noindex")
    ]
    problems = []
    if not site_url:
        problems.append("The website address is not set, so there is no sitemap yet. Set it under Global settings.")
    elif not site_url.startswith("https://"):
        problems.append("The website address must start with https://.")
    elif any(name in site_url for name in ("localhost", "127.0.0.1", ".local", "example.")):
        problems.append("The website address is a test address. Use the address visitors will use.")
    if not general["indexing"]:
        problems.append("Search engines are asked not to list the website, so the sitemap is empty.")
    return {
        "ready": not problems,
        "problems": problems,
        "address": f"{site_url}/sitemap.xml" if site_url else None,
        "pages": len(listed) if general["indexing"] and site_url else 0,
        "leftOut": len(rows) - len(listed),
    }


class ConfigView(APIView):
    """Read and save one kind of site-wide settings."""

    key: str
    action: str
    label: str
    manage_permission: type
    resettable = False

    def get_permissions(self):
        return [self.manage_permission()]

    def payload(self, request) -> dict:
        return {"value": siteconfig.current(self.key), "isDefault": siteconfig.stored(self.key) is None, **_saved_by(self.key)}

    def get(self, request):
        return Response(self.payload(request), headers=NO_STORE)

    def put(self, request):
        try:
            value = siteconfig.CLEANERS[self.key](request.data.get("value"))
        except siteconfig.ConfigError as error:
            return _refused(error)
        if value != siteconfig.current(self.key) or siteconfig.stored(self.key) is None:
            siteconfig.save(self.key, value, request.user)
            activity.record(request.user, self.action, self.key, self.key, self.label)
        return Response(self.payload(request), headers=NO_STORE)

    # What a reset leaves in place, if anything (see SeoView).
    def kept_on_reset(self, value: dict) -> dict | None:
        return None

    def delete(self, request):
        """Back to the website's own values. Nothing is lost that cannot be set again: the change is in the activity log."""
        if not self.resettable:
            return Response({"detail": "These settings cannot be reset."}, status=status.HTTP_405_METHOD_NOT_ALLOWED)
        before = siteconfig.stored(self.key)
        if before is not None:
            kept = self.kept_on_reset(before)
            if kept is None:
                siteconfig.reset(self.key)
            else:
                siteconfig.save(self.key, kept, request.user)
            activity.record(request.user, f"{self.key}.reset", self.key, self.key, self.label)
        return Response(self.payload(request), headers=NO_STORE)


class NavigationView(ConfigView):
    key, action, label = siteconfig.NAVIGATION, "navigation.saved", "Navigation"
    manage_permission = CanManageNavigation
    resettable = True


class SeoView(ConfigView):
    key, action, label = siteconfig.SEO, "seo.saved", "SEO"
    manage_permission = CanManageSeo
    resettable = True

    def kept_on_reset(self, value: dict) -> dict | None:
        # Redirects keep old addresses working; they are not settings to fall back from, so they stay.
        redirects = value.get("redirects") or []
        return {**siteconfig.default(siteconfig.SEO), "redirects": redirects} if redirects else None

    def payload(self, request) -> dict:
        hidden = siteconfig.hidden_paths()
        value = siteconfig.current(self.key)
        default = siteconfig.default(self.key)
        return {
            **super().payload(request),
            # Whether anything but the redirects differs from the website's own values.
            "isDefault": siteconfig.stored(self.key) is None
            or {**value, "redirects": []} == {**default, "redirects": []},
            "sitemap": sitemap_status(),
            # The addresses that can have their own settings.
            "pages": [
                {"path": row["path"], "title": row["title"], "hidden": pages_service.hidden_by(row["path"], hidden) is not None}
                for row in pages_service.public_paths()
            ],
        }


class SettingsView(ConfigView):
    key, action, label = siteconfig.SETTINGS, "settings.saved", "Settings"
    manage_permission = CanManageSettings

    def payload(self, request) -> dict:
        return {
            **super().payload(request),
            # Whether the server can send email. The mail server's own details stay on the server.
            "emailReady": bool(django_settings.EMAIL_HOST_CONFIGURED),
            "emailFrom": django_settings.DEFAULT_FROM_EMAIL if django_settings.EMAIL_HOST_CONFIGURED else None,
        }


# Users

User = get_user_model()


def _last_seen() -> dict[int, object]:
    rows = Activity.objects.filter(actor__isnull=False).values("actor").annotate(latest=Max("created_at"))
    return {row["actor"]: row["latest"] for row in rows}


def member_payload(user, actor, last_seen: dict | None = None) -> dict:
    role = roles.role_of(user)
    seen = [stamp for stamp in (user.last_login, (last_seen or {}).get(user.pk)) if stamp]
    return {
        "id": user.pk,
        "username": user.get_username(),
        "name": user.get_full_name(),
        "email": user.email,
        "role": role,
        "active": user.is_active,
        # Invited, but has not chosen a password yet.
        "pending": user.is_active and not user.has_usable_password(),
        "lastActive": max(seen) if seen else None,
        "joinedAt": user.date_joined,
        "isSelf": user.pk == actor.pk,
        # Whether the signed-in user may change this account at all.
        "canManage": user.pk != actor.pk and role in roles.assignable_roles(actor),
    }


def _members():
    return User.objects.filter(is_staff=True).order_by("-is_active", "first_name", "username")


def _problem(message: str, code: int = status.HTTP_400_BAD_REQUEST) -> Response:
    return Response({"detail": message}, status=code, headers=NO_STORE)


def _send_invite(user, invite: dict, kind: str) -> bool:
    """Email the link, when the server can send email and knows the panel's address."""
    if not (django_settings.EMAIL_HOST_CONFIGURED and django_settings.CMS_URL and user.email):
        return False
    link = f"{django_settings.CMS_URL}/cms/invite?uid={invite['uid']}&token={invite['token']}"
    name = siteconfig.current(siteconfig.SETTINGS)["general"]["siteName"]
    subject = f"Your {name} CMS account" if kind == "invite" else f"Choose a new {name} CMS password"
    body = (
        f"Hello {user.get_full_name() or user.get_username()},\n\n"
        f"Open this link to choose your password for the {name} CMS:\n{link}\n\n"
        f"Your username is {user.get_username()}. The link works once, for 7 days.\n"
    )
    try:
        send_mail(subject, body, None, [user.email])
    except Exception:  # noqa: BLE001 - a mail failure must not undo the invitation; the link is shown instead.
        return False
    return True


class UsersView(APIView):
    permission_classes = [CanManageUsers]

    def get(self, request):
        seen = _last_seen()
        return Response(
            {
                "users": [member_payload(user, request.user, seen) for user in _members()],
                "assignable": roles.assignable_roles(request.user),
            },
            headers=NO_STORE,
        )

    @transaction.atomic
    def post(self, request):
        """Invite someone: creates the account and a one-time link for choosing a password."""
        name, email, role = request.data.get("name"), request.data.get("email"), request.data.get("role")
        if not isinstance(name, str) or not name.strip() or len(name) > 150:
            return _problem("Enter the person’s name.")
        if not isinstance(email, str):
            return _problem("Enter an email address.")
        email = email.strip().lower()
        try:
            validate_email(email)
        except ValidationError:
            return _problem("That is not a valid email address.")
        if len(email) > 150:
            return _problem("That email address is too long.")
        if role not in roles.assignable_roles(request.user):
            return _problem("Your account cannot give that role.", status.HTTP_403_FORBIDDEN)
        if User.objects.filter(Q(username__iexact=email) | Q(email__iexact=email)).exists():
            return _problem("Someone with that email address already has an account.")

        first, _, last = name.strip().partition(" ")
        user = User(username=email, email=email, first_name=first[:150], last_name=last.strip()[:150], is_staff=True)
        user.set_unusable_password()
        user.save()
        roles.set_role(user, role)
        invite = invite_for(user)
        emailed = _send_invite(user, invite, "invite")
        activity.record(
            request.user, "user.invited", "user", user.pk, user.get_full_name() or email,
            role=roles.ROLE_BY_ID[role]["label"],
        )
        return Response(
            {"user": member_payload(user, request.user), "invite": invite, "emailed": emailed},
            status=status.HTTP_201_CREATED,
            headers=NO_STORE,
        )


def _target(request, user_id: int):
    """The account being changed, once it is clear the signed-in user may change it."""
    user = _members().filter(pk=user_id).first()
    if user is None:
        raise Http404("That user could not be found.")
    if user.pk == request.user.pk:
        return user, _problem("You cannot change your own account here.", status.HTTP_403_FORBIDDEN)
    if roles.role_of(user) not in roles.assignable_roles(request.user):
        return user, _problem("Your account cannot manage this user.", status.HTTP_403_FORBIDDEN)
    return user, None


def _last_super(user) -> bool:
    return user.is_superuser and not User.objects.filter(is_superuser=True, is_active=True).exclude(pk=user.pk).exists()


class UserDetailView(APIView):
    permission_classes = [CanManageUsers]

    @transaction.atomic
    def patch(self, request, user_id: int):
        user, refusal = _target(request, user_id)
        if refusal:
            return refusal
        label = user.get_full_name() or user.get_username()

        name = request.data.get("name")
        if name is not None:
            if not isinstance(name, str) or not name.strip() or len(name) > 150:
                return _problem("Enter the person’s name.")
            first, _, last = name.strip().partition(" ")
            if (first, last.strip()) != (user.first_name, user.last_name):
                user.first_name, user.last_name = first[:150], last.strip()[:150]
                user.save()
                label = user.get_full_name()
                activity.record(request.user, "user.updated", "user", user.pk, label, changed=["name"])

        role = request.data.get("role")
        if role is not None and role != roles.role_of(user):
            if role not in roles.assignable_roles(request.user):
                return _problem("Your account cannot give that role.", status.HTTP_403_FORBIDDEN)
            if _last_super(user):
                return _problem("This is the only Super Administrator. Make someone else one first.")
            before = roles.ROLE_BY_ID[roles.role_of(user)]["label"]
            roles.set_role(user, role)
            activity.record(
                request.user, "user.role_changed", "user", user.pk, label,
                role=roles.ROLE_BY_ID[role]["label"], before=before,
            )

        active = request.data.get("active")
        if isinstance(active, bool) and active != user.is_active:
            if not active and _last_super(user):
                return _problem("This is the only Super Administrator. Make someone else one first.")
            user.is_active = active
            user.save()
            if not active:
                # Signed out everywhere, at once.
                Token.objects.filter(user=user).delete()
            activity.record(request.user, "user.reactivated" if active else "user.deactivated", "user", user.pk, label)

        return Response({"user": member_payload(user, request.user, _last_seen())}, headers=NO_STORE)

    @transaction.atomic
    def delete(self, request, user_id: int):
        if not request.user.is_superuser:
            return _problem("Only a Super Administrator can remove users.", status.HTTP_403_FORBIDDEN)
        user, refusal = _target(request, user_id)
        if refusal:
            return refusal
        if _last_super(user):
            return _problem("This is the only Super Administrator. Make someone else one first.")
        label, key = user.get_full_name() or user.get_username(), user.pk
        user.delete()
        activity.record(request.user, "user.removed", "user", key, label)
        return Response(status=status.HTTP_204_NO_CONTENT)


class UserLinkView(APIView):
    """A fresh one-time link for choosing a password: for an invitation that ran out, or a forgotten password."""

    permission_classes = [CanManageUsers]

    def post(self, request, user_id: int):
        user, refusal = _target(request, user_id)
        if refusal:
            return refusal
        if not user.is_active:
            return _problem("Reactivate this user first.")
        invite = invite_for(user)
        emailed = _send_invite(user, invite, "invite" if not user.has_usable_password() else "reset")
        activity.record(request.user, "user.link_created", "user", user.pk, user.get_full_name() or user.get_username())
        return Response({"invite": invite, "emailed": emailed}, headers=NO_STORE)


# Activity and versions


def activity_payload(entry: Activity) -> dict:
    return {
        "id": entry.id,
        "action": entry.action,
        "actor": entry.actor_name or "Someone",
        "actorId": entry.actor_id,
        "targetType": entry.target_type,
        "targetKey": entry.target_key,
        "target": entry.target_label,
        "detail": entry.detail,
        "at": entry.created_at,
    }


class ActivityView(APIView):
    permission_classes = [CanViewActivity]
    PAGE = 50

    def get(self, request):
        entries = Activity.objects.all()
        kind = request.query_params.get("type")
        if kind:
            entries = entries.filter(target_type=kind)
        actor = request.query_params.get("actor")
        if actor:
            entries = entries.filter(actor_name=actor)
        search = (request.query_params.get("search") or "").strip()
        if search:
            entries = entries.filter(
                Q(target_label__icontains=search) | Q(actor_name__icontains=search) | Q(action__icontains=search)
            )
        before = request.query_params.get("before")
        if before and before.isdigit():
            entries = entries.filter(id__lt=int(before))
        page = list(entries[: self.PAGE + 1])
        return Response(
            {
                "entries": [activity_payload(entry) for entry in page[: self.PAGE]],
                "more": len(page) > self.PAGE,
                "actors": sorted({name for name in Activity.objects.values_list("actor_name", flat=True).distinct() if name}),
            },
            headers=NO_STORE,
        )


class VersionsView(APIView):
    """The versions of a page that were published, newest first."""

    permission_classes = [CanViewActivity]

    def get(self, request, key: str):
        document = Document.objects.filter(key=key).first()
        if document is None:
            raise Http404("That page could not be found.")
        versions = list(document.versions.select_related("created_by"))
        # Publishing a page back to how it was leaves two versions with the same content:
        # only the newest of them is the one "on the website now".
        live = next((version.id for version in versions if version.content == document.published), None)
        return Response(
            {
                "title": document.title,
                "path": pages_service.document_path(key),
                "hasDraft": document.has_draft,
                "versions": [
                    {
                        "id": version.id,
                        "note": version.note,
                        "at": version.created_at,
                        "by": activity.display_name(version.created_by) or None,
                        "sections": len(version.content.get("sections", [])),
                        "current": version.id == live,
                    }
                    for version in versions
                ],
            },
            headers=NO_STORE,
        )


class VersionRestoreView(APIView):
    """Bring a version back as a draft, to be checked and published from the editor."""

    def get_permissions(self):
        return [CanViewActivity(), CanEdit()]

    def post(self, request, version_id: int):
        if not DocumentVersion.objects.filter(id=version_id).exists():
            raise Http404("That version could not be found.")
        try:
            document = content.restore_version(version_id, request.user)
        except content.Invalid as error:
            return Response(
                {"detail": "That version no longer fits the page and cannot be restored.", "issues": error.issues},
                status=status.HTTP_422_UNPROCESSABLE_ENTITY,
                headers=NO_STORE,
            )
        return Response(document_state(document), headers=NO_STORE)
