from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Callable
import asyncio
import threading
from contextlib import asynccontextmanager

from core.db import get_conn_ctx, _get_db_type, DictCursor
from core.logging_utils import log_error, log_info, log_debug, log_warning
from core.core_initializer import register_plugin
from core.user_utils import get_user_display_name, get_user_usertag
from core.bio_people import is_private


# Injection priority for participant bios
INJECTION_PRIORITY = 5  # Medium priority - keep essential participant info

# Global flag to track if table has been initialized
_table_initialized = False
_table_lock = threading.Lock()


def _requester_id(message: Any) -> str:
    """Id of whoever sent ``message`` (empty when it cannot be told)."""
    sender = getattr(message, "from_user", None)
    return str(getattr(sender, "id", "") or "")


def register_injection_priority():
    """Register this component's injection priority."""
    log_info(f"[bio_manager] Registered injection priority: {INJECTION_PRIORITY}")
    return INJECTION_PRIORITY


# Register priority when module is loaded
register_injection_priority()


@asynccontextmanager
async def get_db():
    """Context manager for MariaDB database connections."""
    async with get_conn_ctx() as conn:
        log_debug("[bio_manager] Opened database connection")
        try:
            yield conn
        except Exception as e:
            log_error(f"[bio_manager] Database error: {e}")
            raise
        finally:
            log_debug("[bio_manager] Connection released")


JSON_LIST_FIELDS = {"known_as", "likes", "not_likes", "past_events", "social_accounts"}
JSON_DICT_FIELDS = {"contacts"}

VALID_BIO_FIELDS = {
    "known_as",
    "likes",
    "not_likes",
    "information",
    "past_events",
    "feelings",
    "contacts",
    "social_accounts",
    "privacy",
    "created_at",
    "last_accessed",
    "user_name",
}

DEFAULTS = {
    "known_as": [],
    "likes": [],
    "not_likes": [],
    "information": "",
    "past_events": [],
    "feelings": [],
    "contacts": {},
    "social_accounts": [],  # Changed from {} to []
    "privacy": "default",
    "user_name": None,  # Default primary name is None until set
    "created_at": "",
    "last_accessed": "",
}


async def init_bio_table():
    """Initialize the bio table if it doesn't exist and ensure all required columns are present."""
    async with get_db() as conn:
        cursor = await conn.cursor()

        # Create base table
        await cursor.execute("""
            CREATE TABLE IF NOT EXISTS bio (
                id VARCHAR(255) PRIMARY KEY,
                known_as TEXT DEFAULT '[]',
                likes TEXT DEFAULT '[]',
                not_likes TEXT DEFAULT '[]',
                information TEXT DEFAULT '',
                past_events TEXT DEFAULT '[]',
                feelings TEXT DEFAULT '[]',
                contacts TEXT DEFAULT '{}',
                social_accounts TEXT DEFAULT '[]',
                privacy TEXT DEFAULT 'default',
                created_at VARCHAR(50),
                last_accessed VARCHAR(50)
            )
        """)

        # Check and add missing columns on-demand
        is_postgres = _get_db_type() == "postgres"
        if is_postgres:
            await cursor.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'bio'"
            )
        else:
            await cursor.execute("SHOW COLUMNS FROM bio")
        existing_columns = {row[0] for row in await cursor.fetchall()}

        # Add last_update column if missing
        if "last_update" not in existing_columns:
            try:
                await cursor.execute(
                    "ALTER TABLE bio ADD COLUMN last_update TIMESTAMP DEFAULT CURRENT_TIMESTAMP"
                )
                log_info("[bio_manager] Added last_update column to bio table")
            except Exception as e:
                log_warning(f"[bio_manager] Could not add last_update column: {e}")

        # Add update_count column if missing
        if "update_count" not in existing_columns:
            try:
                await cursor.execute(
                    "ALTER TABLE bio ADD COLUMN update_count INT DEFAULT 0"
                )
                log_info("[bio_manager] Added update_count column to bio table")
            except Exception as e:
                log_warning(f"[bio_manager] Could not add update_count column: {e}")

        # Add user_name column if missing
        if "user_name" not in existing_columns:
            try:
                await cursor.execute(
                    "ALTER TABLE bio ADD COLUMN user_name VARCHAR(255)"
                )
                log_info("[bio_manager] Added user_name column to bio table")
            except Exception as e:
                log_warning(f"[bio_manager] Could not add user_name column: {e}")

        await conn.commit()
        log_info("[bio_manager] Bio table initialized and updated")


def _run(coro):
    """Run a coroutine safely even if an event loop is already running.

    IMPORTANT: never call this from the event-loop thread itself. When the loop
    is running AND the caller is the loop thread, ``run_coroutine_threadsafe(
    ...).result()`` schedules the coroutine on the very loop that is blocked
    waiting for it, deadlocking until the 30s timeout (see
    docs/database_connection_management.rst). Prefer the async helpers
    (``_get_bio_light_async``, ``_get_bio_full_async``, ``_update_bio_fields_async``)
    from async code instead.
    """
    try:
        # Log the coroutine name for debugging timeouts
        coro_name = coro.__name__ if hasattr(coro, "__name__") else str(coro)
        log_debug(f"[bio_manager] _run called with: {coro_name}")

        loop = asyncio.get_event_loop()
        if loop.is_running():
            try:
                # If the caller IS the loop thread, run_coroutine_threadsafe
                # would deadlock (the loop is blocked in .result() and can never
                # execute the scheduled coroutine). Run it in a fresh loop on a
                # worker thread instead, mirroring the no-loop fallback below.
                if asyncio.get_running_loop() is loop:
                    log_debug(
                        f"[bio_manager] _run on loop thread; delegating to worker thread for: {coro_name}"
                    )
                    import concurrent.futures

                    with concurrent.futures.ThreadPoolExecutor(
                        max_workers=1, thread_name_prefix="bio_manager_run"
                    ) as ex:
                        return ex.submit(asyncio.run, coro).result(timeout=30.0)
            except RuntimeError:
                pass
            # We're in async context on another thread, use run_coroutine_threadsafe
            log_debug(f"[bio_manager] Using run_coroutine_threadsafe for: {coro_name}")
            result = asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=30.0)
            log_debug(f"[bio_manager] _run completed successfully for: {coro_name}")
            return result
        else:
            # Event loop exists but not running, use run_until_complete
            return loop.run_until_complete(coro)
    except RuntimeError:
        # No event loop at all - this is the only safe place to use asyncio.run()
        return asyncio.run(coro)
    except Exception as e:
        import traceback

        log_error(
            f"[bio_manager] Error in _run: {type(e).__name__}: {e} "
            f"(coroutine={getattr(coro, '__name__', str(coro))})"
        )
        log_debug(f"[bio_manager] Traceback: {traceback.format_exc()}")
        return None


async def _execute(query: str, params: tuple = ()) -> None:
    async with get_conn_ctx() as conn:
        async with conn.cursor() as cur:
            await cur.execute(query, params)


async def _fetchone(query: str, params: tuple = ()):
    async with get_conn_ctx() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(query, params)
            return await cur.fetchone()


def _ensure_table() -> None:
    """Create the bio table if it doesn't exist."""
    global _table_initialized

    # Fast path: if already initialized, skip DB call
    if _table_initialized:
        return

    # Slow path: check and initialize with lock
    with _table_lock:
        # Double-check after acquiring lock
        if _table_initialized:
            return

        _run(init_bio_table())
        _table_initialized = True
        log_debug("[bio_manager] Table initialization completed and cached")


