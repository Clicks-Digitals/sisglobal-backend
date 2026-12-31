"""The management side of the CMS: roles, pages, site settings, media, forms, users and history."""

import csv
from datetime import timedelta
from io import BytesIO, StringIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core import mail
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from apps.api.models import Activity, Document, DocumentVersion, MediaAsset, SiteConfig, Submission
from apps.api.services import roles

from .test_cms import SITE as BASE_SITE
from .test_cms import CmsTestCase, content, png

SITE = {
    **BASE_SITE,
    "sectionTypes": {
        **BASE_SITE["sectionTypes"],
        "vacancy-list": {"label": "Vacancies heading", "fields": [{"name": "title", "kind": "text", "label": "Heading"}]},
        "vacancy": {
            "label": "Vacancy",
            "detailPath": "/vacancies/{slug}",
            "fields": [
                {"name": "title", "kind": "text", "label": "Title", "required": True},
                {"name": "slug", "kind": "text", "label": "Address", "required": True},
            ],
        },
    },
    "docTypes": {
        **BASE_SITE["docTypes"],
        "vacancies": {"label": "Vacancies", "allow": ["vacancy-list", "vacancy"], "require": ["vacancy-list"]},
    },
    "documents": [
        *BASE_SITE["documents"],
        {
            "key": "vacancies",
            "type": "vacancies",
            "title": "Career",
            "content": {
                "sections": [
                    {"uid": "list", "type": "vacancy-list", "title": "Open positions"},
                    {"uid": "v1", "type": "vacancy", "title": "Field Engineer", "slug": "field-engineer"},
                ]
            },
        },
    ],
    "pages": [
        {"path": "/", "title": "Home", "doc": "about"},
        {"path": "/about", "title": "About Us", "doc": "about"},
        {"path": "/about#team", "title": "About: Team", "doc": "about"},
        {"path": "/vacancies", "title": "Career", "doc": "vacancies", "view": "summary"},
        {"path": "/vacancies/:slug", "title": "Vacancy", "doc": "vacancies", "locked": True},
    ],
    "defaults": {
        "navigation": {
            "header": [{"id": "about", "label": "About Us", "note": "", "visible": True, "to": "/about"}],
            "cta": {"label": "Contact Us", "visible": True},
            "footer": [],
        },
        "settings": {"general": {"siteName": "SIS Global", "description": "Built-in description", "legal": "© SIS Global"}},
    },
}


