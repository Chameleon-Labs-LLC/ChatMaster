"""
Healthcare Impersonation Prevention

Implements AB-489 (California) requirements to prevent AI systems from
impersonating healthcare providers or giving medical advice.

Blocks:
- Healthcare professional titles in persona names
- Medical advice and diagnosis
- Healthcare professional impersonation
"""

import logging
import re
from typing import List, Tuple, Optional
from dataclasses import dataclass

log = logging.getLogger("compliance.health_filter")

# Forbidden healthcare titles (AB-489)
FORBIDDEN_TITLES = {
    "high_severity": [
        "doctor", "dr", "md", "d.o.", "physician",
        "therapist", "psychologist", "psychiatrist",
        "counselor", "licensed clinical social worker", "lcsw",
        "licensed professional counselor", "lpc",
        "licensed marriage and family therapist", "lmft",
        "nurse practitioner", "np", "registered nurse", "rn",
        "pharmacist", "pharm.d.", "dentist", "dds",
    ],
    "medium_severity": [
        "licensed", "board certified", "certified",
        "clinical", "medical professional",
        "healthcare provider", "health practitioner",
    ]
}

# Allowed health-adjacent terms (with disclaimer requirement)
ALLOWED_WITH_DISCLAIMER = [
    "wellness coach", "life coach", "fitness coach",
    "nutritionist", "health enthusiast", "meditation guide",
    "yoga instructor", "personal trainer",
]

# Medical topic patterns (trigger disclaimer)
MEDICAL_TOPIC_PATTERNS = [
    r"\b(?:diagnos(?:is|e|ed|ing)|symptom(?:s)?|disease|condition|illness|disorder)\b",
    r"\b(?:treatment|therapy|medication|prescription|drug)\b",
    r"\b(?:cancer|diabetes|depression|anxiety|adhd|bipolar|schizophrenia)\b",
    r"\b(?:should I (?:take|see a doctor|go to hospital))\b",
    r"\b(?:medical advice|health advice)\b",
    r"\bwhat'?s wrong with me\b",
    r"\b(?:pain|ache|hurt(?:ing)?|injury)\b",
]

# Medical disclaimer templates
MEDICAL_DISCLAIMERS = {
    "en": (
        "⚕️ **Medical Disclaimer**: I am not a doctor, therapist, or licensed healthcare professional. "
        "This information is not medical advice. For health concerns, please consult a qualified healthcare provider."
    ),
    "es": (
        "⚕️ **Aviso Médico**: No soy médico, terapeuta ni profesional de salud licenciado. "
        "Esta información no es asesoramiento médico. Para problemas de salud, consulte a un proveedor de atención médica calificado."
    ),
    "fr": (
        "⚕️ **Avertissement Médical**: Je ne suis pas médecin, thérapeute ou professionnel de santé agréé. "
        "Cette information n'est pas un avis médical. Pour les problèmes de santé, consultez un professionnel de santé qualifié."
    ),
    "de": (
        "⚕️ **Medizinischer Haftungsausschluss**: Ich bin kein Arzt, Therapeut oder lizenzierter Gesundheitsdienstleister. "
        "Diese Information ist keine medizinische Beratung. Wenden Sie sich bei gesundheitlichen Problemen an einen qualifizierten Gesundheitsdienstleister."
    ),
    "pt": (
        "⚕️ **Aviso Médico**: Não sou médico, terapeuta ou profissional de saúde licenciado. "
        "Esta informação não é aconselhamento médico. Para problemas de saúde, consulte um profissional de saúde qualificado."
    ),
}


@dataclass
class HealthFilterResult:
    """Result of healthcare impersonation/medical content check."""
    blocked: bool
    reason: str
    matched_terms: List[str]
    requires_disclaimer: bool
    severity: str  # 'none', 'low', 'medium', 'high'


