"""Satellites SatNOGS has renumbered in place.

SatNOGS sometimes rewrites the NORAD id of a provisional satellite record without
leaving the old record behind (no ``norad_follow_id``). Data bundled with this app
(telemetry formats, satellite-specific modes, the gr-satellites catalog) and logs
may still use the old number, so both numbers have to lead to each other.

The links are held in memory: a built-in table for the renumberings already known
(a fresh install never sees the old number in the DB), plus the ones recorded in
``satellites.former_norad_id`` (see load()).
"""

from __future__ import annotations

import sqlite3

# new id -> the id it replaced
_BUILT_IN: dict[int, int] = {
    101094: 98209,  # ERMINAZ-2X
    101095: 98208,  # ERMINAZ-2V
    101098: 98207,  # ERMINAZ-2U
    101102: 98206,  # HADES-L
    100954: 99299,  # SPRITE
    67286: 98425,  # Mule 4T
}

_former: dict[int, int] = dict(_BUILT_IN)


def register(new_id: int, former_id: int) -> None:
    """Record that *former_id* is now known as *new_id*."""
    if new_id != former_id:
        _former[new_id] = former_id


def load(conn: sqlite3.Connection) -> None:
    """Add the links stored in the database."""
    try:
        rows = conn.execute(
            "SELECT norad_cat_id, former_norad_id FROM satellites WHERE former_norad_id IS NOT NULL"
        ).fetchall()
    except sqlite3.Error:
        return
    for row in rows:
        register(int(row[0]), int(row[1]))


def reset() -> None:
    """Forget everything but the built-in links (for tests)."""
    _former.clear()
    _former.update(_BUILT_IN)


def original_norad(norad: int) -> int:
    """The oldest number of the satellite *norad*, which bundled data is keyed by."""
    seen = {norad}
    while norad in _former and _former[norad] not in seen:
        norad = _former[norad]
        seen.add(norad)
    return norad


def current_norad(norad: int) -> int:
    """The newest number of the satellite *norad*."""
    newer = {former: new for new, former in _former.items()}
    seen = {norad}
    while norad in newer and newer[norad] not in seen:
        norad = newer[norad]
        seen.add(norad)
    return norad


def all_ids(norad: int) -> list[int]:
    """Every number of the satellite: *norad* first, then newest to oldest."""
    chain = [current_norad(norad)]
    while chain[-1] in _former and _former[chain[-1]] not in chain:
        chain.append(_former[chain[-1]])
    return [norad, *(n for n in chain if n != norad)]


def tracked_norad(conn: sqlite3.Connection, norad: int) -> int:
    """The number of the satellite *norad* that this database tracks.

    The newest of its numbers with a visible row and transmitters, so a database
    that has not synced since a renumbering still gets the old one. *norad* itself
    when none qualifies.
    """
    ids = sorted(all_ids(norad), key=lambda n: n != current_norad(norad))
    for candidate in ids:
        try:
            row = conn.execute(
                "SELECT 1 FROM satellites s JOIN transmitters t USING (norad_cat_id)"
                " WHERE s.norad_cat_id = ? AND s.is_hidden = 0 LIMIT 1",
                (candidate,),
            ).fetchone()
        except (sqlite3.Error, AttributeError):
            break
        if row is not None:
            return candidate
    return norad
