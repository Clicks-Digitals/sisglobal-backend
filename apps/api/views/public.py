from xml.sax.saxutils import escape

from django.core.cache import cache
from django.http import HttpResponse
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from ..models import MediaAsset
from ..services import content, siteconfig
from ..services import pages as pages_service


class PublishedContentView(APIView):
    """Everything the public website shows. Never includes drafts."""

    authentication_classes: list = []
    permission_classes = [AllowAny]

    def get(self, request):
        version = content.content_version()
        etag = f'"{version}"'
        # Browsers and CDNs may keep a copy, but must check it is still current.
        headers = {"ETag": etag, "Cache-Control": "public, max-age=0, must-revalidate"}
        # Compression in between marks the tag as weak (W/"…"), which still names the same content.
        known = request.headers.get("If-None-Match", "").split(",")
        if any(candidate.strip().removeprefix("W/") == etag for candidate in known):
            return Response(status=status.HTTP_304_NOT_MODIFIED, headers=headers)
        documents = content.published_documents(version)
        site = content.published_site(version)
        return Response(
            {"version": version, "documents": documents, "media": content.media_map(request, documents, site), "site": site},
            headers=headers,
        )


class PreviewContentView(APIView):
    """The same bundle with saved drafts applied, for an editor's private preview."""

    authentication_classes: list = []
    permission_classes = [AllowAny]

    def get(self, request):
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        headers = {"Cache-Control": "private, no-store"}
        if scheme != "Preview" or content.preview_user(token.strip()) is None:
            return Response(
                {"detail": "This preview link is not valid any more. Open Preview again from the CMS."},
                status=status.HTTP_401_UNAUTHORIZED,
                headers=headers,
            )
        documents = content.preview_documents()
        site = siteconfig.public_site()
        # An editor previewing a hidden page should see it, so nothing is hidden in a preview.
        site.pop("hidden", None)
        return Response(
            {"version": "preview", "documents": documents, "media": content.media_map(request, documents, site), "site": site},
            headers=headers,
        )


def _indexable() -> tuple[str, list[dict]]:
    """The website's address, and the pages search engines may list."""
    seo = siteconfig.current(siteconfig.SEO)
    hidden = siteconfig.hidden_paths()
    redirected = {item["from"] for item in seo["redirects"]}
    rows = [
        row
        for row in pages_service.public_paths()
        if pages_service.hidden_by(row["path"], hidden) is None
        and row["path"] not in redirected
        and not seo["pages"].get(row["path"], {}).get("noindex")
    ]
    return seo["global"]["siteUrl"], rows if seo["global"]["indexing"] else []


class SitemapView(APIView):
    """sitemap.xml, built from the pages that are live, visible and allowed in search results."""

    authentication_classes: list = []
    permission_classes = [AllowAny]

    def get(self, request):
        site_url, rows = _indexable()
        if not site_url:
            return HttpResponse(
                "The website address has not been set. Set it in the CMS under SEO, Global settings.\n",
                status=404,
                content_type="text/plain; charset=utf-8",
            )
        lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
        for row in rows:
            modified = f"<lastmod>{row['modifiedAt'].date().isoformat()}</lastmod>" if row["modifiedAt"] else ""
            path = "" if row["path"] == "/" else row["path"]
            lines.append(f"  <url><loc>{escape(site_url + path)}</loc>{modified}</url>")
        lines.append("</urlset>")
        response = HttpResponse("\n".join(lines) + "\n", content_type="application/xml; charset=utf-8")
        response["Cache-Control"] = "public, max-age=300"
        return response


def _clean_path(raw: str) -> str:
    path = "/" + raw.split("?")[0].split("#")[0].strip().lstrip("/")
    return path.rstrip("/") or "/"


def _absolute(site_url: str, address: str) -> str:
    return f"{site_url}{address}" if address.startswith("/") and site_url else address


