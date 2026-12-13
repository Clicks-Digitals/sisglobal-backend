"""Site-wide settings: navigation, SEO, general settings and hidden pages.

Each kind is stored as one JSON value. Everything that comes in is rebuilt
field by field, so only known fields of the right shape are ever stored, and
the public website can trust what it is sent.
"""

import copy
import re
import zoneinfo

from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from ..models import MediaAsset, SiteConfig
from . import pages as pages_service
from . import site as site_service

NAVIGATION = "navigation"
SETTINGS = "settings"
SEO = "seo"
VISIBILITY = "visibility"

LINK_TARGET = re.compile(r"^(/|#|https?://|mailto:|tel:)\S*$")
WEB_ADDRESS = re.compile(r"^https?://[^\s/]+\S*$")
ITEM_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
ANALYTICS_ID = re.compile(r"^G-[A-Z0-9]{4,20}$")
TAG_MANAGER_ID = re.compile(r"^GTM-[A-Z0-9]{4,12}$")
ROBOTS_LINE = re.compile(r"^(user-agent|allow|disallow|crawl-delay)\s*:", re.IGNORECASE)

FALLBACK = {
    NAVIGATION: {"header": [], "cta": {"label": "Contact Us", "visible": True}, "footer": []},
    SETTINGS: {
        "general": {
            "siteName": "SIS Global",
            "description": "",
            "legal": "",
            "timezone": "Asia/Riyadh",
            "logo": None,
            "favicon": None,
        },
        "contact": {"email": "", "social": []},
        "integrations": {"analyticsId": "", "tagManagerId": "", "notifyEmails": []},
        "security": {"sessionDays": 0},
    },
    SEO: {
        "global": {"siteUrl": "", "titleSuffix": "", "description": "", "image": None, "indexing": True, "robotsExtra": ""},
        "pages": {},
        "redirects": [],
    },
    VISIBILITY: {"hidden": []},
}


class ConfigError(Exception):
    """What was sent cannot be saved. ``issues`` says why, in words an editor can act on."""

    def __init__(self, issues: list[str]):
        super().__init__("; ".join(issues))
        self.issues = issues


def default(key: str) -> dict:
    """The value in force until someone saves: the website's own, as exported with the site definition."""
    built_in = site_service.load_site().get("defaults", {}).get(key)
    # A copy all the way down: callers may change what they get without changing the defaults.
    merged = copy.deepcopy({**FALLBACK[key], **(built_in or {})})
    if key == SETTINGS:
        # Parts the website has no say in (who is notified, how long a session lasts) come from here.
        merged = {part: {**FALLBACK[key][part], **merged.get(part, {})} for part in FALLBACK[key]}
    return merged


def stored(key: str):
    row = SiteConfig.objects.filter(key=key).first()
    return row.value if row else None


def current(key: str) -> dict:
    value = stored(key)
    return value if value is not None else default(key)


def save(key: str, value: dict, user) -> SiteConfig:
    row, _ = SiteConfig.objects.update_or_create(key=key, defaults={"value": value, "updated_by": user})
    return row


def reset(key: str) -> bool:
    """Forget what was saved, so the website's own values are in force again. Says whether anything was saved."""
    deleted, _ = SiteConfig.objects.filter(key=key).delete()
    return bool(deleted)


def hidden_paths() -> set[str]:
    return set(current(VISIBILITY).get("hidden", []))


# Checking what comes in


