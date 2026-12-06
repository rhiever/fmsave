"""The senior team's stored captaincy assignments."""

from dataclasses import dataclass

from fmsave._status import register_field_statuses


@dataclass(frozen=True, slots=True)
class Captaincy:
    """The captain and vice-captain stored for the managed senior team.

    Attributes:
        club_uid: The managed club's UID (unconfirmed).
        team_id: The senior team's ID (unconfirmed).
        captain_uid: The captain's player UID, or None if unset or unresolved (unconfirmed).
        vice_captain_uid: The vice-captain's player UID, or None if unset or unresolved
            (unconfirmed).
    """

    club_uid: int
    team_id: int
    captain_uid: int | None
    vice_captain_uid: int | None


register_field_statuses(
    Captaincy, unconfirmed=("club_uid", "team_id", "captain_uid", "vice_captain_uid")
)
