"""
Timezone and timestamp utilities for ChatMaster.

This module provides consistent timezone handling across the application to ensure:
1. All timestamps are stored in UTC in the database
2. All timestamps are displayed in the user's local timezone (via Discord's native formatting)
3. All datetime operations use timezone-aware objects

Key functions:
- utcnow() - Get current time as timezone-aware UTC datetime
- to_discord_timestamp() - Convert datetime to Discord's <t:unix:format> syntax
- format_timestamp() - Format datetime for human-readable display
- parse_stored_timestamp() - Parse timestamps from database (handles both aware and naive)
"""

from datetime import datetime, timezone, timedelta
from typing import Optional
import time


class TimeUtils:
    """Centralized timezone and timestamp handling."""

    @staticmethod
    def utcnow() -> datetime:
        """
        Get current time as timezone-aware UTC datetime.

        Use this instead of datetime.utcnow() or datetime.now().

        Returns:
            Timezone-aware datetime object in UTC
        """
        return datetime.now(timezone.utc)

    @staticmethod
    def now_iso() -> str:
        """
        Get current time as ISO 8601 string with UTC timezone.

        Returns:
            ISO 8601 formatted string with 'Z' suffix
            Example: "2025-01-18T15:47:30.123456Z"
        """
        return TimeUtils.utcnow().isoformat().replace('+00:00', 'Z')

    @staticmethod
    def to_unix_timestamp(dt: Optional[datetime]) -> Optional[int]:
        """
        Convert datetime to Unix timestamp (seconds since epoch).

        Args:
            dt: Datetime object (aware or naive, assumed UTC if naive)

        Returns:
            Unix timestamp as integer, or None if dt is None
        """
        if dt is None:
            return None

        # If naive, assume UTC
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        return int(dt.timestamp())

    @staticmethod
    def to_discord_timestamp(
        dt: Optional[datetime],
        format_style: str = "f"
    ) -> str:
        """
        Convert datetime to Discord's timestamp format for automatic local timezone display.

        Discord will automatically show this in each user's local timezone.

        Args:
            dt: Datetime object to convert (aware or naive, assumed UTC if naive)
            format_style: Discord timestamp style:
                - 't': Short time (16:20)
                - 'T': Long time (16:20:30)
                - 'd': Short date (20/04/2021)
                - 'D': Long date (20 April 2021)
                - 'f': Short datetime (20 April 2021 16:20) [DEFAULT]
                - 'F': Long datetime (Tuesday, 20 April 2021 16:20)
                - 'R': Relative time (2 months ago)

        Returns:
            Discord timestamp string like "<t:1642522800:f>"
            or "Unknown" if dt is None

        Examples:
            >>> TimeUtils.to_discord_timestamp(utcnow())
            '<t:1642522800:f>'

            >>> TimeUtils.to_discord_timestamp(utcnow(), 'R')
            '<t:1642522800:R>'  # Shows as "just now" in Discord
        """
        if dt is None:
            return "Unknown"

        unix_ts = TimeUtils.to_unix_timestamp(dt)
        if unix_ts is None:
            return "Unknown"

        return f"<t:{unix_ts}:{format_style}>"

    @staticmethod
    def parse_stored_timestamp(timestamp_str: Optional[str]) -> Optional[datetime]:
        """
        Parse a timestamp string from the database.

        Handles multiple formats:
        - ISO 8601 with 'Z' suffix: "2025-01-18T15:47:30.123456Z"
        - ISO 8601 without timezone: "2025-01-18T15:47:30.123456" (assumed UTC)
        - ISO 8601 with offset: "2025-01-18T15:47:30.123456+00:00"

        Args:
            timestamp_str: Timestamp string from database

        Returns:
            Timezone-aware datetime in UTC, or None if parsing fails
        """
        if not timestamp_str:
            return None

        try:
            # Handle 'Z' suffix (common ISO 8601 UTC format)
            if timestamp_str.endswith('Z'):
                dt = datetime.fromisoformat(timestamp_str[:-1])
                return dt.replace(tzinfo=timezone.utc)

            # Try parsing with timezone info
            dt = datetime.fromisoformat(timestamp_str)

            # If naive, assume UTC
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)

            # Convert to UTC if in different timezone
            return dt.astimezone(timezone.utc)

        except (ValueError, AttributeError):
            return None

    @staticmethod
    def format_timestamp(
        dt: Optional[datetime],
        include_time: bool = True,
        include_seconds: bool = False
    ) -> str:
        """
        Format datetime as human-readable string.

        Note: This returns UTC time. For user-facing timestamps in Discord,
        prefer to_discord_timestamp() which shows in user's local timezone.

        Args:
            dt: Datetime to format
            include_time: Include time portion
            include_seconds: Include seconds in time

        Returns:
            Formatted string or "Unknown"

        Examples:
            >>> format_timestamp(utcnow(), include_time=False)
            '2025-01-18'

            >>> format_timestamp(utcnow(), include_time=True, include_seconds=False)
            '2025-01-18 15:47 UTC'

            >>> format_timestamp(utcnow(), include_time=True, include_seconds=True)
            '2025-01-18 15:47:30 UTC'
        """
        if dt is None:
            return "Unknown"

        # Ensure timezone-aware
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        # Convert to UTC for display
        dt_utc = dt.astimezone(timezone.utc)

        if include_time:
            if include_seconds:
                return dt_utc.strftime('%Y-%m-%d %H:%M:%S UTC')
            else:
                return dt_utc.strftime('%Y-%m-%d %H:%M UTC')
        else:
            return dt_utc.strftime('%Y-%m-%d')

    @staticmethod
    def format_relative(dt: Optional[datetime]) -> str:
        """
        Format datetime as relative time string (e.g., "2 hours ago").

        Note: For Discord messages, prefer to_discord_timestamp(dt, 'R')
        which provides Discord's native relative time display.

        Args:
            dt: Datetime to format

        Returns:
            Relative time string like "2 hours ago" or "just now"
        """
        if dt is None:
            return "Unknown"

        # Ensure timezone-aware
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        now = TimeUtils.utcnow()
        diff = now - dt

        seconds = diff.total_seconds()

        if seconds < 60:
            return "just now"
        elif seconds < 3600:
            minutes = int(seconds / 60)
            return f"{minutes} minute{'s' if minutes != 1 else ''} ago"
        elif seconds < 86400:
            hours = int(seconds / 3600)
            return f"{hours} hour{'s' if hours != 1 else ''} ago"
        elif seconds < 604800:
            days = int(seconds / 86400)
            return f"{days} day{'s' if days != 1 else ''} ago"
        elif seconds < 2592000:
            weeks = int(seconds / 604800)
            return f"{weeks} week{'s' if weeks != 1 else ''} ago"
        elif seconds < 31536000:
            months = int(seconds / 2592000)
            return f"{months} month{'s' if months != 1 else ''} ago"
        else:
            years = int(seconds / 31536000)
            return f"{years} year{'s' if years != 1 else ''} ago"


# Convenience functions (module-level)
utcnow = TimeUtils.utcnow
now_iso = TimeUtils.now_iso
to_discord_timestamp = TimeUtils.to_discord_timestamp
to_unix_timestamp = TimeUtils.to_unix_timestamp
parse_stored_timestamp = TimeUtils.parse_stored_timestamp
format_timestamp = TimeUtils.format_timestamp
format_relative = TimeUtils.format_relative