class _Check:
    def __init__(self):
        self.issues: list[str] = []

    def problem(self, message: str):
        if message not in self.issues:
            self.issues.append(message)

    def text(self, value, label: str, limit: int, *, required: bool = False) -> str:
        if value is None:
            value = ""
        if not isinstance(value, str):
            self.problem(f"{label} must be text.")
            return ""
        value = value.strip()
        if len(value) > limit:
            self.problem(f"{label} can be at most {limit} characters.")
            value = value[:limit]
        if required and not value:
            self.problem(f"{label} is required.")
        return value

    def flag(self, value, fallback: bool) -> bool:
        return value if isinstance(value, bool) else fallback

    def item_id(self, value, seen: set[str]) -> str:
        if not isinstance(value, str) or not ITEM_ID.match(value) or value in seen:
            self.problem("Every entry needs its own id.")
            return ""
        seen.add(value)
        return value

    def rows(self, value, label: str, limit: int) -> list[dict]:
        if value is None:
            return []
        if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
            self.problem(f"{label} must be a list.")
            return []
        if len(value) > limit:
            self.problem(f"{label} can have at most {limit} entries.")
            return value[:limit]
        return value

    def group(self, value, label: str) -> dict:
        if value is None:
            return {}
        if not isinstance(value, dict):
            self.problem(f"{label} is not in the expected form.")
            return {}
        return value

    def target(self, value, label: str) -> str:
        to = self.text(value, f"The link for “{label}”", 500, required=True)
        if to and not LINK_TARGET.match(to):
            self.problem(f"“{label}” needs a destination such as /about, https://example.com or mailto:name@example.com.")
        return to

    def image(self, value, label: str):
        """A picture from the media library, or nothing (the website's own picture is used)."""
        if value is None:
            return None
        media = value.get("media") if isinstance(value, dict) else None
        if not isinstance(media, int) or isinstance(media, bool):
            self.problem(f"{label} must be a picture from the media library.")
            return None
        if not MediaAsset.objects.filter(id=media, kind=MediaAsset.IMAGE).exists():
            self.problem(f"{label} points to a picture that is no longer in the media library.")
            return None
        alt = value.get("alt", "")
        return {"media": media, "alt": alt[:300] if isinstance(alt, str) else ""}

    def finish(self):
        if self.issues:
            raise ConfigError(self.issues)


def clean_navigation(value) -> dict:
    check = _Check()
    value = check.group(value, "Navigation")
    seen: set[str] = set()

    def link(raw: dict, *, children: bool) -> dict:
        label = check.text(raw.get("label"), "A menu label", 60, required=True)
        item = {
            "id": check.item_id(raw.get("id"), seen),
            "label": label,
            "note": check.text(raw.get("note"), f"The note for “{label}”", 80),
            "visible": check.flag(raw.get("visible"), True),
        }
        nested = [link(child, children=False) for child in check.rows(raw.get("children"), f"The menu under “{label}”", 12)] if children else []
        if raw.get("children") and not children:
            check.problem("A menu can only be one level deep.")
        if nested:
            item["to"] = ""
            item["children"] = nested
        else:
            item["to"] = check.target(raw.get("to"), label)
        return item

    header = [link(item, children=True) for item in check.rows(value.get("header"), "The header menu", 12)]

    cta = check.group(value.get("cta"), "The contact button")
    button = {
        "label": check.text(cta.get("label"), "The contact button’s label", 40, required=True),
        "visible": check.flag(cta.get("visible"), True),
    }

    footer = []
    for raw in check.rows(value.get("footer"), "The footer", 6):
        title = check.text(raw.get("title"), "A footer column’s title", 60, required=True)
        footer.append(
            {
                "id": check.item_id(raw.get("id"), seen),
                "title": title,
                "visible": check.flag(raw.get("visible"), True),
                # Also lists the email address and social links from Settings.
                "contact": check.flag(raw.get("contact"), False),
                "links": [
                    {
                        "id": check.item_id(item.get("id"), seen),
                        "label": (label := check.text(item.get("label"), "A footer link’s label", 60, required=True)),
                        "to": check.target(item.get("to"), label),
                        "visible": check.flag(item.get("visible"), True),
                    }
                    for item in check.rows(raw.get("links"), f"The links under “{title}”", 20)
                ],
            }
        )

    check.finish()
    return {"header": header, "cta": button, "footer": footer}


def _email(check: _Check, value, label: str, *, required: bool = False) -> str:
    address = check.text(value, label, 254, required=required)
    if address:
        try:
            validate_email(address)
        except ValidationError:
            check.problem(f"{label} is not a valid email address.")
    return address


