"""Store reusable API regression task templates."""

from alembic import op
import sqlalchemy as sa


revision = '0005_api_regression_templates'
down_revision = '0004_api_workbench'
branch_labels = None
depends_on = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table('api_regression_templates'):
        return

    op.create_table(
        'api_regression_templates',
        sa.Column('id', sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            'owner_id',
            sa.BigInteger(),
            sa.ForeignKey('users.id', ondelete='CASCADE'),
            nullable=False,
        ),
        sa.Column('name', sa.String(80), nullable=False),
        sa.Column('config', sa.JSON(), nullable=False),
        sa.UniqueConstraint('owner_id', 'name', name='uq_api_regression_templates_owner_name'),
        mysql_engine='InnoDB',
        mysql_charset='utf8mb4',
        mysql_collate='utf8mb4_unicode_ci',
    )


def downgrade() -> None:
    op.drop_table('api_regression_templates')