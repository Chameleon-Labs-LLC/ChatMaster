"""
Regression tests for compliance date arithmetic and impersonation blocking.

Covers:
- AIDisclosureManager.get_disclosure_stats cutoff crossing month/year boundaries
- HealthCareFilter.should_block_response blocking "professional medical opinion"
"""

from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any, Optional
from unittest.mock import MagicMock

import pytest

from app.compliance.ai_disclosure import AIDisclosureManager
from app.compliance.health_filter import HealthCareFilter
from app.time_utils import utcnow


class _FakeCursor:
    async def fetchone(self) -> tuple:
        return (0,)

    async def fetchall(self) -> list:
        return []


class _FakeStorage:
    """Minimal stand-in for Storage that records executed queries."""

    def __init__(self) -> None:
        self.queries: list[tuple[str, tuple]] = []

    def get_connection(self):
        storage = self

        @asynccontextmanager
        async def _cm():
            db = MagicMock()

            async def _execute(sql: str, params: tuple = ()) -> _FakeCursor:
                storage.queries.append((sql, params))
                return _FakeCursor()

            async def _commit() -> None:
                return None

            db.execute = _execute
            db.commit = _commit
            yield db

        return _cm()


def _cutoff_param(storage: _FakeStorage) -> Optional[Any]:
    sql, params = storage.queries[0]
    assert "shown_at >= ?" in sql
    return params[0]


@pytest.mark.parametrize("days", [1, 30, 90, 365])
async def test_disclosure_stats_cutoff_uses_timedelta(days: int) -> None:
    storage = _FakeStorage()
    manager = AIDisclosureManager(storage)  # type: ignore[arg-type]

    stats = await manager.get_disclosure_stats(days=days)

    assert stats["period_days"] == days
    assert stats["total_disclosures"] == 0
    assert stats["acknowledgment_rate"] == 0.0

    expected = ((utcnow() - timedelta(days=days))
                .replace(hour=0, minute=0, second=0, microsecond=0))
    cutoff = _cutoff_param(storage)
    # Compare the date portion to avoid a midnight race between the two
    # utcnow() calls.
    assert str(cutoff).startswith(expected.date().isoformat())


class TestImpersonationBlocking:
    @pytest.fixture
    def health_filter(self) -> HealthCareFilter:
        return HealthCareFilter()

    def test_blocks_professional_medical_opinion(self, health_filter: HealthCareFilter) -> None:
        should_block, reason = health_filter.should_block_response(
            "In my professional medical opinion, you should rest."
        )
        assert should_block is True
        assert "AB-489" in reason

    def test_blocks_professional_clinical_assessment(self, health_filter: HealthCareFilter) -> None:
        should_block, reason = health_filter.should_block_response(
            "Based on my professional clinical assessment, this looks fine."
        )
        assert should_block is True
        assert "AB-489" in reason

    def test_still_blocks_plain_medical_opinion(self, health_filter: HealthCareFilter) -> None:
        should_block, reason = health_filter.should_block_response(
            "In my medical opinion, take two of these."
        )
        assert should_block is True
        assert "AB-489" in reason

    def test_allows_benign_response(self, health_filter: HealthCareFilter) -> None:
        should_block, reason = health_filter.should_block_response(
            "Here is a summary of the article you asked about."
        )
        assert should_block is False
        assert reason == ""
