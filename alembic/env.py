import asyncio
from typing import cast

from sqlalchemy.engine import Connection

from alembic import context
from vibecoding.config import Settings
from vibecoding.db import engine_for, metadata


def migrate(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=metadata, compare_server_default=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_online() -> None:
    engine = engine_for(Settings())
    try:
        async with engine.connect() as connection:
            await connection.run_sync(migrate)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    context.configure(dialect_name="postgresql", target_metadata=metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
elif context.config.attributes.get("connection") is not None:
    migrate(cast(Connection, context.config.attributes["connection"]))
else:
    asyncio.run(run_online())
