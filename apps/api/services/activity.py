"""The activity log: one line for each thing that changes in the CMS."""

from ..models import Activity


def display_name(user) -> str:
    return (user.get_full_name() or user.get_username()) if user else ""


def record(user, action: str, target_type: str = "", key: str = "", label: str = "", **detail) -> Activity:
    actor = user if user is not None and getattr(user, "pk", None) else None
    return Activity.objects.create(
        actor=actor,
        actor_name=display_name(actor),
        action=action,
        target_type=target_type,
        target_key=str(key)[:200],
        target_label=str(label)[:200],
        detail={name: value for name, value in detail.items() if value not in (None, "", [], {})},
    )
