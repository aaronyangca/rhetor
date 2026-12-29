"""record when the in-flight generation started

Revision ID: d7b2e5a91c3f
Revises: c4e8a1f20d57
Create Date: 2026-12-29 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'd7b2e5a91c3f'
down_revision = 'c4e8a1f20d57'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('motions', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column('generation_started_at', sa.DateTime(timezone=True), nullable=True)
        )


def downgrade():
    with op.batch_alter_table('motions', schema=None) as batch_op:
        batch_op.drop_column('generation_started_at')