def clean_settings(value) -> dict:
    check = _Check()
    value = check.group(value, "Settings")
    general = check.group(value.get("general"), "General settings")
    contact = check.group(value.get("contact"), "Contact information")
    integrations = check.group(value.get("integrations"), "Integrations")
    security = check.group(value.get("security"), "Security settings")

    timezone = check.text(general.get("timezone"), "Time zone", 60, required=True)
    if timezone and timezone not in zoneinfo.available_timezones():
        check.problem("Choose a time zone from the list.")

    seen: set[str] = set()
    social = []
    for raw in check.rows(contact.get("social"), "Social media links", 10):
        label = check.text(raw.get("label"), "A social link’s name", 40, required=True)
        url = check.text(raw.get("url"), f"The address for {label}", 500, required=True)
        if url and not WEB_ADDRESS.match(url):
            check.problem(f"The address for {label} must start with https://.")
        social.append({"id": check.item_id(raw.get("id"), seen), "label": label, "url": url})

    analytics = check.text(integrations.get("analyticsId"), "Google Analytics ID", 30).upper()
    if analytics and not ANALYTICS_ID.match(analytics):
        check.problem("A Google Analytics ID looks like G-XXXXXXXXXX.")
    tag_manager = check.text(integrations.get("tagManagerId"), "Google Tag Manager ID", 30).upper()
    if tag_manager and not TAG_MANAGER_ID.match(tag_manager):
        check.problem("A Google Tag Manager ID looks like GTM-XXXXXXX.")

    notify = integrations.get("notifyEmails") or []
    if not isinstance(notify, list) or len(notify) > 10:
        check.problem("Notification addresses must be a list of up to 10 email addresses.")
        notify = []
    notify = [_email(check, address, "A notification address", required=True) for address in notify]

    days = security.get("sessionDays", 0)
    if not isinstance(days, int) or isinstance(days, bool) or not 0 <= days <= 365:
        check.problem("Sign-in length must be a number of days from 0 to 365.")
        days = 0

    cleaned = {
        "general": {
            "siteName": check.text(general.get("siteName"), "Website name", 80, required=True),
            "description": check.text(general.get("description"), "Company description", 400),
            "legal": check.text(general.get("legal"), "Copyright line", 200),
            "timezone": timezone,
            "logo": check.image(general.get("logo"), "The logo"),
            "favicon": check.image(general.get("favicon"), "The browser icon"),
        },
        "contact": {"email": _email(check, contact.get("email"), "The contact email"), "social": social},
        "integrations": {"analyticsId": analytics, "tagManagerId": tag_manager, "notifyEmails": notify},
        "security": {"sessionDays": days},
    }
    check.finish()
    return cleaned


