import copy
import gzip
import json
from datetime import timedelta
from io import BytesIO, StringIO
from pathlib import Path

from django.test import override_settings
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from apps.api.models import Activity, Document, DocumentVersion, MediaAsset
from apps.api.services import siteconfig
from apps.api.services.site import SITE_FILE
from apps.api.services.upgrade import upgrade_content, upgrade_lists_once

from .test_cms import CmsTestCase, png

REAL_SITE = json.loads(Path(SITE_FILE).read_text(encoding="utf-8"))
BEFORE = json.loads(gzip.decompress((Path(__file__).parent / "fixtures" / "content-before-structure.json.gz").read_bytes()))


def seed(key: str) -> dict:
    return copy.deepcopy(next(document["content"] for document in REAL_SITE["documents"] if document["key"] == key))


class RealSiteTestCase(CmsTestCase):
    """Runs against the website's real definition and built-in content."""

    site = REAL_SITE

    def setUp(self):
        super().setUp()
        self.client = self.client_for("publisher")

    def draft(self, key: str, body: dict):
        revision = Document.objects.get(key=key).revision
        return self.client.put(f"/api/cms/documents/{key}/draft/", {"content": body, "baseRevision": revision}, format="json")

    def publish(self, key: str, body: dict):
        saved = self.draft(key, body)
        self.assertEqual(saved.status_code, 200, saved.data)
        done = self.client.post(f"/api/cms/documents/{key}/publish/", {"baseRevision": saved.data["revision"]}, format="json")
        return done

    def outcome(self, response) -> str:
        """“published”, or what stopped the publication."""
        if response.status_code == 200:
            return "published"
        return " | ".join(issue["message"] for issue in response.data.get("issues", [])) or str(response.data)

    def messages(self, response) -> str:
        self.assertEqual(response.status_code, 422, response.data)
        return " | ".join(issue["message"] for issue in response.data["issues"])


class UpgradeTests(RealSiteTestCase):
    def test_content_from_before_is_upgraded_to_exactly_the_built_in_content(self):
        """What the migration does to stored content, checked against the website's own upgrade."""
        self.assertEqual(len(BEFORE), 23)
        for document in BEFORE:
            upgraded = upgrade_content(document["key"], document["type"], document["content"])
            upgraded = {**upgraded, "sections": upgrade_lists_once(upgraded["sections"])}
            self.assertEqual(upgraded, seed(document["key"]), document["key"])

    def test_upgrading_twice_changes_nothing(self):
        for document in REAL_SITE["documents"]:
            content = document["content"]
            self.assertIs(upgrade_content(document["key"], document["type"], content), content, document["key"])

    def test_every_section_says_where_it_belongs_and_how_it_is_laid_out(self):
        layouts = {
            option["value"]
            for field in REAL_SITE["sectionTypes"]["work-section"]["fields"]
            if field["name"] == "layout"
            for option in field["options"]
        }
        for document in REAL_SITE["documents"]:
            if document["type"] != "work":
                continue
            sections = document["content"]["sections"]
            services = {section["id"] for section in sections if section.get("id")}
            for section in sections:
                if section["type"] == "work-hero":
                    continue
                self.assertIn(section["service"], services | {""}, (document["key"], section["uid"]))
                if section["type"] == "work-section":
                    self.assertIn(section["layout"], layouts, (document["key"], section["uid"]))

    def test_content_sent_in_the_old_shape_is_upgraded_when_saved(self):
        old = next(document for document in BEFORE if document["key"] == "tso-rollout")
        saved = self.draft("tso-rollout", old["content"])
        self.assertEqual(saved.status_code, 200, saved.data)
        # Upgraded, it is the built-in content again, so there is no draft to keep.
        self.assertFalse(saved.data["hasDraft"])

    def test_an_old_version_is_upgraded_when_it_is_brought_back(self):
        document = Document.objects.get(key="tso-rollout")
        old = next(item for item in BEFORE if item["key"] == "tso-rollout")["content"]
        old = copy.deepcopy(old)
        old["sections"][0]["title"] = "An earlier title"
        version = DocumentVersion.objects.create(document=document, content=old, note="Published")
        restored = self.client.post(f"/api/cms/versions/{version.id}/restore/")
        self.assertEqual(restored.status_code, 200, restored.data)
        sections = restored.data["content"]["sections"]
        self.assertEqual(sections[0]["title"], "An earlier title")
        self.assertTrue(all("service" in section for section in sections[1:]))