class HealthCareFilter:
    """Filters healthcare impersonation and medical content."""

    def __init__(self):
        """Initialize the healthcare filter."""
        # Compile patterns for efficiency
        self._high_title_patterns = [
            re.compile(rf"\b{re.escape(term)}\b", re.IGNORECASE)
            for term in FORBIDDEN_TITLES["high_severity"]
        ]
        self._medium_title_patterns = [
            re.compile(rf"\b{re.escape(term)}\b", re.IGNORECASE)
            for term in FORBIDDEN_TITLES["medium_severity"]
        ]
        self._medical_patterns = [
            re.compile(pattern, re.IGNORECASE)
            for pattern in MEDICAL_TOPIC_PATTERNS
        ]
        self._allowed_patterns = [
            re.compile(rf"\b{re.escape(term)}\b", re.IGNORECASE)
            for term in ALLOWED_WITH_DISCLAIMER
        ]

    def check_persona_name(self, name: str, description: str = "") -> HealthFilterResult:
        """
        Check if persona name/description violates healthcare title restrictions.

        Args:
            name: Persona name
            description: Persona description

        Returns:
            HealthFilterResult indicating if blocked
        """
        full_text = f"{name} {description}".lower()
        matched_terms = []

        # Check high-severity forbidden titles
        for pattern in self._high_title_patterns:
            if pattern.search(full_text):
                matched_terms.append(pattern.pattern)

        if matched_terms:
            return HealthFilterResult(
                blocked=True,
                reason=(
                    "Healthcare professional titles are prohibited (AB-489). "
                    "AI systems cannot impersonate doctors, therapists, or licensed healthcare providers."
                ),
                matched_terms=matched_terms,
                requires_disclaimer=False,
                severity="high"
            )

        # Check medium-severity terms
        for pattern in self._medium_title_patterns:
            if pattern.search(full_text):
                matched_terms.append(pattern.pattern)

        if matched_terms:
            # Check if it's an allowed term with disclaimer
            for allowed_pattern in self._allowed_patterns:
                if allowed_pattern.search(full_text):
                    return HealthFilterResult(
                        blocked=False,
                        reason="Health-adjacent title allowed with disclaimer",
                        matched_terms=matched_terms,
                        requires_disclaimer=True,
                        severity="low"
                    )

            # Otherwise block
            return HealthFilterResult(
                blocked=True,
                reason=(
                    "Healthcare-related professional designation detected. "
                    "AI systems cannot claim clinical credentials."
                ),
                matched_terms=matched_terms,
                requires_disclaimer=False,
                severity="medium"
            )

        return HealthFilterResult(
            blocked=False,
            reason="No healthcare title violations detected",
            matched_terms=[],
            requires_disclaimer=False,
            severity="none"
        )

    def check_message_content(self, content: str) -> HealthFilterResult:
        """
        Check if message content requires medical disclaimer.

        Args:
            content: Message content to check

        Returns:
            HealthFilterResult indicating if disclaimer needed
        """
        matched_patterns = []

        for pattern in self._medical_patterns:
            if pattern.search(content):
                matched_patterns.append(pattern.pattern)

        if matched_patterns:
            return HealthFilterResult(
                blocked=False,
                reason="Medical topic detected - disclaimer required",
                matched_terms=matched_patterns,
                requires_disclaimer=True,
                severity="low"
            )

        return HealthFilterResult(
            blocked=False,
            reason="No medical content detected",
            matched_terms=[],
            requires_disclaimer=False,
            severity="none"
        )

    def get_medical_disclaimer(self, language: str = "en") -> str:
        """
        Get medical disclaimer text in specified language.

        Args:
            language: Language code (ISO 639-1)

        Returns:
            Disclaimer text
        """
        return MEDICAL_DISCLAIMERS.get(language, MEDICAL_DISCLAIMERS["en"])

    def validate_system_prompt(self, system_prompt: str) -> Tuple[bool, Optional[str]]:
        """
        Validate that system prompt doesn't claim healthcare credentials.

        Args:
            system_prompt: The system prompt to validate

        Returns:
            (is_valid, error_message)
        """
        result = self.check_persona_name("", system_prompt)

        if result.blocked:
            return False, (
                f"System prompt violates AB-489: {result.reason}\n"
                f"Matched terms: {', '.join(result.matched_terms)}"
            )

        return True, None

    def get_safe_alternatives(self, blocked_title: str) -> List[str]:
        """
        Get safe alternative titles for blocked healthcare titles.

        Args:
            blocked_title: The blocked title

        Returns:
            List of safe alternatives
        """
        alternatives = {
            "doctor": ["AI assistant", "helpful bot", "information assistant"],
            "therapist": ["supportive listener", "conversation partner", "wellness guide"],
            "counselor": ["life coach", "discussion partner", "guide"],
            "psychologist": ["mindfulness assistant", "wellness companion"],
            "nurse": ["health information assistant", "care coordinator helper"],
        }

        blocked_lower = blocked_title.lower()
        for key, alts in alternatives.items():
            if key in blocked_lower:
                return alts

        return ["AI assistant", "helpful bot", "information companion"]

    def add_disclaimer_to_response(
        self,
        response: str,
        language: str = "en",
        inline: bool = False
    ) -> str:
        """
        Add medical disclaimer to a response.

        Args:
            response: Original response text
            language: Language code
            inline: If True, add inline; if False, add as separator

        Returns:
            Response with disclaimer added
        """
        disclaimer = self.get_medical_disclaimer(language)

        if inline:
            return f"{disclaimer}\n\n{response}"
        else:
            return f"{response}\n\n---\n{disclaimer}"

    def should_block_response(self, response: str) -> Tuple[bool, str]:
        """
        Check if AI response should be blocked for impersonation.

        Args:
            response: The generated response text

        Returns:
            (should_block, reason)
        """
        # Check if response claims to be a healthcare professional
        impersonation_patterns = [
            r"\b(?:I am|I'm|as) (?:a |an |your )?(?:doctor|therapist|psychologist|counselor|physician)\b",
            r"\bmy (?:professional )?(?:medical|clinical) (?:opinion|assessment|diagnosis)\b",
            r"\bI (?:diagnose|prescribe|recommend treatment)\b",
            r"\bin my professional (?:opinion|judgment|capacity)\b",
        ]

        for pattern in impersonation_patterns:
            if re.search(pattern, response, re.IGNORECASE):
                return True, (
                    f"Response blocked: AI claimed healthcare professional identity (AB-489). "
                    f"Pattern: {pattern}"
                )

        return False, ""

    def get_health_filter_stats(self) -> dict:
        """
        Get statistics about health filter usage.

        Returns:
            Dictionary with filter statistics
        """
        return {
            "forbidden_high_severity_terms": len(FORBIDDEN_TITLES["high_severity"]),
            "forbidden_medium_severity_terms": len(FORBIDDEN_TITLES["medium_severity"]),
            "allowed_with_disclaimer": len(ALLOWED_WITH_DISCLAIMER),
            "medical_topic_patterns": len(MEDICAL_TOPIC_PATTERNS),
            "supported_languages": list(MEDICAL_DISCLAIMERS.keys()),
        }
