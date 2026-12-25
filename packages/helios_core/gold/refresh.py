"""Full deterministic rebuild of the ``gold.current_menu`` projection (ADR-0006).

The accepted pure Menu selector is the single definition of "current": for each
caller-supplied :class:`SelectionRequest` this records ``select_price``'s result
as one ``gold.current_menu`` row. The refresh is a full rebuild over a bounded
input set of scopes -- it deletes every row of each requested scope and
re-inserts -- so a lost table is reconstructed from Identity + Menu (+ Bronze
provenance) without mutating them. The whole-catalog rebuild lives in
:mod:`packages.helios_core.gold.catalog`. Selection precedence, lifecycle,
applicability and no-inferred-price rules are never re-implemented here. The
table holds current answers only, so history-mode requests are rejected.

Each row also names its path's innermost section and its item
(``section_name``, ``item_name``; ADR-0006 Amendment 1): the selected content
name of that ancestor target, from ``select_price`` on the path prefix, so
inherit, pin and suppression rules apply exactly as they do to ``content_name``.

Each row also carries its section's canonical course (ADR-0016 §6): the label
the pinned labeller (``config/course_pin.json``) gave the section, read through
the Menu ``courses`` contract by ``(price page, section native key)``.
``course_labeller`` is set when the section has a label row at the pin
(``course`` NULL when the labeller abstained); both stay NULL for an
unlabelled section.

Business columns are a deterministic function of committed input and the
request; ``refreshed_at`` is the only non-deterministic column and is excluded
from rebuild-equality checks. The command flushes; the caller owns the commit.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import delete, insert

from packages.helios_core.domains.menu.courses import (
    CoursePin,
    load_course_pin,
    section_courses,
)
from packages.helios_core.domains.menu.selection import (
    FamilyReads,
    Selection,
    SelectionRequest,
    TargetRef,
    select_price,
)
from packages.helios_core.gold.models import CurrentMenu

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy.orm import Session


def _encode_path(native_path: tuple[tuple[str, str], ...]) -> str:
    """Deterministic canonical encoding of the target's native-key path."""
    return json.dumps([[kind, key] for kind, key in native_path], separators=(",", ":"))


# (subject, subject kind, record, root key, instant, ancestor target) -> name.
# Current-mode content selection reads no context or currency, so they are not
# part of the key.
_NameKey = tuple[int, str, int, str, datetime, TargetRef]


def _ancestor_name(
    session: Session,
    request: SelectionRequest,
    selection: Selection,
    kind: Literal["section", "item"],
    cache: dict[_NameKey, str | None],
    reads: FamilyReads,
) -> str | None:
    """The selected content name of the innermost ``kind`` node on the target's path.

    ``None`` when the path has no such node, or when that node selects no
    content (structural, suppressed, or an unresolved base). The target's own
    node is its own ancestor: its name is the row's own selected content name.
    """
    path = request.target.native_path
    index = max((i for i, (node_kind, _) in enumerate(path) if node_kind == kind), default=None)
    if index is None:
        return None
    if index == len(path) - 1:
        return selection.content.name if selection.content is not None else None
    target = TargetRef(kind, path[: index + 1])
    key = (
        request.subject_id,
        request.subject_kind,
        request.source_record_id,
        request.root_key,
        request.effective_instant,
        target,
    )
    if key not in cache:
        content = select_price(session, replace(request, target=target), reads=reads).content
        cache[key] = content.name if content is not None else None
    return cache[key]


