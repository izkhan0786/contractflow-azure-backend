from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "ab67a1cf194e"
down_revision: str | None = "d9229535e6c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("lease_token", sa.Uuid(), nullable=True))
    op.add_column(
        "documents",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "documents",
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.execute("UPDATE documents SET status='queued' WHERE status='processing'")
    op.create_index(
        "ix_document_retry",
        "documents",
        ["status", "next_attempt_at", "lease_expires_at"],
    )
    op.create_check_constraint(
        "ck_membership_role",
        "memberships",
        "role IN ('admin', 'author', 'reviewer', 'viewer')",
    )
    op.create_check_constraint(
        "ck_document_status",
        "documents",
        "status IN ('queued', 'processing', 'ready', 'failed')",
    )
    op.create_check_constraint(
        "ck_document_values", "documents", "size_bytes > 0 AND attempts >= 0"
    )
    op.create_check_constraint(
        "ck_draft_status", "drafts", "status IN ('pending', 'approved', 'rejected')"
    )
    op.create_check_constraint(
        "ck_review_separation",
        "drafts",
        "reviewed_by IS NULL OR reviewed_by <> created_by",
    )


def downgrade() -> None:
    op.drop_constraint("ck_review_separation", "drafts", type_="check")
    op.drop_constraint("ck_draft_status", "drafts", type_="check")
    op.drop_constraint("ck_document_values", "documents", type_="check")
    op.drop_constraint("ck_document_status", "documents", type_="check")
    op.drop_constraint("ck_membership_role", "memberships", type_="check")
    op.drop_index("ix_document_retry", table_name="documents")
    op.drop_column("documents", "next_attempt_at")
    op.drop_column("documents", "lease_expires_at")
    op.drop_column("documents", "lease_token")
