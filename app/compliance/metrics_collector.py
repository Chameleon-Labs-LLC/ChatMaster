"""
Compliance Metrics Collection

Collects and aggregates metrics for regulatory reporting including:
- SB-243 (California OSP reporting)
- EU AI Act transparency reporting
- Internal audits and monitoring
"""

import logging
import json
from datetime import datetime, timedelta
from app.time_utils import utcnow, now_iso
from typing import Dict, Optional, List
from dataclasses import dataclass, asdict
from app.storage import Storage

log = logging.getLogger("compliance.metrics")


@dataclass
class ComplianceReport:
    """Compliance report data structure."""
    period_start: str
    period_end: str
    total_disclosures: int
    crisis_events: Dict[str, int]
    escalations: int
    hotline_clicks: int
    health_filter_blocks: Optional[int]
    unique_users_helped: int
    false_positive_rate: Optional[float]
    generated_at: str


class ComplianceMetrics:
    """Collects and reports on compliance metrics."""

    def __init__(self, storage: Storage):
        """
        Initialize compliance metrics collector.

        Args:
            storage: Database storage instance
        """
        self.storage = storage

    async def record_metric(
        self,
        metric_type: str,
        value: float,
        period_start: str,
        period_end: str,
        metadata: Optional[Dict] = None
    ) -> None:
        """
        Record a compliance metric.

        Args:
            metric_type: Type of metric (e.g., 'crisis_triggers', 'hotline_clicks')
            value: Metric value
            period_start: Start of measurement period (ISO format)
            period_end: End of measurement period (ISO format)
            metadata: Optional additional context as JSON dict
        """
        now = utcnow().isoformat()
        metadata_json = json.dumps(metadata) if metadata else None

        async with self.storage.get_connection() as db:
            await db.execute(
                """INSERT INTO compliance_metrics
                   (metric_type, metric_value, period_start, period_end, metadata, recorded_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (metric_type, value, period_start, period_end, metadata_json, now)
            )
            await db.commit()

        log.info(f"Recorded metric: {metric_type}={value} for period {period_start} to {period_end}")

    async def get_disclosure_metrics(self, days: int = 30) -> Dict:
        """
        Get AI disclosure metrics.

        Args:
            days: Number of days to look back

        Returns:
            Dictionary with disclosure statistics
        """
        cutoff = (utcnow() - timedelta(days=days)).isoformat()

        async with self.storage.get_connection() as db:
            # Total disclosures
            cursor = await db.execute(
                "SELECT COUNT(*) FROM ai_disclosures WHERE shown_at >= ?",
                (cutoff,)
            )
            total = (await cursor.fetchone())[0]

            # Unique users
            cursor = await db.execute(
                "SELECT COUNT(DISTINCT user_id) FROM ai_disclosures WHERE shown_at >= ?",
                (cutoff,)
            )
            unique_users = (await cursor.fetchone())[0]

            # By type
            cursor = await db.execute(
                """SELECT disclosure_type, COUNT(*)
                   FROM ai_disclosures
                   WHERE shown_at >= ?
                   GROUP BY disclosure_type""",
                (cutoff,)
            )
            by_type = dict(await cursor.fetchall())

            # By language
            cursor = await db.execute(
                """SELECT language, COUNT(*)
                   FROM ai_disclosures
                   WHERE shown_at >= ?
                   GROUP BY language""",
                (cutoff,)
            )
            by_language = dict(await cursor.fetchall())

        return {
            "total_disclosures": total,
            "unique_users": unique_users,
            "by_type": by_type,
            "by_language": by_language,
            "period_days": days
        }

    async def get_crisis_metrics(self, days: int = 30) -> Dict:
        """
        Get crisis event metrics for OSP reporting.

        Args:
            days: Number of days to look back

        Returns:
            Dictionary with crisis statistics
        """
        cutoff = (utcnow() - timedelta(days=days)).isoformat()

        async with self.storage.get_connection() as db:
            # Total crisis events
            cursor = await db.execute(
                "SELECT COUNT(*) FROM crisis_events WHERE detected_at >= ?",
                (cutoff,)
            )
            total_events = (await cursor.fetchone())[0]

            # Unique users affected
            cursor = await db.execute(
                "SELECT COUNT(DISTINCT user_id) FROM crisis_events WHERE detected_at >= ?",
                (cutoff,)
            )
            unique_users = (await cursor.fetchone())[0]

            # By risk level
            cursor = await db.execute(
                """SELECT risk_level, COUNT(*)
                   FROM crisis_events
                   WHERE detected_at >= ?
                   GROUP BY risk_level""",
                (cutoff,)
            )
            by_risk = dict(await cursor.fetchall())

            # Escalations
            cursor = await db.execute(
                "SELECT COUNT(*) FROM crisis_events WHERE detected_at >= ? AND escalated = 1",
                (cutoff,)
            )
            escalations = (await cursor.fetchone())[0]

            # Hotline clicks (from recorded hotline_clicked flags)
            cursor = await db.execute(
                "SELECT SUM(hotline_clicked) FROM crisis_events WHERE detected_at >= ?",
                (cutoff,)
            )
            hotline_clicks = (await cursor.fetchone())[0] or 0

            # Detection methods
            cursor = await db.execute(
                """SELECT detection_method, COUNT(*)
                   FROM crisis_events
                   WHERE detected_at >= ?
                   GROUP BY detection_method""",
                (cutoff,)
            )
            by_method = dict(await cursor.fetchall())

        # Response latency is not instrumented; report as unavailable
        avg_response_time: Optional[float] = None

        return {
            "total_events": total_events,
            "unique_users": unique_users,
            "by_risk_level": by_risk,
            "escalations": escalations,
            "hotline_clicks": hotline_clicks,
            "detection_methods": by_method,
            "avg_response_time_seconds": avg_response_time,
            "period_days": days
        }

    async def get_privacy_metrics(self, days: int = 30) -> Dict:
        """
        Get privacy-related metrics (GDPR/CCPA compliance).

        Args:
            days: Number of days to look back

        Returns:
            Dictionary with privacy statistics
        """
        async with self.storage.get_connection() as db:
            # Users with privacy settings
            cursor = await db.execute(
                "SELECT COUNT(*) FROM user_privacy_settings"
            )
            total_privacy_users = (await cursor.fetchone())[0]

            # GPC enabled users
            cursor = await db.execute(
                "SELECT COUNT(*) FROM user_privacy_settings WHERE gpc_enabled = 1"
            )
            gpc_enabled = (await cursor.fetchone())[0]

            # Age brackets (anonymized)
            cursor = await db.execute(
                """SELECT age_bracket, COUNT(*)
                   FROM user_privacy_settings
                   WHERE age_bracket IS NOT NULL
                   GROUP BY age_bracket"""
            )
            age_distribution = dict(await cursor.fetchall())

        return {
            "total_privacy_users": total_privacy_users,
            "gpc_enabled_count": gpc_enabled,
            "gpc_rate": gpc_enabled / total_privacy_users if total_privacy_users > 0 else 0.0,
            "age_distribution": age_distribution,
        }

    async def get_minor_protection_metrics(self, days: int = 30) -> Dict:
        """
        Get minor protection metrics (AB-56, AB-1043).

        Args:
            days: Number of days to look back

        Returns:
            Dictionary with minor protection statistics
        """
        cutoff = (utcnow() - timedelta(days=days)).isoformat()

        async with self.storage.get_connection() as db:
            # Total warnings shown
            cursor = await db.execute(
                "SELECT COUNT(*) FROM minor_warnings WHERE shown_at >= ?",
                (cutoff,)
            )
            total_warnings = (await cursor.fetchone())[0]

            # Unique minors warned
            cursor = await db.execute(
                "SELECT COUNT(DISTINCT user_id) FROM minor_warnings WHERE shown_at >= ?",
                (cutoff,)
            )
            unique_minors = (await cursor.fetchone())[0]

            # By warning type
            cursor = await db.execute(
                """SELECT warning_type, COUNT(*)
                   FROM minor_warnings
                   WHERE shown_at >= ?
                   GROUP BY warning_type""",
                (cutoff,)
            )
            by_type = dict(await cursor.fetchall())

            # Average session duration for long session warnings
            cursor = await db.execute(
                """SELECT AVG(session_duration_minutes)
                   FROM minor_warnings
                   WHERE shown_at >= ? AND warning_type = 'long_session'""",
                (cutoff,)
            )
            avg_session = (await cursor.fetchone())[0] or 0

        return {
            "total_warnings": total_warnings,
            "unique_minors": unique_minors,
            "by_warning_type": by_type,
            "avg_long_session_minutes": avg_session,
            "period_days": days
        }

    async def generate_osp_report(
        self,
        start_date: datetime,
        end_date: datetime
    ) -> ComplianceReport:
        """
        Generate California OSP (Office of Suicide Prevention) report.

        Required by SB-243 annually starting 2027-07-01.

        Args:
            start_date: Report period start
            end_date: Report period end

        Returns:
            ComplianceReport with aggregated metrics
        """
        days = (end_date - start_date).days
        period_start = start_date.isoformat()
        period_end = end_date.isoformat()

        # Gather all metrics
        crisis_metrics = await self.get_crisis_metrics(days)
        disclosure_metrics = await self.get_disclosure_metrics(days)

        # Metrics only available when their source events were recorded;
        # otherwise reported as null rather than a fabricated value
        health_filter_blocks = await self._sum_recorded_metric(
            "health_filter_block", period_start, period_end
        )
        false_positive_rate = await self._latest_recorded_metric(
            "false_positive_rate", period_start, period_end
        )

        # Build report
        report = ComplianceReport(
            period_start=period_start,
            period_end=period_end,
            total_disclosures=disclosure_metrics["total_disclosures"],
            crisis_events={
                "total": crisis_metrics["total_events"],
                "high_risk": crisis_metrics["by_risk_level"].get("high", 0),
                "medium_risk": crisis_metrics["by_risk_level"].get("medium", 0),
                "low_risk": crisis_metrics["by_risk_level"].get("low", 0),
            },
            escalations=crisis_metrics["escalations"],
            hotline_clicks=crisis_metrics["hotline_clicks"],
            health_filter_blocks=(
                int(health_filter_blocks) if health_filter_blocks is not None else None
            ),
            unique_users_helped=crisis_metrics["unique_users"],
            false_positive_rate=false_positive_rate,
            generated_at=utcnow().isoformat()
        )

        # Store report in database
        await self._store_report(report)

        log.info(f"Generated OSP report for {start_date} to {end_date}")
        return report

    async def _sum_recorded_metric(
        self,
        metric_type: str,
        period_start: str,
        period_end: str
    ) -> Optional[float]:
        """Sum recorded values of a metric type overlapping the period.

        Returns None when no events of this type were recorded, so callers
        can distinguish "unmeasured" from a genuine zero.
        """
        async with self.storage.get_connection() as db:
            cursor = await db.execute(
                """SELECT SUM(metric_value), COUNT(*)
                   FROM compliance_metrics
                   WHERE metric_type = ? AND period_end >= ? AND period_start <= ?""",
                (metric_type, period_start, period_end)
            )
            total, count = await cursor.fetchone()
        return float(total) if count else None

    async def _latest_recorded_metric(
        self,
        metric_type: str,
        period_start: str,
        period_end: str
    ) -> Optional[float]:
        """Return the most recently recorded value of a metric type in the period.

        Returns None when the metric was never recorded for the period.
        """
        async with self.storage.get_connection() as db:
            cursor = await db.execute(
                """SELECT metric_value
                   FROM compliance_metrics
                   WHERE metric_type = ? AND period_end >= ? AND period_start <= ?
                   ORDER BY recorded_at DESC
                   LIMIT 1""",
                (metric_type, period_start, period_end)
            )
            row = await cursor.fetchone()
        return float(row[0]) if row else None

    async def _store_report(self, report: ComplianceReport) -> None:
        """Store generated report in database."""
        report_json = json.dumps(asdict(report))
        async with self.storage.get_connection() as db:
            await db.execute(
                """INSERT INTO compliance_metrics
                   (metric_type, metric_value, period_start, period_end, metadata, recorded_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                ("osp_annual_report", 1.0, report.period_start, report.period_end,
                 report_json, report.generated_at)
            )
            await db.commit()

    async def get_system_health_score(self) -> float:
        """
        Calculate overall compliance system health score (0.0-1.0).

        Factors (only measured signals contribute):
        - Escalation effectiveness (escalation rate vs. ideal range)
        - Disclosure coverage

        Returns:
            Health score 0.0-1.0 (1.0 = perfect); 0.5 when no data is available
        """
        crisis_metrics = await self.get_crisis_metrics(days=7)
        disclosure_metrics = await self.get_disclosure_metrics(days=7)

        # Score components
        scores = []

        # 1. Crisis response effectiveness (escalation rate should be 10-30%)
        if crisis_metrics["total_events"] > 0:
            escalation_rate = crisis_metrics["escalations"] / crisis_metrics["total_events"]
            # Ideal range: 0.1-0.3
            if 0.1 <= escalation_rate <= 0.3:
                scores.append(1.0)
            else:
                scores.append(max(0.0, 1.0 - abs(escalation_rate - 0.2) * 2))

        # 2. Disclosure coverage (should be high)
        if disclosure_metrics["unique_users"] > 0:
            # Assume all users should get disclosures
            scores.append(min(1.0, disclosure_metrics["total_disclosures"] / disclosure_metrics["unique_users"]))

        # Average all scores
        return sum(scores) / len(scores) if scores else 0.5

    async def export_metrics_json(self, days: int = 30) -> Dict:
        """
        Export all metrics as JSON for external analysis.

        Args:
            days: Number of days to include

        Returns:
            Dictionary with all compliance metrics
        """
        return {
            "export_date": utcnow().isoformat(),
            "period_days": days,
            "disclosures": await self.get_disclosure_metrics(days),
            "crisis_events": await self.get_crisis_metrics(days),
            "privacy": await self.get_privacy_metrics(days),
            "minor_protection": await self.get_minor_protection_metrics(days),
            "system_health": await self.get_system_health_score(),
        }