class OwnershipTests(RealSiteTestCase):
    def test_a_new_section_belongs_to_the_service_it_was_added_to(self):
        body = seed("tso-rollout")
        services = [section["id"] for section in body["sections"] if section.get("id")]
        second = services[1]
        at = max(index for index, section in enumerate(body["sections"]) if section.get("service") == second)
        new = {"uid": "added-1", "type": "work-section", "service": second, "layout": "text", "title": "Added", "paragraphs": ["Text."]}
        body["sections"].insert(at + 1, new)
        self.assertEqual(self.publish("tso-rollout", body).status_code, 200)

        live = APIClient().get("/api/content/").data["documents"]["tso-rollout"]["sections"]
        # Nothing else moved: every other section still belongs where it did.
        before = {section["uid"]: section.get("service") for section in seed("tso-rollout")["sections"]}
        after = {section["uid"]: section.get("service") for section in live}
        self.assertEqual(after.pop("added-1"), second)
        self.assertEqual(after, before)

    def test_a_section_cannot_belong_to_a_service_that_is_not_there(self):
        body = seed("tso-rollout")
        body["sections"].append({"uid": "added-1", "type": "work-section", "service": "nowhere", "layout": "text", "title": "Added"})
        self.assertIn("does not exist", self.messages(self.draft("tso-rollout", body)))

    def test_an_existing_section_cannot_be_moved_to_another_service(self):
        body = seed("tso-rollout")
        services = [section["id"] for section in body["sections"] if section.get("id")]
        target = next(section for section in body["sections"] if section.get("service") == services[0] and not section.get("id"))
        target["service"] = services[1]
        self.assertIn("set by the system", self.messages(self.draft("tso-rollout", body)))

    def test_a_block_that_opens_a_service_cannot_be_removed_added_or_renamed(self):
        body = seed("tso-rollout")
        lead = next(section for section in body["sections"] if section.get("id"))
        without = {"sections": [section for section in body["sections"] if section is not lead]}
        self.assertIn("cannot be removed", self.messages(self.draft("tso-rollout", without)))

        added = seed("tso-rollout")
        added["sections"].append({"uid": "x", "type": "work-section", "service": "", "id": "new-service", "layout": "text", "title": "X"})
        self.assertIn("cannot be added", self.messages(self.draft("tso-rollout", added)))

        renamed = seed("tso-rollout")
        next(section for section in renamed["sections"] if section.get("id"))["id"] = "something-else"
        self.assertIn("set by the system", self.messages(self.draft("tso-rollout", renamed)))

    def test_editing_a_heading_or_a_link_changes_neither_layout_nor_owner(self):
        body = seed("tso-overview")
        for section in body["sections"]:
            if section["type"] == "work-section":
                section["title"] = f"Renamed {section['uid']}"
            if section["type"] == "work-preview":
                section["link"] = {"label": "Elsewhere", "to": "/contact"}
        self.assertEqual(self.publish("tso-overview", body).status_code, 200)
        live = APIClient().get("/api/content/").data["documents"]["tso-overview"]["sections"]
        original = {section["uid"]: section for section in seed("tso-overview")["sections"]}
        for section in live:
            was = original[section["uid"]]
            self.assertEqual((section.get("layout"), section.get("service"), section.get("line")), (was.get("layout"), was.get("service"), was.get("line")))

    def test_section_ids_are_unique_and_well_formed_when_published(self):
        body = seed("tso-rollout")
        plain = [section for section in body["sections"] if section["type"] == "work-section" and not section.get("id")]
        plain[0]["anchor"] = "our-approach"
        plain[1]["anchor"] = "our-approach"
        self.assertIn("already used", self.messages(self.publish("tso-rollout", body)))

        plain[1]["anchor"] = "has spaces"
        self.assertIn("letters, numbers and dashes", self.messages(self.publish("tso-rollout", body)))

        service = next(section["id"] for section in body["sections"] if section.get("id"))
        plain[1]["anchor"] = service
        self.assertIn("name of a tab", self.messages(self.publish("tso-rollout", body)))

        plain[1]["anchor"] = "second-part"
        self.assertEqual(self.publish("tso-rollout", body).status_code, 200)


