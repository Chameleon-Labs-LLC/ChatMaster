"""
Compliance module for ChatMaster.

Implements safety, privacy, and regulatory compliance features including:
- AI identity disclosure (SB-243, EU AI Act, BOT Act)
- Crisis/self-harm detection and response (SB-243, UK Online Safety Act)
- Healthcare impersonation prevention (AB-489)
- Privacy controls (GDPR, CCPA/CPRA)
- Minor protection (AB-56, AB-1043)
"""

from app.compliance.ai_disclosure import AIDisclosureManager
from app.compliance.crisis_protocol import CrisisProtocol
from app.compliance.health_filter import HealthCareFilter
from app.compliance.metrics_collector import ComplianceMetrics

__all__ = [
    "AIDisclosureManager",
    "CrisisProtocol",
    "HealthCareFilter",
    "ComplianceMetrics",
]