async def _ensure_table_async() -> None:
    """Create the bio table if it doesn't exist (async, loop-safe).

    Mirrors ``_ensure_table`` but never goes through the ``_run`` bridge, so it
    is safe to call from the event-loop thread (``_run``'s
    ``run_coroutine_threadsafe().result()`` deadlocks when the loop is already
    running, see docs/database_connection_management.rst).
    """
    global _table_initialized

    # Fast path: if already initialized, skip DB call
    if _table_initialized:
        return

    # Slow path: check and initialize with lock
    with _table_lock:
        # Double-check after acquiring lock
        if _table_initialized:
            return

        await init_bio_table()
        _table_initialized = True
        log_debug("[bio_manager] Table initialization completed and cached (async)")


async def _ensure_user_exists_async(user_id: str) -> None:
    """Create an empty bio entry if the user is missing (async, loop-safe)."""
    await _ensure_table_async()
    row = await _fetchone("SELECT 1 FROM bio WHERE id=%s", (user_id,))
    if not row:
        now = datetime.utcnow().isoformat()

        # Try with all columns first, fallback to basic columns if some are missing
        try:
            await _execute(
                """
                INSERT INTO bio (
                    id, known_as, likes, not_likes, information,
                    past_events, feelings, contacts, social_accounts,
                    privacy, created_at, last_accessed, last_update, update_count
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    user_id,
                    json.dumps([]),
                    json.dumps([]),
                    json.dumps([]),
                    "",
                    json.dumps([]),
                    json.dumps([]),
                    json.dumps({}),
                    json.dumps([]),  # social_accounts should be list
                    "default",
                    now,
                    now,
                    now,  # last_update
                    0,  # update_count
                ),
            )
        except Exception as e:
            # Fallback to basic columns only
            log_warning(f"[bio_manager] Full insert failed ({e}), trying basic columns")
            try:
                await _execute(
                    """
                    INSERT INTO bio (
                        id, known_as, likes, not_likes, information,
                        past_events, feelings, contacts, social_accounts,
                        privacy, created_at, last_accessed
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        user_id,
                        json.dumps([]),
                        json.dumps([]),
                        json.dumps([]),
                        "",
                        json.dumps([]),
                        json.dumps([]),
                        json.dumps({}),
                        json.dumps([]),
                        "default",
                        now,
                        now,
                    ),
                )
                log_info(f"[bio_manager] Created basic bio entry for {user_id}")
            except Exception as e2:
                log_error(
                    f"[bio_manager] Failed to create bio entry for {user_id}: {e2}"
                )
                raise


def _ensure_user_exists(user_id: str) -> None:
    """Create an empty bio entry if the user is missing."""
    _ensure_table()
    row = _run(_fetchone("SELECT 1 FROM bio WHERE id=%s", (user_id,)))
    if not row:
        now = datetime.utcnow().isoformat()

        # Try with all columns first, fallback to basic columns if some are missing
        try:
            _run(
                _execute(
                    """
                    INSERT INTO bio (
                        id, known_as, likes, not_likes, information,
                        past_events, feelings, contacts, social_accounts,
                        privacy, created_at, last_accessed, last_update, update_count
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        user_id,
                        json.dumps([]),
                        json.dumps([]),
                        json.dumps([]),
                        "",
                        json.dumps([]),
                        json.dumps([]),
                        json.dumps({}),
                        json.dumps([]),  # social_accounts should be list
                        "default",
                        now,
                        now,
                        now,  # last_update
                        0,  # update_count
                    ),
                )
            )
        except Exception as e:
            # Fallback to basic columns only
            log_warning(f"[bio_manager] Full insert failed ({e}), trying basic columns")
            try:
                _run(
                    _execute(
                        """
                        INSERT INTO bio (
                            id, known_as, likes, not_likes, information,
                            past_events, feelings, contacts, social_accounts,
                            privacy, created_at, last_accessed
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            user_id,
                            json.dumps([]),
                            json.dumps([]),
                            json.dumps([]),
                            "",
                            json.dumps([]),
                            json.dumps([]),
                            json.dumps({}),
                            json.dumps([]),
                            "default",
                            now,
                            now,
                        ),
                    )
                )
                log_info(f"[bio_manager] Created basic bio entry for {user_id}")
            except Exception as e2:
                log_error(
                    f"[bio_manager] Failed to create bio entry for {user_id}: {e2}"
                )
                raise


def _load_json_field(value: str | None, key: str, default: Any) -> Any:
    """Safely deserialize a JSON field."""
    if not value:
        return default
    try:
        return json.loads(value)
    except Exception as e:  # pragma: no cover - corruption
        log_error(f"[bio_manager] Failed to decode {key}: {e}")
        return default


def _save_json_field(user_id: str, key: str, value: Any) -> None:
    """Serialize and store a JSON field."""
    if key not in VALID_BIO_FIELDS:
        log_error(f"[bio_manager] Invalid field name: {key}")
        return

    # Ensure value is not None and can be serialized
    if value is None:
        value = DEFAULTS.get(key, "")

    try:
        json_value = json.dumps(value)
    except (TypeError, ValueError) as e:
        log_error(f"[bio_manager] Failed to serialize {key}: {e}")
        return

    # Use parameterized query to prevent SQL injection
    query = "UPDATE bio SET {}=%s WHERE id=%s".format(key)
    _run(_execute(query, (json_value, user_id)))


def _merge_nested_dicts(original: dict, updates: dict) -> dict:
    """Recursively merge dictionaries, concatenating lists without duplicates."""
    for k, v in updates.items():
        if k in original:
            old = original[k]
            if isinstance(old, dict) and isinstance(v, dict):
                original[k] = _merge_nested_dicts(old, v)
            elif isinstance(old, list) and isinstance(v, list):
                unique = {json.dumps(x) for x in old + v}
                original[k] = [json.loads(x) for x in unique]
            else:
                original[k] = v
        else:
            original[k] = v
    return original


def _update_json_field(user_id: str, key: str, update_fn: Callable[[Any], Any]) -> None:
    if key not in VALID_BIO_FIELDS:
        log_error(f"[bio_manager] Invalid field name: {key}")
        return

    _ensure_user_exists(user_id)
    # Use parameterized query to prevent SQL injection
    query = "SELECT {} FROM bio WHERE id=%s".format(key)
    row = _run(_fetchone(query, (user_id,)))
    current = _load_json_field(row.get(key), key, DEFAULTS.get(key))

    try:
        updated = update_fn(current)
        # Ensure updated value is not None and can be serialized
        if updated is None:
            updated = DEFAULTS.get(key, "")

        try:
            json.dumps(updated)  # serializability check only
        except (TypeError, ValueError) as e:
            log_error(f"[bio_manager] Failed to serialize updated {key}: {e}")
            return

        _save_json_field(user_id, key, updated)
    except Exception as e:  # pragma: no cover - logic error
        log_error(f"[bio_manager] Error updating {key}: {e}")
        return