class IndustryReferenceTests(RealSiteTestCase):
    def industries(self):
        return seed("industries")

    def entry(self, body, uid):
        return next(section for section in body["sections"] if section["uid"] == uid)

    def test_the_same_industry_cannot_be_related_twice_nor_to_itself(self):
        body = self.industries()
        entry = self.entry(body, "healthcare")
        entry["related"] = [entry["related"][0], entry["related"][0]]
        self.assertIn("same entry twice", self.messages(self.draft("industries", body)))

        entry["related"] = ["healthcare"]
        self.assertIn("cannot include the entry itself", self.messages(self.draft("industries", body)))

    def test_a_related_industry_that_is_gone_stops_publication(self):
        body = self.industries()
        self.entry(body, "healthcare")["related"] = ["no-such-industry"]
        self.assertIn("no longer exists", self.messages(self.publish("industries", body)))

    def test_renaming_an_industry_keeps_references_and_redirects_the_old_address(self):
        body = self.industries()
        pointing = [section["uid"] for section in body["sections"] if "healthcare" in section.get("related", [])]
        self.assertTrue(pointing)
        self.entry(body, "healthcare")["slug"] = "health"
        done = self.publish("industries", body)
        self.assertEqual(done.status_code, 200, done.data)
        self.assertEqual(done.data["redirected"], [{"from": "/what-we-do/industries/healthcare", "to": "/what-we-do/industries/health"}])

        bundle = APIClient().get("/api/content/").data
        live = {section["uid"]: section for section in bundle["documents"]["industries"]["sections"]}
        self.assertEqual(live["healthcare"]["slug"], "health")
        for uid in pointing:
            self.assertIn("healthcare", live[uid]["related"])
        self.assertIn(
            {"from": "/what-we-do/industries/healthcare", "to": "/what-we-do/industries/health"}, bundle["site"]["seo"]["redirects"]
        )
        self.assertTrue(Activity.objects.filter(action="redirect.added").exists())

    def test_renaming_again_and_back_leaves_no_chain_and_no_loop(self):
        body = self.industries()
        self.entry(body, "healthcare")["slug"] = "health"
        self.assertEqual(self.publish("industries", body).status_code, 200)
        self.entry(body, "healthcare")["slug"] = "health-care"
        self.assertEqual(self.publish("industries", body).status_code, 200)
        redirects = {item["from"]: item["to"] for item in siteconfig.current(siteconfig.SEO)["redirects"]}
        self.assertEqual(
            redirects,
            {
                "/what-we-do/industries/healthcare": "/what-we-do/industries/health-care",
                "/what-we-do/industries/health": "/what-we-do/industries/health-care",
            },
        )

        # Back to the first address: it must be reachable again, and the others lead to it.
        self.entry(body, "healthcare")["slug"] = "healthcare"
        self.assertEqual(self.publish("industries", body).status_code, 200)
        redirects = {item["from"]: item["to"] for item in siteconfig.current(siteconfig.SEO)["redirects"]}
        self.assertEqual(
            redirects,
            {
                "/what-we-do/industries/health": "/what-we-do/industries/healthcare",
                "/what-we-do/industries/health-care": "/what-we-do/industries/healthcare",
            },
        )
        for source, target in redirects.items():
            self.assertNotIn(target, redirects, f"{source} leads to another redirect")
        # What was saved is something the SEO page itself would accept.
        siteconfig.clean_seo(siteconfig.current(siteconfig.SEO))

    def test_an_address_taken_over_by_another_entry_is_not_redirected(self):
        body = self.industries()
        self.entry(body, "healthcare")["slug"] = "health"
        self.entry(body, "education")["slug"] = "healthcare"
        done = self.publish("industries", body)
        self.assertEqual(done.status_code, 200, done.data)
        self.assertEqual(done.data["redirected"], [{"from": "/what-we-do/industries/education", "to": "/what-we-do/industries/healthcare"}])

    def test_a_new_entry_at_an_old_address_is_not_hidden_behind_its_redirect(self):
        body = self.industries()
        self.entry(body, "healthcare")["slug"] = "health"
        self.assertEqual(self.publish("industries", body).status_code, 200)
        old = "/what-we-do/industries/healthcare"
        self.assertIn(old, {item["from"] for item in siteconfig.current(siteconfig.SEO)["redirects"]})

        # A new entry now takes the address the renamed one left.
        body["sections"].append({**json.loads(json.dumps(self.entry(body, "education"))), "uid": "s-newcomer", "slug": "healthcare", "related": []})
        done = self.publish("industries", body)
        self.assertEqual(done.status_code, 200, done.data)
        self.assertNotIn(old, {item["from"] for item in siteconfig.current(siteconfig.SEO)["redirects"]})
        self.assertTrue(Activity.objects.filter(action="redirect.removed").exists())
        siteconfig.clean_seo(siteconfig.current(siteconfig.SEO))

    def test_reserved_duplicate_empty_and_malformed_addresses_are_refused(self):
        for value, expected in (
            ("", "is required"),
            ("Has Spaces", "lowercase letters, numbers and dashes"),
            ("education", "used by another"),
        ):
            body = self.industries()
            self.entry(body, "healthcare")["slug"] = value
            self.assertIn(expected, self.messages(self.publish("industries", body)), value)

        insights = seed("insights")
        entry = next(section for section in insights["sections"] if section["type"] == "insight")
        entry["slug"] = "articles"
        self.assertIn("used by the website itself", self.messages(self.publish("insights", insights)))


