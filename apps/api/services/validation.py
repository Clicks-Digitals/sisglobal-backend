"""Checks a document's content against the site definition.

Two levels:

* draft: the content must have the right shape (known section types, known
  fields, values of the right kind), so the editor can always reopen it.
* publish: additionally, required fields are filled in, lists have an allowed
  number of items, links point somewhere and images exist.
"""

import re

from .site import load_site

LINK_TARGET = re.compile(r"^(/|#|https?://|mailto:|tel:)")
SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
ANCHOR = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")


def reserved_slugs(site: dict, definition: dict) -> set[str]:
    """Address names an entry of this kind cannot have: its page would sit at an address the website's own pages use.

    An insight named “articles” would be at /insights/articles, which is the list of articles.
    """
    pattern = definition.get("detailPath") or ""
    before, found, after = pattern.partition("{slug}")
    if not found:
        return set()
    taken = set()
    for page in site.get("pages", []):
        path = page["path"].split("#")[0]
        if ":" in path or not path.startswith(before) or not path.endswith(after):
            continue
        name = path[len(before) : len(path) - len(after)] if after else path[len(before) :]
        if name and "/" not in name:
            taken.add(name)
    return taken
MAX_TEXT = 20_000
MAX_SECTIONS = 400
MAX_ITEMS = 400


class Issue(dict):
    def __init__(self, path: str, message: str, uid: str | None = None):
        super().__init__(path=path, message=message, uid=uid)


ISO_DATE = re.compile(r"^\d{4}-(\d{2})(?:-(\d{2}))?$")
WORDED_DATE = re.compile(r"^(?:(\d{1,2})\s+)?([A-Za-z]{3,})\.?,?\s+\d{4}$")


def is_date(text: str) -> bool:
    """“September 2026”, “12 September 2026” or “2026-09-12”: the forms the website turns into a date."""
    value = text.strip()
    iso = ISO_DATE.match(value)
    if iso:
        return 1 <= int(iso.group(1)) <= 12 and 1 <= int(iso.group(2) or 1) <= 31
    worded = WORDED_DATE.match(value)
    if not worded:
        return False
    word = worded.group(2).lower()
    months = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
    return any(name.startswith(word) or name[:3] == word for name in months) and 1 <= int(worded.group(1) or 1) <= 31


def _is_text(value) -> bool:
    return isinstance(value, str) and len(value) <= MAX_TEXT


def _check_field(field: dict, value, path: str, uid: str | None, publish: bool, media_ids: set[int], issues: list):
    kind = field["kind"]
    label = field.get("label") or field["name"]
    required = publish and field.get("required")

    def problem(message: str):
        issues.append(Issue(path, message, uid))

    if value is None:
        if required:
            problem(f"{label} is required.")
        return

    if kind == "text":
        if not _is_text(value):
            return problem(f"{label} must be text.")
        if required and not value.strip():
            problem(f"{label} is required.")
        elif publish and field.get("slug") and value:
            if not SLUG.match(value):
                problem(f"{label} may only contain lowercase letters, numbers and dashes.")
        elif publish and field.get("unique") and value and not ANCHOR.match(value):
            problem(f"{label} must start with a letter and may only contain letters, numbers and dashes.")
        elif publish and field.get("date") and value.strip() and not is_date(value):
            problem(f"{label} is not a date the website can use. Write a month and year (September 2026) or a full date (12 September 2026).")

    elif kind in ("paragraphs", "strings"):
        if not isinstance(value, list) or len(value) > MAX_ITEMS or not all(_is_text(item) for item in value):
            return problem(f"{label} must be a list of text.")
        if publish:
            if any(not item.strip() for item in value):
                problem(f"{label} has an empty entry. Fill it in or remove it.")
            if field.get("required") and not value:
                problem(f"{label} is required.")

    elif kind == "refs":
        if not isinstance(value, list) or len(value) > MAX_ITEMS or not all(isinstance(item, str) and item for item in value):
            return problem(f"{label} must be a list of entries.")
        if len(set(value)) != len(value):
            problem(f"{label} lists the same entry twice.")
        if publish and field.get("required") and not value:
            problem(f"{label} is required.")

    elif kind == "boolean":
        if not isinstance(value, bool):
            problem(f"{label} must be on or off.")

    elif kind == "select":
        allowed = [option["value"] for option in field.get("options", [])]
        if value not in allowed:
            problem(f"{label} must be one of the listed options.")

    elif kind == "link":
        if not isinstance(value, dict) or set(value) - {"label", "to"}:
            return problem(f"{label} must be a link with a label and a destination.")
        link_label, to = value.get("label", ""), value.get("to", "")
        if not _is_text(link_label) or not _is_text(to):
            return problem(f"{label} must be a link with a label and a destination.")
        if publish:
            if field.get("required") and not link_label.strip():
                problem(f"{label} needs a label.")
            if (link_label.strip() or field.get("required")) and not field.get("labelOnly"):
                if not LINK_TARGET.match(to.strip()):
                    problem(f"{label} needs a destination, such as /about or https://example.com.")

    elif kind == "image":
        if not isinstance(value, dict) or set(value) - {"asset", "media", "alt"}:
            return problem(f"{label} must be an image.")
        if not _is_text(value.get("alt", "")):
            return problem(f"{label}: the description must be text.")
        has_asset = isinstance(value.get("asset"), str) and bool(value["asset"])
        has_media = isinstance(value.get("media"), int) and not isinstance(value.get("media"), bool)
        if has_asset == has_media:
            return problem(f"{label} must point to one image.")
        if publish and has_media and value["media"] not in media_ids:
            problem(f"{label} points to an image that is no longer in the library.")

    elif kind == "list":
        if not isinstance(value, list) or len(value) > MAX_ITEMS:
            return problem(f"{label} must be a list.")
        for index, item in enumerate(value):
            item_path = f"{path}[{index}]"
            if not isinstance(item, dict):
                issues.append(Issue(item_path, f"{label}: every entry must be a group of fields.", uid))
                continue
            _check_fields(field.get("item", []), item, item_path, uid, publish, media_ids, issues)
        if publish:
            low, high = field.get("min"), field.get("max")
            if low is not None and len(value) < low:
                problem(f"{label} needs at least {low} {'entry' if low == 1 else 'entries'}.")
            if high is not None and len(value) > high:
                problem(f"{label} can have at most {high} {'entry' if high == 1 else 'entries'}.")

    else:
        problem(f"{label} has an unknown field kind.")


