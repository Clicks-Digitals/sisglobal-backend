from django.conf import settings
from django.http import Http404
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from ..models import Document, Submission
from ..permissions import CanEdit, CanPublish, IsCmsUser
from ..services import content, roles, siteconfig
from ..services.site import load_site
from .auth import user_payload

NO_STORE = {"Cache-Control": "private, no-store"}


def _name(user) -> str | None:
    return (user.get_full_name() or user.get_username()) if user else None


def document_summary(document: Document) -> dict:
    return {
        "key": document.key,
        "title": document.title,
        "type": document.doc_type,
        "hasDraft": document.has_draft,
        "revision": document.revision,
        "publishedAt": document.published_at,
        "draftUpdatedAt": document.draft_updated_at if document.has_draft else None,
        "draftUpdatedBy": _name(document.draft_updated_by) if document.has_draft else None,
    }


def document_state(document: Document) -> dict:
    return {**document_summary(document), "content": document.working_content}


def editor_nav(site: dict) -> list:
    """The editor's menu. It follows the website's header once that has been changed under Navigation."""
    saved = siteconfig.stored(siteconfig.NAVIGATION)
    if saved is None:
        return site["nav"]

    def internal(item: dict) -> bool:
        return item["to"].startswith("/") and not item["to"].startswith("//")

    nav = [{"label": "Home", "path": "/"}]
    for item in saved["header"]:
        children = [
            {"label": child["label"], "path": child["to"]} for child in item.get("children", []) if internal(child)
        ]
        if children:
            nav.append({"label": item["label"], "children": children})
        elif not item.get("children") and internal(item):
            nav.append({"label": item["label"], "path": item["to"]})
    nav.append({"label": saved["cta"]["label"], "path": "/contact"})
    return nav


def _get_document(key: str) -> Document:
    try:
        return Document.objects.select_related("draft_updated_by").get(key=key)
    except Document.DoesNotExist:
        raise Http404("This page has not been set up in the CMS yet. Run “manage.py cms_sync”.") from None


def _conflict(error: content.Conflict) -> Response:
    current = error.document
    who = _name(current.draft_updated_by) or "Someone else"
    return Response(
        {
            "detail": f"{who} saved a newer version of this page while you were editing.",
            "document": document_summary(current),
        },
        status=status.HTTP_409_CONFLICT,
        headers=NO_STORE,
    )


def _invalid(error: content.Invalid) -> Response:
    return Response(
        {"detail": "Some content needs attention before this can go ahead.", "issues": error.issues},
        status=status.HTTP_422_UNPROCESSABLE_ENTITY,
        headers=NO_STORE,
    )


class SiteView(APIView):
    """What the CMS needs to draw itself: navigation, pages, section types, and where each page stands."""

    permission_classes = [IsCmsUser]

    def get(self, request):
        site = load_site()
        user = request.user
        general = siteconfig.current(siteconfig.SETTINGS)["general"]
        unread = None
        if user.has_perm("api.view_submission"):
            unread = Submission.objects.filter(read_at__isnull=True, archived_at__isnull=True).count()
        return Response(
            {
                "user": user_payload(user),
                "sectionTypes": site["sectionTypes"],
                "docTypes": site["docTypes"],
                "pages": site["pages"],
                "nav": editor_nav(site),
                "tabs": site.get("tabs", {}),
                "documents": [document_summary(document) for document in Document.objects.select_related("draft_updated_by")],
                "roles": [
                    {"id": role["id"], "label": role["label"], "description": role["description"]} for role in roles.ROLES
                ],
                # Dates in the panel are shown in the website's time zone.
                "timezone": general["timezone"],
                "siteName": general["siteName"],
                "unreadSubmissions": unread,
                # A copy for testing: nothing done here reaches the real website.
                "sandbox": bool(settings.CMS_SANDBOX),
            },
            headers=NO_STORE,
        )


class DocumentView(APIView):
    permission_classes = [IsCmsUser]

    def get(self, request, key: str):
        return Response(document_state(_get_document(key)), headers=NO_STORE)


class DraftView(APIView):
    permission_classes = [CanEdit]

    def put(self, request, key: str):
        _get_document(key)
        try:
            document = content.save_draft(
                key, request.data.get("content"), request.data.get("baseRevision"), request.user
            )
        except content.Conflict as error:
            return _conflict(error)
        except content.Invalid as error:
            return _invalid(error)
        return Response(document_state(document), headers=NO_STORE)


class PublishView(APIView):
    permission_classes = [CanPublish]

    def post(self, request, key: str):
        _get_document(key)
        try:
            document = content.publish(key, request.data.get("baseRevision"), request.user)
        except content.Conflict as error:
            return _conflict(error)
        except content.Invalid as error:
            return _invalid(error)
        # Old addresses of renamed entries that now lead to the new ones.
        return Response({**document_state(document), "redirected": getattr(document, "redirected", [])}, headers=NO_STORE)


class PreviewTokenView(APIView):
    """A short-lived key that lets the public website show this editor's saved drafts."""

    permission_classes = [IsCmsUser]

    def post(self, request):
        return Response(
            {"token": content.make_preview_token(request.user), "expiresIn": content.PREVIEW_MAX_AGE},
            headers=NO_STORE,
        )