def pdf(name="brochure.pdf") -> BytesIO:
    data = BytesIO(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n")
    data.name = name
    return data


class ManageTestCase(CmsTestCase):
    site = SITE

    def setUp(self):
        super().setUp()
        users = get_user_model().objects
        self.viewer = users.create_user("viewer", password="correct horse", is_staff=True)
        self.viewer.groups.add(Group.objects.get(name="Viewer"))
        self.admin = users.create_user("admin", password="correct horse", is_staff=True)
        self.admin.groups.add(Group.objects.get(name="Administrator"))
        self.owner = users.create_superuser("owner", password="correct horse")

    def publish(self, client, body, key="about"):
        revision = Document.objects.get(key=key).revision
        saved = client.put(f"/api/cms/documents/{key}/draft/", {"content": body, "baseRevision": revision}, format="json")
        self.assertEqual(saved.status_code, 200, saved.data)
        done = client.post(f"/api/cms/documents/{key}/publish/", {"baseRevision": saved.data["revision"]}, format="json")
        self.assertEqual(done.status_code, 200, done.data)
        return done


class RoleTests(ManageTestCase):
    def test_each_role_is_told_what_it_may_do(self):
        expected = {
            "viewer": ("viewer", []),
            "editor": ("editor", ["edit", "upload", "editMedia"]),
            "publisher": (
                "publisher",
                ["edit", "upload", "editMedia", "publish", "deleteMedia", "pages", "navigation", "seo", "forms", "activity"],
            ),
            "admin": (
                "admin",
                ["edit", "upload", "editMedia", "publish", "deleteMedia", "pages", "navigation", "seo", "forms", "activity", "users", "settings"],
            ),
        }
        for username, (role, allowed) in expected.items():
            user = self.client_for(username).get("/api/auth/me/").data["user"]
            self.assertEqual(user["role"], role)
            self.assertEqual(sorted(name for name, may in user["can"].items() if may), sorted(allowed), username)
        owner = self.client_for("owner").get("/api/auth/me/").data["user"]
        self.assertEqual(owner["role"], "super")
        self.assertTrue(all(owner["can"].values()))

    def test_the_server_refuses_what_a_role_may_not_do(self):
        # (method, address, body, the lowest role that may)
        guarded = [
            ("put", "/api/cms/documents/about/draft/", {"content": content("x"), "baseRevision": 0}, "editor"),
            ("post", "/api/cms/pages/visibility/", {"path": "/about", "hidden": True}, "publisher"),
            ("get", "/api/cms/navigation/", None, "publisher"),
            ("put", "/api/cms/navigation/", {"value": {}}, "publisher"),
            ("get", "/api/cms/seo/", None, "publisher"),
            ("put", "/api/cms/seo/", {"value": {}}, "publisher"),
            ("get", "/api/cms/submissions/", None, "publisher"),
            ("get", "/api/cms/submissions/export/", None, "publisher"),
            ("get", "/api/cms/activity/", None, "publisher"),
            ("get", "/api/cms/documents/about/versions/", None, "publisher"),
            ("get", "/api/cms/settings/", None, "admin"),
            ("put", "/api/cms/settings/", {"value": {}}, "admin"),
            ("get", "/api/cms/users/", None, "admin"),
            ("post", "/api/cms/users/", {"name": "New", "email": "new@example.com", "role": "viewer"}, "admin"),
        ]
        order = ["viewer", "editor", "publisher", "admin"]
        clients = {username: self.client_for(username) for username in order}
        for method, address, body, lowest in guarded:
            for username in order:
                response = getattr(clients[username], method)(address, body, format="json")
                if order.index(username) < order.index(lowest):
                    self.assertEqual(response.status_code, 403, f"{username} {method} {address}")
                else:
                    self.assertNotIn(response.status_code, (401, 403), f"{username} {method} {address}")
            self.assertEqual(getattr(APIClient(), method)(address, body, format="json").status_code, 401, address)

    def test_viewers_can_look_but_not_touch(self):
        client = self.client_for("viewer")
        self.assertEqual(client.get("/api/cms/site/").status_code, 200)
        self.assertEqual(client.get("/api/cms/documents/about/").status_code, 200)
        self.assertEqual(client.get("/api/cms/pages/").status_code, 200)
        self.assertEqual(client.get("/api/cms/media/").status_code, 200)
        self.assertEqual(client.post("/api/cms/media/", {"file": png()}, format="multipart").status_code, 403)
        self.assertEqual(client.get("/api/cms/site/").data["unreadSubmissions"], None)

    def test_the_original_groups_become_roles(self):
        old = Group.objects.create(name="CMS publishers")
        self.viewer.groups.add(old)
        roles.sync_roles()
        self.assertFalse(Group.objects.filter(name="CMS publishers").exists())
        self.assertEqual(roles.role_of(self.viewer), "publisher")


class PagesTests(ManageTestCase):
    def rows(self, client):
        return {row["path"]: row for row in client.get("/api/cms/pages/").data["pages"]}

    def test_lists_fixed_pages_parts_and_entries(self):
        rows = self.rows(self.client_for("viewer"))
        self.assertEqual(rows["/about"]["kind"], "page")
        self.assertEqual(rows["/about#team"]["kind"], "part")
        self.assertFalse(rows["/about#team"]["canHide"])
        self.assertFalse(rows["/"]["canHide"])
        entry = rows["/vacancies/field-engineer"]
        self.assertEqual((entry["kind"], entry["status"], entry["parent"]), ("entry", "live", "/vacancies"))
        self.assertNotIn("/vacancies/:slug", rows)

    def test_a_draft_entry_is_new_until_published_and_removed_until_published(self):
        client = self.client_for("publisher")
        sections = SITE["documents"][1]["content"]["sections"]
        added = {"sections": [*sections, {"uid": "v2", "type": "vacancy", "title": "Planner", "slug": "planner"}]}
        saved = client.put("/api/cms/documents/vacancies/draft/", {"content": added, "baseRevision": 0}, format="json")
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual(self.rows(client)["/vacancies/planner"]["status"], "new")
        self.assertEqual(self.rows(client)["/vacancies"]["status"], "draft")

        removed = {"sections": sections[:1]}
        client.put("/api/cms/documents/vacancies/draft/", {"content": removed, "baseRevision": saved.data["revision"]}, format="json")
        rows = self.rows(client)
        self.assertEqual(rows["/vacancies/field-engineer"]["status"], "removed")
        self.assertNotIn("/vacancies/planner", rows)

    def test_hiding_a_page_reaches_the_public_site_and_the_home_page_cannot_be_hidden(self):
        client = self.client_for("publisher")
        before = APIClient().get("/api/content/")
        self.assertEqual(before.data["site"], {})

        hidden = client.post("/api/cms/pages/visibility/", {"path": "/vacancies/field-engineer", "hidden": True}, format="json")
        self.assertEqual(hidden.status_code, 200, hidden.data)
        after = APIClient().get("/api/content/", HTTP_IF_NONE_MATCH=before.headers["ETag"])
        self.assertEqual(after.status_code, 200)
        self.assertEqual(after.data["site"]["hidden"], ["/vacancies/field-engineer"])

        self.assertEqual(client.post("/api/cms/pages/visibility/", {"path": "/", "hidden": True}, format="json").status_code, 400)
        self.assertEqual(client.post("/api/cms/pages/visibility/", {"path": "/about#team", "hidden": True}, format="json").status_code, 400)
        self.assertEqual(client.post("/api/cms/pages/visibility/", {"path": "/nowhere", "hidden": True}, format="json").status_code, 400)

        client.post("/api/cms/pages/visibility/", {"path": "/vacancies/field-engineer", "hidden": False}, format="json")
        self.assertNotIn("hidden", APIClient().get("/api/content/").data["site"])
        self.assertEqual(
            list(Activity.objects.filter(target_type="page").values_list("action", flat=True)), ["page.shown", "page.hidden"]
        )

    def test_a_preview_shows_hidden_pages(self):
        client = self.client_for("publisher")
        client.post("/api/cms/pages/visibility/", {"path": "/about", "hidden": True}, format="json")
        token = client.post("/api/cms/preview-token/").data["token"]
        preview = APIClient().get("/api/preview/content/", HTTP_AUTHORIZATION=f"Preview {token}")
        self.assertNotIn("hidden", preview.data["site"])


class NavigationTests(ManageTestCase):
    def test_starts_from_the_websites_own_menu_and_is_public_only_once_saved(self):
        client = self.client_for("publisher")
        start = client.get("/api/cms/navigation/").data
        self.assertTrue(start["isDefault"])
        self.assertEqual(start["value"]["header"][0]["label"], "About Us")
        self.assertNotIn("navigation", APIClient().get("/api/content/").data["site"])

        value = {
            "header": [
                {"id": "about", "label": "Company", "visible": True, "to": "/about"},
                {
                    "id": "more",
                    "label": "More",
                    "visible": True,
                    "children": [
                        {"id": "jobs", "label": "Jobs", "note": "Open roles", "visible": False, "to": "/vacancies"},
                        {"id": "ext", "label": "LinkedIn", "to": "https://www.linkedin.com/company/sis-global-hq"},
                    ],
                },
            ],
            "cta": {"label": "Talk to us", "visible": True},
            "footer": [
                {"id": "f1", "title": "Explore", "links": [{"id": "f1a", "label": "About", "to": "/about"}]},
                {"id": "f2", "title": "Contact", "contact": True, "links": []},
            ],
        }
        saved = client.put("/api/cms/navigation/", {"value": value}, format="json")
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertFalse(saved.data["isDefault"])
        self.assertEqual(saved.data["savedBy"], "publisher")

        public = APIClient().get("/api/content/").data["site"]["navigation"]
        self.assertEqual(public["header"][0]["label"], "Company")
        self.assertEqual([child["visible"] for child in public["header"][1]["children"]], [False, True])
        self.assertEqual(public["cta"]["label"], "Talk to us")
        self.assertTrue(public["footer"][1]["contact"])
        self.assertTrue(Activity.objects.filter(action="navigation.saved").exists())

    def test_refuses_what_the_website_could_not_show(self):
        client = self.client_for("publisher")
        for bad in (
            {"header": [{"id": "a", "label": "", "to": "/about"}], "cta": {"label": "Contact"}},
            {"header": [{"id": "a", "label": "Bad", "to": "javascript:alert(1)"}], "cta": {"label": "Contact"}},
            {"header": [{"id": "a", "label": "One", "to": "/a"}, {"id": "a", "label": "Two", "to": "/b"}], "cta": {"label": "Contact"}},
            {
                "header": [
                    {"id": "a", "label": "Deep", "children": [{"id": "b", "label": "Deeper", "children": [{"id": "c", "label": "x", "to": "/"}]}]}
                ],
                "cta": {"label": "Contact"},
            },
            {"header": "nope", "cta": {"label": "Contact"}},
        ):
            response = client.put("/api/cms/navigation/", {"value": bad}, format="json")
            self.assertEqual(response.status_code, 422, bad)
            self.assertTrue(response.data["problems"])
        self.assertFalse(SiteConfig.objects.filter(key="navigation").exists())

    def test_the_editors_menu_follows_the_saved_navigation(self):
        client = self.client_for("publisher")
        value = {
            "header": [
                {"id": "jobs", "label": "Work with us", "to": "/vacancies"},
                {"id": "ext", "label": "Elsewhere", "to": "https://example.com"},
            ],
            "cta": {"label": "Contact Us"},
            "footer": [],
        }
        self.assertEqual(client.put("/api/cms/navigation/", {"value": value}, format="json").status_code, 200)
        labels = [item["label"] for item in client.get("/api/cms/site/").data["nav"]]
        self.assertIn("Work with us", labels)
        self.assertNotIn("Elsewhere", labels)


class SettingsTests(ManageTestCase):
    def value(self, **changes):
        value = self.client_for("admin").get("/api/cms/settings/").data["value"]
        for part, fields in changes.items():
            value[part] = {**value[part], **fields}
        return value

    def test_defaults_come_from_the_website_and_saving_publishes_only_what_visitors_need(self):
        client = self.client_for("admin")
        start = client.get("/api/cms/settings/").data
        self.assertTrue(start["isDefault"])
        self.assertEqual(start["value"]["general"]["description"], "Built-in description")
        self.assertEqual(start["value"]["general"]["timezone"], "Asia/Riyadh")
        self.assertFalse(start["emailReady"])

        value = self.value(
            general={"siteName": "SIS Global Group"},
            contact={"email": "hello@sisglobal.com", "social": [{"id": "li", "label": "LinkedIn", "url": "https://linkedin.com/x"}]},
            integrations={"analyticsId": "g-abc1234567", "tagManagerId": "GTM-ABC1234", "notifyEmails": ["sales@sisglobal.com"]},
            security={"sessionDays": 14},
        )
        saved = client.put("/api/cms/settings/", {"value": value}, format="json")
        self.assertEqual(saved.status_code, 200, saved.data)

        public = APIClient().get("/api/content/").data["site"]["settings"]
        self.assertEqual(public["general"]["siteName"], "SIS Global Group")
        self.assertEqual(public["integrations"], {"analyticsId": "G-ABC1234567", "tagManagerId": "GTM-ABC1234"})
        self.assertNotIn("security", public)
        self.assertNotIn("sales@sisglobal.com", APIClient().get("/api/content/").content.decode())
        self.assertEqual(client.get("/api/cms/site/").data["timezone"], "Asia/Riyadh")

    def test_refuses_values_that_do_not_fit(self):
        client = self.client_for("admin")
        for changes in (
            {"general": {"siteName": ""}},
            {"general": {"timezone": "Mars/Olympus"}},
            {"general": {"logo": {"media": 999, "alt": ""}}},
            {"contact": {"email": "not-an-address"}},
            {"contact": {"social": [{"id": "x", "label": "X", "url": "javascript:alert(1)"}]}},
            {"integrations": {"analyticsId": "<script>"}},
            {"integrations": {"tagManagerId": "GTM"}},
            {"integrations": {"notifyEmails": ["nope"]}},
            {"security": {"sessionDays": 9999}},
        ):
            response = client.put("/api/cms/settings/", {"value": self.value(**changes)}, format="json")
            self.assertEqual(response.status_code, 422, changes)
        self.assertFalse(SiteConfig.objects.filter(key="settings").exists())

    def test_a_sign_in_ends_after_the_chosen_number_of_days(self):
        admin = self.client_for("admin")
        editor = self.client_for("editor")
        admin.put("/api/cms/settings/", {"value": self.value(security={"sessionDays": 7})}, format="json")
        self.assertEqual(editor.get("/api/cms/site/").status_code, 200)

        Token.objects.filter(user=self.editor).update(created=timezone.now() - timedelta(days=8))
        self.assertEqual(editor.get("/api/cms/site/").status_code, 401)
        self.assertFalse(Token.objects.filter(user=self.editor).exists())

    def test_a_logo_from_the_library_is_sent_with_its_address_and_protected_from_deletion(self):
        client = self.client_for("admin")
        media_id = client.post("/api/cms/media/", {"file": png()}, format="multipart").data["id"]
        saved = client.put("/api/cms/settings/", {"value": self.value(general={"logo": {"media": media_id, "alt": "SIS"}})}, format="json")
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertIn(str(media_id), APIClient().get("/api/content/").data["media"])
        refused = client.delete(f"/api/cms/media/{media_id}/")
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(refused.data["usage"][0]["label"], "Settings")


class SeoTests(ManageTestCase):
    def test_page_settings_redirects_sitemap_and_robots(self):
        client = self.client_for("publisher")
        start = client.get("/api/cms/seo/").data
        self.assertEqual(
            [page["path"] for page in start["pages"]], ["/", "/about", "/vacancies", "/vacancies/field-engineer"]
        )
        self.assertEqual(APIClient().get("/sitemap.xml").status_code, 404)

        value = {
            "global": {
                "siteUrl": "https://sisglobal.com/",
                "titleSuffix": " | SIS Global",
                "description": "Default description",
                "indexing": True,
                "robotsExtra": "Disallow: /private",
            },
            "pages": {
                "/about": {"title": "About SIS", "description": "Who we are", "noindex": False},
                "/vacancies": {"noindex": True},
                "/gone": {"title": "Not a page"},
            },
            "redirects": [{"id": "r1", "from": "/careers/", "to": "/vacancies"}],
        }
        saved = client.put("/api/cms/seo/", {"value": value}, format="json")
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual(saved.data["value"]["global"]["siteUrl"], "https://sisglobal.com")
        self.assertNotIn("/gone", saved.data["value"]["pages"])

        public = APIClient().get("/api/content/").data["site"]["seo"]
        self.assertEqual(public["pages"]["/about"]["title"], "About SIS")
        self.assertEqual(public["global"]["titleSuffix"], " | SIS Global")
        self.assertEqual(public["redirects"], [{"from": "/careers", "to": "/vacancies"}])
        self.assertNotIn("robotsExtra", public["global"])

        sitemap = APIClient().get("/sitemap.xml")
        self.assertEqual(sitemap.status_code, 200)
        body = sitemap.content.decode()
        self.assertIn("<loc>https://sisglobal.com</loc>", body)
        self.assertIn("<loc>https://sisglobal.com/about</loc>", body)
        self.assertIn("<loc>https://sisglobal.com/vacancies/field-engineer</loc>", body)
        self.assertNotIn("<loc>https://sisglobal.com/vacancies</loc>", body)
        self.assertNotIn("#", body)

        robots = APIClient().get("/api/robots.txt").content.decode()
        self.assertIn("Allow: /", robots)
        self.assertIn("Disallow: /private", robots)
        self.assertIn("Sitemap: https://sisglobal.com/sitemap.xml", robots)

    def test_hidden_pages_and_switched_off_indexing_leave_the_sitemap(self):
        client = self.client_for("publisher")
        value = {"global": {"siteUrl": "https://sisglobal.com", "indexing": True}, "pages": {}, "redirects": []}
        client.put("/api/cms/seo/", {"value": value}, format="json")
        client.post("/api/cms/pages/visibility/", {"path": "/about", "hidden": True}, format="json")
        self.assertNotIn("/about<", APIClient().get("/sitemap.xml").content.decode())

        value["global"]["indexing"] = False
        client.put("/api/cms/seo/", {"value": value}, format="json")
        self.assertNotIn("<loc>", APIClient().get("/sitemap.xml").content.decode())
        self.assertIn("Disallow: /", APIClient().get("/robots.txt").content.decode())

    def test_head_for_each_address(self):
        def head(path):
            response = APIClient().get("/api/seo/head/", {"path": path})
            self.assertEqual(response.status_code, 200)
            return response.data

        client = self.client_for("publisher")
        # Before anything is saved: pages are still named after themselves.
        self.assertEqual(head("/about")["title"], "About Us")
        self.assertEqual(head("/")["title"], "SIS Global")

        value = {
            "global": {"siteUrl": "https://sisglobal.com", "titleSuffix": " | SIS Global", "description": "Default", "indexing": True},
            "pages": {"/about": {"title": "About SIS", "description": "Who we are"}, "/vacancies": {"noindex": True}},
            "redirects": [{"id": "r1", "from": "/careers", "to": "/vacancies"}],
        }
        self.assertEqual(client.put("/api/cms/seo/", {"value": value}, format="json").status_code, 200)

        about = head("/about/")
        self.assertEqual(about["status"], 200)
        self.assertEqual(about["title"], "About SIS | SIS Global")
        self.assertEqual(about["description"], "Who we are")
        self.assertEqual(about["canonical"], "https://sisglobal.com/about")
        self.assertEqual(about["ogTitle"], "About SIS")
        self.assertEqual(about["robots"], "")

        entry = head("/vacancies/field-engineer")
        self.assertEqual(entry["status"], 200)
        self.assertTrue(entry["title"].endswith(" | SIS Global"))
        self.assertEqual(entry["description"], "Default")

        self.assertEqual(head("/vacancies")["robots"], "noindex, nofollow")
        self.assertEqual(head("/")["canonical"], "https://sisglobal.com")
        self.assertEqual(head("/careers"), {"status": 301, "location": "https://sisglobal.com/vacancies"})

        missing = head("/no-such-page")
        self.assertEqual(missing["status"], 404)
        self.assertEqual(missing["robots"], "noindex, nofollow")

        client.post("/api/cms/pages/visibility/", {"path": "/about", "hidden": True}, format="json")
        self.assertEqual(head("/about"), {"status": 302, "location": "https://sisglobal.com/"})

    def test_refuses_redirects_that_loop_and_rules_that_are_not_rules(self):
        client = self.client_for("publisher")
        for bad in (
            {"redirects": [{"id": "a", "from": "/a", "to": "/a"}]},
            {"redirects": [{"id": "a", "from": "/a", "to": "/b"}, {"id": "b", "from": "/b", "to": "/c"}]},
            {"redirects": [{"id": "a", "from": "/a", "to": "/b"}, {"id": "b", "from": "/a", "to": "/c"}]},
            {"redirects": [{"id": "a", "from": "a", "to": "/b"}]},
            {"redirects": [{"id": "a", "from": "/a", "to": "javascript:alert(1)"}]},
            {"global": {"siteUrl": "sisglobal.com"}},
            {"global": {"robotsExtra": "<script>alert(1)</script>"}},
            {"pages": {"/about": {"canonical": "about"}}},
            {"pages": {"/about": {"image": {"media": 999}}}},
        ):
            response = client.put("/api/cms/seo/", {"value": bad}, format="json")
            self.assertEqual(response.status_code, 422, bad)
        self.assertFalse(SiteConfig.objects.filter(key="seo").exists())


class MediaLibraryTests(ManageTestCase):
    def test_documents_and_pictures_with_details_replace_and_delete(self):
        client = self.client_for("publisher")
        picture = client.post("/api/cms/media/", {"file": png()}, format="multipart").data
        document = client.post("/api/cms/media/", {"file": pdf()}, format="multipart")
        self.assertEqual(document.status_code, 201, document.data)
        self.assertEqual((picture["kind"], document.data["kind"]), ("image", "document"))
        self.assertTrue(document.data["url"].endswith(".pdf"))

        renamed = client.patch(f"/api/cms/media/{picture['id']}/", {"name": "Office.png", "alt": "Our office"}, format="json")
        self.assertEqual((renamed.data["name"], renamed.data["alt"]), ("Office.png", "Our office"))
        self.assertEqual(client.patch(f"/api/cms/media/{picture['id']}/", {"name": " "}, format="json").status_code, 400)

        # A picture can only become another picture.
        self.assertEqual(client.post(f"/api/cms/media/{picture['id']}/replace/", {"file": pdf()}, format="multipart").status_code, 400)
        bigger = BytesIO()
        from PIL import Image

        Image.new("RGB", (10, 8), "white").save(bigger, "PNG")
        bigger.seek(0)
        bigger.name = "new.png"
        replaced = client.post(f"/api/cms/media/{picture['id']}/replace/", {"file": bigger}, format="multipart")
        self.assertEqual(replaced.status_code, 200, replaced.data)
        self.assertEqual((replaced.data["width"], replaced.data["height"], replaced.data["alt"]), (10, 8, "Our office"))
        self.assertNotEqual(replaced.data["url"], picture["url"])

        self.assertEqual(client.delete(f"/api/cms/media/{document.data['id']}/").status_code, 204)
        self.assertEqual(MediaAsset.objects.count(), 1)
        self.assertEqual(
            set(Activity.objects.filter(target_type="media").values_list("action", flat=True)),
            {"media.uploaded", "media.updated", "media.replaced", "media.deleted"},
        )

    def test_a_file_in_use_cannot_be_deleted_and_says_where_it_is_used(self):
        client = self.client_for("publisher")
        media_id = client.post("/api/cms/media/", {"file": png()}, format="multipart").data["id"]
        with_image = {"sections": [{"uid": "hero", "type": "hero", "title": "About", "image": {"media": media_id, "alt": ""}}]}
        saved = self.save(client, with_image, 0)
        self.assertEqual(saved.status_code, 200, saved.data)

        listed = client.get("/api/cms/media/").data["media"][0]
        self.assertEqual([(place["path"], place["state"]) for place in listed["usage"]], [("/", "draft")])
        self.assertEqual(client.delete(f"/api/cms/media/{media_id}/").status_code, 409)

        client.post("/api/cms/documents/about/publish/", {"baseRevision": saved.data["revision"]}, format="json")
        self.assertEqual(client.get("/api/cms/media/").data["media"][0]["usage"][0]["state"], "live")
        self.assertEqual(client.delete(f"/api/cms/media/{media_id}/").status_code, 409)

        self.publish(client, content())
        self.assertEqual(client.delete(f"/api/cms/media/{media_id}/").status_code, 204)

    def test_a_document_cannot_stand_in_for_a_picture(self):
        client = self.client_for("publisher")
        document_id = client.post("/api/cms/media/", {"file": pdf()}, format="multipart").data["id"]
        body = {"sections": [{"uid": "hero", "type": "hero", "title": "About", "image": {"media": document_id, "alt": ""}}]}
        saved = self.save(client, body, 0)
        response = client.post("/api/cms/documents/about/publish/", {"baseRevision": saved.data["revision"]}, format="json")
        self.assertEqual(response.status_code, 422)

    def test_editors_can_describe_files_but_not_delete_them(self):
        publisher = self.client_for("publisher")
        editor = self.client_for("editor")
        media_id = editor.post("/api/cms/media/", {"file": png()}, format="multipart").data["id"]
        self.assertEqual(editor.patch(f"/api/cms/media/{media_id}/", {"alt": "A photo"}, format="json").status_code, 200)
        self.assertEqual(editor.delete(f"/api/cms/media/{media_id}/").status_code, 403)
        self.assertEqual(self.client_for("viewer").patch(f"/api/cms/media/{media_id}/", {"alt": "x"}, format="json").status_code, 403)
        self.assertEqual(publisher.delete(f"/api/cms/media/{media_id}/").status_code, 204)


class FormsTests(ManageTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()

    def enquiry(self, **changes):
        body = {
            "name": "Layla Hassan",
            "email": "layla@example.com",
            "company": "Example Co",
            "interest": "Idarat HCM",
            "message": "Please call me.",
            "page": "/contact",
            **changes,
        }
        return APIClient().post("/api/forms/contact/", body, format="json")

    def apply(self, cv, **changes):
        body = {"name": "Omar Saleh", "email": "omar@example.com", "phone": "+966 5", "vacancy": "field-engineer", "cv": cv, **changes}
        return APIClient().post("/api/forms/application/", body, format="multipart")

    def test_an_enquiry_is_stored_and_listed(self):
        self.assertEqual(self.enquiry().status_code, 201)
        client = self.client_for("publisher")
        self.assertEqual(client.get("/api/cms/site/").data["unreadSubmissions"], 1)

        listing = client.get("/api/cms/submissions/").data
        self.assertEqual(listing["total"], 1)
        row = listing["submissions"][0]
        self.assertEqual((row["form"], row["name"], row["summary"], row["read"]), ("contact", "Layla Hassan", "Example Co", False))
        self.assertEqual(listing["forms"][0], {"id": "contact", "label": "Contact enquiry", "unread": 1})

        detail = client.get(f"/api/cms/submissions/{row['id']}/").data
        self.assertIn({"label": "Message", "value": "Please call me."}, detail["fields"])

        read = client.patch(f"/api/cms/submissions/{row['id']}/", {"read": True}, format="json")
        self.assertTrue(read.data["read"])
        self.assertEqual(client.get("/api/cms/site/").data["unreadSubmissions"], 0)
        self.assertEqual(len(client.get("/api/cms/submissions/?status=unread").data["submissions"]), 0)

        client.patch(f"/api/cms/submissions/{row['id']}/", {"archived": True}, format="json")
        self.assertEqual(len(client.get("/api/cms/submissions/").data["submissions"]), 0)
        self.assertEqual(len(client.get("/api/cms/submissions/?status=archived").data["submissions"]), 1)
        self.assertTrue(Activity.objects.filter(action="submission.archived").exists())

    def test_what_a_form_requires_is_checked_on_the_server(self):
        self.assertEqual(self.enquiry(name=" ").status_code, 400)
        self.assertEqual(self.enquiry(email="not-an-address").status_code, 400)
        self.assertEqual(self.enquiry(company="").status_code, 400)
        self.assertEqual(self.enquiry(message="x" * 6000).status_code, 400)
        self.assertEqual(self.enquiry(name=["a"]).status_code, 400)
        self.assertEqual(APIClient().post("/api/forms/newsletter/", {}, format="json").status_code, 404)
        self.assertEqual(Submission.objects.count(), 0)

    def test_an_application_keeps_its_cv_private(self):
        applied = self.apply(pdf("omar-cv.pdf"))
        self.assertEqual(applied.status_code, 201, applied.data)
        submission = Submission.objects.get()
        self.assertEqual(submission.fields[0], {"label": "Vacancy", "value": "Field Engineer"})
        self.assertTrue(submission.attachment.path.startswith(self.private_root))

        address = f"/api/cms/submissions/{submission.id}/attachment/"
        self.assertEqual(APIClient().get(address).status_code, 401)
        self.assertEqual(self.client_for("editor").get(address).status_code, 403)
        download = self.client_for("publisher").get(address)
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download["Content-Type"], "application/pdf")
        self.assertIn("omar-cv.pdf", download["Content-Disposition"])
        self.assertTrue(b"".join(download.streaming_content).startswith(b"%PDF-"))
        # Nothing about it reaches the public media folder or the public bundle.
        self.assertEqual(MediaAsset.objects.count(), 0)
        self.assertNotIn("omar", APIClient().get("/api/content/").content.decode())

    def test_an_application_needs_a_real_cv_and_an_open_vacancy(self):
        fake = BytesIO(b"<html><script>alert(1)</script></html>")
        fake.name = "cv.pdf"
        self.assertEqual(self.apply(fake).status_code, 400)
        self.assertEqual(self.apply(pdf(), vacancy="closed-role").status_code, 400)
        self.assertEqual(APIClient().post("/api/forms/application/", {"name": "x", "email": "x@example.com", "vacancy": "field-engineer"}, format="multipart").status_code, 400)
        self.assertEqual(Submission.objects.count(), 0)

    def test_the_export_is_safe_to_open_in_a_spreadsheet(self):
        self.enquiry(name="=HYPERLINK(\"http://evil\")", message="+1 danger")
        self.enquiry(name="Second", company="Other Co")
        client = self.client_for("publisher")
        response = client.get("/api/cms/submissions/export/?form=contact")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response["Content-Type"])
        rows = list(csv.reader(StringIO(response.content.decode("utf-8-sig"))))
        self.assertEqual(rows[0][:4], ["Received", "Form", "Status", "Name"])
        self.assertEqual(len(rows), 3)
        cells = [cell for row in rows[1:] for cell in row]
        self.assertIn("'=HYPERLINK(\"http://evil\")", cells)
        self.assertIn("'+1 danger", cells)
        self.assertFalse(any(cell.startswith(("=", "+", "@")) for cell in cells))

    def test_search_finds_text_inside_a_submission(self):
        self.enquiry()
        self.enquiry(name="Someone Else", company="Different", email="someone@different.org")
        client = self.client_for("publisher")
        self.assertEqual(len(client.get("/api/cms/submissions/?search=example co").data["submissions"]), 1)
        self.assertEqual(len(client.get("/api/cms/submissions/?search=layla").data["submissions"]), 1)
        self.assertEqual(len(client.get("/api/cms/submissions/?form=application").data["submissions"]), 0)


