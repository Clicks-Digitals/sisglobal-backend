"""The website's forms: receiving what visitors send, and managing it in the CMS."""

import csv
import io
import uuid
from email.utils import parseaddr

from django.conf import settings as django_settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.mail import EmailMessage
from django.core.validators import validate_email
from django.db.models import Count, Q
from django.http import FileResponse, Http404, HttpResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from ..models import Document, Submission
from ..permissions import CanChangeSubmissions, CanViewSubmissions
from ..services import activity, siteconfig

NO_STORE = {"Cache-Control": "private, no-store"}
MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024

# The forms on the public website, and what each one asks for.
# (name, label, required, longest allowed)
FORMS = {
    "contact": {
        "label": "Contact enquiry",
        "fields": [
            ("name", "Name", True, 200),
            ("email", "Business email", True, 254),
            ("company", "Company", True, 200),
            ("interest", "Area of interest", True, 100),
            ("message", "Message", False, 5000),
        ],
    },
    "application": {
        "label": "Job application",
        "fields": [
            ("name", "Full name", True, 200),
            ("email", "Email", True, 254),
            ("phone", "Phone", False, 60),
            ("location", "Current location", False, 200),
            ("message", "Message", False, 5000),
        ],
        "attachment": "CV / resume",
    },
}

