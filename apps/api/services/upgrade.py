"""Bringing content saved in an earlier shape up to date.

Idarat TSO and Identiti ICT pages used to be drawn by rules read off the content:
a block's heading, its wording and which of its parts were filled in decided where
it showed and how it was laid out. Every section now says so itself:

* ``service``: the part of the page it belongs to ("" is the overview, otherwise
  the id of the service it sits under);
* ``layout``: how a content block is arranged;
* ``join``: a logo strip or call to action drawn inside the band of the section above;
* ``brands``: brand logos as pictures, instead of names looked up in a table;
* a service line's preview on the overview is a section type of its own
  (``work-preview``), found by the id of the line instead of by its link.

Industries refer to each other by section id instead of by address name, so a
renamed industry keeps its relations.

``upgrade_content`` writes this down for content that does not carry it yet, by
asking the old rules one last time. Content that already carries it is returned
unchanged, so it is safe to run on every save. The website has the same steps in
``Frontend/src/content/workUpgrade.ts``; ``tests/test_upgrade.py`` checks the two
give the same result.
"""

import copy
import re

from .site import load_site

PROCESS_TITLE = "How We Work"
SCOPE_TITLE = "Typical Solution Scope"
ECOSYSTEM_TITLE = "Technology Ecosystem"
PROCESS_STEPS = [
    "Site survey and readiness verification",
    "Installation to vendor specification",
    "Commissioning and configuration",
    "Integration and verification",
]
REASON_TITLES = ("Why Idarat TSO", "Why Identiti ICT", "Why Idarat HCM")
_LEADING = re.compile(r"^[\s.,;:]+")


def _filled(value) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return value.strip() != ""
    if isinstance(value, (list, dict)):
        return len(value) > 0
    return True


def _text(value) -> str:
    return value if isinstance(value, str) else ""


def _rows(value) -> list[dict]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _lines(value) -> list[str]:
    return [line for line in value if isinstance(line, str)] if isinstance(value, list) else []


def _is_block(section: dict) -> bool:
    return section.get("type") == "work-section"


def _link_label(section: dict) -> str:
    link = section.get("link")
    return _text(link.get("label")) if isinstance(link, dict) else ""


def _was_offer(section: dict) -> bool:
    return _is_block(section) and _filled(section.get("chips")) and _filled(_link_label(section))


def _was_ecosystem(section: dict) -> bool:
    return section.get("title") == ECOSYSTEM_TITLE


def _was_reasons(section: dict) -> bool:
    return _text(section.get("title")).startswith(REASON_TITLES)


def _was_ict_reasons(section: dict) -> bool:
    return _text(section.get("title")).startswith("Why Identiti ICT")


def _polish(text: str) -> str:
    cleaned = _LEADING.sub("", text).strip()
    if not cleaned:
        return text
    return cleaned[0].upper() + cleaned[1:]


def _split_process(paragraphs: list[str]) -> tuple[list[str], list[dict]]:
    lead, steps = [], []
    for paragraph in paragraphs:
        title = next((step for step in PROCESS_STEPS if paragraph.lower().startswith(step.lower())), None)
        if title:
            steps.append({"title": title, "copy": _polish(paragraph[len(title):])})
        else:
            lead.append(paragraph)
    return lead, steps


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _were_group_cards(groups: list[dict]) -> bool:
    if any(_filled(group.get("copy")) or _filled(group.get("paragraphs")) for group in groups):
        return True
    if not any(_filled(group.get("title")) for group in groups):
        return False
    points = [point for group in groups for point in _lines(group.get("points"))]
    if not points:
        return True
    return sum(len(point) for point in points) / len(points) > 28


def _logo_key(name: str) -> str:
    return re.sub(r"\s+", " ", name.lower().replace("®", "")).strip()


def brand_logo(name: str) -> dict | None:
    """The logo a brand name used to be drawn with, as a picture the content can hold."""
    key = _logo_key(name)
    if not key or key.startswith("other approved") or key.startswith("approved "):
        return None
    asset = (load_site().get("upgrade") or {}).get("brandLogos", {}).get(key)
    return {"asset": asset, "alt": name} if asset else None


def _brand(name: str) -> dict:
    logo = brand_logo(name)
    return {"name": name, "logo": logo} if logo else {"name": name}