class UsersTests(ManageTestCase):
    def test_invite_then_join_with_a_one_time_link(self):
        admin = self.client_for("admin")
        invited = admin.post("/api/cms/users/", {"name": "Nora Ali", "email": "Nora@Example.com", "role": "editor"}, format="json")
        self.assertEqual(invited.status_code, 201, invited.data)
        self.assertEqual((invited.data["user"]["role"], invited.data["user"]["pending"], invited.data["emailed"]), ("editor", True, False))
        invite = invited.data["invite"]

        # Cannot sign in until a password is chosen.
        self.assertEqual(APIClient().post("/api/auth/login/", {"username": "nora@example.com", "password": ""}, format="json").status_code, 400)
        opened = APIClient().get(f"/api/auth/invite/?uid={invite['uid']}&token={invite['token']}")
        self.assertEqual(opened.data, {"name": "Nora Ali", "username": "nora@example.com"})

        weak = APIClient().post("/api/auth/invite/", {**invite, "password": "123"}, format="json")
        self.assertEqual(weak.status_code, 400)
        joined = APIClient().post("/api/auth/invite/", {**invite, "password": "a long safe phrase 42"}, format="json")
        self.assertEqual(joined.status_code, 200, joined.data)
        self.assertEqual(joined.data["user"]["role"], "editor")

        # The link works once.
        self.assertEqual(APIClient().post("/api/auth/invite/", {**invite, "password": "another long phrase 43"}, format="json").status_code, 400)
        self.assertEqual(APIClient().get(f"/api/auth/invite/?uid={invite['uid']}&token=forged").status_code, 400)
        again = admin.post("/api/cms/users/", {"name": "Nora", "email": "nora@example.com", "role": "editor"}, format="json")
        self.assertEqual(again.status_code, 400)

    def test_administrators_manage_only_roles_below_their_own(self):
        admin = self.client_for("admin")
        listing = admin.get("/api/cms/users/").data
        self.assertEqual(listing["assignable"], ["viewer", "editor", "publisher"])
        by_name = {user["username"]: user for user in listing["users"]}
        self.assertTrue(by_name["editor"]["canManage"])
        self.assertFalse(by_name["owner"]["canManage"])
        self.assertFalse(by_name["admin"]["canManage"])
        self.assertNotIn("visitor", by_name)

        self.assertEqual(admin.patch(f"/api/cms/users/{self.editor.pk}/", {"role": "publisher"}, format="json").data["user"]["role"], "publisher")
        self.assertEqual(admin.patch(f"/api/cms/users/{self.editor.pk}/", {"role": "admin"}, format="json").status_code, 403)
        self.assertEqual(admin.patch(f"/api/cms/users/{self.owner.pk}/", {"role": "viewer"}, format="json").status_code, 403)
        self.assertEqual(admin.patch(f"/api/cms/users/{self.admin.pk}/", {"role": "super"}, format="json").status_code, 403)
        self.assertEqual(admin.post("/api/cms/users/", {"name": "X", "email": "x@example.com", "role": "admin"}, format="json").status_code, 403)
        self.assertEqual(admin.delete(f"/api/cms/users/{self.editor.pk}/").status_code, 403)
        self.assertEqual(admin.patch(f"/api/cms/users/{self.visitor.pk}/", {"role": "viewer"}, format="json").status_code, 404)

    def test_deactivating_signs_the_user_out_at_once(self):
        admin = self.client_for("admin")
        editor = self.client_for("editor")
        self.assertEqual(editor.get("/api/cms/site/").status_code, 200)
        off = admin.patch(f"/api/cms/users/{self.editor.pk}/", {"active": False}, format="json")
        self.assertFalse(off.data["user"]["active"])
        self.assertEqual(editor.get("/api/cms/site/").status_code, 401)
        self.assertEqual(APIClient().post("/api/auth/login/", {"username": "editor", "password": "correct horse"}, format="json").status_code, 400)
        self.assertEqual(admin.post(f"/api/cms/users/{self.editor.pk}/link/").status_code, 400)

        admin.patch(f"/api/cms/users/{self.editor.pk}/", {"active": True}, format="json")
        self.assertEqual(self.client_for("editor").get("/api/cms/site/").status_code, 200)

    def test_the_last_super_administrator_is_protected_and_only_they_remove_users(self):
        owner = self.client_for("owner")
        self.assertEqual(owner.patch(f"/api/cms/users/{self.owner.pk}/", {"role": "viewer"}, format="json").status_code, 403)
        promoted = owner.patch(f"/api/cms/users/{self.admin.pk}/", {"role": "super"}, format="json")
        self.assertEqual(promoted.data["user"]["role"], "super")

        # Two now: one may demote the other, and then the last one is safe again.
        second = self.client_for("admin")
        self.assertEqual(second.patch(f"/api/cms/users/{self.owner.pk}/", {"role": "admin"}, format="json").status_code, 200)
        self.owner.refresh_from_db()
        self.assertFalse(self.owner.is_superuser)

        self.assertEqual(second.delete(f"/api/cms/users/{self.editor.pk}/").status_code, 204)
        self.assertFalse(get_user_model().objects.filter(username="editor").exists())
        self.assertEqual(
            set(Activity.objects.filter(target_type="user").exclude(action="session.signed_in").values_list("action", flat=True)),
            {"user.role_changed", "user.removed"},
        )

    def test_a_reset_link_lets_someone_choose_a_new_password(self):
        admin = self.client_for("admin")
        link = admin.post(f"/api/cms/users/{self.editor.pk}/link/").data["invite"]
        done = APIClient().post("/api/auth/invite/", {**link, "password": "a brand new phrase 77"}, format="json")
        self.assertEqual(done.status_code, 200)
        self.assertEqual(APIClient().post("/api/auth/login/", {"username": "editor", "password": "correct horse"}, format="json").status_code, 400)

    def test_changing_your_own_password(self):
        client = self.client_for("editor")
        self.assertEqual(client.post("/api/auth/password/", {"current": "wrong", "password": "a brand new phrase 77"}, format="json").status_code, 400)
        self.assertEqual(client.post("/api/auth/password/", {"current": "correct horse", "password": "short"}, format="json").status_code, 400)
        changed = client.post("/api/auth/password/", {"current": "correct horse", "password": "a brand new phrase 77"}, format="json")
        self.assertEqual(changed.status_code, 200, changed.data)
        # The old sign-in stops; the new token carries on.
        self.assertEqual(client.get("/api/auth/me/").status_code, 401)
        client.credentials(HTTP_AUTHORIZATION=f"Token {changed.data['token']}")
        self.assertEqual(client.get("/api/auth/me/").status_code, 200)


