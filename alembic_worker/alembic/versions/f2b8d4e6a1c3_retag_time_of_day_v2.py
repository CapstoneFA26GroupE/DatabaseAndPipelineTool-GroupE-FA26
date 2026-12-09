"""re-tag day/night with the improved method

S4 Ticket 3: the day/night score changed (sky median instead of average,
threshold 35 instead of 40, camera warm-up rule). Clearing the old tags makes
open_pilot_upload_worker re-tag every uploaded image automatically when idle.

Revision ID: f2b8d4e6a1c3
Revises: e5a7c19d3b42
Create Date: 2026-11-28

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'f2b8d4e6a1c3'
down_revision: Union[str, Sequence[str], None] = 'e5a7c19d3b42'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Clear old day/night tags so they are recomputed."""
    op.execute("UPDATE frames SET time_of_day = NULL, brightness = NULL WHERE time_of_day IS NOT NULL")


def downgrade() -> None:
    """Nothing to undo: tags are recomputed either way."""
