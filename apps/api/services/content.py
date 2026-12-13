"""Reading and changing website content: drafts, publishing, previews and the
bundle the public website loads."""

import hashlib

from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.db import transaction
from django.db.models import Count, Max
from django.utils import timezone

from ..models import Document, DocumentVersion, MediaAsset, SiteConfig
from . import activity, siteconfig
from . import site as site_service
from .upgrade import upgrade_content
from .validation import Issue, referenced_media, structure_changes, validate_content

PREVIEW_SALT = "cms-preview"
PREVIEW_MAX_AGE = 60 * 60 * 2  # seconds
FIRST_VERSION_NOTE = "Before the first change in the CMS"
# Publishing again this soon after one's own last publish counts as one sitting: when room is
# needed, the versions in between go first, so a burst of publishes cannot push out real history.
BURST = timedelta(minutes=10)


def versions_kept() -> int:
    """How many published versions of a page are kept for restoring (``CMS_VERSIONS_KEPT``)."""
    return max(5, int(getattr(settings, "CMS_VERSIONS_KEPT", 30)))

# The published bundle, kept per process and replaced whenever the version changes.
_bundle_cache: dict = {"version": None, "documents": None, "site": None}


class Conflict(Exception):
    """Someone saved a newer version of the document than the one being edited."""

    def __init__(self, document: Document):
        self.document = document


class Invalid(Exception):
    def __init__(self, issues: list[Issue]):
        self.issues = issues


def content_version() -> str:
    """Changes whenever anything the public website shows changes.

    Derived from the database, so every server process agrees on it and a
    publish is visible everywhere at once.
    """
    documents = Document.objects.filter(published__isnull=False).aggregate(latest=Max("published_at"), count=Count("id"))
    media = MediaAsset.objects.aggregate(latest=Max("id"), count=Count("id"), changed=Max("updated_at"))
    config = SiteConfig.objects.aggregate(changed=Max("updated_at"), count=Count("id"))
    raw = (
        f"{documents['latest']}|{documents['count']}|{media['latest']}|{media['count']}|{media['changed']}"
        f"|{config['changed']}|{config['count']}"
    )
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def media_map(request, documents: dict, site: dict | None = None) -> dict:
    """The uploaded images these documents use, by id, with addresses the website can load them from.

    Only images the given documents and site settings refer to are listed, so an
    upload that is so far used only in a draft is not revealed to the public.
    """
    used: set[int] = referenced_media(site) if site else set()
    for document in documents.values():
        used |= referenced_media(document)
    if not used:
        return {}
    return {
        str(asset.id): {
            "url": request.build_absolute_uri(asset.file.url),
            "width": asset.width,
            "height": asset.height,
        }
        for asset in MediaAsset.objects.filter(id__in=used)
    }


def _fill_cache(version: str) -> None:
    if _bundle_cache["version"] != version:
        _bundle_cache["documents"] = {
            document.key: document.published
            for document in Document.objects.filter(published__isnull=False)
        }
        _bundle_cache["site"] = siteconfig.public_site()
        _bundle_cache["version"] = version


def published_documents(version: str) -> dict:
    _fill_cache(version)
    return _bundle_cache["documents"]


def published_site(version: str) -> dict:
    """Navigation, settings, SEO and hidden pages, as far as they have been saved in the CMS."""
    _fill_cache(version)
    return _bundle_cache["site"]


def preview_documents() -> dict:
    """Every document as an editor sees it: saved drafts over the live content."""
    return {
        document.key: document.working_content
        for document in Document.objects.all()
        if document.working_content is not None
    }


def make_preview_token(user) -> str:
    return signing.dumps({"user": user.pk}, salt=PREVIEW_SALT)


def preview_user(token: str):
    """The editor a preview token was issued to, or ``None`` if it is not valid any more."""
    try:
        data = signing.loads(token, salt=PREVIEW_SALT, max_age=PREVIEW_MAX_AGE)
    except signing.BadSignature:
        return None
    user = get_user_model().objects.filter(pk=data.get("user"), is_active=True, is_staff=True).first()
    return user


def _locked(key: str, base_revision) -> Document:
    document = Document.objects.select_for_update().get(key=key)
    if base_revision != document.revision:
        raise Conflict(document)
    return document


