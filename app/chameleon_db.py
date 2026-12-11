"""
ChameleonLabs PostgreSQL database client for user verification.

This module connects to the external ChameleonLabs database to verify
user registrations and sync customer information.
"""

import asyncio
import logging
import ssl
from typing import Optional, Dict, Any, Union
from urllib.parse import urlparse, parse_qs

logger = logging.getLogger(__name__)


def _build_ssl_setting(
    ssl_mode: str, ssl_root_cert: Optional[str] = None
) -> Union[str, ssl.SSLContext]:
    """
    Translate a libpq ``sslmode`` into an asyncpg ``ssl`` argument.

    ``disable``/``allow``/``prefer``/``require`` are passed through as strings;
    asyncpg implements their documented semantics (``require`` and above never
    fall back to plaintext). ``verify-ca`` and ``verify-full`` validate the
    server certificate against a trusted CA bundle (``ssl_root_cert`` if given,
    otherwise the system trust store), and ``verify-full`` additionally
    verifies the hostname.

    Raises:
        ValueError: If ``ssl_mode`` is not a recognized sslmode.
    """
    if ssl_mode in ('disable', 'allow', 'prefer', 'require'):
        return ssl_mode
    if ssl_mode in ('verify-ca', 'verify-full'):
        ssl_ctx = ssl.create_default_context(cafile=ssl_root_cert)
        ssl_ctx.check_hostname = ssl_mode == 'verify-full'
        ssl_ctx.verify_mode = ssl.CERT_REQUIRED
        return ssl_ctx
    raise ValueError(f"Unsupported sslmode: {ssl_mode!r}")


class ChameleonLabsDB:
    """Async PostgreSQL client for ChameleonLabs user verification."""

    def __init__(self, database_url: str):
        """
        Initialize the database client.

        Args:
            database_url: PostgreSQL connection URL
        """
        self.database_url = database_url
        self._pool = None
        self._connected = False

    async def connect(self) -> bool:
        """
        Establish connection pool to the PostgreSQL database.

        Returns:
            True if connection successful, False otherwise.
        """
        try:
            import asyncpg
        except ImportError:
            logger.error("asyncpg not installed. Run: pip install asyncpg")
            return False

        try:
            # Parse the connection URL
            parsed = urlparse(self.database_url)

            # Extract SSL settings from query params
            query_params = parse_qs(parsed.query)
            ssl_mode = query_params.get('sslmode', ['prefer'])[0]
            ssl_root_cert = query_params.get('sslrootcert', [None])[0]

            # Build connection kwargs
            connect_kwargs = {
                'host': parsed.hostname,
                'port': parsed.port or 5432,
                'user': parsed.username,
                'password': parsed.password,
                'database': parsed.path.lstrip('/').split('?')[0],
                'min_size': 1,
                'max_size': 5,
                'command_timeout': 30,
                'ssl': _build_ssl_setting(ssl_mode, ssl_root_cert),
            }

            self._pool = await asyncpg.create_pool(**connect_kwargs)
            self._connected = True
            logger.info("Connected to ChameleonLabs PostgreSQL database")
            return True

        except Exception as e:
            logger.error(f"Failed to connect to ChameleonLabs database: {e}")
            self._connected = False
            return False

    async def close(self):
        """Close the connection pool."""
        if self._pool:
            await self._pool.close()
            self._connected = False
            logger.info("Closed ChameleonLabs database connection")

    @property
    def is_connected(self) -> bool:
        """Check if database is connected."""
        return self._connected and self._pool is not None

    async def find_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        """
        Look up a user by email address.

        Args:
            email: Email address to search for (case-insensitive).

        Returns:
            Dict with user data if found, None otherwise.
            Keys: id, email, name, avatar, company, created_at, last_login
        """
        if not self.is_connected:
            if not await self.connect():
                return None

        try:
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    SELECT id, email, name, avatar, company, "createdAt", "lastLogin"
                    FROM users
                    WHERE LOWER(email) = LOWER($1)
                    """,
                    email
                )

                if row:
                    return {
                        'id': row['id'],
                        'email': row['email'],
                        'name': row['name'],
                        'avatar': row['avatar'],
                        'company': row['company'],
                        'created_at': row['createdAt'].isoformat() if row['createdAt'] else None,
                        'last_login': row['lastLogin'].isoformat() if row['lastLogin'] else None,
                    }
                return None

        except Exception as e:
            logger.error(f"Error looking up user by email: {e}")
            return None

    async def check_app_access(self, user_id: str, app_id: str = 'chatmaster') -> Optional[Dict[str, Any]]:
        """
        Check if a user has access to an app.

        Args:
            user_id: ChameleonLabs user ID
            app_id: App identifier (default: 'chatmaster')

        Returns:
            Dict with access info if found, None otherwise.
            Keys: role, granted_at, expires_at
        """
        if not self.is_connected:
            if not await self.connect():
                return None

        try:
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    SELECT role, "grantedAt", "expiresAt"
                    FROM app_access
                    WHERE "userId" = $1 AND "appId" = $2
                    """,
                    user_id, app_id
                )

                if row:
                    return {
                        'role': row['role'],
                        'granted_at': row['grantedAt'].isoformat() if row['grantedAt'] else None,
                        'expires_at': row['expiresAt'].isoformat() if row['expiresAt'] else None,
                    }
                return None

        except Exception as e:
            logger.error(f"Error checking app access: {e}")
            return None

    async def get_user_subscription_status(self, user_id: str) -> Optional[str]:
        """
        Get the user's subscription status.

        Args:
            user_id: ChameleonLabs user ID

        Returns:
            Subscription status string ('active', 'canceled', etc.) or None.
        """
        if not self.is_connected:
            if not await self.connect():
                return None

        try:
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    SELECT status
                    FROM subscriptions
                    WHERE "userId" = $1
                    ORDER BY "createdAt" DESC
                    LIMIT 1
                    """,
                    user_id
                )
                return row['status'] if row else None

        except Exception as e:
            logger.error(f"Error getting subscription status: {e}")
            return None


# Singleton instance
_chameleon_db: Optional[ChameleonLabsDB] = None


def get_chameleon_db(database_url: Optional[str] = None) -> Optional[ChameleonLabsDB]:
    """
    Get or create the ChameleonLabs database client singleton.

    Args:
        database_url: PostgreSQL connection URL (required on first call)

    Returns:
        ChameleonLabsDB instance or None if not configured.
    """
    global _chameleon_db

    if _chameleon_db is None and database_url:
        _chameleon_db = ChameleonLabsDB(database_url)

    return _chameleon_db


async def close_chameleon_db():
    """Close the ChameleonLabs database connection."""
    global _chameleon_db
    if _chameleon_db:
        await _chameleon_db.close()
        _chameleon_db = None
