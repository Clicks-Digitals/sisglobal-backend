import json
from unittest import mock

from django.core.mail import EmailMultiAlternatives, get_connection
from django.test import SimpleTestCase, override_settings

from apps.api import mail


class FakeResponse:
    def __init__(self, body: bytes = b""):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@override_settings(
    MS_GRAPH_TENANT_ID="tenant",
    MS_GRAPH_CLIENT_ID="client",
    MS_GRAPH_CLIENT_SECRET="secret",
    DEFAULT_FROM_EMAIL="SIS Global <info@sisglobal.net>",
)
class GraphEmailBackendTests(SimpleTestCase):
    def setUp(self):
        mail._token.update(value="", expires=0.0)

    def test_signs_in_once_and_sends_from_the_default_mailbox(self):
        calls = []

        def urlopen(request, timeout):
            calls.append(request)
            if "login.microsoftonline.com" in request.full_url:
                return FakeResponse(json.dumps({"access_token": "tok", "expires_in": 3600}).encode())
            return FakeResponse()

        connection = get_connection("apps.api.mail.GraphEmailBackend")
        message = EmailMultiAlternatives("Hello", "Plain", None, ["Team <team@example.com>"], reply_to=["visitor@example.com"], connection=connection)
        message.attach_alternative("<p>Rich</p>", "text/html")
        message.attach("cv.txt", "my cv", "text/plain")
        with mock.patch("urllib.request.urlopen", urlopen):
            self.assertEqual(message.send(), 1)
            self.assertEqual(EmailMultiAlternatives("Again", "x", None, ["a@example.com"], connection=connection).send(), 1)

        self.assertEqual(sum("oauth2" in call.full_url for call in calls), 1)
        self.assertIn("/tenant/oauth2/v2.0/token", calls[0].full_url)
        send = calls[1]
        self.assertEqual(send.full_url, "https://graph.microsoft.com/v1.0/users/info%40sisglobal.net/sendMail")
        self.assertEqual(send.get_header("Authorization"), "Bearer tok")
        body = json.loads(send.data)["message"]
        self.assertEqual(body["body"], {"contentType": "HTML", "content": "<p>Rich</p>"})
        self.assertEqual(body["toRecipients"], [{"emailAddress": {"address": "team@example.com", "name": "Team"}}])
        self.assertEqual(body["replyTo"][0]["emailAddress"]["address"], "visitor@example.com")
        self.assertEqual(body["attachments"][0]["name"], "cv.txt")

    def test_failures_raise_unless_told_to_stay_quiet(self):
        def urlopen(request, timeout):
            raise mail.urllib.error.HTTPError(request.full_url, 401, "no", {}, None)

        with mock.patch("urllib.request.urlopen", urlopen):
            loud = EmailMultiAlternatives("x", "x", None, ["a@example.com"], connection=get_connection("apps.api.mail.GraphEmailBackend"))
            with self.assertRaises(mail.GraphError):
                loud.send()
            quiet = get_connection("apps.api.mail.GraphEmailBackend", fail_silently=True)
            self.assertEqual(EmailMultiAlternatives("x", "x", None, ["a@example.com"], connection=quiet).send(), 0)