async def _get_bio_light_async(user_id: str) -> dict:
    """Async version of get_bio_light - returns a lightweight bio for the user."""
    try:
        row = await _fetchone(
            "SELECT known_as, likes, not_likes, feelings, information, privacy "
            "FROM bio WHERE id=%s",
            (user_id,),
        )
        if not row:
            return {}

        result = {
            "known_as": _load_json_field(
                row.get("known_as"), "known_as", DEFAULTS["known_as"]
            ),
            "likes": _load_json_field(row.get("likes"), "likes", DEFAULTS["likes"]),
            "not_likes": _load_json_field(
                row.get("not_likes"), "not_likes", DEFAULTS["not_likes"]
            ),
            "feelings": _load_json_field(
                row.get("feelings"), "feelings", DEFAULTS["feelings"]
            ),
            "information": row.get("information") or "",
            "privacy": row.get("privacy") or "default",
        }

        # Ensure all expected fields exist and are of correct types
        if not isinstance(result.get("known_as"), list):
            result["known_as"] = DEFAULTS["known_as"]
        if not isinstance(result.get("likes"), list):
            result["likes"] = DEFAULTS["likes"]
        if not isinstance(result.get("not_likes"), list):
            result["not_likes"] = DEFAULTS["not_likes"]
        if not isinstance(result.get("feelings"), list):
            result["feelings"] = DEFAULTS["feelings"]
        if not isinstance(result.get("information"), str):
            result["information"] = ""

        return result
    except Exception as e:
        log_error(
            f"[bio_manager] Error in _get_bio_light_async for user {user_id}: {e}"
        )
        return {}


def get_bio_light(user_id: str) -> dict:
    """Return a lightweight bio for the user (sync wrapper)."""
    try:
        _ensure_table()
        row = _run(
            _fetchone(
                "SELECT known_as, likes, not_likes, feelings, information FROM bio WHERE id=%s",
                (user_id,),
            )
        )
        if not row:
            return {}

        result = {
            "known_as": _load_json_field(
                row.get("known_as"), "known_as", DEFAULTS["known_as"]
            ),
            "likes": _load_json_field(row.get("likes"), "likes", DEFAULTS["likes"]),
            "not_likes": _load_json_field(
                row.get("not_likes"), "not_likes", DEFAULTS["not_likes"]
            ),
            "feelings": _load_json_field(
                row.get("feelings"), "feelings", DEFAULTS["feelings"]
            ),
            "information": row.get("information") or "",
        }

        # Ensure all expected fields exist and are of correct types
        if not isinstance(result.get("known_as"), list):
            result["known_as"] = DEFAULTS["known_as"]
        if not isinstance(result.get("likes"), list):
            result["likes"] = DEFAULTS["likes"]
        if not isinstance(result.get("not_likes"), list):
            result["not_likes"] = DEFAULTS["not_likes"]
        if not isinstance(result.get("feelings"), list):
            result["feelings"] = DEFAULTS["feelings"]
        if not isinstance(result.get("information"), str):
            result["information"] = ""

        return result
    except Exception as e:
        log_error(f"[bio_manager] Error in get_bio_light for user {user_id}: {e}")
        return {}


def get_bio_full(user_id: str) -> dict:
    """Return the full bio for the user."""
    _ensure_table()
    row = _run(_fetchone("SELECT * FROM bio WHERE id=%s", (user_id,)))
    if not row:
        return {}
    result = {"id": row.get("id"), "information": row.get("information") or ""}
    for key in JSON_LIST_FIELDS | JSON_DICT_FIELDS:
        result[key] = _load_json_field(row.get(key), key, DEFAULTS[key])
    result["privacy"] = row.get("privacy") or "default"
    result["created_at"] = row.get("created_at") or ""
    result["last_accessed"] = row.get("last_accessed") or ""
    result["last_update"] = row.get("last_update") or ""
    result["update_count"] = row.get("update_count") or 0
    return result


async def _get_bio_full_async(user_id: str) -> dict:
    """Async version of get_bio_full - returns the full bio for the user.

    Loop-safe: never uses the ``_run`` bridge (see docs/database_connection_management.rst).
    """
    try:
        row = await _fetchone("SELECT * FROM bio WHERE id=%s", (user_id,))
        if not row:
            return {}
        result = {"id": row.get("id"), "information": row.get("information") or ""}
        for key in JSON_LIST_FIELDS | JSON_DICT_FIELDS:
            result[key] = _load_json_field(row.get(key), key, DEFAULTS[key])
        result["privacy"] = row.get("privacy") or "default"
        result["created_at"] = row.get("created_at") or ""
        result["last_accessed"] = row.get("last_accessed") or ""
        result["last_update"] = row.get("last_update") or ""
        result["update_count"] = row.get("update_count") or 0
        return result
    except Exception as e:
        log_error(f"[bio_manager] Error in _get_bio_full_async for user {user_id}: {e}")
        return {}


def _validate_bio_consistency(existing_bio: dict, updates: dict) -> tuple[bool, str]:
    """Validate bio updates for consistency with existing data."""
    # Check age consistency
    if "information" in updates:
        new_info = updates["information"].lower()
        existing_info = existing_bio.get("information", "").lower()

        # Check for contradictory age information
        import re

        age_pattern = r"(\d{1,3})\s*(?:anni?|years?|old)"
        new_ages = re.findall(age_pattern, new_info)
        existing_ages = re.findall(age_pattern, existing_info)

        if new_ages and existing_ages:
            new_age = int(new_ages[0])
            existing_age = int(existing_ages[0])
            if abs(new_age - existing_age) > 10:  # Age difference too large
                return False, f"Age inconsistency detected: {existing_age} vs {new_age}"

    # Check name consistency
    if "known_as" in updates and existing_bio.get("known_as"):
        new_names = set(updates["known_as"])
        existing_names = set(existing_bio["known_as"])
        if new_names and existing_names and not new_names.intersection(existing_names):
            return False, "Name inconsistency: no matching names with existing bio"

    # Check location consistency (if mentioned in information)
    if "information" in updates:
        new_info = updates["information"].lower()
        existing_info = existing_bio.get("information", "").lower()

        # Extract locations (simple heuristic)
        locations = [
            "tokyo",
            "japan",
            "osaka",
            "kyoto",
            "kizugawa",
            "italy",
            "rome",
            "milan",
        ]
        new_locations = [loc for loc in locations if loc in new_info]
        existing_locations = [loc for loc in locations if loc in existing_info]

        if new_locations and existing_locations:
            if not set(new_locations).intersection(set(existing_locations)):
                return (
                    False,
                    f"Location inconsistency: {existing_locations} vs {new_locations}",
                )

    return True, ""


def _check_update_limits(user_id: str, updates: dict) -> tuple[bool, str]:
    """Check update frequency and amplitude limits."""
    try:
        # Get current bio data including update tracking
        current = get_bio_full(user_id)
        last_update_str = current.get("last_update", "")
        update_count = current.get("update_count", 0)

        # Parse last update time
        if last_update_str:
            try:
                last_update = datetime.fromisoformat(
                    last_update_str.replace("Z", "+00:00")
                )
            except Exception:
                last_update = datetime.utcnow() - timedelta(
                    hours=2
                )  # Default to 2 hours ago
        else:
            last_update = datetime.utcnow() - timedelta(hours=2)

        now = datetime.utcnow()

        # Frequency check: minimum 1 hour between updates
        if (now - last_update) < timedelta(hours=1):
            return (
                False,
                "Updates too frequent. Please wait at least 1 hour between updates.",
            )

        # Amplitude check: maximum 3 fields per update
        if len(updates) > 3:
            return (
                False,
                f"Too many fields updated at once ({len(updates)}). Maximum 3 fields per update.",
            )

        # Daily limit: maximum 50 updates per day
        if update_count >= 50 and (now - last_update) < timedelta(days=1):
            return False, "Daily update limit reached (50 updates per day)."

        return True, ""

    except Exception as e:
        log_warning(f"[bio] Error checking update limits: {e}")
        return True, ""  # Allow update on error to avoid blocking legitimate updates