class SeoHeadView(APIView):
    """What belongs in the <head> of one address, and the status it should be served with.

    The website's edge middleware asks this for every page it serves, so search
    engines and link previews (which do not run JavaScript) see the same title,
    description and picture the website sets in the browser. The rules match the
    website's SiteHead component; a page with no meta title is named after itself.

        GET /api/seo/head/?path=/about
    """

    authentication_classes: list = []
    permission_classes = [AllowAny]

    def get(self, request):
        path = _clean_path(request.query_params.get("path", "/"))
        version = content.content_version()
        key = f"seo-head:{version}:{path}"
        body = cache.get(key)
        if body is None:
            body = self._head(request, path)
            cache.set(key, body, 600)
        response = Response(body)
        # Short, because a publish in the CMS should reach shared links quickly.
        response["Cache-Control"] = "public, max-age=60"
        return response

    def _head(self, request, path: str) -> dict:
        seo = siteconfig.current(siteconfig.SEO)
        general = siteconfig.current(siteconfig.SETTINGS)["general"]
        site_name = general.get("siteName") or "SIS Global"
        site_url = seo["global"]["siteUrl"]

        redirect = next((item for item in seo["redirects"] if item["from"] == path), None)
        if redirect and redirect["to"].split("?")[0].split("#")[0].rstrip("/") != path:
            return {"status": 301, "location": _absolute(site_url, redirect["to"])}
        if path != "/" and pages_service.hidden_by(path, siteconfig.hidden_paths()):
            return {"status": 302, "location": _absolute(site_url, "/")}

        names = {row["path"]: row["title"] for row in pages_service.public_paths()}
        if path not in names:
            return {
                "status": 404,
                "title": f"Page not found{seo['global']['titleSuffix']}" if seo["global"]["titleSuffix"] else site_name,
                "robots": "noindex, nofollow",
            }

        page = seo["pages"].get(path, {})
        # Untitled pages are named after themselves; the home page's name (“Home”) says nothing, so it gets the site's.
        name = page.get("title") or (names[path] if path != "/" else "")
        title = f"{name}{seo['global']['titleSuffix']}" if name else site_name
        description = page.get("description") or seo["global"]["description"] or general.get("description") or ""
        canonical = page.get("canonical") or ""
        address = _absolute(site_url, canonical) if canonical else (site_url and f"{site_url}{'' if path == '/' else path}")
        image_ref = page.get("image") or seo["global"]["image"]
        image = ""
        if image_ref and image_ref.get("media"):
            asset = MediaAsset.objects.filter(id=image_ref["media"]).first()
            if asset:
                image = request.build_absolute_uri(asset.file.url)
        return {
            "status": 200,
            "title": title,
            "description": description,
            "robots": "" if seo["global"]["indexing"] and not page.get("noindex") else "noindex, nofollow",
            "canonical": address,
            "ogType": "website",
            "ogSiteName": site_name,
            "ogTitle": page.get("ogTitle") or name or site_name,
            "ogDescription": page.get("ogDescription") or description,
            "ogImage": image,
            "ogImageAlt": (image_ref or {}).get("alt", "") if image else "",
            "twitterCard": "summary_large_image" if image else "summary",
        }


class RobotsView(APIView):
    """robots.txt, following the indexing switch and the extra rules set in the CMS."""

    authentication_classes: list = []
    permission_classes = [AllowAny]

    def get(self, request):
        seo = siteconfig.current(siteconfig.SEO)["global"]
        lines = ["User-agent: *", "Allow: /" if seo["indexing"] else "Disallow: /"]
        if seo["robotsExtra"]:
            lines += ["", seo["robotsExtra"]]
        if seo["indexing"] and seo["siteUrl"]:
            lines += ["", f"Sitemap: {seo['siteUrl']}/sitemap.xml"]
        response = HttpResponse("\n".join(lines) + "\n", content_type="text/plain; charset=utf-8")
        response["Cache-Control"] = "public, max-age=300"
        return response
