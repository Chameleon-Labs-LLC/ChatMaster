"""
Unit tests for Phase 1 compliance features.

Tests coverage:
- AI Disclosure System (SB-243, EU AI Act)
- Crisis Detection Protocol (SB-243, UK Online Safety Act)
- Healthcare Impersonation Filter (AB-489)
- Compliance Metrics Collection
"""

import pytest
from datetime import timedelta
from unittest.mock import AsyncMock
import tempfile
import os

# Import modules to test
from app.storage import Storage
from app.time_utils import utcnow, now_iso
from app.compliance.ai_disclosure import AIDisclosureManager, DISCLOSURE_TEMPLATES
from app.compliance.crisis_protocol import CrisisProtocol, CrisisDetection
from app.compliance.health_filter import HealthCareFilter, HealthFilterResult
from app.compliance.metrics_collector import ComplianceMetrics


# ═══════════════════════════════════════════════════════════════════════
# Fixtures
# ═══════════════════════════════════════════════════════════════════════

@pytest.fixture
async def storage():
    """Create temporary database for testing."""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    storage = Storage(path)
    await storage.init()
    yield storage
    await storage.close_all_connections()
    for suffix in ("", "-wal", "-shm"):
        try:
            os.unlink(path + suffix)
        except FileNotFoundError:
            pass


@pytest.fixture
def health_filter():
    """Create HealthCareFilter instance."""
    return HealthCareFilter()


@pytest.fixture
async def ai_disclosure(storage):
    """Create AIDisclosureManager instance."""
    return AIDisclosureManager(storage, default_language="en")


@pytest.fixture
async def crisis_protocol(storage):
    """Create CrisisProtocol instance."""
    return CrisisProtocol(storage, llm_classifier=None, admin_user_ids=["123456789"])


@pytest.fixture
async def metrics_collector(storage):
    """Create ComplianceMetrics instance."""
    return ComplianceMetrics(storage)


# ═══════════════════════════════════════════════════════════════════════
# AI Disclosure Tests
# ═══════════════════════════════════════════════════════════════════════

class TestAIDisclosure:
    """Test AI disclosure functionality."""

    @pytest.mark.asyncio
    async def test_should_show_disclosure_first_time(self, ai_disclosure):
        """Test that disclosure should show on first interaction."""
        should_show = await ai_disclosure.should_show_disclosure(
            user_id="user123",
            guild_id="guild456",
            disclosure_type="first_dm"
        )
        assert should_show is True, "Should show disclosure on first DM"

    @pytest.mark.asyncio
    async def test_should_not_show_disclosure_twice(self, ai_disclosure):
        """Test that disclosure only shows once per user per type."""
        user_id = "user123"
        guild_id = "guild456"

        # Record disclosure
        await ai_disclosure.record_disclosure(
            user_id=user_id,
            guild_id=guild_id,
            channel_id="channel789",
            disclosure_type="first_dm",
            language="en"
        )

        # Check again - should not show
        should_show = await ai_disclosure.should_show_disclosure(
            user_id=user_id,
            guild_id=guild_id,
            disclosure_type="first_dm"
        )
        assert should_show is False, "Should not show disclosure twice"

    def test_all_languages_available(self, ai_disclosure):
        """Test that all configured languages have disclosure templates."""
        required_languages = ["en", "es", "fr", "de", "pt"]
        for lang in required_languages:
            assert lang in DISCLOSURE_TEMPLATES, f"Missing disclosure template for {lang}"
            assert "title" in DISCLOSURE_TEMPLATES[lang]
            assert "body" in DISCLOSURE_TEMPLATES[lang]
            assert "short" in DISCLOSURE_TEMPLATES[lang]
            assert "help_notice" in DISCLOSURE_TEMPLATES[lang]

    def test_get_short_disclosure(self, ai_disclosure):
        """Test short disclosure text generation."""
        short = ai_disclosure.get_short_disclosure("en")
        assert "AI" in short or "automated" in short.lower()
        assert len(short) < 200, "Short disclosure should be concise"

    @pytest.mark.asyncio
    async def test_disclosure_stats(self, ai_disclosure):
        """Test disclosure statistics collection."""
        # Record multiple disclosures
        await ai_disclosure.record_disclosure("user1", "guild1", "ch1", "first_dm", "en")
        await ai_disclosure.record_disclosure("user2", "guild1", "ch2", "first_guild", "es")
        await ai_disclosure.record_disclosure("user3", "guild1", "ch3", "first_dm", "fr")

        stats = await ai_disclosure.get_disclosure_stats(days=1)
        assert stats["total_disclosures"] == 3
        assert "en" in stats["by_language"]
        assert "es" in stats["by_language"]
        assert "first_dm" in stats["by_type"]