def _brand_groups(section: dict) -> list[dict]:
    groups = _rows(section.get("groups"))
    chips = _lines(section.get("chips"))
    if any(_filled(group.get("title")) and _filled(group.get("points")) for group in groups):
        loose = [{"title": "", "items": [_brand(name) for name in chips]}] if chips else []
        return loose + [
            {"title": _text(group.get("title")), "items": [_brand(name) for name in _lines(group.get("points"))]}
            for group in groups
        ]
    names = _unique(chips + [point for group in groups for point in _lines(group.get("points"))])
    return [{"title": "", "items": [_brand(name) for name in names]}]


def _without(section: dict, names: list[str]) -> dict:
    return {name: value for name, value in section.items() if name not in names}


def _to_process(section: dict) -> dict:
    lead, steps = _split_process(_lines(section.get("paragraphs")))
    result = {**section, "layout": "process", "paragraphs": lead}
    if steps:
        result["steps"] = steps
    return result


def _to_ecosystem(section: dict) -> dict:
    return {**_without(section, ["chips", "groups"]), "layout": "ecosystem", "brands": _brand_groups(section)}


def _plain_list(items: list[dict]) -> bool:
    return all(not _filled(item.get("copy")) and not _filled(item.get("href")) and not item.get("image") for item in items)


def _part_layout(section: dict, family: str) -> dict:
    """The layout a block of a service used to get."""
    items = _rows(section.get("items"))
    if items:
        if family == "tso" or any(item.get("image") for item in items):
            return {**section, "layout": "photo-cards"}
        return {**section, "layout": "bullets" if _plain_list(items) else "cards"}
    if _filled(section.get("points")):
        return {**section, "layout": "text"}
    if _filled(section.get("partner")) and _filled(section.get("paragraphs")):
        return {**section, "layout": "partner"}
    if section.get("title") == PROCESS_TITLE and _filled(section.get("paragraphs")):
        return _to_process(section)
    if section.get("title") == SCOPE_TITLE and _filled(section.get("paragraphs")):
        return {**section, "layout": "scope"}
    if _was_ecosystem(section):
        return _to_ecosystem(section)
    groups = _rows(section.get("groups"))
    if groups and not _filled(section.get("paragraphs")):
        return {**section, "layout": "groups"} if _were_group_cards(groups) else _to_ecosystem(section)
    return {**section, "layout": "text"}


def _block_layout(section: dict, family: str, page: str) -> dict:
    """The layout a block of an overview used to get."""
    if _filled(section.get("steps")):
        # More than four steps did not fit across the page and were drawn downwards.
        return {**section, "layout": "steps-down" if len(section["steps"]) > 4 else "steps"}
    if _filled(section.get("why")):
        return {**section, "layout": "reasons" if family == "tso" or page == "hardware" else "reasons-light"}
    items = _rows(section.get("items"))
    if items:
        if any(_filled(item.get("href")) or item.get("image") for item in items):
            return {**section, "layout": "photo-cards"}
        return {**section, "layout": "bullets" if family == "ict" and _plain_list(items) else "cards"}
    if section.get("title") == PROCESS_TITLE and _filled(section.get("paragraphs")):
        return _to_process(section)
    if section.get("title") == SCOPE_TITLE and _filled(section.get("paragraphs")):
        return {**section, "layout": "scope"}
    if _was_ecosystem(section):
        return _to_ecosystem(section)
    return {**section, "layout": "text"}


def _to_preview(section: dict) -> dict:
    link = section.get("link") if isinstance(section.get("link"), dict) else {"label": "", "to": ""}
    to = _text(link.get("to"))
    return {
        "uid": section.get("uid"),
        "type": "work-preview",
        "service": "",
        # The website used to find a service line's preview by the end of its link.
        "line": re.sub(r"/+$", "", to.split("#")[0]).split("/")[-1],
        "title": _text(section.get("title")),
        "paragraphs": _lines(section.get("paragraphs")),
        "chips": _lines(section.get("chips")),
        "link": link,
    }


def work_needs_upgrade(sections: list) -> bool:
    return any(
        isinstance(section, dict) and section.get("type") != "work-hero" and "service" not in section
        for section in sections
    )


