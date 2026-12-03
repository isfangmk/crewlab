"""baseline existing schema

Revision ID: 1734156122da
Revises: 
Create Date: 2026-12-03 15:59:30.920015

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '1734156122da'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Baseline only: the existing schema predates Alembic and is stamped head.

    Do not add DDL here. New schema changes get their own revision.
    """
    pass


def downgrade() -> None:
    """Baseline is a no-op; there is nothing to roll back."""
    pass