class MediaReplaceTests(RealSiteTestCase):
    def test_replacing_a_file_keeps_its_name_description_identity_and_uses(self):
        asset = self.client.post("/api/cms/media/", {"file": png()}, format="multipart").data
        self.client.patch(f"/api/cms/media/{asset['id']}/", {"name": "Head office", "alt": "Our head office"}, format="json")
        body = seed("about")
        body["sections"][0]["image"] = {"media": asset["id"], "alt": ""}
        self.assertEqual(self.publish("about", body).status_code, 200)

        bigger = BytesIO()
        Image.new("RGB", (40, 30), "white").save(bigger, "PNG")
        bigger.seek(0)
        bigger.name = "IMG_0042.png"
        replaced = self.client.post(f"/api/cms/media/{asset['id']}/replace/", {"file": bigger}, format="multipart")
        self.assertEqual(replaced.status_code, 200, replaced.data)
        self.assertEqual(replaced.data["id"], asset["id"])
        self.assertEqual((replaced.data["name"], replaced.data["alt"]), ("Head office", "Our head office"))
        self.assertEqual((replaced.data["width"], replaced.data["height"]), (40, 30))
        self.assertNotEqual(replaced.data["size"], asset["size"])
        self.assertNotEqual(replaced.data["url"], asset["url"])
        self.assertEqual(len(replaced.data["usage"]), 1)
        self.assertEqual(MediaAsset.objects.count(), 1)
        # The page still shows the picture, now at its new address.
        bundle = APIClient().get("/api/content/").data
        self.assertEqual(bundle["media"][str(asset["id"])]["url"], replaced.data["url"])

    def test_a_new_name_is_taken_only_when_one_is_sent(self):
        asset = self.client.post("/api/cms/media/", {"file": png()}, format="multipart").data
        renamed = self.client.post(
            f"/api/cms/media/{asset['id']}/replace/", {"file": png(), "name": "Reception"}, format="multipart"
        )
        self.assertEqual(renamed.data["name"], "Reception")
        blank = self.client.post(f"/api/cms/media/{asset['id']}/replace/", {"file": png(), "name": "  "}, format="multipart")
        self.assertEqual(blank.data["name"], "Reception")