def clean_seo(value) -> dict:
    check = _Check()
    value = check.group(value, "SEO settings")
    general = check.group(value.get("global"), "Global SEO settings")

    site_url = check.text(general.get("siteUrl"), "Website address", 200).rstrip("/")
    if site_url and not WEB_ADDRESS.match(site_url):
        check.problem("The website address must start with https://.")

    robots = general.get("robotsExtra") or ""
    if not isinstance(robots, str) or len(robots) > 2000:
        check.problem("The extra robots.txt rules must be text of at most 2000 characters.")
        robots = ""
    lines = [line.strip() for line in robots.splitlines()]
    for line in lines:
        if line and not line.startswith("#") and not ROBOTS_LINE.match(line):
            check.problem(f"“{line[:60]}” is not a robots.txt rule. Rules start with User-agent, Allow, Disallow or Crawl-delay.")

    known = {row["path"] for row in pages_service.public_paths(published_only=False)}
    raw_pages = value.get("pages") or {}
    if not isinstance(raw_pages, dict):
        check.problem("Page settings are not in the expected form.")
        raw_pages = {}
    page_settings = {}
    for path, raw in raw_pages.items():
        if not isinstance(raw, dict):
            continue
        if path not in known:
            # A page that no longer exists: its settings are dropped rather than refused.
            continue
        canonical = check.text(raw.get("canonical"), f"The canonical address for {path}", 500)
        if canonical and not (canonical.startswith("/") or WEB_ADDRESS.match(canonical)):
            check.problem(f"The canonical address for {path} must start with / or https://.")
        entry = {
            "title": check.text(raw.get("title"), f"The meta title for {path}", 120),
            "description": check.text(raw.get("description"), f"The meta description for {path}", 320),
            "ogTitle": check.text(raw.get("ogTitle"), f"The social title for {path}", 120),
            "ogDescription": check.text(raw.get("ogDescription"), f"The social description for {path}", 320),
            "image": check.image(raw.get("image"), f"The social picture for {path}"),
            "canonical": canonical,
            "noindex": check.flag(raw.get("noindex"), False),
        }
        if any(entry.values()):
            page_settings[path] = entry

    seen_ids: set[str] = set()
    sources: set[str] = set()
    redirects = []
    for raw in check.rows(value.get("redirects"), "Redirects", 200):
        source = check.text(raw.get("from"), "A redirect’s old address", 300, required=True).rstrip("/")
        target = check.text(raw.get("to"), "A redirect’s new address", 500, required=True)
        if source and (not source.startswith("/") or "#" in source or "?" in source or " " in source):
            check.problem(f"“{source}”: an old address starts with / and has no #, ? or spaces.")
        if not source and raw.get("from"):
            check.problem("The home page cannot be redirected.")
        if target and not (target.startswith("/") or WEB_ADDRESS.match(target)):
            check.problem(f"“{target}”: a new address starts with / or https://.")
        if source and source == target.rstrip("/"):
            check.problem(f"“{source}” redirects to itself.")
        if source in sources:
            check.problem(f"“{source}” has two redirects.")
        sources.add(source)
        redirects.append({"id": check.item_id(raw.get("id"), seen_ids), "from": source, "to": target})
    targets = {item["to"].rstrip("/") for item in redirects}
    for item in redirects:
        if item["from"] in targets and item["from"]:
            check.problem(
                f"“{item['from']}” is where one redirect ends and another begins. Point the first one straight at the final address."
            )

    # Kept as typed, spaces included: “ | SIS Global” needs its leading space.
    suffix = general.get("titleSuffix", "")
    cleaned = {
        "global": {
            "siteUrl": site_url,
            "titleSuffix": suffix[:60] if isinstance(suffix, str) else "",
            "description": check.text(general.get("description"), "The default description", 320),
            "image": check.image(general.get("image"), "The default social picture"),
            "indexing": check.flag(general.get("indexing"), True),
            "robotsExtra": "\n".join(lines).strip(),
        },
        "pages": page_settings,
        "redirects": redirects,
    }
    check.finish()
    return cleaned


CLEANERS = {NAVIGATION: clean_navigation, SETTINGS: clean_settings, SEO: clean_seo}


def public_site() -> dict:
    """What the public website needs of the saved settings. Kinds nobody has saved are left out."""
    rows = {row.key: row.value for row in SiteConfig.objects.all()}
    out: dict = {}
    if NAVIGATION in rows:
        out["navigation"] = rows[NAVIGATION]
    if SETTINGS in rows:
        value = rows[SETTINGS]
        general = {name: item for name, item in value["general"].items() if name != "timezone"}
        out["settings"] = {
            "general": general,
            "contact": value["contact"],
            "integrations": {
                "analyticsId": value["integrations"]["analyticsId"],
                "tagManagerId": value["integrations"]["tagManagerId"],
            },
        }
    if SEO in rows:
        value = rows[SEO]
        out["seo"] = {
            "global": {name: item for name, item in value["global"].items() if name != "robotsExtra"},
            "pages": value["pages"],
            "redirects": [{"from": item["from"], "to": item["to"]} for item in value["redirects"]],
        }
    if rows.get(VISIBILITY, {}).get("hidden"):
        out["hidden"] = rows[VISIBILITY]["hidden"]
    return out