def _check_fields(fields: list, data: dict, path: str, uid: str | None, publish: bool, media_ids: set[int], issues: list):
    known = {field["name"] for field in fields}
    for name in data:
        if name not in known and name not in ("uid", "type"):
            issues.append(Issue(f"{path}.{name}", f"“{name}” is not a field of this section.", uid))
    for field in fields:
        _check_field(field, data.get(field["name"]), f"{path}.{field['name']}", uid, publish, media_ids, issues)


def validate_content(doc_type: str, content, *, publish: bool = False, media_ids: set[int] | None = None) -> list[Issue]:
    """Return the problems found in ``content``; an empty list means it is valid."""
    site = load_site()
    rules = site["docTypes"].get(doc_type)
    if rules is None:
        return [Issue("", f"Unknown document type “{doc_type}”.")]
    if not isinstance(content, dict) or set(content) != {"sections"} or not isinstance(content["sections"], list):
        return [Issue("", "Content must be a list of sections.")]

    sections = content["sections"]
    if len(sections) > MAX_SECTIONS:
        return [Issue("sections", "This page has too many sections.")]

    issues: list[Issue] = []
    seen: set[str] = set()
    slugs: set[tuple] = set()
    media_ids = media_ids or set()
    allowed = set(rules.get("allow", []))

    for index, section in enumerate(sections):
        path = f"sections[{index}]"
        if not isinstance(section, dict):
            issues.append(Issue(path, "Every section must be a group of fields."))
            continue
        uid = section.get("uid")
        if not isinstance(uid, str) or not uid or len(uid) > 80:
            issues.append(Issue(path, "Every section needs an id."))
            uid = None
        elif uid in seen:
            issues.append(Issue(path, "Two sections share the same id.", uid))
        else:
            seen.add(uid)

        section_type = section.get("type")
        definition = site["sectionTypes"].get(section_type) if isinstance(section_type, str) else None
        if definition is None or section_type not in allowed:
            issues.append(Issue(path, f"“{section_type}” sections cannot be used on this page.", uid))
            continue
        _check_fields(definition.get("fields", []), section, path, uid, publish, media_ids, issues)

        if publish:
            # Address names must be unique among entries of the same kind, or two entries would share a page.
            for field in definition.get("fields", []):
                value = section.get(field["name"])
                if field.get("slug") and isinstance(value, str) and value:
                    taken = (section_type, field["name"], value)
                    label = field.get("label") or field["name"]
                    if taken in slugs:
                        issues.append(Issue(f"{path}.{field['name']}", f"{label} “{value}” is already used by another entry.", uid))
                    elif value in reserved_slugs(site, definition):
                        issues.append(
                            Issue(f"{path}.{field['name']}", f"{label} “{value}” is used by the website itself. Choose another.", uid)
                        )
                    slugs.add(taken)

    issues.extend(_check_structure(site, sections, publish))

    types = [section.get("type") for section in sections if isinstance(section, dict)]
    first = rules.get("first")
    if first and (not types or types[0] != first):
        label = site["sectionTypes"].get(first, {}).get("label", first)
        issues.append(Issue("sections", f"The page must start with its {label} section."))
    # Pages with a set design: the website draws each kind of section in a fixed order.
    order = rules.get("order") or []
    if publish and order:
        highest = -1
        for index, section in enumerate(sections):
            kind = section.get("type") if isinstance(section, dict) else None
            if kind not in order:
                continue
            rank = order.index(kind)
            if rank < highest:
                label = site["sectionTypes"].get(kind, {}).get("label", kind)
                after = site["sectionTypes"].get(order[highest], {}).get("label", order[highest])
                issues.append(
                    Issue(
                        f"sections[{index}]",
                        f"The website shows {label} sections above “{after}”. Move this section there.",
                        section.get("uid"),
                    )
                )
            else:
                highest = rank
    for required in rules.get("require", []):
        if required not in types:
            label = site["sectionTypes"].get(required, {}).get("label", required)
            issues.append(Issue("sections", f"The {label} section is required and cannot be removed."))

    return issues