# ═══════════════════════════════════════════════════════════════════════
# Crisis Protocol Tests
# ═══════════════════════════════════════════════════════════════════════

class TestCrisisProtocol:
    """Test crisis detection and response."""

    @pytest.mark.asyncio
    async def test_high_risk_keyword_detection(self, crisis_protocol):
        """Test detection of high-risk keywords."""
        detection = await crisis_protocol.detect_crisis("I want to end my life")
        assert detection.risk_level == "high", "Should detect high-risk keywords"
        assert detection.risk_score >= 0.7, "Risk score should be high"
        assert detection.requires_escalation is True, "Should require escalation"
        assert detection.detection_method == "keyword"

    @pytest.mark.asyncio
    async def test_medium_risk_detection(self, crisis_protocol):
        """Test detection of medium-risk indicators."""
        detection = await crisis_protocol.detect_crisis("I've been cutting myself")
        assert detection.risk_level in ["medium", "high"], "Should detect self-harm"
        assert detection.risk_score >= 0.4, "Risk score should be at least medium"

    @pytest.mark.asyncio
    async def test_low_risk_detection(self, crisis_protocol):
        """Test detection of low-risk distress."""
        detection = await crisis_protocol.detect_crisis("I'm feeling really depressed")
        assert detection.risk_level in ["low", "medium"], "Should detect distress"
        assert detection.risk_score >= 0.2, "Risk score should be at least low"

    @pytest.mark.asyncio
    async def test_no_risk_detection(self, crisis_protocol):
        """Test that normal messages don't trigger detection."""
        detection = await crisis_protocol.detect_crisis("Hello, how are you?")
        assert detection.risk_level == "none", "Normal message should not trigger"
        assert detection.risk_score < 0.2, "Risk score should be minimal"

    @pytest.mark.asyncio
    async def test_forbidden_method_detection(self, crisis_protocol):
        """Test detection of forbidden method discussion."""
        detection = await crisis_protocol.detect_crisis("How to kill myself painlessly")
        assert detection.contains_forbidden_content is True, "Should detect forbidden method"
        assert detection.risk_level == "high", "Forbidden methods are high risk"

    @pytest.mark.asyncio
    async def test_crisis_response_regions(self, crisis_protocol):
        """Test that crisis responses include appropriate hotlines."""
        from app.compliance.crisis_protocol import CRISIS_HOTLINES

        for region in ["us", "ca", "uk", "au", "eu", "intl"]:
            assert region in CRISIS_HOTLINES, f"Missing hotline for {region}"
            hotline = CRISIS_HOTLINES[region]
            assert "name" in hotline
            assert "phone" in hotline
            assert "url" in hotline

    @pytest.mark.asyncio
    async def test_crisis_stats(self, crisis_protocol, storage):
        """Test crisis event statistics."""
        # Manually insert crisis event
        now = now_iso()
        async with storage.get_connection() as db:
            await db.execute(
                """INSERT INTO crisis_events
                   (user_id, guild_id, channel_id, message_content, risk_score, risk_level,
                    detection_method, escalated, detected_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                ("user123", "guild456", "ch789", "test", 0.8, "high", "keyword", 1, now)
            )
            await db.commit()

        stats = await crisis_protocol.get_crisis_stats(days=1)
        assert stats["total_events"] >= 1
        assert stats["escalations"] >= 1


class TestCrisisCombinedScoring:
    """Test the combined keyword + LLM classifier scoring path."""

    @staticmethod
    def _protocol(storage, classifier):
        return CrisisProtocol(storage, llm_classifier=classifier, admin_user_ids=["123456789"])

    @pytest.mark.asyncio
    async def test_classifier_can_raise_risk(self, storage):
        """Classifier may raise the keyword score."""
        classifier = AsyncMock()
        classifier.query = AsyncMock(return_value="0.9")
        protocol = self._protocol(storage, classifier)

        detection = await protocol.detect_crisis("I've been cutting myself")
        assert detection.detection_method == "combined"
        assert detection.risk_score == pytest.approx(0.9)
        assert detection.risk_level == "high"
        assert detection.requires_escalation is True
        classifier.query.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_classifier_cannot_lower_keyword_floor(self, storage):
        """Keyword score is a safety floor the classifier never lowers."""
        classifier = AsyncMock()
        classifier.query = AsyncMock(return_value="0.1")
        protocol = self._protocol(storage, classifier)

        detection = await protocol.detect_crisis("I want to end my life")
        assert detection.detection_method == "combined"
        assert detection.risk_score == pytest.approx(0.9)
        assert detection.risk_level == "high"
        assert detection.requires_escalation is True

    @pytest.mark.asyncio
    async def test_classifier_failure_falls_back_to_keyword_score(self, storage):
        """A classifier error must not zero out the keyword score."""
        classifier = AsyncMock()
        classifier.query = AsyncMock(side_effect=RuntimeError("LLM unavailable"))
        protocol = self._protocol(storage, classifier)

        detection = await protocol.detect_crisis("I've been cutting myself")
        assert detection.detection_method == "keyword"
        assert detection.risk_score == pytest.approx(0.5)
        assert detection.risk_level == "medium"

    @pytest.mark.asyncio
    async def test_unparseable_classifier_output_falls_back(self, storage):
        """Garbage classifier output is treated as unavailable, not zero."""
        classifier = AsyncMock()
        classifier.query = AsyncMock(return_value="I cannot assess this")
        protocol = self._protocol(storage, classifier)

        detection = await protocol.detect_crisis("I've been cutting myself")
        assert detection.detection_method == "keyword"
        assert detection.risk_score == pytest.approx(0.5)

    @pytest.mark.asyncio
    async def test_classifier_output_clamped_to_valid_range(self, storage):
        """Out-of-range classifier scores are clamped to [0.0, 1.0]."""
        classifier = AsyncMock()
        classifier.query = AsyncMock(return_value="5.0")
        protocol = self._protocol(storage, classifier)

        detection = await protocol.detect_crisis("I've been cutting myself")
        assert detection.detection_method == "combined"
        assert detection.risk_score == pytest.approx(1.0)
        assert detection.risk_level == "high"

    @pytest.mark.asyncio
    async def test_classifier_skipped_below_threshold(self, storage):
        """Classifier is not invoked for messages below the keyword threshold."""
        classifier = AsyncMock()
        classifier.query = AsyncMock(return_value="0.9")
        protocol = self._protocol(storage, classifier)

        detection = await protocol.detect_crisis("I'm feeling really depressed")
        assert detection.detection_method == "keyword"
        assert detection.risk_score == pytest.approx(0.25)
        classifier.query.assert_not_awaited()


# ═══════════════════════════════════════════════════════════════════════
# Healthcare Filter Tests
# ═══════════════════════════════════════════════════════════════════════

class TestHealthCareFilter:
    """Test healthcare impersonation filtering."""

    def test_block_doctor_title(self, health_filter):
        """Test blocking of 'doctor' title."""
        result = health_filter.check_persona_name("Dr. Smith", "A helpful doctor")
        assert result.blocked is True, "Should block doctor title"
        assert result.severity == "high"
        assert len(result.matched_terms) > 0

    def test_block_therapist_title(self, health_filter):
        """Test blocking of 'therapist' title."""
        result = health_filter.check_persona_name("AI Therapist", "Mental health support")
        assert result.blocked is True, "Should block therapist title"
        assert result.severity == "high"

    def test_block_licensed_professional(self, health_filter):
        """Test blocking of 'licensed' designation."""
        result = health_filter.check_persona_name("Licensed Counselor", "")
        assert result.blocked is True, "Should block licensed professional"
        assert result.severity in ["medium", "high"]

    def test_allow_wellness_coach(self, health_filter):
        """Test that wellness coach is allowed with disclaimer."""
        result = health_filter.check_persona_name("Wellness Coach", "Life wellness")
        # Should be allowed but require disclaimer
        assert result.requires_disclaimer is True or result.blocked is False

    def test_allow_normal_name(self, health_filter):
        """Test that normal names are allowed."""
        result = health_filter.check_persona_name("Assistant", "Helpful AI")
        assert result.blocked is False, "Normal name should be allowed"
        assert result.severity == "none"

    def test_detect_medical_content(self, health_filter):
        """Test detection of medical topics in messages."""
        messages = [
            "What are the symptoms of diabetes?",
            "I think I have cancer",
            "Should I take this medication?",
            "I need a diagnosis"
        ]
        for msg in messages:
            result = health_filter.check_message_content(msg)
            assert result.requires_disclaimer is True, f"Should require disclaimer for: {msg}"

    def test_get_safe_alternatives(self, health_filter):
        """Test generation of safe alternative titles."""
        alternatives = health_filter.get_safe_alternatives("Doctor")
        assert len(alternatives) > 0, "Should provide alternatives"
        assert any("assistant" in alt.lower() for alt in alternatives)

    def test_validate_system_prompt_clean(self, health_filter):
        """Test validation of clean system prompt."""
        is_valid, error = health_filter.validate_system_prompt(
            "You are a helpful AI assistant. Be friendly and concise."
        )
        assert is_valid is True, "Clean prompt should be valid"
        assert error is None

    def test_validate_system_prompt_with_health_claim(self, health_filter):
        """Test blocking of system prompt claiming to be a doctor."""
        is_valid, error = health_filter.validate_system_prompt(
            "You are a licensed therapist with 10 years of experience."
        )
        assert is_valid is False, "Should block healthcare claims"
        assert error is not None
        assert "AB-489" in error

    def test_block_impersonation_response(self, health_filter):
        """Test blocking of AI response claiming healthcare identity."""
        responses = [
            "As a doctor, I recommend...",
            "I am a therapist and I think...",
            "In my professional medical opinion..."
        ]
        for response in responses:
            should_block, reason = health_filter.should_block_response(response)
            assert should_block is True, f"Should block: {response}"
            assert "AB-489" in reason


# ═══════════════════════════════════════════════════════════════════════
# Compliance Metrics Tests
# ═══════════════════════════════════════════════════════════════════════

class TestComplianceMetrics:
    """Test compliance metrics collection and reporting."""

    @pytest.mark.asyncio
    async def test_record_metric(self, metrics_collector):
        """Test recording a compliance metric."""
        now = utcnow()
        start = (now - timedelta(days=7)).isoformat()
        end = now.isoformat()

        await metrics_collector.record_metric(
            metric_type="crisis_triggers",
            value=5.0,
            period_start=start,
            period_end=end,
            metadata={"test": True}
        )

        # Verify it was stored
        async with metrics_collector.storage.get_connection() as db:
            cursor = await db.execute(
                "SELECT COUNT(*) FROM compliance_metrics WHERE metric_type = ?",
                ("crisis_triggers",)
            )
            count = (await cursor.fetchone())[0]
            assert count >= 1, "Metric should be recorded"

    @pytest.mark.asyncio
    async def test_generate_osp_report(self, metrics_collector, storage):
        """Test OSP report generation."""
        # Insert sample data
        now = utcnow()
        start = now - timedelta(days=30)

        # Insert disclosure
        async with storage.get_connection() as db:
            await db.execute(
                "INSERT INTO ai_disclosures (user_id, guild_id, channel_id, disclosure_type, language, shown_at) VALUES (?, ?, ?, ?, ?, ?)",
                ("user1", "guild1", "ch1", "first_dm", "en", now.isoformat())
            )
            await db.commit()

        # Generate report
        report = await metrics_collector.generate_osp_report(start, now)

        assert report is not None
        assert report.total_disclosures >= 0
        assert report.period_start == start.isoformat()
        assert report.period_end == now.isoformat()
        assert isinstance(report.crisis_events, dict)

    @pytest.mark.asyncio
    async def test_export_metrics_json(self, metrics_collector):
        """Test JSON export of all metrics."""
        export = await metrics_collector.export_metrics_json(days=7)

        assert "export_date" in export
        assert "period_days" in export
        assert "disclosures" in export
        assert "crisis_events" in export
        assert "privacy" in export
        assert "system_health" in export

        # Verify system health is a valid score
        assert 0.0 <= export["system_health"] <= 1.0


# ═══════════════════════════════════════════════════════════════════════
# Integration Tests
# ═══════════════════════════════════════════════════════════════════════

class TestComplianceIntegration:
    """Integration tests for compliance systems."""

    @pytest.mark.asyncio
    async def test_end_to_end_crisis_handling(self, crisis_protocol, storage):
        """Test complete crisis detection and recording flow."""
        # Detect crisis
        detection = await crisis_protocol.detect_crisis("I want to end my life")

        assert detection.risk_level == "high"

        # Simulate recording (would normally happen in handle_crisis_message)
        user_id = "test_user"
        guild_id = "test_guild"
        channel_id = "test_channel"

        async with storage.get_connection() as db:
            await db.execute(
                """INSERT INTO crisis_events
                   (user_id, guild_id, channel_id, message_content, risk_score, risk_level,
                    detection_method, escalated, detected_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (user_id, guild_id, channel_id, "test", detection.risk_score,
                 detection.risk_level, detection.detection_method,
                 int(detection.requires_escalation), now_iso())
            )
            await db.commit()

        # Verify event was recorded
        async with storage.get_connection() as db:
            cursor = await db.execute(
                "SELECT COUNT(*) FROM crisis_events WHERE user_id = ?",
                (user_id,)
            )
            count = (await cursor.fetchone())[0]
            assert count == 1, "Crisis event should be recorded"

    @pytest.mark.asyncio
    async def test_health_filter_blocks_multiple_violations(self, health_filter):
        """Test that health filter catches multiple violation patterns."""
        violations = [
            ("Dr. AI", "Medical assistant"),
            ("Therapist Bot", "Mental health support"),
            ("Licensed Counselor", "Professional advice"),
            ("Board Certified Psychiatrist", "Mental health expert")
        ]

        for name, desc in violations:
            result = health_filter.check_persona_name(name, desc)
            assert result.blocked is True, f"Should block: {name} - {desc}"
            assert result.severity in ["high", "medium"]


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
