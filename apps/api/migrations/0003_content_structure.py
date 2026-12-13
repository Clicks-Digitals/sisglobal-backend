from django.db import migrations, models

FIRST_VERSION_NOTE = "Before the first change in the CMS"


def upgrade_stored_content(apps, schema_editor):
    """Bring every stored copy of the content up to date: what is live, saved drafts, and the version history.

    Pages of Idarat TSO and Identiti ICT get their structure written into each section,
    industries refer to each other by id, and a list that was drawn as a grid because it had six
    entries is marked as a grid (see ``apps/api/services/upgrade.py``). Wording,
    pictures and order are not changed, and running it twice changes nothing.
    """
    from apps.api.services.site import content_hash
    from apps.api.services.upgrade import upgrade_content, upgrade_lists_once

    Document = apps.get_model("api", "Document")
    DocumentVersion = apps.get_model("api", "DocumentVersion")

    def upgrade(document, content):
        content = upgrade_content(document.key, document.doc_type, content)
        if isinstance(content, dict) and isinstance(content.get("sections"), list):
            sections = upgrade_lists_once(content["sections"])
            if sections is not content["sections"]:
                content = {**content, "sections": sections}
        return content

    for document in Document.objects.all():
        untouched = document.published is not None and content_hash(document.published) == document.seed_hash
        published = upgrade(document, document.published)
        draft = upgrade(document, document.draft)
        if published is not document.published or draft is not document.draft:
            if published is not document.published and untouched:
                # Still the built-in content, so a later sync may keep updating it.
                document.seed_hash = content_hash(published)
            document.published = published
            document.draft = draft
            document.save(update_fields=["published", "draft", "seed_hash"])
        for version in DocumentVersion.objects.filter(document=document):
            content = upgrade(document, version.content)
            pinned = version.note == FIRST_VERSION_NOTE
            if content is not version.content or pinned != version.pinned:
                version.content = content
                version.pinned = pinned
                version.save(update_fields=["content", "pinned"])


class Migration(migrations.Migration):
    dependencies = [("api", "0002_management")]

    operations = [
        migrations.AddField(
            model_name="documentversion",
            name="pinned",
            field=models.BooleanField(default=False),
        ),
        # Going back keeps the upgraded content: it still holds everything the earlier shape did.
        migrations.RunPython(upgrade_stored_content, migrations.RunPython.noop),
    ]
