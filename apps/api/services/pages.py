"""Every address of the public website, worked out from the site definition and the content.

Fixed pages come from the site definition. Collection entries (an article, a
vacancy, an industry) are sections of a document, each with its own address.
"""

from ..models import Document
from . import site as site_service

HOME = "/"
# Pages the rest of the website depends on: every “Contact Us” button leads to the contact page.
REQUIRED = {HOME, "/contact"}


def hidden_by(path: str | None, hidden: set[str]) -> str | None:
    """The hidden address that takes ``path`` off the website: itself, or the page it sits under."""
    if not path:
        return None
    base = path.split("#")[0]
    for item in hidden:
        if base == item or base.startswith(f"{item}/"):
            return item
    return None


def _visibility(path: str | None, hidden: set[str]) -> dict:
    by = hidden_by(path, hidden)
    # ``hiddenBy`` is set when the page is hidden because the page above it is.
    return {"hidden": by is not None, "hiddenBy": by if by and by != path else None}


def _entry_path(definition: dict, section: dict) -> str | None:
    pattern = definition.get("detailPath")
    slug = section.get("slug")
    if not pattern or not isinstance(slug, str) or not slug:
        return None
    return pattern.replace("{slug}", slug)


def _entry_types(site: dict) -> dict:
    return {name: definition for name, definition in site["sectionTypes"].items() if definition.get("detailPath")}


def _list_page(site: dict, doc_key: str, section: dict) -> str | None:
    """The list page an entry appears on: the one whose filter the entry passes."""
    for page in site["pages"]:
        if page["doc"] != doc_key or page.get("view") != "summary":
            continue
        where = (page.get("scope") or {}).get("where") or {}
        if all(section.get(field) == value for field, value in where.items()):
            return page["path"]
    return None


def _sections(content) -> list[dict]:
    if not isinstance(content, dict):
        return []
    return [section for section in content.get("sections", []) if isinstance(section, dict)]


def page_rows(hidden: set[str]) -> list[dict]:
    """One row per address, as the Pages screen lists them."""
    site = site_service.load_site()
    documents = {
        document.key: document
        for document in Document.objects.select_related("draft_updated_by", "published_by")
    }
    entry_types = _entry_types(site)
    rows: list[dict] = []

    def stamp(document: Document | None) -> dict:
        if document is None:
            return {"modifiedAt": None, "modifiedBy": None}
        user = document.draft_updated_by if document.has_draft else document.published_by
        return {
            "modifiedAt": document.draft_updated_at if document.has_draft else document.published_at,
            "modifiedBy": (user.get_full_name() or user.get_username()) if user else None,
        }

    for page in site["pages"]:
        path = page["path"]
        if ":" in path:
            continue
        document = documents.get(page["doc"])
        part = "#" in path
        rows.append(
            {
                "path": path,
                "title": page["title"],
                "doc": page["doc"],
                "kind": "part" if part else "page",
                "status": "draft" if document and document.has_draft else "live",
                **_visibility(path, hidden),
                "required": path in REQUIRED,
                # A part of a page shares its address, and a page in a row of tabs is linked from its
                # neighbours, so neither can be taken away on its own.
                "canHide": not part and path not in REQUIRED and not page.get("tabs"),
                **stamp(document),
            }
        )

    for key, document in documents.items():
        live = {section.get("uid"): section for section in _sections(document.published)}
        working = _sections(document.working_content)
        seen = set()
        for section in working:
            definition = entry_types.get(section.get("type"))
            if definition is None:
                continue
            uid = section.get("uid")
            seen.add(uid)
            path = _entry_path(definition, section)
            before = live.get(uid)
            rows.append(
                {
                    "path": path,
                    "title": section.get("title") or "Untitled",
                    "doc": key,
                    "kind": "entry",
                    "entryType": section["type"],
                    "entryLabel": definition.get("label", section["type"]),
                    "uid": uid,
                    "parent": _list_page(site, key, section),
                    "status": "new" if before is None else ("live" if before == section else "draft"),
                    **_visibility(path, hidden),
                    "required": False,
                    "canHide": bool(path),
                    **stamp(document),
                }
            )
        for uid, section in live.items():
            definition = entry_types.get(section.get("type"))
            if definition is None or uid in seen:
                continue
            path = _entry_path(definition, section)
            rows.append(
                {
                    "path": path,
                    "title": section.get("title") or "Untitled",
                    "doc": key,
                    "kind": "entry",
                    "entryType": section["type"],
                    "entryLabel": definition.get("label", section["type"]),
                    "uid": uid,
                    "parent": _list_page(site, key, section),
                    "status": "removed",
                    **_visibility(path, hidden),
                    "required": False,
                    "canHide": False,
                    **stamp(document),
                }
            )
    return rows


def public_paths(*, published_only: bool = True) -> list[dict]:
    """Addresses a visitor can open: fixed pages, and entries that are live. Parts of pages are left out."""
    site = site_service.load_site()
    entry_types = _entry_types(site)
    found: list[dict] = []
    seen: set[str] = set()

    def add(path: str, title: str, modified):
        if path not in seen:
            seen.add(path)
            found.append({"path": path, "title": title, "modifiedAt": modified})

    documents = {document.key: document for document in Document.objects.all()}
    for page in site["pages"]:
        if ":" in page["path"] or "#" in page["path"]:
            continue
        document = documents.get(page["doc"])
        add(page["path"], page["title"], document.published_at if document else None)
    for document in documents.values():
        content = document.published if published_only else document.working_content
        for section in _sections(content):
            definition = entry_types.get(section.get("type"))
            path = _entry_path(definition, section) if definition else None
            if path:
                add(path, section.get("title") or path, document.published_at)
    return found


def document_path(key: str) -> str | None:
    """The first address a document is shown at, for linking to it."""
    for page in site_service.load_site()["pages"]:
        if page["doc"] == key and ":" not in page["path"]:
            return page["path"]
    return None
