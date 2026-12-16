"""Build jobs count their attempts, so a build that keeps crashing its worker stops being retried.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-16

A job whose worker died (its heartbeat went quiet) goes back to the queue. Without a limit, a
build that crashes the process every time would be retried for ever; after MAX_ATTEMPTS
(app/db/queue.py) it is marked failed instead. The partial index finds running jobs quickly
when looking for quiet heartbeats.
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

UPGRADE = """
ALTER TABLE build_jobs ADD COLUMN attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0);
CREATE INDEX build_jobs_running_idx ON build_jobs (heartbeat_at) WHERE status = 'running';
"""

DOWNGRADE = """
DROP INDEX build_jobs_running_idx;
ALTER TABLE build_jobs DROP COLUMN attempts;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
