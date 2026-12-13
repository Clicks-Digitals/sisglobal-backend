import shutil
import tempfile
from io import BytesIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from PIL import Image
from rest_framework.test import APIClient

from apps.api.models import Document, MediaAsset
from apps.api.services import content as content_service

SITE = {
    "sectionTypes": {
        "hero": {
            "label": "Page header",
            "fields": [
                {"name": "title", "kind": "text", "label": "Page title", "required": True},
                {"name": "image", "kind": "image", "label": "Background picture"},
            ],
        },
        "cards": {
            "label": "Cards",
            "fields": [
                {"name": "title", "kind": "text", "label": "Heading"},
                {"name": "link", "kind": "link", "label": "Button"},
                {
                    "name": "items",
                    "kind": "list",
                    "label": "Cards",
                    "min": 1,
                    "item": [{"name": "title", "kind": "text", "label": "Title", "required": True}],
                },
            ],
        },
    },
    "docTypes": {"page": {"label": "Page", "allow": ["hero", "cards"], "require": ["hero"], "first": "hero"}},
    "documents": [
        {
            "key": "about",
            "type": "page",
            "title": "About Us",
            "content": {"sections": [{"uid": "hero", "type": "hero", "title": "About SIS Global"}]},
        }
    ],
    "pages": [{"path": "/about", "title": "About Us", "doc": "about"}],
    "nav": [],
    "tabs": {},
}


def content(title="About SIS Global", extra=()):
    return {"sections": [{"uid": "hero", "type": "hero", "title": title}, *extra]}


def png() -> BytesIO:
    data = BytesIO()
    Image.new("RGB", (4, 3), "navy").save(data, "PNG")
    data.seek(0)
    data.name = "photo.png"
    return data


class CmsTestCase(TestCase):
    # The site definition the tests run against. Test classes may swap in a fuller one.
    site = SITE
    # Whether the server has a mail transport. Tests that send mail turn it on; it is kept in memory.
    email_ready = False

    def setUp(self):
        for target in (
            "apps.api.services.site.load_site",
            "apps.api.services.validation.load_site",
            "apps.api.views.cms.load_site",
            "apps.api.management.commands.cms_sync.load_site",
        ):
            patcher = mock.patch(target, return_value=self.site)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.media_root = tempfile.mkdtemp()
        self.private_root = tempfile.mkdtemp()
        # Nothing is emailed unless a test sets a mail transport up, whatever this machine's own settings are.
        settings = override_settings(
            MEDIA_ROOT=self.media_root,
            PRIVATE_ROOT=self.private_root,
            EMAIL_HOST_CONFIGURED=self.email_ready,
            EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        )
        settings.enable()
        self.addCleanup(settings.disable)
        self.addCleanup(shutil.rmtree, self.media_root, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.private_root, ignore_errors=True)

        cache.clear()
        content_service._bundle_cache.update(version=None, documents=None, site=None)
        call_command("cms_sync", verbosity=0)

        users = get_user_model().objects
        self.publisher = users.create_user("publisher", password="correct horse", is_staff=True)
        self.publisher.groups.add(Group.objects.get(name="Publisher"))
        self.editor = users.create_user("editor", password="correct horse", is_staff=True)
        self.editor.groups.add(Group.objects.get(name="Content Editor"))
        self.visitor = users.create_user("visitor", password="correct horse")

    def client_for(self, username: str | None) -> APIClient:
        client = APIClient()
        if username:
            response = client.post("/api/auth/login/", {"username": username, "password": "correct horse"}, format="json")
            self.assertEqual(response.status_code, 200, response.data)
            client.credentials(HTTP_AUTHORIZATION=f"Token {response.data['token']}")
        return client

    def save(self, client, body, revision):
        return client.put("/api/cms/documents/about/draft/", {"content": body, "baseRevision": revision}, format="json")


class SignInTests(CmsTestCase):
    def test_staff_can_sign_in_and_see_what_they_may_do(self):
        response = APIClient().post("/api/auth/login/", {"username": "editor", "password": "correct horse"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["user"]["canEdit"])
        self.assertFalse(response.data["user"]["canPublish"])

    def test_wrong_password_and_non_staff_get_the_same_refusal(self):
        wrong = APIClient().post("/api/auth/login/", {"username": "editor", "password": "nope"}, format="json")
        visitor = APIClient().post("/api/auth/login/", {"username": "visitor", "password": "correct horse"}, format="json")
        self.assertEqual(wrong.status_code, 400)
        self.assertEqual(visitor.status_code, 400)
        self.assertEqual(wrong.data, visitor.data)

    def test_signing_out_ends_the_session(self):
        client = self.client_for("editor")
        self.assertEqual(client.post("/api/auth/logout/").status_code, 204)
        self.assertEqual(client.get("/api/cms/site/").status_code, 401)


class AccessTests(CmsTestCase):
    def test_cms_routes_refuse_anonymous_requests(self):
        client = APIClient()
        self.assertEqual(client.get("/api/cms/site/").status_code, 401)
        self.assertEqual(client.get("/api/cms/documents/about/").status_code, 401)
        self.assertEqual(self.save(client, content("Hacked"), 0).status_code, 401)
        self.assertEqual(client.post("/api/cms/documents/about/publish/", {"baseRevision": 0}, format="json").status_code, 401)
        self.assertEqual(client.post("/api/cms/preview-token/").status_code, 401)
        self.assertEqual(client.get("/api/cms/media/").status_code, 401)
        self.assertEqual(client.post("/api/cms/media/", {"file": png()}, format="multipart").status_code, 401)
        self.assertEqual(Document.objects.get(key="about").draft, None)

    def test_a_token_for_a_non_staff_account_is_refused(self):
        from rest_framework.authtoken.models import Token

        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=self.visitor).key}")
        self.assertEqual(client.get("/api/cms/site/").status_code, 403)
        self.assertEqual(self.save(client, content("Hacked"), 0).status_code, 403)

    def test_editors_can_save_but_not_publish(self):
        client = self.client_for("editor")
        self.assertEqual(self.save(client, content("Edited"), 0).status_code, 200)
        response = client.post("/api/cms/documents/about/publish/", {"baseRevision": 1}, format="json")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Document.objects.get(key="about").published, content())


