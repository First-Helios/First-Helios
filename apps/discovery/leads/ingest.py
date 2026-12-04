"""Persist a lead-source record in Bronze and assign it to a venue (ADR-0032).

The one write the leads tooling makes. Amendment 1's catalog matches use it now;
the APH lead promotion (``assign_to_existing``, base decision 3) is meant to call
the same function for its records.
"""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, Literal

from packages.helios_core.identity.commands import (
    DecisionMetadata,
    assign_source_record,
    resolve_source_record_observation,
)

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session

    from packages.helios_core.provenance.contracts import BronzeObservation

AssignOutcome = Literal["assigned", "unchanged", "needs_review", "other_subject"]


def persist_and_assign(
    session: Session,
    observation: BronzeObservation,
    *,
    subject_id: int,
    method: str,
    decided_at: datetime,
) -> AssignOutcome:
    """Persist ``observation`` and assign its record to ``subject_id`` unless already decided.

    Bronze is idempotent on (namespace, key, hash): a repeated observation reuses its
    Version. The assignment is a ``rule`` decision with the observation's Evidence. A
    record already resolved is left as it is (``unchanged`` on this Subject,
    ``other_subject`` on another), and a ``needs_review`` record, which a person or a
    rule took away from a Subject, is never re-assigned here. Flushes; the caller commits.
    """
    result = resolve_source_record_observation(
        session, observation=observation, decided_at=decided_at
    )
    if result.state == "resolved":
        return "unchanged" if result.subject_id == subject_id else "other_subject"
    if result.state == "needs_review":
        return "needs_review"
    assign_source_record(
        session,
        source_record_id=result.source_record_id,
        to_subject_id=subject_id,
        decision=DecisionMetadata(
            confidence=Decimal("1"),
            method=method,
            method_version="1",
            actor_class="rule",
            decided_at=decided_at,
            effective_at=observation.observed_at,
        ),
        evidence_ids=[result.evidence_id],
    )
    return "assigned"
