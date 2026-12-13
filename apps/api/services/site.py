"""The site definition: which pages exist, which section types they may use and
which fields each section type has.

The website owns this definition, because it owns the components that render the
content. It is exported from the Frontend project (``npm run cms:export``) into
``apps/api/site/site.json``, so the API validates content against the same rules
the website renders with.
"""

import hashlib
import json
from pathlib import Path

SITE_FILE = Path(__file__).resolve().parent.parent / "site" / "site.json"

_cache: dict = {"mtime": None, "site": None}

EMPTY_SITE = {"sectionTypes": {}, "docTypes": {}, "documents": [], "pages": [], "nav": [], "tabs": {}}


def load_site() -> dict:
    """Read the site definition, re-reading it only when the file changes."""
    try:
        mtime = SITE_FILE.stat().st_mtime
    except FileNotFoundError:
        return EMPTY_SITE
    if _cache["mtime"] != mtime:
        _cache["site"] = json.loads(SITE_FILE.read_text(encoding="utf-8"))
        _cache["mtime"] = mtime
    return _cache["site"]


def content_hash(content) -> str:
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
