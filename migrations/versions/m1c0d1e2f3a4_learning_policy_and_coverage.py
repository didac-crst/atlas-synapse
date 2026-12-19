"""Snapshot mastery policy on results; mark scope curriculum coverage.

Revision ID: m1c0d1e2f3a4
Revises: l1a2b3c4d5e6
Create Date: 2026-12-19 18:10:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "m1c0d1e2f3a4"
down_revision: str | Sequence[str] | None = "l1a2b3c4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "learning_scope",
        sa.Column(
            "curriculum_coverage",
            sa.String(length=16),
            nullable=False,
            server_default="partial",
        ),
    )
    op.create_check_constraint(
        "ck_learning_scope_curriculum_coverage",
        "learning_scope",
        "curriculum_coverage IN ('partial', 'complete')",
    )
    op.add_column(
        "learning_assessment_result",
        sa.Column("mastery_policy_version", sa.Text(), nullable=True),
    )
    op.execute(
        """
        UPDATE learning_assessment_result AS result
        SET mastery_policy_version = item.mastery_policy_version
        FROM learning_item AS item
        WHERE result.learning_item_id = item.id
          AND result.mastery_policy_version IS NULL
        """
    )
    op.alter_column(
        "learning_assessment_result",
        "mastery_policy_version",
        existing_type=sa.Text(),
        nullable=False,
    )


def downgrade() -> None:
    op.drop_column("learning_assessment_result", "mastery_policy_version")
    op.drop_constraint(
        "ck_learning_scope_curriculum_coverage", "learning_scope", type_="check"
    )
    op.drop_column("learning_scope", "curriculum_coverage")
