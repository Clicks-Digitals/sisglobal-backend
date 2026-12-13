import gzip
import hashlib
import json
import shutil
import tarfile
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import serializers
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

MANIFEST = "manifest.json"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


class Command(BaseCommand):
    help = (
        "Write a dated backup of everything the CMS holds: pages (live and draft), every kept version, "
        "site settings, the media library and its files, form messages and their private attachments, "
        "the activity log and the accounts. Older backups beyond --keep are removed. Changes nothing else. "
        "To restore into an empty, migrated database: “manage.py loaddata <backup>/data.json.gz”, then "
        "unpack media.tar into MEDIA_ROOT and private.tar into PRIVATE_ROOT."
    )

    def add_arguments(self, parser):
        parser.add_argument("--to", default=None, help="Directory that holds the backups (default: CMS_BACKUP_DIR, or ./backups).")
        parser.add_argument("--keep", type=int, default=14, help="How many backups to keep in that directory (default 14).")
        parser.add_argument("--no-files", action="store_true", help="Leave out uploaded pictures and private attachments.")

    def handle(self, *args, **options):
        root = Path(options["to"] or getattr(settings, "CMS_BACKUP_DIR", None) or Path(settings.BASE_DIR) / "backups").resolve()
        keep = options["keep"]
        if keep < 1:
            raise CommandError("--keep must be at least 1.")
        for inside in (settings.MEDIA_ROOT, settings.PRIVATE_ROOT):
            if root == Path(inside).resolve() or Path(inside).resolve() in root.parents:
                raise CommandError(f"{root} is inside {inside}. Backups must live outside the files they copy.")

        stamp = timezone.now().strftime("%Y%m%dT%H%M%SZ")
        target = root / stamp
        if target.exists():
            raise CommandError(f"{target} already exists.")
        target.mkdir(parents=True)

        # Sign-in tokens are left out: they are secrets, and signing in again makes new ones.
        models = [get_user_model(), *apps.get_app_config("api").get_models()]
        counts: dict[str, int] = {}
        data = target / "data.json.gz"
        with gzip.open(data, "wt", encoding="utf-8") as out:
            out.write("[")
            first = True
            for model in models:
                label = model._meta.label_lower
                counts[label] = 0
                for row in model._default_manager.order_by("pk").iterator(chunk_size=200):
                    out.write(("" if first else ",") + serializers.serialize("json", [row])[1:-1])
                    first = False
                    counts[label] += 1
            out.write("]")

        files: dict[str, dict] = {"data.json.gz": {"sha256": _sha256(data), "bytes": data.stat().st_size}}
        if not options["no_files"]:
            for name, source in (("media.tar", settings.MEDIA_ROOT), ("private.tar", settings.PRIVATE_ROOT)):
                source = Path(source)
                archive = target / name
                held = 0
                with tarfile.open(archive, "w") as tar:
                    if source.is_dir():
                        for path in sorted(source.rglob("*")):
                            if path.is_file():
                                tar.add(path, arcname=str(path.relative_to(source)))
                                held += 1
                files[name] = {"sha256": _sha256(archive), "bytes": archive.stat().st_size, "files": held}

        manifest = {
            "madeAt": timezone.now().isoformat(),
            "database": settings.DATABASES["default"]["NAME"],
            "sandbox": bool(getattr(settings, "CMS_SANDBOX", False)),
            "rows": counts,
            "files": files,
        }
        (target / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

        # Only directories this command made (they hold a manifest) are ever removed.
        made = sorted((path for path in root.iterdir() if path.is_dir() and (path / MANIFEST).is_file()), key=lambda path: path.name)
        removed = made[:-keep] if len(made) > keep else []
        for old in removed:
            shutil.rmtree(old)

        rows = ", ".join(f"{count} {label.split('.')[-1]}" for label, count in counts.items())
        self.stdout.write(f"Rows: {rows}.")
        for name, facts in files.items():
            extra = f", {facts['files']} files" if "files" in facts else ""
            self.stdout.write(f"{name}: {facts['bytes']} bytes{extra}, sha256 {facts['sha256'][:16]}…")
        if removed:
            self.stdout.write(f"Removed {len(removed)} older backups; {keep} kept.")
        self.stdout.write(self.style.SUCCESS(f"Backup written to {target}"))
