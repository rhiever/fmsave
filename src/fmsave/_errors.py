"""Exceptions and warnings raised by fmsave."""

from typing import Self

from fmsave._frozen import FrozenMapping

ISSUES_URL = "https://github.com/rhiever/fmsave/issues"


class FmsaveError(Exception):
    """Base class for every error fmsave raises on purpose."""


class NotAFmSaveError(FmsaveError):
    """The file is not a Football Manager save."""


class CorruptSaveError(FmsaveError):
    """The save is damaged, truncated, or was being written while it was read."""


class UnsupportedGameError(FmsaveError):
    """The save comes from a Football Manager version fmsave cannot read."""


class IncompleteMatchHistoryError(UnsupportedGameError):
    """A match history could not be established, with shareable aggregate counts."""

    def __init__(self, reason: str, counts: dict[str, int]) -> None:
        super().__init__(reason)
        self.counts = FrozenMapping(counts)

    def __reduce__(self) -> tuple[type[Self], tuple[str, dict[str, int]], dict[str, object]]:
        state: dict[str, object] = {**vars(self), "args": self.args}
        return type(self), (str(self), dict(self.counts)), state


class ReaderCheckError(FmsaveError):
    """A reader's checks failed, so its output would not be trustworthy."""

    report_reason: str | None = None


class ManagedClubAmbiguityError(ReaderCheckError):
    """The available links do not establish which club the human manager runs."""


class SaveChangedError(FmsaveError):
    """The save file changed on disk after it was opened."""


class SaveClosedError(FmsaveError):
    """A reader was called on a closed save."""


class AmbiguousNameError(FmsaveError):
    """A name matched more than one record where exactly one was needed."""


class FmsaveWarning(UserWarning):
    """Base class for every warning fmsave issues on purpose."""


class UnknownBuildWarning(FmsaveWarning):
    """The save comes from an FM26 build fmsave has no full set of layout tables for, or from
    FM27, which fmsave reads only in part. For an unverified FM27 build, the message also
    explains how fmsave tries registered FM27 layouts.

    Attributes:
        region: Region of a reported layout fallback, or None for a general build warning.
        source_build: Build supplying the reported layout.
        source_schema: Schema of that layout, when known.
        save_schema: Schema of the save's region, when known.
        fallback_checked: True when the warning follows a successful structural check of
            the fallback, False when fmsave is about to try it, and None for a general
            build warning. A structural check does not verify the meaning of decoded fields.
    """

    def __init__(
        self,
        *args: object,
        region: str | None = None,
        source_build: str | None = None,
        source_schema: int | None = None,
        save_schema: int | None = None,
        fallback_checked: bool | None = None,
    ) -> None:
        super().__init__(*args)
        self.region = region
        self.source_build = source_build
        self.source_schema = source_schema
        self.save_schema = save_schema
        self.fallback_checked = fallback_checked


class ReaderCheckWarning(FmsaveWarning):
    """A reader's measured checks failed and it handed its table back anyway.

    Advisory checks warn in either mode. Failed blocking checks warn when the save is opened
    without `strict=True`. Structural failures raise `ReaderCheckError`.
    """
