"""Complete the API workbench library, environments, and durable execution records."""

from alembic import op
import sqlalchemy as sa


revision = '0004_api_workbench'
down_revision = '0003_ai_models'
branch_labels = None
depends_on = None

MYSQL_OPTIONS = {'mysql_engine': 'InnoDB', 'mysql_charset': 'utf8mb4', 'mysql_collate': 'utf8mb4_unicode_ci'}


def ident():
    return sa.Column('id', sa.BigInteger, primary_key=True, autoincrement=True)


def owner(*, primary_key=False):
    return sa.Column('owner_id', sa.BigInteger, sa.ForeignKey('users.id', ondelete='CASCADE'),
                     nullable=False, primary_key=primary_key, autoincrement=False)


def name():
    return sa.Column('name', sa.String(80), nullable=False)


def create(name, *columns):
    if not sa.inspect(op.get_bind()).has_table(name):
        op.create_table(name, *columns, **MYSQL_OPTIONS)


def index(table, name, *columns):
    if name not in {item['name'] for item in sa.inspect(op.get_bind()).get_indexes(table)}:
        op.create_index(name, table, list(columns))


def add(table, *columns):
    existing = {item['name'] for item in sa.inspect(op.get_bind()).get_columns(table)}
    for column in columns:
        if column.name not in existing:
            op.add_column(table, column)


def upgrade():
    create('api_collections', ident(), owner(), name(),
           sa.UniqueConstraint('owner_id', 'name', name='uq_api_collections_owner_name'))
    create('api_folders', ident(),
           sa.Column('collection_id', sa.BigInteger, sa.ForeignKey('api_collections.id', ondelete='CASCADE'), nullable=False),
           name(), sa.UniqueConstraint('collection_id', 'name', name='uq_api_folders_collection_name'))
    create('api_environments', ident(), owner(), name(), sa.Column('target_id', sa.String(40), nullable=False),
           sa.Column('variables', sa.LargeBinary, nullable=False),
           sa.UniqueConstraint('owner_id', 'name', name='uq_api_environments_owner_name'))
    create('api_workspace_variables', owner(primary_key=True), sa.Column('variables', sa.LargeBinary, nullable=False))
    create('api_datasets', ident(), owner(), name(), sa.Column('rows', sa.JSON, nullable=False),
           sa.UniqueConstraint('owner_id', 'name', name='uq_api_datasets_owner_name'))
    create(
        'api_batch_jobs', ident(), owner(), name(),
        sa.Column('environment_id', sa.BigInteger),
        sa.Column('environment_name', sa.String(80)),
        sa.Column('dataset_name', sa.String(80)),
        sa.Column('plan', sa.JSON, nullable=False),
        sa.Column('data_rows', sa.JSON, nullable=False),
        sa.Column('failure_policy', sa.String(10), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('total', sa.Integer, nullable=False),
        sa.Column('remaining_timeout_seconds', sa.Integer, nullable=False),
        sa.Column('created_at', sa.DateTime, nullable=False),
        sa.Column('started_at', sa.DateTime),
        sa.Column('finished_at', sa.DateTime),
        sa.Column('lease_until', sa.DateTime),
        sa.Column('lease_token', sa.String(32)),
        sa.Column('cancel_requested', sa.Boolean, nullable=False),
        sa.Column('message', sa.String(200)),
    )
    index('api_batch_jobs', 'ix_api_batch_jobs_owner_id_id', 'owner_id', 'id')
    index('api_batch_jobs', 'ix_api_batch_jobs_status_id', 'status', 'id')
    create(
        'api_batch_results',
        sa.Column('job_id', sa.BigInteger, sa.ForeignKey('api_batch_jobs.id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
        sa.Column('row_number', sa.Integer, primary_key=True, autoincrement=False),
        sa.Column('step_number', sa.Integer, primary_key=True, autoincrement=False),
        sa.Column('case_id', sa.BigInteger, nullable=False), name(),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('created_at', sa.DateTime, nullable=False), sa.Column('evidence', sa.JSON, nullable=False),
    )
    create('api_bug_drafts', ident(), owner(), sa.Column('source', sa.String(100), nullable=False),
           sa.Column('title', sa.String(120), nullable=False), sa.Column('created_at', sa.DateTime, nullable=False),
           sa.Column('evidence', sa.JSON, nullable=False), sa.UniqueConstraint('owner_id', 'source', name='uq_api_bug_drafts_owner_source'))

    add('api_workspace_cases', sa.Column('collection_id', sa.BigInteger), sa.Column('folder_id', sa.BigInteger),
        sa.Column('last_status', sa.String(16)), sa.Column('last_run_at', sa.DateTime), sa.Column('analysis', sa.JSON))
    existing = {item['name'] for item in sa.inspect(op.get_bind()).get_foreign_keys('api_workspace_cases')}
    for column, target in [('collection_id', 'api_collections'), ('folder_id', 'api_folders')]:
        constraint = f'fk_api_workspace_cases_{column}'
        if constraint not in existing:
            op.create_foreign_key(constraint, 'api_workspace_cases', target, [column], ['id'], ondelete='SET NULL')
    add('api_workspace_scenarios', sa.Column('failure_policy', sa.String(10), nullable=False, server_default='stop'))
    add('api_workspace_runs', sa.Column('environment_name', sa.String(80)))
    checks = {item['name'] for item in sa.inspect(op.get_bind()).get_check_constraints('api_workspace_runs')}
    if 'ck_api_workspace_runs_one_source' in checks:
        op.execute('ALTER TABLE api_workspace_runs DROP CHECK ck_api_workspace_runs_one_source')
    if 'ck_api_workspace_runs_max_one_source' not in checks:
        op.create_check_constraint('ck_api_workspace_runs_max_one_source', 'api_workspace_runs', 'case_id IS NULL OR scenario_id IS NULL')


def downgrade():
    raise RuntimeError('API workbench data is retained and this migration does not support downgrade')
