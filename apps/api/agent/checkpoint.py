"""LangGraph Postgres checkpointer for pause/resume (spec/architecture.md, agent.md; checkpoints kept 7 days).

Needs psycopg 3 (`psycopg[binary,pool]`) and `langgraph-checkpoint-postgres`, imported lazily so importing the app
never needs them. The connection must be DIRECT or SESSION-mode: the Supabase TRANSACTION pooler (port 6543)
breaks the checkpointer (prepared statements and pipeline mode), so `chat_config.checkpoint_dsn()` refuses it.
Configure with CHECKPOINT_DATABASE_URL (falls back to DATABASE_URL only when that is not a transaction pooler).

The checkpoint tables are created by a separate manual step (spec/data.md deployment order):
`python -m agent.checkpoint setup` (run from apps/api, with CHECKPOINT_DATABASE_URL set). The API never creates
tables on its own, and building the checkpointer opens no connection until the first turn that needs it.
"""
from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any, Callable, List, Optional

from . import chat_config

logger = logging.getLogger(__name__)


class CheckpointerUnavailable(Exception):
    """No usable checkpoint connection (not configured, pooler refused, or the packages are missing)."""


class CheckpointDeleteError(Exception):
    """Checkpoint rows could not be deleted or listed (anything other than 'the checkpoint tables do not exist yet')."""


CHECKPOINT_TABLES = ("checkpoint_writes", "checkpoint_blobs", "checkpoints")
UNDEFINED_TABLE = "42P01"


def _is_missing_table(e: Exception) -> bool:
    return getattr(e, "sqlstate", None) == UNDEFINED_TABLE or type(e).__name__ == "UndefinedTable"


class CheckpointAdmin:
    """Synchronous delete and idle-listing on the CHECKPOINT connection (the one the saver uses), not on the main
    database session. The only failure swallowed is 'table does not exist' (nothing was ever created, so nothing to
    delete); a connection error, permission error or anything else raises CheckpointDeleteError. With no checkpoint
    connection configured the stream endpoint answers 503, so no checkpoint can exist and there is nothing to delete.
    `connect` is injectable for tests; the default is psycopg 3."""

    def __init__(self, dsn: Optional[str] = None, connect: Optional[Callable[[str], Any]] = None):
        self._dsn, self._connect = dsn, connect

    def _open(self):
        dsn = self._dsn or chat_config.checkpoint_dsn()
        if not dsn:
            return None
        if self._connect is not None:
            return self._connect(dsn)
        try:
            import psycopg
        except ImportError:
            raise CheckpointDeleteError("psycopg is not installed")
        return psycopg.connect(dsn, autocommit=True, prepare_threshold=0, connect_timeout=5)

    def delete_threads(self, thread_ids) -> None:
        ids = [str(t) for t in thread_ids]
        if not ids:
            return
        try:
            conn = self._open()
            if conn is None:
                return
            with conn:
                for table in CHECKPOINT_TABLES:
                    try:
                        conn.execute(f"DELETE FROM {table} WHERE thread_id = ANY(%s)", (ids,))
                    except Exception as e:   # noqa: BLE001
                        if not _is_missing_table(e):
                            raise
                        logger.warning("checkpoint table %s does not exist; nothing to delete", table)
        except CheckpointDeleteError:
            raise
        except Exception as e:   # noqa: BLE001
            raise CheckpointDeleteError(type(e).__name__)

    def stale_thread_ids(self, cutoff) -> List[str]:
        """Thread ids whose newest checkpoint is older than `cutoff`."""
        try:
            conn = self._open()
            if conn is None:
                return []
            with conn:
                try:
                    cur = conn.execute("SELECT thread_id FROM checkpoints GROUP BY thread_id "
                                       "HAVING max((checkpoint->>'ts')::timestamptz) < %s", (cutoff,))
                    return [str(r[0]) for r in cur.fetchall()]
                except Exception as e:   # noqa: BLE001
                    if not _is_missing_table(e):
                        raise
                    logger.warning("checkpoint tables do not exist; nothing to clean up")
                    return []
        except CheckpointDeleteError:
            raise
        except Exception as e:   # noqa: BLE001
            raise CheckpointDeleteError(type(e).__name__)


class LazyPostgresCheckpointer:
    """Builds the pool and the saver on first use (so startup is offline). `get()` returns an AsyncPostgresSaver."""

    def __init__(self, dsn: Optional[str] = None, max_size: int = 5):
        self._dsn = dsn
        self._max_size = max_size
        self._saver: Any = None
        self._pool: Any = None
        self._lock = asyncio.Lock()

    def configured(self) -> bool:
        return bool(self._dsn or chat_config.checkpoint_dsn())

    async def get(self) -> Any:
        if self._saver is not None:
            return self._saver
        async with self._lock:
            if self._saver is not None:
                return self._saver
            dsn = self._dsn or chat_config.checkpoint_dsn()
            if not dsn:
                raise CheckpointerUnavailable("CHECKPOINT_DATABASE_URL is not set (or points at a transaction pooler)")
            try:
                from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
                from psycopg.rows import dict_row
                from psycopg_pool import AsyncConnectionPool
            except ImportError as e:
                raise CheckpointerUnavailable(f"checkpoint packages are not installed ({type(e).__name__})")
            pool = AsyncConnectionPool(conninfo=dsn, max_size=self._max_size, open=False,
                                       kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
            await pool.open()
            self._pool, self._saver = pool, AsyncPostgresSaver(pool)
            return self._saver

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = self._saver = None


def make_lazy_saver(cp: LazyPostgresCheckpointer) -> Any:
    """A BaseCheckpointSaver that forwards every call to the real saver, built on first use. This lets the graph be
    compiled at startup without opening a database connection. Only the async methods exist (the agent is async)."""
    from langgraph.checkpoint.base import BaseCheckpointSaver

    class LazyCheckpointSaver(BaseCheckpointSaver):
        async def aget_tuple(self, config):
            return await (await cp.get()).aget_tuple(config)

        async def alist(self, config, *, filter=None, before=None, limit=None):
            async for item in (await cp.get()).alist(config, filter=filter, before=before, limit=limit):
                yield item

        async def aput(self, config, checkpoint, metadata, new_versions):
            return await (await cp.get()).aput(config, checkpoint, metadata, new_versions)

        async def aput_writes(self, config, writes, task_id, task_path=""):
            return await (await cp.get()).aput_writes(config, writes, task_id, task_path)

        async def adelete_thread(self, thread_id):
            return await (await cp.get()).adelete_thread(thread_id)

    return LazyCheckpointSaver()


async def setup_tables(dsn: Optional[str] = None) -> None:
    """The manual setup step: creates LangGraph's checkpoint tables (idempotent)."""
    cp = LazyPostgresCheckpointer(dsn)
    saver = await cp.get()
    await saver.setup()
    await cp.close()


if __name__ == "__main__":      # python -m agent.checkpoint setup
    from dotenv import load_dotenv
    load_dotenv()
    if len(sys.argv) == 2 and sys.argv[1] == "setup":
        try:
            asyncio.run(setup_tables())
        except CheckpointerUnavailable as e:
            print(f"cannot set up the checkpoint tables: {e}")
            sys.exit(1)
        print("checkpoint tables are ready")
    else:
        print("usage: python -m agent.checkpoint setup")
        sys.exit(2)