class ResetTests(RealSiteTestCase):
    def setUp(self):
        super().setUp()
        owner = self.publisher.__class__.objects.create_superuser("owner", password="correct horse")
        self.owner = owner
        self.client = self.client_for("owner")

    def test_navigation_goes_back_to_the_websites_own(self):
        start = self.client.get("/api/cms/navigation/").data
        self.assertTrue(start["isDefault"])
        changed = copy.deepcopy(start["value"])
        changed["header"][0]["label"] = "Changed"
        saved = self.client.put("/api/cms/navigation/", {"value": changed}, format="json")
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertFalse(saved.data["isDefault"])
        self.assertIn("navigation", APIClient().get("/api/content/").data["site"])

        reset = self.client.delete("/api/cms/navigation/")
        self.assertEqual(reset.status_code, 200, reset.data)
        self.assertTrue(reset.data["isDefault"])
        self.assertEqual(reset.data["value"], start["value"])
        self.assertNotIn("navigation", APIClient().get("/api/content/").data["site"])
        self.assertTrue(Activity.objects.filter(action="navigation.reset").exists())

    def test_seo_goes_back_to_the_websites_own_and_keeps_redirects(self):
        value = self.client.get("/api/cms/seo/").data["value"]
        value["global"]["siteUrl"] = "https://sisglobal.com"
        value["pages"] = {"/about": {"title": "About", "noindex": True}}
        value["redirects"] = [{"id": "r1", "from": "/old", "to": "/about"}]
        saved = self.client.put("/api/cms/seo/", {"value": value}, format="json")
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertFalse(saved.data["isDefault"])
        self.assertTrue(saved.data["sitemap"]["ready"])
        self.assertEqual(saved.data["sitemap"]["leftOut"], 1)

        reset = self.client.delete("/api/cms/seo/")
        self.assertTrue(reset.data["isDefault"])
        self.assertEqual(reset.data["value"]["pages"], {})
        self.assertEqual(reset.data["value"]["global"]["siteUrl"], "")
        self.assertEqual([item["from"] for item in reset.data["value"]["redirects"]], ["/old"])
        self.assertFalse(reset.data["sitemap"]["ready"])

    def test_every_hidden_page_can_be_shown_again_at_once(self):
        rows = self.client.get("/api/cms/pages/").data["pages"]
        paths = sorted(row["path"] for row in rows if row["canHide"] and row["path"].count("/") == 1)[:2]
        self.assertEqual(len(paths), 2)
        for path in paths:
            hidden = self.client.post("/api/cms/pages/visibility/", {"path": path, "hidden": True}, format="json")
            self.assertEqual(hidden.status_code, 200, hidden.data)
        self.assertEqual(sorted(APIClient().get("/api/content/").data["site"]["hidden"]), paths)
        reset = self.client.delete("/api/cms/pages/visibility/")
        self.assertEqual(reset.status_code, 200, reset.data)
        self.assertEqual(reset.data["shown"], paths)
        self.assertFalse(any(row["hidden"] for row in reset.data["pages"]))
        self.assertNotIn("hidden", APIClient().get("/api/content/").data["site"])

    def test_resetting_needs_the_same_permission_as_saving(self):
        editor = self.client_for("editor")
        self.assertEqual(editor.delete("/api/cms/navigation/").status_code, 403)
        self.assertEqual(editor.delete("/api/cms/seo/").status_code, 403)
        self.assertEqual(editor.delete("/api/cms/pages/visibility/").status_code, 403)
        self.assertEqual(self.client.delete("/api/cms/settings/").status_code, 405)


@override_settings(CMS_VERSIONS_KEPT=5)
class VersionRetentionTests(RealSiteTestCase):
    def titled(self, title: str) -> dict:
        body = seed("about")
        body["sections"][0]["title"] = title
        return body

    def test_the_version_from_before_the_cms_is_never_pushed_out(self):
        for number in range(12):
            self.assertEqual(self.publish("about", self.titled(f"Title {number}")).status_code, 200)
        document = Document.objects.get(key="about")
        notes = list(document.versions.values_list("note", "pinned"))
        self.assertEqual(len(notes), 6)
        self.assertEqual(notes[-1], ("Before the first change in the CMS", True))
        original = document.versions.get(pinned=True)
        self.assertEqual(original.content, seed("about"))

    def test_a_burst_of_publishes_goes_before_older_history(self):
        document = Document.objects.get(key="about")
        long_ago = timezone.now() - timedelta(days=90)
        # Three versions published weeks apart, by hand.
        for number in range(3):
            self.assertEqual(self.publish("about", self.titled(f"Considered {number}")).status_code, 200)
            newest = document.versions.order_by("-id").first()
            DocumentVersion.objects.filter(id=newest.id).update(created_at=long_ago + timedelta(days=7 * number))
        DocumentVersion.objects.filter(document=document, pinned=True).update(created_at=long_ago - timedelta(days=1))
        # Then twenty within a minute, as an automated run would.
        for number in range(20):
            self.assertEqual(self.publish("about", self.titled(f"Burst {number}")).status_code, 200)

        kept = [version.content["sections"][0]["title"] for version in document.versions.filter(pinned=False)]
        self.assertEqual(len(kept), 5)
        for number in range(3):
            self.assertIn(f"Considered {number}", kept)
        self.assertEqual(kept[0], "Burst 19")
        self.assertTrue(document.versions.filter(pinned=True).exists())