def _row_values(
    session: Session,
    request: SelectionRequest,
    selection: Selection,
    refreshed_at: datetime,
    names: dict[_NameKey, str | None],
    reads: FamilyReads,
) -> dict[str, Any]:
    price = selection.local_price
    content = selection.content
    staleness: int | None = None
    if price.state == "priced" and price.observed_at is not None:
        # An age: a price observed after E is fresh at E, not negatively aged,
        # and ck_gold_staleness rejects a negative value (R69).
        staleness = max(0, int((request.effective_instant - price.observed_at).total_seconds()))
    return {
        "subject_id": request.subject_id,
        "subject_kind": request.subject_kind,
        "source_record_id": request.source_record_id,
        "root_key": request.root_key,
        "target_kind": request.target.kind,
        "target_path": _encode_path(request.target.native_path),
        "channel": request.context.channel,
        "service_period": request.context.service_period,
        "valid_from": request.context.valid_from,
        "valid_to": request.context.valid_to,
        "currency_code": request.currency_code,
        "effective_instant": request.effective_instant,
        "price_state": price.state,
        "amount_minor": price.amount_minor,
        "price_scope_subject_id": price.scope_subject_id,
        "price_source_kind": price.source_kind,
        "price_observed_at": price.observed_at,
        "price_confidence": price.confidence,
        "price_page_id": price.page_id,
        "price_evidence_ids": list(price.evidence_ids),
        "staleness_seconds": staleness,
        "content_scope": content.scope if content is not None else None,
        "content_name": content.name if content is not None else None,
        "content_description": content.description if content is not None else None,
        "content_source_kind": content.source_kind if content is not None else None,
        "content_observed_at": content.observed_at if content is not None else None,
        "content_scope_subject_id": content.scope_subject_id if content is not None else None,
        "content_page_id": content.page_id if content is not None else None,
        "content_evidence_ids": list(content.evidence_ids) if content is not None else [],
        "section_name": _ancestor_name(session, request, selection, "section", names, reads),
        "item_name": _ancestor_name(session, request, selection, "item", names, reads),
        "organization_claim_count": len(selection.organization),
        "refreshed_at": refreshed_at,
    }


def _section_key(request: SelectionRequest) -> str | None:
    """The native key of the request path's section (``None`` for a base-pinned path)."""
    kind, key = request.target.native_path[0]
    return key if kind == "section" else None


def _label_courses(
    session: Session,
    requests: list[SelectionRequest],
    rows: list[dict[str, Any]],
    pin: CoursePin,
) -> None:
    """Fill ``course`` / ``course_labeller`` from the section labels at the pin."""
    pages = {row["price_page_id"] for row in rows if row["price_page_id"] is not None}
    labels = section_courses(session, pin.labeller, pages)
    for request, row in zip(requests, rows, strict=True):
        page, section = row["price_page_id"], _section_key(request)
        if page is None or section is None or (page, section) not in labels:
            row["course"] = row["course_labeller"] = None  # unlabelled at the pin
        else:
            row["course"] = labels[(page, section)]  # None: the labeller abstained
            row["course_labeller"] = pin.labeller


def refresh_current_menu(
    session: Session,
    requests: Iterable[SelectionRequest],
    *,
    subject_ids: Iterable[int] = (),
    refreshed_at: datetime | None = None,
    course_pin: CoursePin | None = None,
) -> int:
    """Rebuild ``gold.current_menu`` for the requested bounded scope set.

    Every scope (subject) named by ``subject_ids`` or by a request is fully
    cleared first -- all of its rows, from every family -- then one row per
    request is inserted from the selector result. A scope that has left the
    current catalog (closed, retired, remapped away, or with no priced target
    left) yields no request; name it in ``subject_ids`` so its stale rows go
    too. Returns the number of rows written. Requests must be grain-unique; a
    duplicate grain is a caller error the unique constraint rejects. A request
    with a knowledge or observation cutoff is rejected before any write: the
    table records neither cutoff, so it holds current answers only.
    """
    ordered = list(requests)
    if any(r.knowledge_cutoff is not None or r.observation_cutoff is not None for r in ordered):
        raise ValueError("gold.current_menu holds current answers only; cutoff requests rejected")
    stamp = refreshed_at if refreshed_at is not None else datetime.now(UTC)

    scopes = sorted({*subject_ids, *(r.subject_id for r in ordered)})
    if scopes:
        session.execute(delete(CurrentMenu).where(CurrentMenu.subject_id.in_(scopes)))
    session.flush()

    names: dict[_NameKey, str | None] = {}
    reads = FamilyReads()
    rows = [
        _row_values(
            session, request, select_price(session, request, reads=reads), stamp, names, reads
        )
        for request in ordered
    ]
    _label_courses(session, ordered, rows, course_pin or load_course_pin())
    if rows:
        session.execute(insert(CurrentMenu), rows)
    session.flush()
    return len(rows)
