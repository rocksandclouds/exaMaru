"""shuffle flags per study round

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-10 10:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0004'
down_revision: Union[str, Sequence[str], None] = '0003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('study_rounds', sa.Column('shuffle_questions', sa.Boolean(), nullable=False,
                                            server_default=sa.text('false')))
    op.add_column('study_rounds', sa.Column('shuffle_options', sa.Boolean(), nullable=False,
                                            server_default=sa.text('false')))


def downgrade() -> None:
    op.drop_column('study_rounds', 'shuffle_options')
    op.drop_column('study_rounds', 'shuffle_questions')