def upgrade_work(sections: list, family: str, page: str) -> list:
    """Write down, for every section saved without it, where it belongs and how it is laid out."""
    if not work_needs_upgrade(sections):
        return sections
    cta_label = (load_site().get("upgrade") or {}).get("serviceCtaLabel", "Talk to Our Team")

    owner = ""
    fresh: set = set()
    upgraded: list = []
    for section in sections:
        if not isinstance(section, dict) or section.get("type") == "work-hero":
            upgraded.append(section)
            continue
        lead = _is_block(section) and _filled(section.get("id"))
        if lead:
            owner = _text(section.get("id"))
        if "service" in section:
            upgraded.append(section)
            continue
        fresh.add(section.get("uid"))
        if _was_offer(section):
            upgraded.append(_to_preview(section))
            continue
        result = {**section, "service": owner}
        kind = section.get("type")
        if kind == "work-cta":
            result["join"] = False
            if owner:
                # The closing button of a service was drawn with a fixed label, whatever was stored.
                result["label"] = cta_label
        elif kind == "work-partners":
            result["join"] = False
        elif _is_block(section):
            if lead:
                result["layout"] = "text"
            else:
                result = _part_layout(result, family) if owner else _block_layout(result, family, page)
        upgraded.append(result)

    # A logo strip straight after ICT's reasons, and a call to action straight after the others', shared their band.
    overview = [
        section
        for section in upgraded
        if isinstance(section, dict) and section.get("type") != "work-hero" and section.get("service") == ""
    ]
    for index, section in enumerate(overview):
        above = overview[index - 1] if index else None
        if above is None or section.get("uid") not in fresh or not _is_block(above):
            continue
        if section.get("type") == "work-partners" and _was_ict_reasons(above):
            section["join"] = True
        if section.get("type") == "work-cta" and _was_reasons(above) and not _was_ict_reasons(above):
            section["join"] = True
    return upgraded


def upgrade_industries(sections: list) -> list:
    """Related industries are named by section id. Address names saved earlier are looked up once."""
    industries = [section for section in sections if isinstance(section, dict) and section.get("type") == "industry"]
    uids = {section.get("uid") for section in industries}
    by_slug = {section.get("slug"): section.get("uid") for section in industries if _filled(section.get("slug"))}
    changed = False
    result = []
    for section in sections:
        if isinstance(section, dict) and section.get("type") == "industry" and isinstance(section.get("related"), list):
            related = []
            converted = False
            for value in section["related"]:
                # An id stays as it is; an address name becomes the id of the industry at that address.
                target = value if value in uids else by_slug.get(value)
                if target is None:
                    # Kept as written, so that publishing reports it instead of it vanishing unnoticed.
                    target = value
                converted = converted or target != value
                related.append(target)
            if converted:
                # Looking addresses up can name an industry twice, or the industry itself. Lists that
                # were already ids are left as they are: the checks say what is wrong with them.
                unique = []
                for target in related:
                    if target != section.get("uid") and target not in unique:
                        unique.append(target)
                related = unique
            if related != section["related"]:
                section = {**section, "related": related}
                changed = True
        result.append(section)
    return result if changed else sections


def upgrade_lists_once(sections: list) -> list:
    """Run once, when the layouts became explicit: a numbered list of exactly six entries was drawn as a grid.

    Not part of ``upgrade_content``: afterwards “Numbered rows” with six entries is a choice like any other.
    """
    changed = False
    result = []
    for section in sections:
        if (
            isinstance(section, dict)
            and section.get("type") == "hcm-group"
            and section.get("style") == "stack"
            and isinstance(section.get("items"), list)
            and len(section["items"]) == 6
        ):
            section = {**section, "style": "grid"}
            changed = True
        result.append(section)
    return result if changed else sections


def upgrade_content(key: str, doc_type: str, content):
    """``content`` in today's shape. Returns the same object when there was nothing to do."""
    if not isinstance(content, dict) or not isinstance(content.get("sections"), list):
        return content
    sections = content["sections"]
    if doc_type == "work":
        family, _, page = key.partition("-")
        upgraded = upgrade_work(copy.deepcopy(sections), family, page) if work_needs_upgrade(sections) else sections
    elif doc_type == "industries":
        upgraded = upgrade_industries(sections)
    else:
        upgraded = sections
    return content if upgraded is sections else {**content, "sections": upgraded}
