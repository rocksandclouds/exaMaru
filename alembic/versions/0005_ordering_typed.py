"""ordering items on answer overrides, typed flashcard answers

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-11 10:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0005'
down_revision: Union[str, Sequence[str], None] = '0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('answer_overrides',
                  sa.Column('items', postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column('round_answers', sa.Column('typed', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('round_answers', 'typed')
    op.drop_column('answer_overrides', 'items')
