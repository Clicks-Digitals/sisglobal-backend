from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.models import update_last_login
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from ..permissions import IsCmsUser
from ..services import activity, roles

NO_STORE = {"Cache-Control": "private, no-store"}


def user_payload(user) -> dict:
    role = roles.role_of(user)
    return {
        "id": user.pk,
        "username": user.get_username(),
        "name": user.get_full_name() or user.get_username(),
        "email": user.email,
        "role": role,
        "roleLabel": roles.ROLE_BY_ID[role]["label"],
        "canEdit": user.has_perm("api.change_document"),
        "canPublish": user.has_perm("api.publish_document"),
        "canUpload": user.has_perm("api.add_mediaasset"),
        "can": roles.capabilities(user),
    }


def _password_problems(password, user) -> list[str]:
    if not isinstance(password, str) or not password:
        return ["Enter a password."]
    try:
        validate_password(password, user)
    except ValidationError as error:
        return list(error.messages)
    return []


class LoginView(APIView):
    """Exchange a staff username and password for an API token."""

    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"

    def post(self, request):
        username = request.data.get("username")
        password = request.data.get("password")
        user = None
        if isinstance(username, str) and isinstance(password, str):
            user = authenticate(request, username=username.strip(), password=password)
        # One message for every failure, so the form does not reveal which accounts exist.
        if user is None or not user.is_active or not user.is_staff:
            return Response(
                {"detail": "That username and password do not match a CMS account."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        token, _ = Token.objects.get_or_create(user=user)
        update_last_login(None, user)
        activity.record(user, "session.signed_in", "user", user.pk, user.get_username())
        return Response({"token": token.key, "user": user_payload(user)})


class LogoutView(APIView):
    """Ends the sign-in everywhere: an account has one token, shared by every device."""

    permission_classes = [IsCmsUser]

    def post(self, request):
        Token.objects.filter(user=request.user).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeView(APIView):
    permission_classes = [IsCmsUser]

    def get(self, request):
        token = Token.objects.filter(user=request.user).first()
        return Response(
            {"user": user_payload(request.user), "signedInAt": token.created if token else None},
            headers=NO_STORE,
        )


class PasswordView(APIView):
    """Change your own password. Other devices are signed out; this one gets a fresh token."""

    permission_classes = [IsCmsUser]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"

    def post(self, request):
        user = request.user
        current = request.data.get("current")
        if not isinstance(current, str) or not user.check_password(current):
            return Response({"detail": "The current password is not right."}, status=status.HTTP_400_BAD_REQUEST)
        problems = _password_problems(request.data.get("password"), user)
        if problems:
            return Response({"detail": " ".join(problems)}, status=status.HTTP_400_BAD_REQUEST)
        user.set_password(request.data["password"])
        user.save()
        Token.objects.filter(user=user).delete()
        token = Token.objects.create(user=user)
        activity.record(user, "user.password_changed", "user", user.pk, user.get_username())
        return Response({"token": token.key}, headers=NO_STORE)


def invite_for(user) -> dict:
    """A one-time key that lets this person choose their password. It stops working once used."""
    return {"uid": user.pk, "token": default_token_generator.make_token(user)}


class InviteView(APIView):
    """Open an invitation (or a password reset link) and choose a password."""

    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"

    def _user(self, uid, token):
        try:
            user = get_user_model().objects.filter(pk=int(uid), is_active=True, is_staff=True).first()
        except (TypeError, ValueError):
            user = None
        if user is None or not isinstance(token, str) or not default_token_generator.check_token(user, token):
            return None
        return user

    def _expired(self):
        return Response(
            {"detail": "This link is not valid any more. Ask an administrator for a new one."},
            status=status.HTTP_400_BAD_REQUEST,
            headers=NO_STORE,
        )

    def get(self, request):
        user = self._user(request.query_params.get("uid"), request.query_params.get("token"))
        if user is None:
            return self._expired()
        return Response(
            {"name": user.get_full_name() or user.get_username(), "username": user.get_username()},
            headers=NO_STORE,
        )

    def post(self, request):
        user = self._user(request.data.get("uid"), request.data.get("token"))
        if user is None:
            return self._expired()
        problems = _password_problems(request.data.get("password"), user)
        if problems:
            return Response({"detail": " ".join(problems)}, status=status.HTTP_400_BAD_REQUEST, headers=NO_STORE)
        user.set_password(request.data["password"])
        user.save()
        Token.objects.filter(user=user).delete()
        token = Token.objects.create(user=user)
        update_last_login(None, user)
        activity.record(user, "user.joined", "user", user.pk, user.get_username())
        return Response({"token": token.key, "user": user_payload(user)}, headers=NO_STORE)
