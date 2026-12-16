from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c01f90e854c2"
down_revision: str | None = "ab67a1cf194e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "drafts",
        sa.Column("confidence_reasons", sa.JSON(), server_default="[]", nullable=False),
    )
    op.add_column(
        "drafts",
        sa.Column(
            "pipeline_version",
            sa.String(60),
            server_default="legacy-v1",
            nullable=False,
        ),
    )
    op.add_column(
        "drafts",
        sa.Column(
            "generation_strategy",
            sa.String(120),
            server_default="legacy-unknown",
            nullable=False,
        ),
    )
    op.add_column(
        "drafts",
        sa.Column(
            "acknowledged_low_confidence",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )
    op.execute(
        "UPDATE drafts SET acknowledged_low_confidence=true "
        "WHERE status='approved' AND low_confidence"
    )
    op.execute(
        "UPDATE drafts SET confidence_reasons='[\"legacy_low_confidence\"]' "
        "WHERE low_confidence"
    )
    for field in (
        "confidence_reasons",
        "pipeline_version",
        "generation_strategy",
        "acknowledged_low_confidence",
    ):
        op.alter_column("drafts", field, server_default=None)
    op.create_check_constraint(
        "ck_draft_review_metadata",
        "drafts",
        "(status = 'pending' AND reviewed_by IS NULL AND reviewed_at IS NULL "
        "AND review_note IS NULL AND NOT acknowledged_low_confidence) OR "
        "(status IN ('approved','rejected') AND reviewed_by IS NOT NULL "
        "AND reviewed_at IS NOT NULL AND review_note IS NOT NULL)",
    )
    op.create_check_constraint(
        "ck_draft_approval_confidence",
        "drafts",
        "status <> 'approved' OR NOT low_confidence OR acknowledged_low_confidence",
    )
    op.execute("""
        CREATE FUNCTION enforce_draft_review() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'INSERT' THEN
              IF NEW.status <> 'pending' THEN
                  RAISE EXCEPTION 'New drafts must start pending';
              END IF;
              RETURN NEW;
          END IF;
          IF OLD.status <> 'pending' OR NEW.status NOT IN ('approved', 'rejected')
             OR (to_jsonb(OLD) - ARRAY['status','reviewed_by','review_note',
                  'reviewed_at','acknowledged_low_confidence'])
                IS DISTINCT FROM
                (to_jsonb(NEW) - ARRAY['status','reviewed_by','review_note',
                  'reviewed_at','acknowledged_low_confidence']) THEN
              RAISE EXCEPTION 'Draft evidence and completed decisions are immutable';
          END IF;
          IF NEW.status = 'approved' AND json_array_length(NEW.citations) = 0 THEN
              RAISE EXCEPTION 'Approval requires cited evidence';
          END IF;
          RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER draft_review_only BEFORE INSERT OR UPDATE ON drafts
        FOR EACH ROW EXECUTE FUNCTION enforce_draft_review()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER draft_review_only ON drafts")
    op.execute("DROP FUNCTION enforce_draft_review()")
    op.drop_constraint("ck_draft_approval_confidence", "drafts", type_="check")
    op.drop_constraint("ck_draft_review_metadata", "drafts", type_="check")
    op.drop_column("drafts", "acknowledged_low_confidence")
    op.drop_column("drafts", "generation_strategy")
    op.drop_column("drafts", "pipeline_version")
    op.drop_column("drafts", "confidence_reasons")