class HistoryTests(ManageTestCase):
    def test_saving_and_publishing_are_recorded_with_what_changed(self):
        client = self.client_for("publisher")
        extra = [{"uid": "c1", "type": "cards", "title": "Values", "items": [{"title": "One"}]}]
        self.publish(client, content("New title", extra=extra))

        log = client.get("/api/cms/activity/").data
        actions = [entry["action"] for entry in log["entries"]]
        self.assertEqual(actions[:2], ["page.published", "draft.saved"])
        published = log["entries"][0]
        self.assertEqual((published["actor"], published["target"], published["targetKey"]), ("publisher", "About Us", "about"))
        self.assertEqual(published["detail"]["added"], ["Cards: Values"])
        self.assertIn("publisher", log["actors"])

        only_pages = client.get("/api/cms/activity/?type=page").data["entries"]
        self.assertEqual(len(only_pages), 2)
        self.assertEqual(len(client.get("/api/cms/activity/?type=media").data["entries"]), 0)
        self.assertEqual(len(client.get("/api/cms/activity/?actor=publisher").data["entries"]), len(log["entries"]))
        self.assertEqual(len(client.get("/api/cms/activity/?search=nothing-like-this").data["entries"]), 0)

    def test_published_versions_can_be_brought_back_as_a_draft(self):
        client = self.client_for("publisher")
        self.publish(client, content("Second title"))
        self.publish(client, content("Third title"))

        history = client.get("/api/cms/documents/about/versions/").data
        self.assertEqual(history["path"], "/")
        notes = [version["note"] for version in history["versions"]]
        self.assertEqual(notes, ["Published", "Published", "Before the first change in the CMS"])
        self.assertEqual([version["current"] for version in history["versions"]], [True, False, False])

        original = history["versions"][-1]["id"]
        restored = client.post(f"/api/cms/versions/{original}/restore/")
        self.assertEqual(restored.status_code, 200, restored.data)
        self.assertTrue(restored.data["hasDraft"])
        self.assertEqual(restored.data["content"], content())
        # Nothing reaches the website until it is published.
        self.assertEqual(APIClient().get("/api/content/").data["documents"]["about"], content("Third title"))
        self.assertTrue(Activity.objects.filter(action="version.restored").exists())

    def test_only_the_newest_matching_version_is_marked_as_live(self):
        client = self.client_for("publisher")
        self.publish(client, content("Second title"))
        # Publishing the page back to how it started leaves two versions with the same content.
        self.publish(client, content())

        versions = client.get("/api/cms/documents/about/versions/").data["versions"]
        self.assertEqual([version["current"] for version in versions], [True, False, False])

    def test_only_those_who_may_edit_can_restore(self):
        client = self.client_for("publisher")
        self.publish(client, content("Second title"))
        version = DocumentVersion.objects.first().id
        self.assertEqual(self.client_for("editor").post(f"/api/cms/versions/{version}/restore/").status_code, 403)
        self.assertEqual(self.client_for("viewer").post(f"/api/cms/versions/{version}/restore/").status_code, 403)
        self.assertEqual(client.post("/api/cms/versions/999999/restore/").status_code, 404)


