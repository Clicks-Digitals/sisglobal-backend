import urllib.error
import urllib.request

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.api.models import Document, DocumentVersion, MediaAsset
from apps.api.services import content as content_service
from apps.api.services import siteconfig
from apps.api.services.upgrade import upgrade_content
from apps.api.services.validation import validate_content
from apps.api.views.manage import sitemap_status


class Command(BaseCommand):
    help = (
        "Check that the CMS is fit to serve the website: every page is valid and in today's shape, "
        "pictures that pages use exist, and the sitemap is set up. With --live, also fetch the "
        "sitemap and robots.txt from the website's public address. Changes nothing."
    )

    def add_arguments(self, parser):
        parser.add_argument("--live", action="store_true", help="Fetch sitemap.xml and robots.txt from the website address.")
        parser.add_argument("--strict", action="store_true", help="Treat warnings (such as an unset website address) as failures.")

    def handle(self, *args, **options):
        failures: list[str] = []
        warnings: list[str] = []

        media_ids = set(MediaAsset.objects.values_list("id", flat=True))
        documents = list(Document.objects.all())
        for document in documents:
            for label, body in (("live", document.published), ("draft", document.draft)):
                if body is None:
                    continue
                if upgrade_content(document.key, document.doc_type, body) is not body:
                    failures.append(f"{document.key} ({label}): saved in an earlier shape. Run “manage.py migrate”.")
                issues = validate_content(document.doc_type, body, publish=label == "live", media_ids=media_ids)
                for issue in issues[:5]:
                    failures.append(f"{document.key} ({label}) {issue['path']}: {issue['message']}")
        self.stdout.write(f"Content: {len(documents)} documents checked.")

        versions = DocumentVersion.objects.count()
        pinned = DocumentVersion.objects.filter(pinned=True).count()
        self.stdout.write(
            f"History: {versions} versions kept ({pinned} from before the first change); "
            f"up to {content_service.versions_kept()} per page."
        )

        status = sitemap_status()
        for problem in status["problems"]:
            warnings.append(f"Sitemap: {problem}")
        if status["ready"]:
            self.stdout.write(f"Sitemap: {status['pages']} pages listed at {status['address']}.")

        if options["live"]:
            site_url = siteconfig.current(siteconfig.SEO)["global"]["siteUrl"]
            if not site_url:
                failures.append("Live check: the website address is not set, so there is nothing to fetch.")
            else:
                for name, marker in (("sitemap.xml", "<urlset"), ("robots.txt", "User-agent")):
                    address = f"{site_url}/{name}"
                    try:
                        with urllib.request.urlopen(address, timeout=10) as response:  # noqa: S310 - an operator's own address
                            body = response.read(200_000).decode("utf-8", "replace")
                    except (urllib.error.URLError, TimeoutError, ValueError) as error:
                        failures.append(f"Live check: {address} could not be fetched ({error}).")
                        continue
                    if marker not in body:
                        failures.append(
                            f"Live check: {address} does not return {name}. The website’s host must pass "
                            f"/{name} on to this API (/api/{name})."
                        )
                    else:
                        self.stdout.write(f"Live check: {address} is served.")

        if settings.DEBUG:
            warnings.append("DEBUG is on. Use the production settings on a live server.")
        if getattr(settings, "CMS_SANDBOX", False):
            warnings.append("This is a test copy (CMS_SANDBOX is set).")

        for warning in warnings:
            self.stdout.write(self.style.WARNING(f"Warning: {warning}"))
        for failure in failures:
            self.stdout.write(self.style.ERROR(f"Problem: {failure}"))
        if failures or (options["strict"] and warnings):
            raise CommandError(f"{len(failures)} problems, {len(warnings)} warnings.")
        self.stdout.write(self.style.SUCCESS(f"CMS check passed with {len(warnings)} warnings."))
