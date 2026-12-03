"""Extend the workbench tree and variable pools without rekeying existing assets."""

from alembic import op
import sqlalchemy as sa


revision = '0006_api_workbench_scopes'
down_revision = '0005_api_regression_templates'
branch_labels = None
depends_on = None

MYSQL = {'mysql_engine': 'InnoDB', 'mysql_charset': 'utf8mb4', 'mysql_collate': 'utf8mb4_unicode_ci'}
CASES = 'api_workspace_cases'
FLOWS = 'api_workspace_scenarios'
DATASETS = 'api_datasets'
RESULTS = 'api_batch_results'
VARIABLES = 'api_pool_variables'
CATEGORIES = 'api_pool_categories'


def add(table, *columns):
    existing = {column['name'] for column in sa.inspect(op.get_bind()).get_columns(table)}
    for column in columns:
        if column.name not in existing:
            op.add_column(table, column)


def foreign(table, name, column, target):
    existing = {key['name'] for key in sa.inspect(op.get_bind()).get_foreign_keys(table)}
    if name not in existing:
        op.create_foreign_key(name, table, target, [column], ['id'], ondelete='SET NULL')


def scope_columns():
    return (
        sa.Column('id', sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column('owner_id', sa.BigInteger(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('scope_type', sa.String(12), nullable=False),
        sa.Column('scope_id', sa.BigInteger(), nullable=False),
    )


def upgrade() -> None:
    add(CASES, sa.Column('flow_id', sa.BigInteger()), sa.Column('sort_order', sa.Integer(), nullable=False, server_default='0'))
    add(FLOWS,
        sa.Column('collection_id', sa.BigInteger()), sa.Column('folder_id', sa.BigInteger()),
        sa.Column('sort_order', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('repeat', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('dataset_id', sa.BigInteger()), sa.Column('read_mode', sa.String(12)),
    )
    foreign(CASES, 'fk_api_cases_flow', 'flow_id', FLOWS)
    foreign(FLOWS, 'fk_api_flows_project', 'collection_id', 'api_collections')
    foreign(FLOWS, 'fk_api_flows_module', 'folder_id', 'api_folders')
    foreign(FLOWS, 'fk_api_flows_dataset', 'dataset_id', DATASETS)

    add(DATASETS,
        sa.Column('scope_type', sa.String(12), nullable=False, server_default='global'),
        sa.Column('scope_id', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('category', sa.String(48), nullable=False, server_default='默认分类'),
        sa.Column('delimiter', sa.String(1), nullable=False, server_default=','),
        sa.Column('has_header', sa.Boolean(), nullable=False, server_default='1'),
        sa.Column('read_mode', sa.String(12), nullable=False, server_default='sequential'),
    )
    add(RESULTS, sa.Column('live_values', sa.LargeBinary()))
    if not sa.inspect(op.get_bind()).has_table(VARIABLES):
        op.create_table(
            VARIABLES, *scope_columns(),
            sa.Column('category', sa.String(48), nullable=False),
            sa.Column('name', sa.String(32), nullable=False),
            sa.Column('source_type', sa.String(12), nullable=False),
            sa.Column('value', sa.LargeBinary()), sa.Column('rule_config', sa.JSON()),
            sa.Column('description', sa.String(200), nullable=False),
            sa.Column('secret', sa.Boolean(), nullable=False),
            sa.Column('updated_at', sa.DateTime(), nullable=False),
            sa.UniqueConstraint('owner_id', 'scope_type', 'scope_id', 'name', name='uq_api_pool_scope_name'),
            **MYSQL,
        )
    if not sa.inspect(op.get_bind()).has_table(CATEGORIES):
        op.create_table(
            CATEGORIES, *scope_columns(), sa.Column('name', sa.String(48), nullable=False),
            sa.UniqueConstraint('owner_id', 'scope_type', 'scope_id', 'name', name='uq_api_pool_category'),
            **MYSQL,
        )
    op.execute(sa.text("""
        UPDATE api_workspace_scenarios AS flow
        JOIN api_workspace_cases AS first_case
          ON first_case.id = CAST(JSON_UNQUOTE(JSON_EXTRACT(flow.steps, '$[0].case_id')) AS UNSIGNED)
         AND first_case.owner_id = flow.owner_id
        SET flow.collection_id = first_case.collection_id, flow.folder_id = first_case.folder_id
        WHERE flow.collection_id IS NULL AND flow.folder_id IS NULL
    """))


def downgrade() -> None:
    op.drop_table(CATEGORIES)
    op.drop_table(VARIABLES)
    for table, key in ((CASES, 'fk_api_cases_flow'), (FLOWS, 'fk_api_flows_project'),
                       (FLOWS, 'fk_api_flows_module'), (FLOWS, 'fk_api_flows_dataset')):
        op.drop_constraint(key, table, type_='foreignkey')
    for table, columns in (
        (CASES, ('flow_id', 'sort_order')),
        (FLOWS, ('collection_id', 'folder_id', 'sort_order', 'repeat', 'dataset_id', 'read_mode')),
        (DATASETS, ('scope_type', 'scope_id', 'category', 'delimiter', 'has_header', 'read_mode')),
        (RESULTS, ('live_values',)),
    ):
        for column in columns:
            op.drop_column(table, column)