async def _check_update_limits_async(user_id: str, updates: dict) -> tuple[bool, str]:
    """Async, loop-safe version of _check_update_limits."""
    try:
        # Get current bio data including update tracking
        current = await _get_bio_full_async(user_id)
        last_update_str = current.get("last_update", "")
        update_count = current.get("update_count", 0)

        # Parse last update time
        if last_update_str:
            try:
                last_update = datetime.fromisoformat(
                    last_update_str.replace("Z", "+00:00")
                )
            except Exception:
                last_update = datetime.utcnow() - timedelta(
                    hours=2
                )  # Default to 2 hours ago
        else:
            last_update = datetime.utcnow() - timedelta(hours=2)

        now = datetime.utcnow()

        # Frequency check: minimum 1 hour between updates
        if (now - last_update) < timedelta(hours=1):
            return (
                False,
                "Updates too frequent. Please wait at least 1 hour between updates.",
            )

        # Amplitude check: maximum 3 fields per update
        if len(updates) > 3:
            return (
                False,
                f"Too many fields updated at once ({len(updates)}). Maximum 3 fields per update.",
            )

        # Daily limit: maximum 50 updates per day
        if update_count >= 50 and (now - last_update) < timedelta(days=1):
            return False, "Daily update limit reached (50 updates per day)."

        return True, ""

    except Exception as e:
        log_warning(f"[bio] Error checking update limits: {e}")
        return True, ""  # Allow update on error to avoid blocking legitimate updates


def update_bio_fields(user_id: str, updates: dict) -> None:
    """Safely update multiple fields in the user's bio, preserving existing values."""

    if not updates:
        return

    # Validate update limits
    limits_ok, limit_msg = _check_update_limits(user_id, updates)
    if not limits_ok:
        log_warning(f"[bio] Update rejected for user {user_id}: {limit_msg}")
        raise ValueError(f"Bio update rejected: {limit_msg}")

    _ensure_user_exists(user_id)
    current = get_bio_full(user_id)

    # Validate consistency
    consistency_ok, consistency_msg = _validate_bio_consistency(current, updates)
    if not consistency_ok:
        log_warning(f"[bio] Inconsistent update for user {user_id}: {consistency_msg}")
        raise ValueError(f"Bio update rejected: {consistency_msg}")

    merged: dict[str, Any] = {}

    for field in VALID_BIO_FIELDS:
        old_val = current.get(field)
        new_val = updates.get(field)

        if isinstance(old_val, str) and field not in [
            "information",
            "privacy",
            "user_name",
        ]:
            try:
                old_val = json.loads(old_val)
            except Exception:
                old_val = []

        if new_val is None:
            merged[field] = old_val
            continue

        log_debug(f"[bio] Merging field '{field}': old={old_val}, new={new_val}")

        if isinstance(old_val, list) and isinstance(new_val, list):
            unique = {json.dumps(x) for x in old_val + new_val}
            merged[field] = [json.loads(x) for x in unique]
            log_debug(f"[bio] Merged list for '{field}': {merged[field]}")
        elif isinstance(old_val, dict) and isinstance(new_val, dict):
            merged[field] = _merge_nested_dicts(old_val, new_val)
        else:
            merged[field] = new_val
            log_debug(f"[bio] Direct assignment for '{field}': {merged[field]}")

    # Update tracking fields
    now = datetime.utcnow().isoformat()
    merged["last_update"] = now
    merged["update_count"] = (
        current.get("update_count", 0) + 1
    ) % 6  # Reset after 5 updates

    # Try to update with all fields, fallback to basic fields if some columns are missing
    is_postgres = _get_db_type() == "postgres"
    try:
        if is_postgres:
            query = """
                INSERT INTO bio (
                    id, known_as, likes, not_likes, information,
                    past_events, feelings, contacts, social_accounts,
                    privacy, created_at, last_accessed, last_update, update_count
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    known_as = EXCLUDED.known_as,
                    likes = EXCLUDED.likes,
                    not_likes = EXCLUDED.not_likes,
                    information = EXCLUDED.information,
                    past_events = EXCLUDED.past_events,
                    feelings = EXCLUDED.feelings,
                    contacts = EXCLUDED.contacts,
                    social_accounts = EXCLUDED.social_accounts,
                    privacy = EXCLUDED.privacy,
                    created_at = EXCLUDED.created_at,
                    last_accessed = EXCLUDED.last_accessed,
                    last_update = EXCLUDED.last_update,
                    update_count = EXCLUDED.update_count
            """
        else:
            query = """
                REPLACE INTO bio (
                    id, known_as, likes, not_likes, information,
                    past_events, feelings, contacts, social_accounts,
                    privacy, created_at, last_accessed, last_update, update_count
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """
        _run(
            _execute(
                query,
                (
                    user_id,
                    json.dumps(merged.get("known_as") or []),
                    json.dumps(merged.get("likes") or []),
                    json.dumps(merged.get("not_likes") or []),
                    str(merged.get("information") or ""),
                    json.dumps(merged.get("past_events") or []),
                    json.dumps(merged.get("feelings") or []),
                    json.dumps(merged.get("contacts") or {}),
                    json.dumps(merged.get("social_accounts") or []),
                    merged.get("privacy") or "default",
                    str(merged.get("created_at") or datetime.utcnow().isoformat()),
                    str(merged.get("last_accessed") or datetime.utcnow().isoformat()),
                    merged.get("last_update"),
                    merged.get("update_count"),
                ),
            )
        )
    except Exception as e:
        # Fallback to basic columns only
        log_warning(f"[bio_manager] Full replace failed ({e}), trying basic columns")
        if is_postgres:
            fallback_query = """
                INSERT INTO bio (
                    id, known_as, likes, not_likes, information,
                    past_events, feelings, contacts, social_accounts,
                    privacy, created_at, last_accessed
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    known_as = EXCLUDED.known_as,
                    likes = EXCLUDED.likes,
                    not_likes = EXCLUDED.not_likes,
                    information = EXCLUDED.information,
                    past_events = EXCLUDED.past_events,
                    feelings = EXCLUDED.feelings,
                    contacts = EXCLUDED.contacts,
                    social_accounts = EXCLUDED.social_accounts,
                    privacy = EXCLUDED.privacy,
                    created_at = EXCLUDED.created_at,
                    last_accessed = EXCLUDED.last_accessed
            """
        else:
            fallback_query = """
                REPLACE INTO bio (
                    id, known_as, likes, not_likes, information,
                    past_events, feelings, contacts, social_accounts,
                    privacy, created_at, last_accessed
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """
        _run(
            _execute(
                fallback_query,
                (
                    user_id,
                    json.dumps(merged.get("known_as") or []),
                    json.dumps(merged.get("likes") or []),
                    json.dumps(merged.get("not_likes") or []),
                    str(merged.get("information") or ""),
                    json.dumps(merged.get("past_events") or []),
                    json.dumps(merged.get("feelings") or []),
                    json.dumps(merged.get("contacts") or {}),
                    json.dumps(merged.get("social_accounts") or []),
                    merged.get("privacy") or "default",
                    str(merged.get("created_at") or datetime.utcnow().isoformat()),
                    str(merged.get("last_accessed") or datetime.utcnow().isoformat()),
                ),
            )
        )


async def _update_last_accessed_async(user_id: str, timestamp: str) -> None:
    """Async version to update last_accessed field without blocking."""
    try:
        await _execute(
            "UPDATE bio SET last_accessed = %s WHERE id = %s", (timestamp, user_id)
        )
    except Exception as e:
        log_warning(
            f"[bio_manager] Failed to update last_accessed for user {user_id}: {e}"
        )


# Pseudo-users the system speaks as (internal beats, the web-search delivery): they
# have no name worth keeping on a profile.
_INTERNAL_SENDER_IDS = frozenset({"-1", "0", "0.0"})


