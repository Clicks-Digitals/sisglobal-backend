from xml.sax.saxutils import escape

from django.http import HttpResponse
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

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
