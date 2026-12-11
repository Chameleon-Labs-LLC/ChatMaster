"""
Heimdallr Alert API Server

A secure, spam-proof REST API that accepts service-down alerts from Heimdallr
installations and sends Discord DMs to registered users.

Features:
- API key + HMAC signature authentication
- Multi-tier rate limiting (per key, user, service, guild, global)
- Alert deduplication
- Discord DM delivery
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Optional

from aiohttp import web

from app.time_utils import utcnow

if TYPE_CHECKING:
    import discord
    from app.storage import Storage

logger = logging.getLogger(__name__)


@dataclass
class AlertAPIConfig:
    """Configuration for the Alert API server."""
    enabled: bool = False
    host: str = "0.0.0.0"
    port: int = 8080

    # Rate limits (per hour)
    per_key_hourly: int = 100
    per_user_hourly: int = 200
    per_service_hourly: int = 10
    per_guild_hourly: int = 500
    global_hourly: int = 5000

    # Key settings
    default_expiry_days: int = 30
    max_expiry_days: int = 365
    max_keys_per_user: int = 5

    # Alert settings
    dedup_window_minutes: int = 60
    max_message_length: int = 2000
    allowed_priorities: list[str] | None = None

    def __post_init__(self):
        if self.allowed_priorities is None:
            self.allowed_priorities = ["P1", "P2", "P3", "P4"]


# Priority colors for Discord embeds
PRIORITY_COLORS = {
    "P1": 0xFF0000,  # Red - Critical
    "P2": 0xFF8C00,  # Orange - High
    "P3": 0xFFD700,  # Yellow - Medium
    "P4": 0x00CED1,  # Cyan - Low
}

# Timestamp validation window (seconds)
TIMESTAMP_WINDOW = 300  # 5 minutes


class AlertAPIServer:
    """Async HTTP server for receiving alerts from Heimdallr."""

    def __init__(
        self,
        storage: Storage,
        discord_client: discord.Client,
        config: AlertAPIConfig,
    ):
        self.storage = storage
        self.discord_client = discord_client
        self.config = config
        self.app = web.Application(middlewares=[self._error_middleware])
        self._setup_routes()
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        # Serializes rate-limit check+increment so concurrent requests can't race
        self._rate_limit_lock = asyncio.Lock()
        # Serializes dedup check+reservation; maps fingerprint -> monotonic reserve time
        self._dedup_lock = asyncio.Lock()
        self._reserved_fingerprints: dict[str, float] = {}

    def _setup_routes(self):
        """Configure API routes."""
        self.app.router.add_get("/api/v1/health", self.health_check)
        self.app.router.add_post("/api/v1/alert", self.submit_alert)
        self.app.router.add_get("/api/v1/key/info", self.key_info)

    @web.middleware
    async def _error_middleware(self, request: web.Request, handler: Callable):
        """Global error handling middleware."""
        try:
            return await handler(request)
        except web.HTTPException:
            raise
        except Exception as e:
            logger.exception(f"Unhandled error in Alert API: {e}")
            return web.json_response(
                {"success": False, "error": "internal_error", "message": str(e)},
                status=500,
            )

    async def start(self):
        """Start the API server."""
        if not self.config.enabled:
            logger.info("Alert API is disabled in config")
            return

        self._runner = web.AppRunner(self.app)
        await self._runner.setup()
        self._site = web.TCPSite(
            self._runner,
            self.config.host,
            self.config.port,
        )
        await self._site.start()
        logger.info(f"Alert API server started on {self.config.host}:{self.config.port}")

    async def stop(self):
        """Stop the API server."""
        if self._runner:
            await self._runner.cleanup()
            logger.info("Alert API server stopped")

    # =========================================================================
    # Authentication
    # =========================================================================

    async def _authenticate(self, request: web.Request) -> dict | None:
        """Validate API key and HMAC signature.

        Returns:
            Key data dict if valid, None otherwise (with error response set)
        """
        # Get required headers
        api_key = request.headers.get("X-API-Key")
        timestamp = request.headers.get("X-Timestamp")
        signature = request.headers.get("X-Signature")

        if not all([api_key, timestamp, signature]):
            return None

        # Validate timestamp (prevent replay attacks)
        try:
            request_time = int(timestamp)
            now = int(time.time())
            if abs(now - request_time) > TIMESTAMP_WINDOW:
                logger.warning(f"Timestamp outside window: {request_time} vs {now}")
                return None
        except ValueError:
            logger.warning(f"Invalid timestamp format: {timestamp}")
            return None

        # Validate API key
        key_data = await self.storage.validate_alert_api_key(api_key)
        if not key_data:
            logger.warning(f"Invalid or expired API key: {api_key[:12]}...")
            return None

        # Verify HMAC signature
        body = await request.text()
        message = f"{timestamp}.{body}"
        expected_signature = hmac.new(
            key_data["api_secret"].encode(),
            message.encode(),
            hashlib.sha256,
        ).hexdigest()

        if not hmac.compare_digest(signature, expected_signature):
            logger.warning(f"Invalid HMAC signature for key: {api_key[:12]}...")
            return None

        # Update last used timestamp
        await self.storage.update_alert_api_key_last_used(api_key)

        return key_data

    # =========================================================================
    # Rate Limiting
    # =========================================================================

    async def _check_rate_limits(
        self,
        key_data: dict,
        service_name: str,
    ) -> tuple[bool, str | None, int | None]:
        """Check all rate limit tiers.

        Returns:
            Tuple of (allowed, limit_type, retry_after_seconds)
        """
        # Check global limit
        allowed, current = await self.storage.check_alert_rate_limit(
            "global", "global", self.config.global_hourly
        )
        if not allowed:
            return False, "global", 3600

        # Check per-guild limit (if key is guild-restricted)
        if key_data.get("guild_id"):
            allowed, current = await self.storage.check_alert_rate_limit(
                "guild", key_data["guild_id"], self.config.per_guild_hourly
            )
            if not allowed:
                return False, "per_guild", 3600

        # Check per-user limit
        allowed, current = await self.storage.check_alert_rate_limit(
            "user", key_data["user_id"], self.config.per_user_hourly
        )
        if not allowed:
            return False, "per_user", 3600

        # Check per-key limit
        allowed, current = await self.storage.check_alert_rate_limit(
            "key", str(key_data["id"]), self.config.per_key_hourly
        )
        if not allowed:
            return False, "per_key", 3600

        # Check per-service limit
        allowed, current = await self.storage.check_alert_rate_limit(
            "service", f"{key_data['user_id']}:{service_name}", self.config.per_service_hourly
        )
        if not allowed:
            return False, "per_service", 3600

        return True, None, None

    async def _increment_rate_limits(self, key_data: dict, service_name: str):
        """Increment all relevant rate limit counters."""
        await self.storage.increment_alert_rate_limit("global", "global")
        await self.storage.increment_alert_rate_limit("user", key_data["user_id"])
        await self.storage.increment_alert_rate_limit("key", str(key_data["id"]))
        await self.storage.increment_alert_rate_limit(
            "service", f"{key_data['user_id']}:{service_name}"
        )
        if key_data.get("guild_id"):
            await self.storage.increment_alert_rate_limit("guild", key_data["guild_id"])

    async def _consume_rate_limits(
        self,
        key_data: dict,
        service_name: str,
    ) -> tuple[bool, str | None, int | None]:
        """Atomically check all rate limit tiers and increment on success.

        Returns:
            Tuple of (allowed, limit_type, retry_after_seconds)
        """
        async with self._rate_limit_lock:
            allowed, limit_type, retry_after = await self._check_rate_limits(
                key_data, service_name
            )
            if not allowed:
                return allowed, limit_type, retry_after
            await self._increment_rate_limits(key_data, service_name)
            return True, None, None

    async def _reserve_alert_fingerprint(self, fingerprint: str) -> bool:
        """Atomically check for a duplicate alert and reserve the fingerprint.

        Returns:
            True if reserved (not a duplicate), False if a duplicate exists
            or another request already holds the reservation.
        """
        window_seconds = self.config.dedup_window_minutes * 60
        async with self._dedup_lock:
            now = time.monotonic()
            self._reserved_fingerprints = {
                fp: ts for fp, ts in self._reserved_fingerprints.items()
                if now - ts < window_seconds
            }
            if fingerprint in self._reserved_fingerprints:
                return False
            if await self.storage.check_alert_duplicate(
                fingerprint, self.config.dedup_window_minutes
            ):
                return False
            self._reserved_fingerprints[fingerprint] = now
            return True

    def _release_alert_fingerprint(self, fingerprint: str) -> None:
        """Release a fingerprint reservation (e.g. after a rate-limit rejection)."""
        self._reserved_fingerprints.pop(fingerprint, None)

    # =========================================================================
    # API Endpoints
    # =========================================================================

    async def health_check(self, request: web.Request) -> web.Response:
        """GET /api/v1/health - Health check endpoint (no auth required)."""
        return web.json_response({
            "status": "ok",
            "service": "chatmaster-alert-api",
            "version": "1.0.0",
            "discord_connected": self.discord_client.is_ready() if self.discord_client else False,
        })

    async def key_info(self, request: web.Request) -> web.Response:
        """GET /api/v1/key/info - Get current key info and limits."""
        key_data = await self._authenticate(request)
        if not key_data:
            return web.json_response(
                {"success": False, "error": "unauthorized", "message": "Invalid credentials"},
                status=401,
            )

        # Get current rate limit status
        _, key_count = await self.storage.check_alert_rate_limit(
            "key", str(key_data["id"]), self.config.per_key_hourly
        )
        _, user_count = await self.storage.check_alert_rate_limit(
            "user", key_data["user_id"], self.config.per_user_hourly
        )

        return web.json_response({
            "success": True,
            "key": {
                "name": key_data["name"],
                "guild_id": key_data["guild_id"],
                "services": key_data["services"],
                "expires_at": key_data["expires_at"],
                "created_at": key_data["created_at"],
                "last_used_at": key_data["last_used_at"],
            },
            "limits": {
                "per_key": {"current": key_count, "max": self.config.per_key_hourly},
                "per_user": {"current": user_count, "max": self.config.per_user_hourly},
                "per_service": {"max": self.config.per_service_hourly},
            },
        })

    async def submit_alert(self, request: web.Request) -> web.Response:
        """POST /api/v1/alert - Submit a service alert."""
        # Authenticate
        key_data = await self._authenticate(request)
        if not key_data:
            return web.json_response(
                {"success": False, "error": "unauthorized", "message": "Invalid credentials"},
                status=401,
            )

        # Parse request body
        try:
            body = await request.json()
        except json.JSONDecodeError:
            return web.json_response(
                {"success": False, "error": "invalid_json", "message": "Invalid JSON body"},
                status=400,
            )

        # Validate required fields
        service = body.get("service")
        priority = body.get("priority")
        title = body.get("title")
        message = body.get("message", "")

        if not all([service, priority, title]):
            return web.json_response(
                {"success": False, "error": "missing_fields", "message": "service, priority, and title are required"},
                status=400,
            )

        # Validate priority
        if priority not in self.config.allowed_priorities:
            return web.json_response(
                {"success": False, "error": "invalid_priority", "message": f"Priority must be one of: {', '.join(self.config.allowed_priorities)}"},
                status=400,
            )

        # Validate message length
        if len(message) > self.config.max_message_length:
            return web.json_response(
                {"success": False, "error": "message_too_long", "message": f"Message exceeds {self.config.max_message_length} characters"},
                status=400,
            )

        # Check service restriction
        if key_data["services"] and service not in key_data["services"]:
            return web.json_response(
                {"success": False, "error": "service_not_allowed", "message": f"This key is not authorized for service '{service}'"},
                status=403,
            )

        # Generate fingerprint for deduplication
        fingerprint = hashlib.sha256(
            f"{key_data['user_id']}:{service}:{priority}:{title}".encode()
        ).hexdigest()[:16]

        # Atomically check for duplicates and reserve the fingerprint
        if not await self._reserve_alert_fingerprint(fingerprint):
            return web.json_response({
                "success": True,
                "alert_id": None,
                "dm_sent": False,
                "message": "Duplicate alert suppressed",
                "duplicate": True,
            })

        # Atomically check and consume rate limits
        allowed, limit_type, retry_after = await self._consume_rate_limits(key_data, service)
        if not allowed:
            self._release_alert_fingerprint(fingerprint)
            return web.json_response(
                {
                    "success": False,
                    "error": "rate_limited",
                    "limit_type": limit_type,
                    "retry_after": retry_after,
                    "message": f"Rate limit exceeded ({limit_type})",
                },
                status=429,
                headers={"Retry-After": str(retry_after)},
            )

        try:
            # Send Discord DM to owner
            dm_sent = await self._send_alert_dm(key_data, service, priority, title, message, body.get("details"))

            # Send to subscribers
            subscribers_notified = 0
            try:
                subscribers = await self.storage.get_active_subscribers_for_alert(
                    owner_user_id=key_data["user_id"],
                    api_key_id=key_data["id"],
                    service_name=service,
                    priority=priority,
                )
                for sub in subscribers:
                    sent = await self._send_subscriber_alert_dm(
                        subscriber_user_id=sub["subscriber_user_id"],
                        owner_user_id=key_data["user_id"],
                        key_name=key_data["name"],
                        service=service,
                        priority=priority,
                        title=title,
                        message=message,
                        details=body.get("details"),
                    )
                    if sent:
                        subscribers_notified += 1
            except Exception as e:
                logger.warning(f"Failed to notify subscribers: {e}")

            # Log alert to history
            alert_id = await self.storage.log_alert(
                api_key_id=key_data["id"],
                user_id=key_data["user_id"],
                service_name=service,
                priority=priority,
                title=title,
                message=message,
                guild_id=key_data.get("guild_id"),
                fingerprint=fingerprint,
                dm_sent=dm_sent,
            )
        except Exception:
            # Nothing was recorded for this fingerprint; release the
            # reservation so an identical retry isn't suppressed for the
            # whole dedup window.
            self._release_alert_fingerprint(fingerprint)
            raise

        return web.json_response({
            "success": True,
            "alert_id": str(alert_id),
            "dm_sent": dm_sent,
            "subscribers_notified": subscribers_notified,
            "message": "Alert delivered" if dm_sent else "Alert logged but DM failed",
        })

    # =========================================================================
    # Discord Integration
    # =========================================================================

    async def _send_alert_dm(
        self,
        key_data: dict,
        service: str,
        priority: str,
        title: str,
        message: str,
        details: dict | None = None,
    ) -> bool:
        """Send alert as Discord DM to the user.

        Returns:
            True if DM was sent successfully
        """
        if not self.discord_client or not self.discord_client.is_ready():
            logger.warning("Discord client not ready, cannot send DM")
            return False

        try:
            # Get Discord user
            user_id = int(key_data["user_id"])
            user = await self.discord_client.fetch_user(user_id)
            if not user:
                logger.warning(f"Could not find Discord user: {user_id}")
                return False

            # Build embed
            import discord
            color = PRIORITY_COLORS.get(priority, 0x808080)
            embed = discord.Embed(
                title=f"{priority} Alert: {title}",
                description=message if message else None,
                color=color,
                timestamp=utcnow(),
            )
            embed.add_field(name="Service", value=service, inline=True)
            embed.add_field(name="Priority", value=priority, inline=True)
            embed.add_field(name="Key", value=key_data["name"], inline=True)

            if details:
                # Add relevant details
                if "host" in details:
                    embed.add_field(name="Host", value=details["host"], inline=True)
                if "port" in details:
                    embed.add_field(name="Port", value=str(details["port"]), inline=True)
                if "error_type" in details:
                    embed.add_field(name="Error", value=details["error_type"], inline=True)
                if "check_time" in details:
                    embed.add_field(name="Detected", value=details["check_time"], inline=True)

            embed.set_footer(text="Heimdallr Alert via ChatMaster")

            # Send DM
            await user.send(embed=embed)
            logger.info(f"Alert DM sent to user {user_id}: {title}")
            return True

        except discord.Forbidden:
            logger.warning(f"Cannot DM user {key_data['user_id']} - DMs disabled")
            return False
        except Exception as e:
            logger.exception(f"Failed to send alert DM: {e}")
            return False

    async def _send_subscriber_alert_dm(
        self,
        subscriber_user_id: str,
        owner_user_id: str,
        key_name: str,
        service: str,
        priority: str,
        title: str,
        message: str,
        details: dict | None = None,
    ) -> bool:
        """Send alert DM to a subscriber.

        Returns:
            True if DM was sent successfully
        """
        if not self.discord_client or not self.discord_client.is_ready():
            return False

        try:
            import discord
            user = await self.discord_client.fetch_user(int(subscriber_user_id))
            if not user:
                logger.warning(f"Could not find subscriber: {subscriber_user_id}")
                return False

            color = PRIORITY_COLORS.get(priority, 0x808080)
            embed = discord.Embed(
                title=f"{priority} Alert: {title}",
                description=message if message else None,
                color=color,
                timestamp=utcnow(),
            )
            embed.add_field(name="Service", value=service, inline=True)
            embed.add_field(name="Priority", value=priority, inline=True)
            embed.add_field(name="Key", value=key_name, inline=True)
            embed.add_field(name="Shared by", value=f"<@{owner_user_id}>", inline=True)

            if details:
                if "host" in details:
                    embed.add_field(name="Host", value=details["host"], inline=True)
                if "port" in details:
                    embed.add_field(name="Port", value=str(details["port"]), inline=True)
                if "error_type" in details:
                    embed.add_field(name="Error", value=details["error_type"], inline=True)

            embed.set_footer(text="Shared Alert via ChatMaster • Use /alert_api subscriptions to manage")

            await user.send(embed=embed)
            logger.info(f"Subscriber alert DM sent to {subscriber_user_id}: {title}")
            return True

        except discord.Forbidden:
            logger.warning(f"Cannot DM subscriber {subscriber_user_id} - DMs disabled")
            return False
        except Exception as e:
            logger.warning(f"Failed to send subscriber alert DM: {e}")
            return False


def create_alert_api_config(config_data: dict | None) -> AlertAPIConfig:
    """Create AlertAPIConfig from config.yaml data.

    Args:
        config_data: The 'alert_api' section from config.yaml

    Returns:
        AlertAPIConfig instance
    """
    if not config_data:
        return AlertAPIConfig()

    limits = config_data.get("limits", {})
    keys = config_data.get("keys", {})
    alerts = config_data.get("alerts", {})

    return AlertAPIConfig(
        enabled=bool(config_data.get("enabled", False)),
        host=str(config_data.get("host", "0.0.0.0")),
        port=int(config_data.get("port", 8080)),
        # Rate limits
        per_key_hourly=int(limits.get("per_key_hourly", 100)),
        per_user_hourly=int(limits.get("per_user_hourly", 200)),
        per_service_hourly=int(limits.get("per_service_hourly", 10)),
        per_guild_hourly=int(limits.get("per_guild_hourly", 500)),
        global_hourly=int(limits.get("global_hourly", 5000)),
        # Key settings
        default_expiry_days=int(keys.get("default_expiry_days", 30)),
        max_expiry_days=int(keys.get("max_expiry_days", 365)),
        max_keys_per_user=int(keys.get("max_keys_per_user", 5)),
        # Alert settings
        dedup_window_minutes=int(alerts.get("dedup_window_minutes", 60)),
        max_message_length=int(alerts.get("max_message_length", 2000)),
        allowed_priorities=alerts.get("allowed_priorities", ["P1", "P2", "P3", "P4"]),
    )