async def _remember_display_name_async(user_id: str, display_name: Any) -> None:
    """Keep the platform's display name of a person on a profile that has none.

    Every message carries the sender's name, but a profile used to get a name only
    if the model chose to write one with ``bio_update``, and it never did: all 111
    profiles on the live store were nameless, so the People tab listed everybody
    as unnamed. The name the platform reports is stored once, when the profile has
    no name; a name the person or the model has set is never overwritten.
    """
    clean = " ".join(str(display_name or "").split())[:255]
    if not clean or str(user_id) in _INTERNAL_SENDER_IDS:
        return
    try:
        await _execute(
            "UPDATE bio SET user_name = %s WHERE id = %s "
            "AND (user_name IS NULL OR user_name = '')",
            (clean, str(user_id)),
        )
    except Exception as e:
        log_warning(f"[bio_manager] Failed to store the name of user {user_id}: {e}")


async def _update_bio_fields_async(user_id: str, updates: dict) -> None:
    """Safely update multiple fields in the user's bio (async, loop-safe).

    Mirrors ``update_bio_fields`` but never uses the ``_run`` bridge, so it is
    safe to call from the event-loop thread (e.g. the Agent Lane action path).
    """

    if not updates:
        return

    # Validate update limits
    limits_ok, limit_msg = await _check_update_limits_async(user_id, updates)
    if not limits_ok:
        log_warning(f"[bio] Update rejected for user {user_id}: {limit_msg}")
        raise ValueError(f"Bio update rejected: {limit_msg}")

    await _ensure_user_exists_async(user_id)
    current = await _get_bio_full_async(user_id)

    # Validate consistency
    consistency_ok, consistency_msg = _validate_bio_consistency(current, updates)
    if not consistency_ok:
        log_warning(f"[bio] Inconsistent update for user {user_id}: {consistency_msg}")
        raise ValueError(f"Bio update rejected: {consistency_msg}")

    merged: dict[str, Any] = {}

    for field in VALID_BIO_FIELDS:
        old_val = current.get(field)
        new_val = updates.get(field)

        if isinstance(old_val, str) and field not in [
            "information",
            "privacy",
            "user_name",
        ]:
            try:
                old_val = json.loads(old_val)
            except Exception:
                old_val = []

        if new_val is None:
            merged[field] = old_val
            continue

        log_debug(f"[bio] Merging field '{field}': old={old_val}, new={new_val}")

        if isinstance(old_val, list) and isinstance(new_val, list):
            unique = {json.dumps(x) for x in old_val + new_val}
            merged[field] = [json.loads(x) for x in unique]
            log_debug(f"[bio] Merged list for '{field}': {merged[field]}")
        elif isinstance(old_val, dict) and isinstance(new_val, dict):
            merged[field] = _merge_nested_dicts(old_val, new_val)
        else:
            merged[field] = new_val
            log_debug(f"[bio] Direct assignment for '{field}': {merged[field]}")

    # Update tracking fields
    now = datetime.utcnow().isoformat()
    merged["last_update"] = now
    merged["update_count"] = (
        current.get("update_count", 0) + 1
    ) % 6  # Reset after 5 updates

    await _store_bio_row(user_id, merged)


async def _store_bio_row(user_id: str, merged: dict[str, Any]) -> None:
    """Write the whole profile row ``merged`` (every field of ``VALID_BIO_FIELDS`` plus the
    ``last_update`` / ``update_count`` clock)."""
    # Try to update with all fields, fallback to basic fields if some columns are missing
    is_postgres = _get_db_type() == "postgres"
    try:
        if is_postgres:
            query = """
                INSERT INTO bio (
                    id, known_as, likes, not_likes, information,
                    past_events, feelings, contacts, social_accounts,
                    privacy, created_at, last_accessed, last_update, update_count
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    known_as = EXCLUDED.known_as,
                    likes = EXCLUDED.likes,
                    not_likes = EXCLUDED.not_likes,
                    information = EXCLUDED.information,
                    past_events = EXCLUDED.past_events,
                    feelings = EXCLUDED.feelings,
                    contacts = EXCLUDED.contacts,
                    social_accounts = EXCLUDED.social_accounts,
                    privacy = EXCLUDED.privacy,
                    created_at = EXCLUDED.created_at,
                    last_accessed = EXCLUDED.last_accessed,
                    last_update = EXCLUDED.last_update,
                    update_count = EXCLUDED.update_count
            """
        else:
            query = """
                REPLACE INTO bio (
                    id, known_as, likes, not_likes, information,
                    past_events, feelings, contacts, social_accounts,
                    privacy, created_at, last_accessed, last_update, update_count
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """
        await _execute(
            query,
            (
                user_id,
                json.dumps(merged.get("known_as") or []),
                json.dumps(merged.get("likes") or []),
                json.dumps(merged.get("not_likes") or []),
                str(merged.get("information") or ""),
                json.dumps(merged.get("past_events") or []),
                json.dumps(merged.get("feelings") or []),
                json.dumps(merged.get("contacts") or {}),
                json.dumps(merged.get("social_accounts") or []),
                merged.get("privacy") or "default",
                str(merged.get("created_at") or datetime.utcnow().isoformat()),
                str(merged.get("last_accessed") or datetime.utcnow().isoformat()),
                merged.get("last_update"),
                merged.get("update_count"),
            ),
        )
    except Exception as e:
        # Fallback to basic columns only
        log_warning(f"[bio_manager] Full replace failed ({e}), trying basic columns")
        if is_postgres:
            fallback_query = """
                INSERT INTO bio (
                    id, known_as, likes, not_likes, information,
                    past_events, feelings, contacts, social_accounts,
                    privacy, created_at, last_accessed
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    known_as = EXCLUDED.known_as,
                    likes = EXCLUDED.likes,
                    not_likes = EXCLUDED.not_likes,
                    information = EXCLUDED.information,
                    past_events = EXCLUDED.past_events,
                    feelings = EXCLUDED.feelings,
                    contacts = EXCLUDED.contacts,
                    social_accounts = EXCLUDED.social_accounts,
                    privacy = EXCLUDED.privacy,
                    created_at = EXCLUDED.created_at,
                    last_accessed = EXCLUDED.last_accessed
            """
        else:
            fallback_query = """
                REPLACE INTO bio (
                    id, known_as, likes, not_likes, information,
                    past_events, feelings, contacts, social_accounts,
                    privacy, created_at, last_accessed
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """
        await _execute(
            fallback_query,
            (
                user_id,
                json.dumps(merged.get("known_as") or []),
                json.dumps(merged.get("likes") or []),
                json.dumps(merged.get("not_likes") or []),
                str(merged.get("information") or ""),
                json.dumps(merged.get("past_events") or []),
                json.dumps(merged.get("feelings") or []),
                json.dumps(merged.get("contacts") or {}),
                json.dumps(merged.get("social_accounts") or []),
                merged.get("privacy") or "default",
                str(merged.get("created_at") or datetime.utcnow().isoformat()),
                str(merged.get("last_accessed") or datetime.utcnow().isoformat()),
            ),
        )


