"""Tests for compliance metrics honesty: unmeasured values are null, not fabricated.

Covers:
- Crisis metrics report response time as unavailable (None), not a placeholder
- OSP report emits None for health-filter blocks / false-positive rate when
  no source events were recorded
- OSP report derives those values from recorded compliance_metrics events
  when they exist
- System health score contains no hard-coded responsiveness component
"""

import os
import tempfile
from datetime import timedelta

import pytest

from app.compliance.metrics_collector import ComplianceMetrics
from app.storage import Storage
from app.time_utils import utcnow


@pytest.fixture
async def storage():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    storage = Storage(path)
    await storage.init()
    yield storage
    await storage.close_all_connections()
    os.unlink(path)


@pytest.fixture
def metrics(storage):
    return ComplianceMetrics(storage)


@pytest.mark.asyncio
async def test_crisis_metrics_response_time_unavailable(metrics):
    result = await metrics.get_crisis_metrics(days=7)
    assert result["avg_response_time_seconds"] is None


@pytest.mark.asyncio
async def test_osp_report_unmeasured_values_are_none(metrics):
    end = utcnow()
    start = end - timedelta(days=30)
    report = await metrics.generate_osp_report(start, end)
    assert report.health_filter_blocks is None
    assert report.false_positive_rate is None


@pytest.mark.asyncio
async def test_osp_report_uses_recorded_events(metrics):
    end = utcnow()
    start = end - timedelta(days=30)
    period_start = start.isoformat()
    period_end = end.isoformat()

    await metrics.record_metric("health_filter_block", 3.0, period_start, period_end)
    await metrics.record_metric("health_filter_block", 2.0, period_start, period_end)
    await metrics.record_metric("false_positive_rate", 0.125, period_start, period_end)

    report = await metrics.generate_osp_report(start, end)
    assert report.health_filter_blocks == 5
    assert report.false_positive_rate == 0.125


@pytest.mark.asyncio
async def test_recorded_events_outside_period_ignored(metrics):
    end = utcnow()
    start = end - timedelta(days=30)
    old_start = (start - timedelta(days=90)).isoformat()
    old_end = (start - timedelta(days=60)).isoformat()

    await metrics.record_metric("health_filter_block", 7.0, old_start, old_end)
    await metrics.record_metric("false_positive_rate", 0.5, old_start, old_end)

    report = await metrics.generate_osp_report(start, end)
    assert report.health_filter_blocks is None
    assert report.false_positive_rate is None


@pytest.mark.asyncio
async def test_health_score_no_placeholder_with_empty_data(metrics):
    score = await metrics.get_system_health_score()
    assert score == 0.5