class DraftAndPublishTests(CmsTestCase):
    def test_a_draft_stays_private_until_it_is_published(self):
        client = self.client_for("publisher")
        saved = self.save(client, content("Draft title"), 0)
        self.assertEqual(saved.status_code, 200)
        self.assertTrue(saved.data["hasDraft"])

        # The editor gets the draft back; the public still gets the live version.
        self.assertEqual(client.get("/api/cms/documents/about/").data["content"], content("Draft title"))
        public = APIClient().get("/api/content/")
        self.assertEqual(public.data["documents"]["about"], content())
        self.assertNotIn("Draft title", public.content.decode())

        published = client.post("/api/cms/documents/about/publish/", {"baseRevision": saved.data["revision"]}, format="json")
        self.assertEqual(published.status_code, 200)
        self.assertFalse(published.data["hasDraft"])
        self.assertEqual(APIClient().get("/api/content/").data["documents"]["about"], content("Draft title"))

    def test_publishing_changes_the_version_so_caches_refresh(self):
        client = self.client_for("publisher")
        before = APIClient().get("/api/content/")
        etag = before.headers["ETag"]
        self.assertEqual(APIClient().get("/api/content/", HTTP_IF_NONE_MATCH=etag).status_code, 304)
        # A compressed copy carries the same tag marked as weak.
        self.assertEqual(APIClient().get("/api/content/", HTTP_IF_NONE_MATCH=f"W/{etag}").status_code, 304)

        saved = self.save(client, content("New title"), 0)
        self.assertEqual(APIClient().get("/api/content/", HTTP_IF_NONE_MATCH=etag).status_code, 304)
        client.post("/api/cms/documents/about/publish/", {"baseRevision": saved.data["revision"]}, format="json")

        after = APIClient().get("/api/content/", HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(after.status_code, 200)
        self.assertNotEqual(after.headers["ETag"], etag)

    def test_a_save_based_on_an_older_version_is_refused(self):
        first = self.client_for("publisher")
        second = self.client_for("editor")
        self.assertEqual(self.save(first, content("From the first editor"), 0).status_code, 200)

        clash = self.save(second, content("From the second editor"), 0)
        self.assertEqual(clash.status_code, 409)
        self.assertEqual(clash.data["document"]["revision"], 1)
        self.assertEqual(Document.objects.get(key="about").draft, content("From the first editor"))

    def test_drafts_may_be_incomplete_but_published_pages_may_not(self):
        client = self.client_for("publisher")
        unfinished = content("", extra=[{"uid": "c1", "type": "cards", "items": [], "link": {"label": "More", "to": ""}}])
        saved = self.save(client, unfinished, 0)
        self.assertEqual(saved.status_code, 200)

        response = client.post("/api/cms/documents/about/publish/", {"baseRevision": saved.data["revision"]}, format="json")
        self.assertEqual(response.status_code, 422)
        messages = " ".join(issue["message"] for issue in response.data["issues"])
        self.assertIn("Page title is required", messages)
        self.assertIn("at least 1", messages)
        self.assertIn("destination", messages)
        self.assertEqual(APIClient().get("/api/content/").data["documents"]["about"], content())

    def test_content_of_the_wrong_shape_is_never_saved(self):
        client = self.client_for("publisher")
        for bad in (
            {"sections": "nope"},
            {"sections": [{"uid": "hero", "type": "unknown"}]},
            {"sections": [{"uid": "hero", "type": "hero", "title": 5}]},
            {"sections": [{"uid": "hero", "type": "hero", "title": "x", "script": "<script>"}]},
            {"sections": [{"uid": "a", "type": "hero", "title": "x"}, {"uid": "a", "type": "cards"}]},
            {"sections": [{"uid": "hero", "type": "hero", "title": "x", "image": {"media": "1", "alt": ""}}]},
        ):
            response = self.save(client, bad, 0)
            self.assertEqual(response.status_code, 422, bad)
        self.assertIsNone(Document.objects.get(key="about").draft)

    def test_the_required_first_section_cannot_be_removed(self):
        client = self.client_for("publisher")
        response = self.save(client, {"sections": [{"uid": "c1", "type": "cards", "items": [{"title": "One"}]}]}, 0)
        self.assertEqual(response.status_code, 422)
        self.assertIn("Page header", " ".join(issue["message"] for issue in response.data["issues"]))
        self.assertIsNone(Document.objects.get(key="about").draft)


class PreviewTests(CmsTestCase):
    def test_preview_shows_drafts_only_with_a_valid_key(self):
        client = self.client_for("editor")
        self.save(client, content("Draft title"), 0)
        token = client.post("/api/cms/preview-token/").data["token"]

        preview = APIClient().get("/api/preview/content/", HTTP_AUTHORIZATION=f"Preview {token}")
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.data["documents"]["about"], content("Draft title"))
        self.assertIn("no-store", preview.headers["Cache-Control"])

        self.assertEqual(APIClient().get("/api/preview/content/").status_code, 401)
        self.assertEqual(APIClient().get("/api/preview/content/", HTTP_AUTHORIZATION="Preview forged").status_code, 401)

    def test_a_preview_key_stops_working_when_the_account_is_disabled(self):
        client = self.client_for("editor")
        token = client.post("/api/cms/preview-token/").data["token"]
        self.editor.is_active = False
        self.editor.save()
        self.assertEqual(APIClient().get("/api/preview/content/", HTTP_AUTHORIZATION=f"Preview {token}").status_code, 401)