async def replace_bio_fields(user_id: str, fields: dict) -> None:
    """Store ``fields`` as the final value of those profile fields.

    For a writer that has already weighed the new facts against the stored profile (the
    Debrief extractor is shown the profile and reports only what is new): it sends the
    final value of each field it changes, so nothing is merged, and an outdated entry can be
    retired, which a union cannot do. Not the model's ``bio_update``: it carries none of
    that path's guards (the one-hour spacing, the field cap, the consistency check) and it
    leaves ``last_update`` and ``update_count`` alone, so it never locks the persona's own
    ``bio_update`` out.
    """
    unknown = set(fields) - VALID_BIO_FIELDS
    if unknown:
        raise ValueError(f"unknown bio field(s): {sorted(unknown)}")
    if not fields:
        return
    await _ensure_user_exists_async(user_id)
    current = await _get_bio_full_async(user_id)
    merged: dict[str, Any] = {}
    for field in VALID_BIO_FIELDS:
        merged[field] = fields[field] if field in fields else current.get(field)
    merged["last_update"] = current.get("last_update") or None
    merged["update_count"] = current.get("update_count", 0)
    await _store_bio_row(user_id, merged)


def update_bio_fields_auto(user_id: str, updates: dict) -> None:
    """Update bio fields automatically without checking update limits (for system operations like last_accessed)."""
    if not updates:
        return

    _ensure_user_exists(user_id)
    current = get_bio_full(user_id)

    merged: dict[str, Any] = {}

    for field in VALID_BIO_FIELDS:
        old_val = current.get(field)
        new_val = updates.get(field)

        if isinstance(old_val, str) and field not in [
            "information",
            "privacy",
            "user_name",
        ]:
            try:
                old_val = json.loads(old_val)
            except Exception:
                old_val = []

        if new_val is None:
            merged[field] = old_val
        elif field in ["known_as", "likes", "not_likes", "past_events", "feelings"]:
            # List fields: merge without duplicates
            if not isinstance(old_val, list):
                old_val = []
            if not isinstance(new_val, list):
                new_val = [new_val]
            merged[field] = list(set(old_val + new_val))
        elif field in ["contacts", "social_accounts"]:
            # Dict fields: merge
            if not isinstance(old_val, dict):
                old_val = {}
            if not isinstance(new_val, dict):
                new_val = {}
            merged[field] = {**old_val, **new_val}
        else:
            # Other fields: replace
            merged[field] = new_val

    # Preserve creation time and update metadata
    merged["created_at"] = current.get("created_at", datetime.utcnow().isoformat())
    merged["last_update"] = datetime.utcnow().isoformat()

    # Don't increment update_count for automatic updates
    merged["update_count"] = current.get("update_count", 0)

    is_postgres = _get_db_type() == "postgres"
    try:
        if is_postgres:
            query = """
                INSERT INTO bio (
                    id, known_as, likes, not_likes, information,
                    past_events, feelings, contacts, social_accounts,
                    privacy, created_at, last_accessed, last_update, update_count
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    known_as = EXCLUDED.known_as,
                    likes = EXCLUDED.likes,
                    not_likes = EXCLUDED.not_likes,
                    information = EXCLUDED.information,
                    past_events = EXCLUDED.past_events,
                    feelings = EXCLUDED.feelings,
                    contacts = EXCLUDED.contacts,
                    social_accounts = EXCLUDED.social_accounts,
                    privacy = EXCLUDED.privacy,
                    created_at = EXCLUDED.created_at,
                    last_accessed = EXCLUDED.last_accessed,
                    last_update = EXCLUDED.last_update,
                    update_count = EXCLUDED.update_count
            """
        else:
            query = """
                REPLACE INTO bio (
                    id, known_as, likes, not_likes, information,
                    past_events, feelings, contacts, social_accounts,
                    privacy, created_at, last_accessed, last_update, update_count
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """
        _run(
            _execute(
                query,
                (
                    user_id,
                    json.dumps(merged.get("known_as") or []),
                    json.dumps(merged.get("likes") or []),
                    json.dumps(merged.get("not_likes") or []),
                    str(merged.get("information") or ""),
                    json.dumps(merged.get("past_events") or []),
                    json.dumps(merged.get("feelings") or []),
                    json.dumps(merged.get("contacts") or {}),
                    json.dumps(merged.get("social_accounts") or []),
                    merged.get("privacy") or "default",
                    str(merged.get("created_at") or datetime.utcnow().isoformat()),
                    str(merged.get("last_accessed") or datetime.utcnow().isoformat()),
                    merged.get("last_update"),
                    merged.get("update_count"),
                ),
            )
        )
    except Exception as e:
        # Fallback to basic columns only
        log_warning(f"[bio_manager] Auto update failed ({e}), trying basic columns")
        if is_postgres:
            fallback_query = """
                INSERT INTO bio (
                    id, known_as, likes, not_likes, information,
                    past_events, feelings, contacts, social_accounts,
                    privacy, created_at, last_accessed
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    known_as = EXCLUDED.known_as,
                    likes = EXCLUDED.likes,
                    not_likes = EXCLUDED.not_likes,
                    information = EXCLUDED.information,
                    past_events = EXCLUDED.past_events,
                    feelings = EXCLUDED.feelings,
                    contacts = EXCLUDED.contacts,
                    social_accounts = EXCLUDED.social_accounts,
                    privacy = EXCLUDED.privacy,
                    created_at = EXCLUDED.created_at,
                    last_accessed = EXCLUDED.last_accessed
            """
        else:
            fallback_query = """
                REPLACE INTO bio (
                    id, known_as, likes, not_likes, information,
                    past_events, feelings, contacts, social_accounts,
                    privacy, created_at, last_accessed
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """
        _run(
            _execute(
                fallback_query,
                (
                    user_id,
                    json.dumps(merged.get("known_as") or []),
                    json.dumps(merged.get("likes") or []),
                    json.dumps(merged.get("not_likes") or []),
                    str(merged.get("information") or ""),
                    json.dumps(merged.get("past_events") or []),
                    json.dumps(merged.get("feelings") or []),
                    json.dumps(merged.get("contacts") or {}),
                    json.dumps(merged.get("social_accounts") or []),
                    merged.get("privacy") or "default",
                    str(merged.get("created_at") or datetime.utcnow().isoformat()),
                    str(merged.get("last_accessed") or datetime.utcnow().isoformat()),
                ),
            )
        )


def append_to_bio_list(user_id: str, field: str, value: Any) -> None:
    """Append a value to a list field, supporting dot notation for nesting."""
    parts = field.split(".")
    key = parts[0]

    def updater(data: Any) -> Any:
        if not isinstance(data, (list, dict)):
            data = [] if len(parts) == 1 else {}

        target = data
        for p in parts[1:-1]:
            if not isinstance(target, dict):
                target = {}
            target = target.setdefault(p, {})

        if len(parts) == 1:
            lst = target
        else:
            lst = target.get(parts[-1], [])

        if not isinstance(lst, list):
            lst = []
        if value not in lst:
            lst.append(value)

        if len(parts) == 1:
            return lst
        target[parts[-1]] = lst
        return data

    _update_json_field(user_id, key, updater)


def add_past_event(user_id: str, summary: str, dt: datetime | None = None) -> None:
    dt = dt or datetime.utcnow()
    entry = {
        "date": dt.strftime("%Y-%m-%d"),
        "time": dt.strftime("%H:%M"),
        "summary": summary,
    }
    append_to_bio_list(user_id, "past_events", entry)


def alter_feeling(user_id: str, feeling_type: str, intensity: int) -> None:
    normalized = feeling_type.lower().strip()

    def updater(feels: Any) -> list[dict]:
        if not isinstance(feels, list):
            feels = []
        for f in feels:
            if isinstance(f, dict) and f.get("type", "").lower() == normalized:
                f["intensity"] = intensity
                break
        else:
            feels.append({"type": normalized, "intensity": intensity})
        return feels

    _update_json_field(user_id, "feelings", updater)