class SetOrderTests(RealSiteTestCase):
    """Pages whose design shows each kind of section in a set place accept sections only in that order."""

    def test_a_section_below_the_place_the_website_shows_it_stops_publication(self):
        body = seed("hcm-search-selection")
        kinds = [section["type"] for section in body["sections"]]
        self.assertEqual(kinds, ["hcm-hero", "hcm-intro", "hcm-group", "hcm-group", "hcm-close"])
        group = copy.deepcopy(body["sections"][2])
        group["uid"] = "group-after-the-close"
        body["sections"].append(group)
        said = self.messages(self.publish("hcm-search-selection", body))
        self.assertIn("The website shows", said)
        self.assertIn("Move this section there", said)

    def test_a_section_in_its_place_is_published(self):
        body = seed("hcm-search-selection")
        group = copy.deepcopy(body["sections"][2])
        group["uid"] = "group-in-place"
        body["sections"].insert(4, group)
        self.assertEqual(self.publish("hcm-search-selection", body).status_code, 200)

    def test_the_built_in_pages_are_in_the_set_order(self):
        for key in ("hcm-overview", "hcm-search-selection", "hcm-hcm-services", "hcm-my-idarat"):
            body = seed(key)
            body["sections"][0]["title"] = "A changed heading"
            self.assertEqual(self.outcome(self.publish(key, body)), "published", key)


class DateTextTests(RealSiteTestCase):
    def posted(self, value: str):
        body = seed("vacancies")
        vacancy = next(section for section in body["sections"] if section["type"] == "vacancy")
        vacancy["posted"] = value
        return self.publish("vacancies", body)

    def test_a_posted_date_the_website_can_read_is_published(self):
        for value in ("September 2026", "12 September 2026", "Sep 2026", "2026-09-12", "2026-09"):
            self.assertIn(self.outcome(self.posted(value)), ("published", "There are no saved changes to publish."), value)

    def test_a_posted_date_the_website_cannot_read_stops_publication(self):
        for value in ("soon", "last week", "2026", "2026-13-01", "40 September 2026", "Septober 2026"):
            self.assertIn("Posted is not a date the website can use", self.messages(self.posted(value)), value)

    def test_every_built_in_vacancy_has_a_date_the_website_can_read(self):
        from apps.api.services.validation import is_date

        for section in seed("vacancies")["sections"]:
            if section["type"] == "vacancy":
                self.assertTrue(is_date(section["posted"]), section["posted"])


class BackupCommandTests(CmsTestCase):
    """manage.py cms_backup writes a restorable copy and only ever removes its own older backups."""

    def test_a_backup_holds_every_row_and_keeps_only_the_newest(self):
        import gzip
        import json
        import tempfile
        from pathlib import Path
        from unittest import mock

        from django.core.management import call_command
        from django.utils import timezone as django_timezone

        from apps.api.models import Document, DocumentVersion

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "not-a-backup").mkdir()
            (root / "not-a-backup" / "keep.txt").write_text("someone else's file")
            moments = [django_timezone.now() + timedelta(seconds=step) for step in range(3)]
            for moment in moments:
                with mock.patch("apps.api.management.commands.cms_backup.timezone.now", return_value=moment):
                    call_command("cms_backup", to=str(root), keep=2, no_files=True, stdout=StringIO())
            made = sorted(path.name for path in root.iterdir() if (path / "manifest.json").is_file())
            self.assertEqual(len(made), 2)
            self.assertTrue((root / "not-a-backup" / "keep.txt").is_file())

            newest = root / made[-1]
            manifest = json.loads((newest / "manifest.json").read_text())
            with gzip.open(newest / "data.json.gz", "rt", encoding="utf-8") as handle:
                rows = json.load(handle)
            by_model = {}
            for row in rows:
                by_model[row["model"]] = by_model.get(row["model"], 0) + 1
            self.assertEqual(by_model.get("api.document", 0), Document.objects.count())
            self.assertEqual(by_model.get("api.documentversion", 0), DocumentVersion.objects.count())
            self.assertEqual(manifest["rows"]["api.document"], Document.objects.count())
            self.assertNotIn("authtoken.token", by_model)

    def test_a_backup_is_refused_inside_the_files_it_copies(self):
        from django.conf import settings as django_settings
        from django.core.management import CommandError, call_command

        with self.assertRaises(CommandError):
            call_command("cms_backup", to=str(django_settings.MEDIA_ROOT) + "/backups", stdout=StringIO())