# What a CV may be, recognised by how the file starts rather than by its name.
ATTACHMENT_TYPES = {
    "pdf": (b"%PDF-", "application/pdf"),
    "doc": (b"\xd0\xcf\x11\xe0", "application/msword"),
    "docx": (b"PK\x03\x04", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
}


def _bad(message: str) -> Response:
    return Response({"detail": message}, status=status.HTTP_400_BAD_REQUEST)


def _vacancy_title(slug: str) -> str | None:
    document = Document.objects.filter(key="vacancies").first()
    sections = (document.published or {}).get("sections", []) if document else []
    for section in sections:
        if section.get("type") == "vacancy" and section.get("slug") == slug:
            return section.get("title") or slug
    return None


def _send(subject: str, body: str, to: list[str], reply_to: list[str] | None = None) -> None:
    """Sends one email, if the server can. A failure never holds up or undoes a submission."""
    if not to or not django_settings.EMAIL_HOST_CONFIGURED:
        return
    try:
        EmailMessage(subject, body, None, to, reply_to=reply_to).send(fail_silently=True)
    except Exception:  # noqa: BLE001 - the submission is stored either way.
        pass


def _notify(submission: Submission) -> None:
    """Tell the team that something arrived: the addresses listed under Settings, or else the sending mailbox."""
    recipients = siteconfig.current(siteconfig.SETTINGS)["integrations"].get("notifyEmails", [])
    if not recipients:
        mailbox = parseaddr(django_settings.DEFAULT_FROM_EMAIL)[1]
        recipients = [mailbox] if mailbox and not mailbox.endswith("@localhost") else []
    lines = [f"{field['label']}: {field['value']}" for field in submission.fields if field["value"]]
    if submission.attachment_name:
        lines.append(f"Attachment: {submission.attachment_name} (open it in the CMS)")
    _send(
        f"New {FORMS[submission.form]['label'].lower()} from {submission.name}",
        "\n".join(lines) + "\n\nReply to this email to answer them, or open the CMS, Forms, to archive it.\n",
        recipients,
        reply_to=[submission.email],
    )


def _confirm(submission: Submission) -> None:
    """Let the person who filled in the form know it arrived."""
    general = siteconfig.current(siteconfig.SETTINGS)["general"]
    site_name = general.get("siteName") or "SIS Global"
    first_name = submission.name.split()[0] if submission.name.split() else submission.name
    if submission.form == "application":
        vacancy = next((field["value"] for field in submission.fields if field["label"] == "Vacancy"), "")
        subject = f"We received your application{f' for {vacancy}' if vacancy else ''}"
        middle = (
            f"Thank you for applying{f' for the {vacancy} role' if vacancy else ''} at {site_name}. "
            "Our recruitment team will review your application and CV, and will contact you if your profile matches the role."
        )
    else:
        subject = f"We received your message | {site_name}"
        middle = (
            f"Thank you for contacting {site_name}. We have received your enquiry, "
            "and the right specialist will get back to you shortly."
        )
    body = f"Dear {first_name},\n\n{middle}\n\nKind regards,\nThe {site_name} team\n"
    _send(subject, body, [submission.email])


class SubmitView(APIView):
    """Where the website's forms send what a visitor filled in."""

    authentication_classes: list = []
    permission_classes = [AllowAny]
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "forms"

    def post(self, request, form: str):
        definition = FORMS.get(form)
        if definition is None:
            raise Http404("That form does not exist.")

        fields = []
        values = {}
        for name, label, required, limit in definition["fields"]:
            value = request.data.get(name, "")
            if not isinstance(value, str):
                return _bad(f"{label} must be text.")
            value = value.strip()
            if required and not value:
                return _bad(f"{label} is required.")
            if len(value) > limit:
                return _bad(f"{label} is too long.")
            values[name] = value
            fields.append({"label": label, "value": value})
        try:
            validate_email(values["email"])
        except ValidationError:
            return _bad("Enter a valid email address.")

        page = request.data.get("page", "")
        page = page[:300] if isinstance(page, str) and page.startswith("/") else ""

        submission = Submission(form=form, name=values["name"], email=values["email"], page=page)

        if form == "application":
            vacancy = request.data.get("vacancy", "")
            title = _vacancy_title(vacancy) if isinstance(vacancy, str) else None
            if title is None:
                return _bad("That vacancy is no longer open.")
            fields.insert(0, {"label": "Vacancy", "value": title})
            submission.page = submission.page or f"/vacancies/{vacancy}"

            upload = request.FILES.get("cv")
            if upload is None:
                return _bad("Attach your CV as a PDF or Word document.")
            if upload.size > MAX_ATTACHMENT_BYTES:
                return _bad("That CV is larger than 8 MB. Attach a smaller file.")
            data = upload.read()
            extension = next((name for name, (start, _) in ATTACHMENT_TYPES.items() if data.startswith(start)), None)
            if extension is None:
                return _bad("Attach your CV as a PDF or Word document.")
            submission.attachment_name = (upload.name or f"cv.{extension}")[:200]
            submission.attachment_size = len(data)
            # Stored under a name of our own, outside anything the website serves.
            submission.attachment.save(f"{uuid.uuid4().hex}.{extension}", ContentFile(data), save=False)

        submission.fields = fields
        submission.save()
        _notify(submission)
        _confirm(submission)
        return Response({"received": True}, status=status.HTTP_201_CREATED)


def submission_payload(submission: Submission, *, full: bool = False) -> dict:
    payload = {
        "id": submission.id,
        "form": submission.form,
        "formLabel": FORMS.get(submission.form, {}).get("label", submission.form),
        "name": submission.name,
        "email": submission.email,
        "page": submission.page,
        "at": submission.created_at,
        "read": submission.read_at is not None,
        "archived": submission.archived_at is not None,
        "attachment": (
            {"name": submission.attachment_name, "size": submission.attachment_size} if submission.attachment else None
        ),
        # The first thing worth showing in a list: the vacancy, the company or the start of the message.
        "summary": next(
            (field["value"] for field in submission.fields if field["label"] in ("Vacancy", "Company") and field["value"]),
            "",
        ),
    }
    if full:
        payload["fields"] = submission.fields
    return payload


def _filtered(request):
    submissions = Submission.objects.all()
    form = request.query_params.get("form")
    if form in FORMS:
        submissions = submissions.filter(form=form)
    state = request.query_params.get("status")
    if state == "archived":
        submissions = submissions.filter(archived_at__isnull=False)
    else:
        submissions = submissions.filter(archived_at__isnull=True)
        if state == "unread":
            submissions = submissions.filter(read_at__isnull=True)
        elif state == "read":
            submissions = submissions.filter(read_at__isnull=False)
    search = (request.query_params.get("search") or "").strip()
    if search:
        submissions = submissions.filter(
            Q(name__icontains=search) | Q(email__icontains=search) | Q(fields__icontains=search)
        )
    return submissions


class SubmissionsView(APIView):
    permission_classes = [CanViewSubmissions]
    PAGE = 50

    def get(self, request):
        submissions = _filtered(request)
        total = submissions.count()
        before = request.query_params.get("before")
        if before and before.isdigit():
            submissions = submissions.filter(id__lt=int(before))
        page = list(submissions[: self.PAGE + 1])
        counts = Submission.objects.filter(archived_at__isnull=True, read_at__isnull=True).values("form").annotate(n=Count("id"))
        unread = {row["form"]: row["n"] for row in counts}
        return Response(
            {
                "submissions": [submission_payload(submission) for submission in page[: self.PAGE]],
                "more": len(page) > self.PAGE,
                "total": total,
                "forms": [
                    {"id": name, "label": definition["label"], "unread": unread.get(name, 0)}
                    for name, definition in FORMS.items()
                ],
                "unread": sum(unread.values()),
            },
            headers=NO_STORE,
        )


def _submission(submission_id: int) -> Submission:
    try:
        return Submission.objects.get(id=submission_id)
    except Submission.DoesNotExist:
        raise Http404("That submission could not be found.") from None


class SubmissionDetailView(APIView):
    def get_permissions(self):
        return [CanChangeSubmissions()] if self.request.method == "PATCH" else [CanViewSubmissions()]

    def get(self, request, submission_id: int):
        return Response(submission_payload(_submission(submission_id), full=True), headers=NO_STORE)

    def patch(self, request, submission_id: int):
        submission = _submission(submission_id)
        read, archived = request.data.get("read"), request.data.get("archived")
        if isinstance(read, bool):
            submission.read_at = (submission.read_at or timezone.now()) if read else None
        if isinstance(archived, bool) and archived != (submission.archived_at is not None):
            submission.archived_at = timezone.now() if archived else None
            activity.record(
                request.user,
                "submission.archived" if archived else "submission.restored",
                "submission",
                submission.id,
                f"{FORMS.get(submission.form, {}).get('label', submission.form)} from {submission.name}",
            )
        submission.save()
        return Response(submission_payload(submission, full=True), headers=NO_STORE)


class SubmissionAttachmentView(APIView):
    """The file a visitor attached. Only served to signed-in users who may see submissions."""

    permission_classes = [CanViewSubmissions]

    def get(self, request, submission_id: int):
        submission = _submission(submission_id)
        if not submission.attachment:
            raise Http404("This submission has no attachment.")
        extension = submission.attachment.name.rsplit(".", 1)[-1]
        content_type = ATTACHMENT_TYPES.get(extension, (b"", "application/octet-stream"))[1]
        response = FileResponse(submission.attachment.open("rb"), content_type=content_type)
        name = submission.attachment_name.replace('"', "").replace("\n", " ").replace("\r", " ")
        response["Content-Disposition"] = f'attachment; filename="{name.encode("ascii", "ignore").decode() or "attachment"}"'
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response


def _cell(value) -> str:
    """Text that a spreadsheet will not mistake for a formula."""
    text = str(value)
    return f"'{text}" if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


class SubmissionsExportView(APIView):
    """The submissions that match the current filters, as a CSV file."""

    permission_classes = [CanViewSubmissions]

    def get(self, request):
        submissions = list(_filtered(request)[:5000])
        labels: list[str] = []
        for submission in submissions:
            for field in submission.fields:
                if field["label"] not in labels:
                    labels.append(field["label"])
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["Received", "Form", "Status", *labels, "Attachment", "Sent from"])
        for submission in submissions:
            answers = {field["label"]: field["value"] for field in submission.fields}
            state = "Archived" if submission.archived_at else ("Read" if submission.read_at else "Unread")
            writer.writerow(
                [
                    submission.created_at.strftime("%Y-%m-%d %H:%M UTC"),
                    FORMS.get(submission.form, {}).get("label", submission.form),
                    state,
                    *[_cell(answers.get(label, "")) for label in labels],
                    _cell(submission.attachment_name),
                    _cell(submission.page),
                ]
            )
        activity.record(request.user, "submissions.exported", "submission", "", "Form submissions", count=len(submissions))
        # The byte order mark makes Excel read the file as UTF-8.
        response = HttpResponse("\ufeff" + out.getvalue(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="form-submissions.csv"'
        response["Cache-Control"] = "private, no-store"
        return response
