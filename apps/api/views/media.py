import uuid
from io import BytesIO

from django.core.files.base import ContentFile
from django.http import Http404
from PIL import Image, UnidentifiedImageError
from rest_framework import status
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from ..models import MediaAsset
from ..permissions import CanDeleteMedia, CanEditMedia, CanUpload, IsCmsUser
from ..services import activity, content

MAX_UPLOAD_BYTES = 8 * 1024 * 1024
IMAGE_FORMATS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "GIF": "gif"}
NO_STORE = {"Cache-Control": "private, no-store"}


class UploadError(Exception):
    pass


def media_payload(request, asset: MediaAsset, usage: dict | None = None) -> dict:
    payload = {
        "id": asset.id,
        "kind": asset.kind,
        "name": asset.name,
        "alt": asset.alt,
        "url": request.build_absolute_uri(asset.file.url),
        "width": asset.width,
        "height": asset.height,
        "size": asset.size,
        "createdAt": asset.created_at,
        "updatedAt": asset.updated_at,
        "uploadedBy": activity.display_name(asset.uploaded_by) or None,
    }
    if usage is not None:
        payload["usage"] = usage.get(asset.id, [])
    return payload


def read_upload(upload, only: str | None = None) -> dict:
    """Check an uploaded file by what it contains, not by its name. Pictures and PDFs are accepted."""
    if upload is None:
        raise UploadError("Choose a file to upload.")
    if upload.size > MAX_UPLOAD_BYTES:
        raise UploadError("That file is larger than 8 MB. Choose a smaller one.")
    data = upload.read()

    if data[:5] == b"%PDF-":
        if only == MediaAsset.IMAGE:
            raise UploadError("A picture can only be replaced by another picture.")
        return {"kind": MediaAsset.DOCUMENT, "extension": "pdf", "data": data, "width": 0, "height": 0}

    try:
        with Image.open(BytesIO(data)) as image:
            image_format = image.format
            width, height = image.size
            image.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
        image_format = None
    extension = IMAGE_FORMATS.get(image_format or "")
    if extension is None:
        raise UploadError("That file is not a JPG, PNG, WebP or GIF picture, or a PDF document.")
    if only == MediaAsset.DOCUMENT:
        raise UploadError("A document can only be replaced by another PDF.")
    return {"kind": MediaAsset.IMAGE, "extension": extension, "data": data, "width": width, "height": height}


def _store(asset: MediaAsset, checked: dict) -> None:
    asset.kind = checked["kind"]
    asset.width, asset.height, asset.size = checked["width"], checked["height"], len(checked["data"])
    # The stored name never comes from the upload, so it cannot clash or carry a misleading extension.
    asset.file.save(f"{uuid.uuid4().hex[:16]}.{checked['extension']}", ContentFile(checked["data"]), save=True)


def _asset(asset_id: int) -> MediaAsset:
    try:
        return MediaAsset.objects.select_related("uploaded_by").get(id=asset_id)
    except MediaAsset.DoesNotExist:
        raise Http404("That file is not in the media library any more.") from None


class MediaView(APIView):
    parser_classes = [MultiPartParser]

    def get_permissions(self):
        return [CanUpload()] if self.request.method == "POST" else [IsCmsUser()]

    def get(self, request):
        usage = content.media_usage()
        return Response(
            {
                "media": [
                    media_payload(request, asset, usage) for asset in MediaAsset.objects.select_related("uploaded_by")
                ]
            },
            headers=NO_STORE,
        )

    def post(self, request):
        try:
            checked = read_upload(request.FILES.get("file"))
        except UploadError as error:
            return Response({"detail": str(error)}, status=status.HTTP_400_BAD_REQUEST)
        asset = MediaAsset(name=(request.FILES["file"].name or "file")[:200], uploaded_by=request.user)
        _store(asset, checked)
        activity.record(request.user, "media.uploaded", "media", asset.id, asset.name)
        return Response(media_payload(request, asset, {}), status=status.HTTP_201_CREATED, headers=NO_STORE)


class MediaDetailView(APIView):
    parser_classes = [JSONParser]

    def get_permissions(self):
        return [CanDeleteMedia()] if self.request.method == "DELETE" else [CanEditMedia()]

    def patch(self, request, asset_id: int):
        asset = _asset(asset_id)
        changed = []
        for field, limit in (("name", 200), ("alt", 300)):
            value = request.data.get(field)
            if value is None:
                continue
            if not isinstance(value, str) or len(value.strip()) > limit or (field == "name" and not value.strip()):
                return Response(
                    {"detail": "The file needs a name." if field == "name" else "That description is too long."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if getattr(asset, field) != value.strip():
                setattr(asset, field, value.strip())
                changed.append(field)
        if changed:
            asset.save()
            activity.record(request.user, "media.updated", "media", asset.id, asset.name, changed=changed)
        return Response(media_payload(request, asset, content.media_usage()), headers=NO_STORE)

    def delete(self, request, asset_id: int):
        asset = _asset(asset_id)
        usage = content.media_usage().get(asset.id, [])
        if usage:
            places = ", ".join(sorted({place["label"] for place in usage})[:5])
            return Response(
                {"detail": f"This file is in use on: {places}. Replace it there first, then delete it.", "usage": usage},
                status=status.HTTP_409_CONFLICT,
                headers=NO_STORE,
            )
        name = asset.name
        asset.file.delete(save=False)
        asset.delete()
        activity.record(request.user, "media.deleted", "media", asset_id, name)
        return Response(status=status.HTTP_204_NO_CONTENT)


class MediaReplaceView(APIView):
    """Swap the file behind a library entry. Every page that uses it shows the new file.

    The entry stays the same entry: its id (which content refers to), its name and its
    description are kept, and only what belongs to the file changes (its size, its
    dimensions, its address). A new name is taken only when one is sent with the file.
    """

    parser_classes = [MultiPartParser]
    permission_classes = [CanEditMedia]

    def post(self, request, asset_id: int):
        asset = _asset(asset_id)
        try:
            checked = read_upload(request.FILES.get("file"), only=asset.kind)
        except UploadError as error:
            return Response({"detail": str(error)}, status=status.HTTP_400_BAD_REQUEST)
        previous = asset.file.name
        storage = asset.file.storage
        renamed = request.data.get("name")
        if isinstance(renamed, str) and renamed.strip():
            asset.name = renamed.strip()[:200]
        _store(asset, checked)
        if previous and previous != asset.file.name:
            storage.delete(previous)
        activity.record(request.user, "media.replaced", "media", asset.id, asset.name)
        return Response(media_payload(request, asset, content.media_usage()), headers=NO_STORE)