def _section_changes(before, after) -> dict:
    """Which sections a save added or removed, by the names editors know them by."""
    types = site_service.load_site()["sectionTypes"]

    def by_uid(content) -> dict:
        sections = content.get("sections", []) if isinstance(content, dict) else []
        return {section.get("uid"): section for section in sections if isinstance(section, dict)}

    def name(section: dict) -> str:
        label = types.get(section.get("type"), {}).get("label", section.get("type") or "Section")
        title = section.get("title")
        return f"{label}: {title}" if isinstance(title, str) and title.strip() else label

    old, new = by_uid(before), by_uid(after)
    return {
        "added": [name(section) for uid, section in new.items() if uid not in old][:20],
        "removed": [name(section) for uid, section in old.items() if uid not in new][:20],
    }


@transaction.atomic
def save_draft(key: str, content, base_revision, user) -> Document:
    document = _locked(key, base_revision)
    # Content sent in an earlier shape (an older copy of the CMS, a restored backup) is brought up to date first.
    content = upgrade_content(document.key, document.doc_type, content)
    # What the edit may not do to the page's structure is said first: it explains the rest.
    issues = structure_changes(site_service.load_site(), document.working_content, content)
    if not issues:
        issues = validate_content(document.doc_type, content)
    if issues:
        raise Invalid(issues)
    changes = _section_changes(document.working_content, content)
    # Saving exactly what is live means there is nothing left to publish.
    document.draft = None if content == document.published else content
    document.draft_updated_at = timezone.now()
    document.draft_updated_by = user
    document.revision += 1
    document.save()
    activity.record(
        user,
        "draft.saved" if document.draft is not None else "draft.cleared",
        "page",
        document.key,
        document.title,
        **changes,
    )
    return document


def _prune_versions(document: Document) -> None:
    """Make room once a page has more versions than are kept.

    The version from before the CMS first changed the page is never removed. Of the
    rest, versions the same person replaced within minutes go first (a sitting of
    corrections, or an automated run), oldest first; only then the oldest ones.
    """
    limit = versions_kept()
    versions = list(document.versions.filter(pinned=False).order_by("-created_at", "-id"))
    extra = len(versions) - limit
    if extra <= 0:
        return
    # Newest first: versions[index - 1] is the one that replaced versions[index].
    bursts = [
        version
        for index, version in enumerate(versions)
        if index > 0
        and versions[index - 1].created_by_id == version.created_by_id
        and versions[index - 1].created_at - version.created_at <= BURST
    ]
    doomed = list(reversed(bursts))[:extra]
    if len(doomed) < extra:
        chosen = {version.id for version in doomed}
        doomed += [version for version in reversed(versions) if version.id not in chosen][: extra - len(doomed)]
    DocumentVersion.objects.filter(id__in=[version.id for version in doomed]).delete()


def _keep_version(document: Document, content, user, note: str, *, pinned: bool = False) -> None:
    DocumentVersion.objects.create(document=document, content=content, created_by=user, note=note, pinned=pinned)
    _prune_versions(document)


def _entry_paths(content) -> dict[str, str]:
    """The address of every entry in ``content`` that has a page of its own, by section id."""
    types = site_service.load_site()["sectionTypes"]
    paths: dict[str, str] = {}
    sections = content.get("sections", []) if isinstance(content, dict) else []
    for section in sections:
        if not isinstance(section, dict):
            continue
        pattern = types.get(section.get("type"), {}).get("detailPath")
        slug = section.get("slug")
        if pattern and isinstance(slug, str) and slug:
            paths[section.get("uid")] = pattern.replace("{slug}", slug)
    return paths