class BioPlugin:
    """Plugin providing bio storage and retrieval utilities."""

    display_name = "Bio Manager"

    def __init__(self):
        self._participants: list[dict[str, Any]] = []
        register_plugin("bio_manager", self)
        log_info("[bio_manager] BioPlugin initialized and registered")

    def get_supported_action_types(self):
        return ["static_inject", "bio_full_request", "bio_update"]

    def get_supported_actions(self):
        return {
            "static_inject": {
                "description": "Inject short bios and feelings for participants",
                "required_fields": [],
                "optional_fields": [],
            },
            "bio_full_request": {
                "description": "Retrieve full bios for a list of targets",
                "required_fields": ["targets"],
                "optional_fields": [],
            },
            "bio_update": {
                "description": "Update fields inside a user's bio",
                "required_fields": ["target", "fields"],
                "optional_fields": [],
            },
        }

    def get_prompt_instructions(self, action_name: str) -> dict:
        """Provide detailed prompt instructions for LLM on how to use bio actions."""
        if action_name == "bio_update":
            return {
                "description": "Update a user's bio with new information learned from conversation. Use this to store personality traits, preferences, life events, contacts, and feelings about the user.",
                "when_to_use": "When you learn new information about a user through conversation - their likes/dislikes, personality, life events, social connections, or when their emotional state changes.",
                "examples": [
                    {
                        "scenario": "User mentions they love pizza and hate pineapple on it",
                        "payload": {
                            "target": "user_123",
                            "fields": {
                                "likes": ["pizza"],
                                "not_likes": ["pineapple on pizza"],
                            },
                        },
                    },
                    {
                        "scenario": "User shares they got a promotion at work",
                        "payload": {
                            "target": "Jay",
                            "fields": {
                                "past_events": [
                                    {
                                        "date": "2025-09-10",
                                        "time": "14:30",
                                        "summary": "Got promoted at work",
                                    }
                                ],
                                "feelings": [{"type": "excited", "intensity": 9}],
                            },
                        },
                    },
                    {
                        "scenario": "User mentions their nickname and shares contact info",
                        "payload": {
                            "target": "user_456",
                            "fields": {
                                "known_as": ["Jay", "J"],
                                "contacts": {
                                    "telegram": ["@jay_username"],
                                    "email": ["jay@example.com"],
                                },
                                "information": "Software developer who loves gaming",
                            },
                        },
                    },
                ],
                "field_types": {
                    "known_as": "List of nicknames and aliases",
                    "likes": "List of things the user enjoys",
                    "not_likes": "List of things the user dislikes",
                    "information": "Short descriptive text about the user",
                    "past_events": "List of significant life events with date/time/summary",
                    "feelings": "Current emotional state towards the user with type and intensity (1-10)",
                    "contacts": "Contact information organized by platform",
                    "social_accounts": "Social media handles and usernames",
                },
                "notes": [
                    "Target can be a user ID (numbers) or a name/nickname",
                    "Information should be factual and based on what the user actually shared",
                    "Update your feelings towards the users based on their actions, words and behavior",
                    "Store contact info when users share social handles or contact details",
                    "Record significant life events with proper timestamps",
                ],
            }
        elif action_name == "bio_full_request":
            return {
                "description": "Request complete bio information for one or more users. Use this when you need detailed information about users for context or to answer questions about them.",
                "when_to_use": "When you need to know more about users mentioned in conversation, or when asked directly about someone's preferences, history, or details.",
                "examples": [
                    {
                        "scenario": "User asks 'What do you know about Jay?'",
                        "payload": {"targets": ["Jay"]},
                    },
                    {
                        "scenario": "Planning something and need to know user preferences",
                        "payload": {"targets": ["user_123", "user_456"]},
                    },
                ],
                "notes": [
                    "Targets can be user IDs, names, or nicknames",
                    "Use this to retrieve detailed bio information for context",
                    "The response will contain complete user profiles including preferences, history, and contacts",
                ],
            }
        elif action_name == "static_inject":
            return {
                "description": "Automatically injects basic bio information for conversation participants. This action runs automatically and provides context about who is participating in the current conversation.",
                "when_to_use": "This action runs automaticamente - you don't need to call it explicitly. It provides background context about conversation participants.",
                "notes": [
                    "This action is automatic and provides lightweight user context",
                    "Gives you basic info about participants: nicknames, short bio, current feelings",
                    "Helps you understand who you're talking to and their general preferences",
                ],
            }
        return {}

    async def get_static_injection(self, message=None, context_memory=None) -> dict:
        """Gather participants and inject short bios and feelings (async version)."""
        if not message or context_memory is None:
            self._participants = []
            return {}

        participants: list[dict[str, Any]] = []
        seen: set[str] = set()

        if getattr(message, "from_user", None):
            uid = str(message.from_user.id)
            try:
                from core.bot_ward import is_bot_sender

                sender_is_bot = is_bot_sender(
                    message, getattr(message, "interface_path", None)
                )
            except Exception:
                sender_is_bot = False
            participants.append(
                {
                    "id": uid,
                    "username": get_user_display_name(
                        getattr(message, "from_user", None)
                    ),
                    "usertag": get_user_usertag(getattr(message, "from_user", None)),
                    # The person writing this turn: the prompt marks them so the
                    # model never mistakes another participant (or the trainer)
                    # for its current interlocutor.
                    "is_sender": True,
                    "is_bot": sender_is_bot,
                }
            )
            seen.add(uid)

        chat_msgs = context_memory.get(getattr(message, "chat_id", None), [])
        for m in chat_msgs:
            uid = str(m.get("user_id"))
            if uid and uid not in seen:
                participants.append(
                    {
                        "id": uid,
                        "username": m.get("username"),
                        "usertag": m.get("usertag"),
                    }
                )
                seen.add(uid)

        self._participants = participants

        if not participants:
            return {}

        now = datetime.utcnow().isoformat()

        async def _fetch_and_format(p):
            try:
                bio = await _get_bio_light_async(p["id"])
                if not isinstance(bio, dict):
                    log_warning(
                        f"[bio_manager] _get_bio_light_async returned non-dict for user {p['id']}: {type(bio)}"
                    )
                    bio = {}

                if p.get("username") and not p.get("is_bot"):
                    await _remember_display_name_async(p["id"], p.get("username"))

                short_info = bio.get("information", "")[:200]
                nicknames = bio.get("known_as", [])
                feelings = bio.get("feelings", [])
                if is_private(bio.get("privacy")) and not p.get("is_sender"):
                    # What a person confided stays between them and the persona: a
                    # private profile is shown only while that person is the one
                    # talking, never to someone else in the same conversation.
                    short_info, nicknames, feelings = "", [], []
                entry = {
                    "id": p["id"],
                    "username": p.get("username"),
                    "usertag": p.get("usertag"),
                    "is_sender": bool(p.get("is_sender")),
                    "is_bot": bool(p.get("is_bot")),
                    "nicknames": nicknames,
                    "short_bio": short_info,
                    "feelings": feelings,
                }

                # Update last_accessed in parallel too
                try:
                    await _update_last_accessed_async(p["id"], now)
                except Exception as e:
                    log_warning(
                        f"[bio_manager] Failed to update last_accessed for user {p['id']}: {e}"
                    )

                return entry
            except Exception as e:
                log_error(f"[bio_manager] Error fetching bio for {p['id']}: {e}")
                return {
                    "id": p["id"],
                    "username": p.get("username"),
                    "usertag": p.get("usertag"),
                    "is_sender": bool(p.get("is_sender")),
                    "is_bot": bool(p.get("is_bot")),
                    "nicknames": [],
                    "short_bio": "",
                    "feelings": [],
                }

        results = await asyncio.gather(
            *[_fetch_and_format(p) for p in participants], return_exceptions=True
        )

        data = []
        for res in results:
            if isinstance(res, dict):
                data.append(res)
            elif isinstance(res, Exception):
                log_error(f"[bio_manager] asyncio.gather returned exception: {res}")

        return {"participants": data}

    def _resolve_target(self, target: Any) -> str | None:
        if target is None:
            return None
        target = str(target)
        if target.isdigit():
            return target
        for p in self._participants:
            if target in {p.get("usertag"), p.get("username")}:
                return p["id"]
            bio = get_bio_light(p["id"])
            # Ensure bio is a dict before calling .get()
            if isinstance(bio, dict) and target in bio.get("known_as", []):
                return p["id"]
        return None

    async def _resolve_target_async(self, target: Any) -> str | None:
        """Async, loop-safe version of _resolve_target."""
        if target is None:
            return None
        target = str(target)
        if target.isdigit():
            return target
        for p in self._participants:
            if target in {p.get("usertag"), p.get("username")}:
                return p["id"]
            bio = await _get_bio_light_async(p["id"])
            # Ensure bio is a dict before calling .get()
            if isinstance(bio, dict) and target in bio.get("known_as", []):
                return p["id"]
        return None

    async def execute_action(self, action: dict, context: dict, bot, original_message):
        action_type = action.get("type")
        payload = action.get("payload", {}) or {}
        if action_type == "bio_full_request":
            targets = payload.get("targets", [])
            # Fallback per compatibilità con formato vecchio
            if not targets:
                targets = action.get("targets", [])

            # LLMs may emit a comma-separated string instead of a list
            if isinstance(targets, str):
                targets = [t.strip() for t in targets.split(",") if t.strip()]

            bios = []
            requester = _requester_id(original_message)
            for t in targets:
                uid = await self._resolve_target_async(t)
                if uid:
                    bio = await _get_bio_full_async(uid)
                    if is_private(bio.get("privacy")) and str(uid) != requester:
                        # A private profile is only handed to the person it is
                        # about: anyone else gets no detail, not even contacts.
                        bio = {
                            "id": bio.get("id"),
                            "privacy": bio.get("privacy"),
                            "information": "",
                            "note": "this person asked to keep their profile private",
                        }
                    bios.append(bio)
            if bios:
                # Return the bios data instead of trying to send directly
                return {
                    "success": True,
                    "action_type": "bio_full_request",
                    "data": bios,
                    "message": f"Retrieved {len(bios)} bio(s)",
                }
            else:
                return {
                    "success": False,
                    "action_type": "bio_full_request",
                    "message": "No matching bios found",
                }
        elif action_type == "bio_update":
            target = payload.get("target")
            fields = payload.get("fields", {})

            # Fallback per compatibilità con formato vecchio
            if not target:
                target = action.get("target")
            if not fields:
                fields = action.get("fields", {})

            uid = await self._resolve_target_async(target)
            if uid and isinstance(fields, dict):
                try:
                    # Special handling for user_name field - check if it's a "call me" request
                    if "user_name" in fields:
                        await self._update_user_name_async(uid, fields["user_name"])
                        # Remove user_name from fields since it's been handled specially
                        remaining_fields = {
                            k: v for k, v in fields.items() if k != "user_name"
                        }
                        if remaining_fields:
                            await _update_bio_fields_async(uid, remaining_fields)
                    else:
                        await _update_bio_fields_async(uid, fields)

                    return {
                        "success": True,
                        "action_type": "bio_update",
                        "message": f"Updated bio for user {target}",
                        "updated_fields": list(fields.keys()),
                    }
                except Exception as e:
                    return {
                        "success": False,
                        "action_type": "bio_update",
                        "message": f"Failed to update bio: {e}",
                    }
            else:
                return {
                    "success": False,
                    "action_type": "bio_update",
                    "message": f"Invalid target '{target}' or fields",
                }

        return {"success": False, "message": f"Unsupported action type: {action_type}"}

    @staticmethod
    async def _update_user_name_async(user_id: str, new_name: str) -> None:
        """Async, loop-safe version of update_user_name."""
        await _ensure_user_exists_async(user_id)
        current = await _get_bio_full_async(user_id)

        # Get current user_name and known_as
        current_name = current.get("user_name")
        known_as = current.get("known_as", [])

        # Parse known_as if it's a JSON string
        if isinstance(known_as, str):
            try:
                known_as = json.loads(known_as)
            except Exception:
                known_as = []

        # If there's an existing name, move it to known_as
        if current_name and current_name != new_name:
            if current_name not in known_as:
                known_as.append(current_name)

        # Remove new name from known_as if it's there
        if new_name in known_as:
            known_as.remove(new_name)

        # Update both fields
        updates = {"user_name": new_name, "known_as": known_as}

        await _update_bio_fields_async(user_id, updates)
        log_info(
            f"[bio_manager] Updated user_name for {user_id}: '{new_name}' (moved '{current_name}' to known_as)"
        )

    @staticmethod
    def update_user_name(user_id: str, new_name: str) -> None:
        """Update user's primary name, moving old name to known_as if it exists."""
        _ensure_user_exists(user_id)
        current = get_bio_full(user_id)

        # Get current user_name and known_as
        current_name = current.get("user_name")
        known_as = current.get("known_as", [])

        # Parse known_as if it's a JSON string
        if isinstance(known_as, str):
            try:
                known_as = json.loads(known_as)
            except Exception:
                known_as = []

        # If there's an existing name, move it to known_as
        if current_name and current_name != new_name:
            if current_name not in known_as:
                known_as.append(current_name)

        # Remove new name from known_as if it's there
        if new_name in known_as:
            known_as.remove(new_name)

        # Update both fields
        updates = {"user_name": new_name, "known_as": known_as}

        update_bio_fields(user_id, updates)
        log_info(
            f"[bio_manager] Updated user_name for {user_id}: '{new_name}' (moved '{current_name}' to known_as)"
        )

    @staticmethod
    async def resolve_user_info(user_identifier: str) -> tuple[str, str] | None:
        """Resolve user identifier to (user_id, user_name) tuple.

        Args:
            user_identifier: Can be user ID, username, or any known_as name

        Returns:
            Tuple of (user_id, user_name) or None if not found
        """
        try:
            # First check if it's a direct user ID match
            bio = await _get_bio_full_async(user_identifier)
            if bio and bio.get("id"):
                user_name = bio.get("user_name") or user_identifier
                return (user_identifier, user_name)
        except Exception:
            pass

        # Search through all users for a match in user_name or known_as
        try:
            async with get_conn_ctx() as conn:
                async with conn.cursor(DictCursor) as cursor:
                    # Search by user_name
                    await cursor.execute(
                        "SELECT id, user_name FROM bio WHERE user_name = %s",
                        (user_identifier,),
                    )
                    result = await cursor.fetchone()
                    if result:
                        return (
                            str(result.get("id")),
                            result.get("user_name", user_identifier),
                        )

                    # Search by known_as (more complex since it's JSON)
                    await cursor.execute("SELECT id, user_name, known_as FROM bio")
                    for row in await cursor.fetchall():
                        user_id = str(row.get("id"))
                        user_name = row.get("user_name") or user_id
                        known_as_json = row.get("known_as")
                        try:
                            known_as = (
                                json.loads(known_as_json) if known_as_json else []
                            )
                            if user_identifier in known_as:
                                return (user_id, user_name)
                        except Exception:
                            continue

                    return None

        except Exception as e:
            log_warning(f"[bio_manager] Error resolving user {user_identifier}: {e}")
            return None


# Export plugin class for auto-loading
PLUGIN_CLASS = BioPlugin