@override_settings(CMS_URL="https://cms.example.test", DEFAULT_FROM_EMAIL="cms@example.test")
class EmailTests(ManageTestCase):
    """Mail goes through a local test transport: it is kept in memory and nothing leaves the machine."""

    email_ready = True

    def setUp(self):
        super().setUp()
        cache.clear()
        mail.outbox.clear()

    def notify(self, addresses):
        client = self.client_for("owner")
        value = client.get("/api/cms/settings/").data["value"]
        value["integrations"]["notifyEmails"] = addresses
        saved = client.put("/api/cms/settings/", {"value": value}, format="json")
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertTrue(saved.data["emailReady"])
        return client

    def test_a_new_enquiry_is_emailed_to_the_team_and_confirmed_to_the_visitor(self):
        self.notify(["office@example.test", "sales@example.test"])
        body = {"name": "Layla Hassan", "email": "layla@example.com", "company": "Example Co", "interest": "Idarat HCM", "message": "Please call me.", "page": "/contact"}
        self.assertEqual(APIClient().post("/api/forms/contact/", body, format="json").status_code, 201)

        self.assertEqual(len(mail.outbox), 2)
        team, visitor = mail.outbox
        self.assertEqual(team.to, ["office@example.test", "sales@example.test"])
        self.assertEqual(team.from_email, "cms@example.test")
        self.assertEqual(team.reply_to, ["layla@example.com"])
        self.assertIn("Layla Hassan", team.subject)
        self.assertIn("Please call me.", team.body)

        self.assertEqual(visitor.to, ["layla@example.com"])
        self.assertIn("received your message", visitor.subject)
        self.assertIn("Dear Layla,", visitor.body)
        self.assertNotIn("Please call me.", visitor.body)

    def test_an_application_names_its_attachment_without_sending_it(self):
        self.notify(["hr@example.test"])
        body = {"name": "Omar Saleh", "email": "omar@example.com", "phone": "+966 5", "vacancy": "field-engineer", "cv": pdf("cv.pdf")}
        self.assertEqual(APIClient().post("/api/forms/application/", body, format="multipart").status_code, 201)
        team, visitor = mail.outbox
        self.assertIn("cv.pdf", team.body)
        self.assertEqual(team.attachments, [])
        self.assertEqual(visitor.to, ["omar@example.com"])
        self.assertIn("application", visitor.subject)

    def test_with_no_address_listed_the_team_hears_through_the_sending_mailbox(self):
        self.notify([])
        body = {"name": "Layla Hassan", "email": "layla@example.com", "company": "Example Co", "interest": "Idarat HCM", "message": "Hello.", "page": "/contact"}
        self.assertEqual(APIClient().post("/api/forms/contact/", body, format="json").status_code, 201)
        self.assertEqual([message.to for message in mail.outbox], [["cms@example.test"], ["layla@example.com"]])

    def test_nothing_is_sent_without_a_mail_transport(self):
        self.notify(["office@example.test"])
        body = {"name": "Layla Hassan", "email": "layla@example.com", "company": "Example Co", "interest": "Idarat HCM", "message": "Hello.", "page": "/contact"}
        with override_settings(EMAIL_HOST_CONFIGURED=False):
            self.assertEqual(APIClient().post("/api/forms/contact/", body, format="json").status_code, 201)
        self.assertEqual(mail.outbox, [])

    def test_an_invitation_and_a_password_reset_are_emailed_with_a_working_link(self):
        client = self.client_for("owner")
        invited = client.post(
            "/api/cms/users/",
            {"name": "New Editor", "email": "new.editor@example.test", "role": "editor"},
            format="json",
        )
        self.assertEqual(invited.status_code, 201, invited.data)
        self.assertTrue(invited.data["emailed"])
        message = mail.outbox[-1]
        self.assertEqual(message.to, ["new.editor@example.test"])
        link = next(line for line in message.body.splitlines() if line.startswith("https://cms.example.test/cms/invite?"))
        uid, token = (part.split("=")[1] for part in link.split("?")[1].split("&"))
        joined = APIClient().post("/api/auth/invite/", {"uid": uid, "token": token, "password": "a long new password"}, format="json")
        self.assertEqual(joined.status_code, 200, joined.data)

        sent = len(mail.outbox)
        reset = client.post(f"/api/cms/users/{invited.data['user']['id']}/link/")
        self.assertEqual(reset.status_code, 200, reset.data)
        self.assertTrue(reset.data["emailed"])
        self.assertEqual(len(mail.outbox), sent + 1)
        self.assertIn("password", mail.outbox[-1].subject.lower())
