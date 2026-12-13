from django.conf import settings
from django.contrib import admin
from django.urls import include, path, re_path
from django.views.static import serve

from apps.api.views.public import RobotsView, SitemapView


def media(request, path):
    """Serve images uploaded through the CMS. Stored names are unique, so they can be cached for good."""
    response = serve(request, path, document_root=settings.MEDIA_ROOT)
    response["Cache-Control"] = "public, max-age=31536000, immutable"
    return response


urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", include("apps.api.urls")),
    # Also at the top level, so the website's host can pass /sitemap.xml and /robots.txt straight through.
    path("sitemap.xml", SitemapView.as_view()),
    path("robots.txt", RobotsView.as_view()),
    re_path(r"^media/(?P<path>.*)$", media),
]
