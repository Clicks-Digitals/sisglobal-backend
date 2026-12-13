from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.api.models import Document
from apps.api.services.roles import sync_roles
from apps.api.services.site import content_hash, load_site
from apps.api.services.validation import validate_content


class Command(BaseCommand):
    help = (
        "Bring the CMS in line with the website's built-in content (apps/api/site/site.json). "
        "Creates missing pages and updates pages nobody has edited. Pages that were edited in the "
        "CMS are never overwritten, so this is safe to run on every deploy."
    )

    @transaction.atomic
    def handle(self, *args, **options):
        site = load_site()
        if not site["documents"]:
            raise CommandError("apps/api/site/site.json is missing or empty. Run “npm run cms:export” in the Frontend project.")

        sync_roles()

        created, updated, kept, unchanged = [], [], [], []
        for seed in site["documents"]:
            key, content = seed["key"], seed["content"]
            issues = validate_content(seed["type"], content, publish=True)
            if issues:
                details = "\n".join(f"  {issue['path']}: {issue['message']}" for issue in issues[:10])
                raise CommandError(f"The built-in content for “{key}” is not valid:\n{details}")

            new_hash = content_hash(content)
            document = Document.objects.filter(key=key).first()
            if document is None:
                Document.objects.create(
                    key=key,
                    doc_type=seed["type"],
                    title=seed["title"],
                    published=content,
                    published_at=timezone.now(),
                    seed_hash=new_hash,
                )
                created.append(key)
                continue

            document.title = seed["title"]
            document.doc_type = seed["type"]
            untouched = document.draft is None and content_hash(document.published) == document.seed_hash
            if document.seed_hash == new_hash:
                unchanged.append(key)
            elif untouched:
                document.published = content
                document.published_at = timezone.now()
                document.seed_hash = new_hash
                document.revision += 1
                updated.append(key)
            else:
                kept.append(key)
            document.save()

        self.stdout.write(self.style.SUCCESS(
            f"CMS synced: {len(created)} created, {len(updated)} updated, "
            f"{len(unchanged)} already current, {len(kept)} kept because they were edited in the CMS."
        ))
        if kept:
            self.stdout.write("Kept as edited: " + ", ".join(kept))
