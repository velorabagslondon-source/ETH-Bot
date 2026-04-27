"""
app/database/migrations.py

Database migration utilities.
Simple version-tracked schema migration without Alembic dependency.
For production systems, migrate to Alembic when schema complexity grows.
"""
from __future__ import annotations

from app.database.models import Base
from app.logger import get_logger

log = get_logger("database")


async def run_migrations(engine) -> None:
    """
    Apply all pending schema migrations.
    Currently: create all tables if not existing.
    """
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    log.info("Migrations applied (create_all)")


async def drop_all(engine) -> None:
    """Drop all tables. Use only in tests."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    log.warning("All tables dropped")