def _check_structure(site: dict, sections: list, publish: bool) -> list[Issue]:
    """Rules that span sections: references between entries, ownership of sections, and ids to jump to."""
    issues: list[Issue] = []
    known = [
        (index, section, site["sectionTypes"].get(section.get("type")))
        for index, section in enumerate(sections)
        if isinstance(section, dict)
    ]
    known = [(index, section, definition) for index, section, definition in known if definition]

    # The parts of a page: a section that carries an identity names one, and other sections point at it.
    identities: dict[str, set[str]] = {}
    for index, section, definition in known:
        for field in definition.get("fields", []):
            value = section.get(field["name"])
            if field.get("identity") and isinstance(value, str) and value:
                taken = identities.setdefault(field["name"], set())
                if value in taken:
                    issues.append(Issue(f"sections[{index}].{field['name']}", "Two sections open the same part of the page.", section.get("uid")))
                taken.add(value)
    services = identities.get("id", set())

    anchors: dict[str, int] = {}
    for index, section, definition in known:
        uid = section.get("uid")
        for field in definition.get("fields", []):
            name, value = field["name"], section.get(field["name"])
            path = f"sections[{index}].{name}"
            label = field.get("label") or name

            # A section belongs to the overview ("") or to a service that exists on this page.
            if name == "service" and field.get("system") and isinstance(value, str) and value and value not in services:
                issues.append(Issue(path, "This section belongs to a part of the page that does not exist.", uid))

            if publish and field.get("unique") and isinstance(value, str) and value:
                if value in anchors:
                    issues.append(Issue(path, f"{label} “{value}” is already used by another section of this page.", uid))
                elif value in services:
                    issues.append(Issue(path, f"{label} “{value}” is the name of a tab of this page. Choose another.", uid))
                anchors.setdefault(value, index)

            if field["kind"] == "refs" and isinstance(value, list):
                wanted = field.get("ref")
                targets = {other.get("uid") for _, other, _ in known if other.get("type") == wanted}
                for at, target in enumerate(value):
                    if not isinstance(target, str):
                        continue
                    if target == uid:
                        issues.append(Issue(f"{path}[{at}]", f"{label} cannot include the entry itself.", uid))
                    elif publish and target not in targets:
                        issues.append(Issue(f"{path}[{at}]", f"{label} names an entry that no longer exists. Remove it.", uid))
    return issues


def structure_changes(site: dict, before, after) -> list[Issue]:
    """What an edit may not do to the structure the system looks after.

    A system field keeps the value it was created with, and a section the website's
    navigation depends on (one that carries an identity) is neither added nor removed.
    """
    def by_uid(content) -> dict:
        sections = content.get("sections", []) if isinstance(content, dict) else []
        return {section.get("uid"): section for section in sections if isinstance(section, dict)}

    def identity(section: dict):
        definition = site["sectionTypes"].get(section.get("type")) or {}
        for field in definition.get("fields", []):
            value = section.get(field["name"])
            if field.get("identity") and isinstance(value, str) and value:
                return field["name"], value
        return None

    old, new = by_uid(before), by_uid(after)
    if not old:
        return []
    issues: list[Issue] = []
    positions = {section.get("uid"): index for index, section in enumerate(after.get("sections", [])) if isinstance(section, dict)}
    for uid, section in new.items():
        definition = site["sectionTypes"].get(section.get("type")) or {}
        label = definition.get("label", "Section")
        path = f"sections[{positions[uid]}]"
        previous = old.get(uid)
        if previous is None:
            if identity(section):
                issues.append(Issue(path, f"A “{label}” section that opens a part of the page cannot be added here.", uid))
            continue
        if previous.get("type") != section.get("type"):
            issues.append(Issue(path, "A section cannot change its type.", uid))
            continue
        for field in definition.get("fields", []):
            if field.get("system") and section.get(field["name"]) != previous.get(field["name"]):
                issues.append(Issue(f"{path}.{field['name']}", f"“{field.get('label') or field['name']}” of the {label} section is set by the system and cannot be changed.", uid))
    for uid, section in old.items():
        if uid not in new and identity(section):
            definition = site["sectionTypes"].get(section.get("type")) or {}
            title = section.get("title") or definition.get("label", "Section")
            issues.append(Issue("sections", f"“{title}” opens a part of the page that the website’s menus lead to, so it cannot be removed.", None))
    return issues


def referenced_media(content) -> set[int]:
    """Ids of uploaded images used anywhere in ``content``."""
    found: set[int] = set()

    def walk(value):
        if isinstance(value, dict):
            media = value.get("media")
            if isinstance(media, int) and not isinstance(media, bool) and set(value) <= {"media", "alt"}:
                found.add(media)
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(content)
    return found