def _redirect_renamed(before, after, user) -> list[dict]:
    """Send the old address of every renamed entry to its new one.

    Runs inside the publish, so an address never changes without its redirect. An old
    address that another entry has taken over is left alone, a redirect that would lead
    away from an address an entry now has is dropped (also when the entry is new), and
    redirects that ended at an old address are pointed straight at the new one, so no
    chain or loop can form.
    """
    old, new = _entry_paths(before), _entry_paths(after)
    live = set(new.values())
    moves = [
        {"from": old[uid], "to": path}
        for uid, path in new.items()
        if uid in old and old[uid] != path and old[uid] not in live
    ]
    seo = siteconfig.current(siteconfig.SEO)
    redirects = [dict(item) for item in seo.get("redirects", [])]
    # An address an entry takes with this publish (a new entry, or one renamed onto it) must open
    # that entry: an older redirect that leads away from it would hide the entry from visitors.
    taken_over = live - set(old.values())
    freed = [item for item in redirects if item["from"] in taken_over]
    if not moves and not freed:
        return []
    redirects = [item for item in redirects if item["from"] not in taken_over]
    for move in moves:
        # The new address must be reachable: nothing may redirect away from it.
        redirects = [item for item in redirects if item["from"] != move["to"]]
        for item in redirects:
            if item["to"].rstrip("/") == move["from"]:
                item["to"] = move["to"]
        redirects = [item for item in redirects if item["from"] != move["from"] and item["from"] != item["to"].rstrip("/")]
        taken = {item["id"] for item in redirects}
        number = 1
        while f"renamed-{number}" in taken:
            number += 1
        redirects.append({"id": f"renamed-{number}", "from": move["from"], "to": move["to"]})
    siteconfig.save(siteconfig.SEO, {**seo, "redirects": redirects}, user)
    for move in moves:
        activity.record(user, "redirect.added", "seo", siteconfig.SEO, "SEO", **{"from": move["from"], "to": move["to"]})
    for item in freed:
        activity.record(user, "redirect.removed", "seo", siteconfig.SEO, "SEO", **{"from": item["from"], "to": item["to"]})
    return moves


@transaction.atomic
def publish(key: str, base_revision, user) -> Document:
    document = _locked(key, base_revision)
    if document.draft is None:
        raise Invalid([Issue("", "There are no saved changes to publish.")])
    media_ids = set(MediaAsset.objects.filter(kind=MediaAsset.IMAGE).values_list("id", flat=True))
    issues = validate_content(document.doc_type, document.draft, publish=True, media_ids=media_ids)
    if issues:
        raise Invalid(issues)
    changes = _section_changes(document.published, document.draft)
    # The version being replaced is kept too, the first time, so there is always something to go back to.
    if document.published is not None and not document.versions.exists():
        _keep_version(document, document.published, document.published_by, FIRST_VERSION_NOTE, pinned=True)
    # Renamed entries keep working at their old address. Recorded on the document for the answer to the CMS.
    document.redirected = _redirect_renamed(document.published, document.draft, user)
    document.published = document.draft
    document.published_at = timezone.now()
    document.published_by = user
    document.draft = None
    document.revision += 1
    document.save()
    _keep_version(document, document.published, user, "Published")
    activity.record(user, "page.published", "page", document.key, document.title, **changes)
    return document


@transaction.atomic
def restore_version(version_id: int, user) -> Document:
    """Bring an earlier published version back as a draft. Nothing changes on the website until it is published."""
    version = DocumentVersion.objects.select_related("document").get(id=version_id)
    document = Document.objects.select_for_update().get(id=version.document_id)
    restored = upgrade_content(document.key, document.doc_type, version.content)
    issues = validate_content(document.doc_type, restored)
    if issues:
        raise Invalid(issues)
    document.draft = None if restored == document.published else restored
    document.draft_updated_at = timezone.now()
    document.draft_updated_by = user
    document.revision += 1
    document.save()
    activity.record(
        user, "version.restored", "page", document.key, document.title, version=version.created_at.isoformat()
    )
    return document


def media_usage() -> dict[int, list[dict]]:
    """Where each uploaded file is used: on which pages (live or draft) and in which site settings."""
    from . import pages as pages_service

    usage: dict[int, list[dict]] = {}

    def note(ids: set[int], place: dict):
        for media_id in ids:
            places = usage.setdefault(media_id, [])
            if place not in places:
                places.append(place)

    for document in Document.objects.all():
        path = pages_service.document_path(document.key)
        live = referenced_media(document.published)
        note(live, {"label": document.title, "path": path, "state": "live"})
        if document.draft is not None:
            note(referenced_media(document.draft) - live, {"label": document.title, "path": path, "state": "draft"})
    labels = {siteconfig.SETTINGS: "Settings", siteconfig.SEO: "SEO"}
    for row in SiteConfig.objects.filter(key__in=labels):
        note(referenced_media(row.value), {"label": labels[row.key], "path": None, "state": "live"})
    return usage
