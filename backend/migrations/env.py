from hashlib import sha256

from alembic import context
from sqlalchemy import create_engine, text

# Import the modules that declare mapped tables before reading the shared metadata.
from app import ai_model_config, api_lab_models, api_workspace_models, models
from app.config import get_settings


def run_online() -> None:
    settings = get_settings()
    engine = create_engine(
        settings.url(migration=True), hide_parameters=True,
        connect_args={"connect_timeout": 3, "read_timeout": 35, "write_timeout": 10},
    )
    lock = sha256(f"testfusion-alembic:{settings.db_name}".encode()).hexdigest()
    try:
        with engine.connect() as connection:
            if connection.scalar(text("SELECT GET_LOCK(:name, 30)"), {"name": lock}) != 1:
                raise RuntimeError("Could not acquire the TestFusion migration lock")
            connection.commit()
            try:
                context.configure(connection=connection, target_metadata=models.Base.metadata, compare_type=True)
                with context.begin_transaction():
                    context.run_migrations()
                connection.commit()
            finally:
                connection.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": lock})
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("TestFusion migrations require a live connection to the dedicated MySQL schema")
else:
    run_online()