class MediaTests(CmsTestCase):
    def test_upload_then_use_then_remove_the_reference(self):
        client = self.client_for("publisher")
        uploaded = client.post("/api/cms/media/", {"file": png()}, format="multipart")
        self.assertEqual(uploaded.status_code, 201, uploaded.data)
        self.assertEqual((uploaded.data["width"], uploaded.data["height"]), (4, 3))
        media_id = uploaded.data["id"]

        with_image = {"sections": [{"uid": "hero", "type": "hero", "title": "About", "image": {"media": media_id, "alt": "Office"}}]}
        saved = self.save(client, with_image, 0)
        # Used only in a draft so far: the public is not told the file exists.
        self.assertEqual(APIClient().get("/api/content/").data["media"], {})
        published = client.post("/api/cms/documents/about/publish/", {"baseRevision": saved.data["revision"]}, format="json")
        self.assertEqual(published.status_code, 200, published.data)
        public = APIClient().get("/api/content/").data
        self.assertIn(str(media_id), public["media"])

        # Taking the picture off the page leaves the file in the library.
        saved = self.save(client, {"sections": [{"uid": "hero", "type": "hero", "title": "About", "image": None}]}, published.data["revision"])
        client.post("/api/cms/documents/about/publish/", {"baseRevision": saved.data["revision"]}, format="json")
        self.assertEqual(APIClient().get("/api/content/").data["media"], {})
        self.assertTrue(MediaAsset.objects.filter(id=media_id).exists())
        self.assertEqual(len(client.get("/api/cms/media/").data["media"]), 1)

    def test_only_real_images_are_accepted(self):
        client = self.client_for("publisher")
        fake = BytesIO(b"<svg onload=alert(1)>")
        fake.name = "photo.png"
        self.assertEqual(client.post("/api/cms/media/", {"file": fake}, format="multipart").status_code, 400)
        self.assertEqual(MediaAsset.objects.count(), 0)

    def test_publishing_refuses_a_picture_that_is_not_in_the_library(self):
        client = self.client_for("publisher")
        missing = {"sections": [{"uid": "hero", "type": "hero", "title": "About", "image": {"media": 999, "alt": ""}}]}
        saved = self.save(client, missing, 0)
        response = client.post("/api/cms/documents/about/publish/", {"baseRevision": saved.data["revision"]}, format="json")
        self.assertEqual(response.status_code, 422)


class SyncTests(CmsTestCase):
    def test_running_sync_again_changes_nothing(self):
        call_command("cms_sync", verbosity=0)
        self.assertEqual(Document.objects.count(), 1)
        self.assertEqual(Document.objects.get(key="about").revision, 0)

    def test_sync_updates_untouched_pages_and_keeps_edited_ones(self):
        changed = {**SITE, "documents": [{**SITE["documents"][0], "content": content("New built-in title")}]}

        with mock.patch("apps.api.management.commands.cms_sync.load_site", return_value=changed):
            call_command("cms_sync", verbosity=0)
        self.assertEqual(Document.objects.get(key="about").published, content("New built-in title"))

        client = self.client_for("publisher")
        document = Document.objects.get(key="about")
        self.save(client, content("Edited in the CMS"), document.revision)
        again = {**SITE, "documents": [{**SITE["documents"][0], "content": content("Another built-in title")}]}
        with mock.patch("apps.api.management.commands.cms_sync.load_site", return_value=again):
            call_command("cms_sync", verbosity=0)
        document.refresh_from_db()
        self.assertEqual(document.draft, content("Edited in the CMS"))
        self.assertEqual(document.published, content("New built-in title"))
