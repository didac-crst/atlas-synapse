"""Mark backfilled mastery policy snapshots as historically uncertain.

Revision ID: n1a2b3c4d5e6
Revises: m1c0d1e2f3a4
Create Date: 2026-12-19 18:20:00.000000

Rows that already exist when this revision runs received mastery_policy_version
by copying the current LearningItem policy. That copy is not apply-time
certainty, so those rows are marked provenance=backfilled. New results record
provenance=captured.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "n1a2b3c4d5e6"
down_revision: str | Sequence[str] | None = "m1c0d1e2f3a4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "learning_assessment_result",
        sa.Column("mastery_policy_provenance", sa.String(length=16), nullable=True),
    )
    op.execute(
        """
        UPDATE learning_assessment_result
        SET mastery_policy_provenance = 'backfilled'
        WHERE mastery_policy_provenance IS NULL
        """
    )
    op.alter_column(
        "learning_assessment_result",
        "mastery_policy_provenance",
        existing_type=sa.String(length=16),
        nullable=False,
        server_default="captured",
    )
    op.create_check_constraint(
        "ck_learning_assessment_result_mastery_policy_provenance",
        "learning_assessment_result",
        "mastery_policy_provenance IN ('captured', 'backfilled')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_learning_assessment_result_mastery_policy_provenance",
        "learning_assessment_result",
        type_="check",
    )
    op.drop_column("learning_assessment_result", "mastery_policy_provenance")
