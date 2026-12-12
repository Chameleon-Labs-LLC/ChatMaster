"""Model configuration with max tokens, thinking modes, and capabilities.

This module provides model-specific configurations for all supported LLM providers,
including maximum output tokens and extended thinking/reasoning support.

Updated: April 2026
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional, Dict, Tuple
import logging

from app import model_registry

log = logging.getLogger("llm.model_config")


@dataclass
class ModelConfig:
    """Configuration for a specific LLM model."""

    # Model identification
    model_id: str
    provider: str  # openai, anthropic, google

    # Token limits
    max_output_tokens: int
    default_output_tokens: int = 4096
    context_window: int = 128000

    # Thinking/reasoning support
    supports_thinking: bool = False
    thinking_param: Optional[str] = None  # reasoning_effort, extended_thinking, thinkingBudget

    # Provider-specific notes
    uses_max_completion_tokens: bool = False  # OpenAI reasoning models
    requires_beta_header: bool = False  # Anthropic extended thinking
    supports_temperature: bool = True  # Anthropic 4.7+/Fable removed sampling params (400 if sent)


# ============================================================================
# Model Registry - All supported models with their capabilities
# ============================================================================

MODEL_CONFIGS: Dict[str, ModelConfig] = {
    # -------------------------------------------------------------------------
    # OpenAI Models
    # -------------------------------------------------------------------------

    # GPT-5 (flagship) - API supports max 16384 completion tokens
    "gpt-5": ModelConfig(
        model_id="gpt-5",
        provider="openai",
        max_output_tokens=16384,
        default_output_tokens=8192,
        context_window=128000,
        supports_thinking=False,
        uses_max_completion_tokens=True,
    ),
    "openai/gpt-5": ModelConfig(
        model_id="gpt-5",
        provider="openai",
        max_output_tokens=16384,
        default_output_tokens=8192,
        context_window=128000,
        supports_thinking=False,
        uses_max_completion_tokens=True,
    ),
    "openai/gpt-5-chat-latest": ModelConfig(
        model_id="gpt-5-chat-latest",
        provider="openai",
        max_output_tokens=16384,
        default_output_tokens=8192,
        context_window=128000,
        supports_thinking=False,
        uses_max_completion_tokens=True,
    ),

    # GPT-5.2 series (December 2025) - reasoning model with Instant/Thinking/Pro variants
    "gpt-5.2": ModelConfig(
        model_id="gpt-5.2",
        provider="openai",
        max_output_tokens=16384,
        default_output_tokens=8192,
        context_window=128000,
        supports_thinking=True,
        thinking_param="reasoning_effort",
        uses_max_completion_tokens=True,
    ),
    "openai/gpt-5.2": ModelConfig(
        model_id="gpt-5.2",
        provider="openai",
        max_output_tokens=16384,
        default_output_tokens=8192,
        context_window=128000,
        supports_thinking=True,
        thinking_param="reasoning_effort",
        uses_max_completion_tokens=True,
    ),
    # GPT-5.2 Instant (fast, cheap - ideal for simple tasks like reports)
    "gpt-5.2-chat-latest": ModelConfig(
        model_id="gpt-5.2-chat-latest",
        provider="openai",
        max_output_tokens=16384,
        default_output_tokens=4096,
        context_window=128000,
        supports_thinking=False,
        uses_max_completion_tokens=True,
    ),
    "openai/gpt-5.2-chat-latest": ModelConfig(
        model_id="gpt-5.2-chat-latest",
        provider="openai",
        max_output_tokens=16384,
        default_output_tokens=4096,
        context_window=128000,
        supports_thinking=False,
        uses_max_completion_tokens=True,
    ),
    # GPT-5.2 Pro (maximum capability)
    "gpt-5.2-pro": ModelConfig(
        model_id="gpt-5.2-pro",
        provider="openai",
        max_output_tokens=32768,
        default_output_tokens=16000,
        context_window=200000,
        supports_thinking=True,
        thinking_param="reasoning_effort",
        uses_max_completion_tokens=True,
    ),
    "openai/gpt-5.2-pro": ModelConfig(
        model_id="gpt-5.2-pro",
        provider="openai",
        max_output_tokens=32768,
        default_output_tokens=16000,
        context_window=200000,
        supports_thinking=True,
        thinking_param="reasoning_effort",
        uses_max_completion_tokens=True,
    ),

    # GPT-4.1 series
    "gpt-4.1": ModelConfig(
        model_id="gpt-4.1",
        provider="openai",
        max_output_tokens=32768,
        default_output_tokens=8192,
        context_window=1000000,
        uses_max_completion_tokens=True,
    ),
    "gpt-4.1-mini": ModelConfig(
        model_id="gpt-4.1-mini",
        provider="openai",
        max_output_tokens=32768,
        default_output_tokens=8192,
        context_window=1000000,
        uses_max_completion_tokens=True,
    ),

    # GPT-4o series
    "gpt-4o": ModelConfig(
        model_id="gpt-4o",
        provider="openai",
        max_output_tokens=16384,
        default_output_tokens=4096,
        context_window=128000,
        uses_max_completion_tokens=True,
    ),
    "openai/gpt-4o": ModelConfig(
        model_id="gpt-4o",
        provider="openai",
        max_output_tokens=16384,
        default_output_tokens=4096,
        context_window=128000,
        uses_max_completion_tokens=True,
    ),
    "gpt-4o-mini": ModelConfig(
        model_id="gpt-4o-mini",
        provider="openai",
        max_output_tokens=16384,
        default_output_tokens=4096,
        context_window=128000,
        uses_max_completion_tokens=True,
    ),

    # OpenAI Reasoning Models (o-series)
    "o1": ModelConfig(
        model_id="o1",
        provider="openai",
        max_output_tokens=100000,
        default_output_tokens=16000,
        context_window=200000,
        supports_thinking=True,
        thinking_param="reasoning_effort",
        uses_max_completion_tokens=True,
    ),
    "o1-pro": ModelConfig(
        model_id="o1-pro",
        provider="openai",
        max_output_tokens=100000,
        default_output_tokens=16000,
        context_window=200000,
        supports_thinking=True,
        thinking_param="reasoning_effort",
        uses_max_completion_tokens=True,
    ),
    "o3": ModelConfig(
        model_id="o3",
        provider="openai",
        max_output_tokens=100000,
        default_output_tokens=16000,
        context_window=200000,
        supports_thinking=True,
        thinking_param="reasoning_effort",
        uses_max_completion_tokens=True,
    ),
    "o3-pro": ModelConfig(
        model_id="o3-pro",
        provider="openai",
        max_output_tokens=100000,
        default_output_tokens=16000,
        context_window=200000,
        supports_thinking=True,
        thinking_param="reasoning_effort",
        uses_max_completion_tokens=True,
    ),
    "o3-mini": ModelConfig(
        model_id="o3-mini",
        provider="openai",
        max_output_tokens=100000,
        default_output_tokens=16000,
        context_window=200000,
        supports_thinking=True,
        thinking_param="reasoning_effort",
        uses_max_completion_tokens=True,
    ),
    "o3-mini-2025-01-31": ModelConfig(
        model_id="o3-mini-2025-01-31",
        provider="openai",
        max_output_tokens=100000,
        default_output_tokens=16000,
        context_window=200000,
        supports_thinking=True,
        thinking_param="reasoning_effort",
        uses_max_completion_tokens=True,
    ),
    "o4-mini": ModelConfig(
        model_id="o4-mini",
        provider="openai",
        max_output_tokens=100000,
        default_output_tokens=16000,
        context_window=200000,
        supports_thinking=True,
        thinking_param="reasoning_effort",
        uses_max_completion_tokens=True,
    ),

    # GPT-5.4 series (March 2026) - flagship model with 1M+ context
    "gpt-5.4": ModelConfig(
        model_id="gpt-5.4",
        provider="openai",
        max_output_tokens=128000,
        default_output_tokens=8192,
        context_window=1050000,
        supports_thinking=False,
        uses_max_completion_tokens=True,
    ),
    "openai/gpt-5.4": ModelConfig(
        model_id="gpt-5.4",
        provider="openai",
        max_output_tokens=128000,
        default_output_tokens=8192,
        context_window=1050000,
        supports_thinking=False,
        uses_max_completion_tokens=True,
    ),
    "gpt-5.4-pro": ModelConfig(
        model_id="gpt-5.4-pro",
        provider="openai",
        max_output_tokens=128000,
        default_output_tokens=16000,
        context_window=1050000,
        supports_thinking=False,
        uses_max_completion_tokens=True,
    ),
    "openai/gpt-5.4-pro": ModelConfig(
        model_id="gpt-5.4-pro",
        provider="openai",
        max_output_tokens=128000,
        default_output_tokens=16000,
        context_window=1050000,
        supports_thinking=False,
        uses_max_completion_tokens=True,
    ),
    "gpt-5.4-mini": ModelConfig(
        model_id="gpt-5.4-mini",
        provider="openai",
        max_output_tokens=64000,
        default_output_tokens=4096,
        context_window=512000,
        supports_thinking=False,
        uses_max_completion_tokens=True,
    ),
    "openai/gpt-5.4-mini": ModelConfig(
        model_id="gpt-5.4-mini",
        provider="openai",
        max_output_tokens=64000,
        default_output_tokens=4096,
        context_window=512000,
        supports_thinking=False,
        uses_max_completion_tokens=True,
    ),
    "gpt-5.4-nano": ModelConfig(
        model_id="gpt-5.4-nano",
        provider="openai",
        max_output_tokens=32000,
        default_output_tokens=4096,
        context_window=256000,
        supports_thinking=False,
        uses_max_completion_tokens=True,
    ),
    "openai/gpt-5.4-nano": ModelConfig(
        model_id="gpt-5.4-nano",
        provider="openai",
        max_output_tokens=32000,
        default_output_tokens=4096,
        context_window=256000,
        supports_thinking=False,
        uses_max_completion_tokens=True,
    ),

    # -------------------------------------------------------------------------
    # Anthropic Claude Models
    # -------------------------------------------------------------------------

    # Claude 4.6 (latest flagship)
    "claude-opus-4-6": ModelConfig(
        model_id="claude-opus-4-6",
        provider="anthropic",
        max_output_tokens=128000,
        default_output_tokens=8192,
        context_window=200000,
        supports_thinking=True,
        thinking_param="adaptive_thinking",
    ),
    "anthropic/claude-opus-4-6": ModelConfig(
        model_id="claude-opus-4-6",
        provider="anthropic",
        max_output_tokens=128000,
        default_output_tokens=8192,
        context_window=200000,
        supports_thinking=True,
        thinking_param="adaptive_thinking",
    ),

    # Claude Fable 5 (Mythos-class tier above Opus) and Opus 4.7/4.8.
    # These models removed sampling params: sending temperature returns a 400,
    # and thinking must be adaptive (thinking.type.enabled is rejected).
    "claude-fable-5": ModelConfig(
        model_id="claude-fable-5",
        provider="anthropic",
        max_output_tokens=128000,
        default_output_tokens=8192,
        context_window=1000000,
        supports_thinking=True,
        thinking_param="adaptive_thinking",
        supports_temperature=False,
    ),
    "anthropic/claude-fable-5": ModelConfig(
        model_id="claude-fable-5",
        provider="anthropic",
        max_output_tokens=128000,
        default_output_tokens=8192,
        context_window=1000000,
        supports_thinking=True,
        thinking_param="adaptive_thinking",
        supports_temperature=False,
    ),
    "claude-opus-4-8": ModelConfig(
        model_id="claude-opus-4-8",
        provider="anthropic",
        max_output_tokens=128000,
        default_output_tokens=8192,
        context_window=1000000,
        supports_thinking=True,
        thinking_param="adaptive_thinking",
        supports_temperature=False,
    ),
    "anthropic/claude-opus-4-8": ModelConfig(
        model_id="claude-opus-4-8",
        provider="anthropic",
        max_output_tokens=128000,
        default_output_tokens=8192,
        context_window=1000000,
        supports_thinking=True,
        thinking_param="adaptive_thinking",
        supports_temperature=False,
    ),
    "claude-opus-4-7": ModelConfig(
        model_id="claude-opus-4-7",
        provider="anthropic",
        max_output_tokens=128000,
        default_output_tokens=8192,
        context_window=1000000,
        supports_thinking=True,
        thinking_param="adaptive_thinking",
        supports_temperature=False,
    ),
    "anthropic/claude-opus-4-7": ModelConfig(
        model_id="claude-opus-4-7",
        provider="anthropic",
        max_output_tokens=128000,
        default_output_tokens=8192,
        context_window=1000000,
        supports_thinking=True,
        thinking_param="adaptive_thinking",
        supports_temperature=False,
    ),

    # Claude 4.5 series
    "claude-opus-4-5-20251101": ModelConfig(
        model_id="claude-opus-4-5-20251101",
        provider="anthropic",
        max_output_tokens=64000,
        default_output_tokens=8192,
        context_window=200000,
        supports_thinking=True,
        thinking_param="extended_thinking",
        requires_beta_header=True,
    ),
    "anthropic/claude-opus-4-5-20251101": ModelConfig(
        model_id="claude-opus-4-5-20251101",
        provider="anthropic",
        max_output_tokens=64000,
        default_output_tokens=8192,
        context_window=200000,
        supports_thinking=True,
        thinking_param="extended_thinking",
        requires_beta_header=True,
    ),
    "claude-sonnet-4-6": ModelConfig(
        model_id="claude-sonnet-4-6",
        provider="anthropic",
        max_output_tokens=64000,
        default_output_tokens=8192,
        context_window=200000,
        supports_thinking=True,
        thinking_param="extended_thinking",
        requires_beta_header=True,
    ),
    "anthropic/claude-sonnet-4-6": ModelConfig(
        model_id="claude-sonnet-4-6",
        provider="anthropic",
        max_output_tokens=64000,
        default_output_tokens=8192,
        context_window=200000,
        supports_thinking=True,
        thinking_param="extended_thinking",
        requires_beta_header=True,
    ),

    # Claude 4 series
    "claude-opus-4-20250514": ModelConfig(
        model_id="claude-opus-4-20250514",
        provider="anthropic",
        max_output_tokens=64000,
        default_output_tokens=8192,
        context_window=200000,
        supports_thinking=True,
        thinking_param="extended_thinking",
        requires_beta_header=True,
    ),
    "anthropic/claude-opus-4-20250514": ModelConfig(
        model_id="claude-opus-4-20250514",
        provider="anthropic",
        max_output_tokens=64000,
        default_output_tokens=8192,
        context_window=200000,
        supports_thinking=True,
        thinking_param="extended_thinking",
        requires_beta_header=True,
    ),
    "claude-sonnet-4-6": ModelConfig(
        model_id="claude-sonnet-4-6",
        provider="anthropic",
        max_output_tokens=64000,
        default_output_tokens=8192,
        context_window=200000,
        supports_thinking=True,
        thinking_param="extended_thinking",
        requires_beta_header=True,
    ),
    "anthropic/claude-sonnet-4-6": ModelConfig(
        model_id="claude-sonnet-4-6",
        provider="anthropic",
        max_output_tokens=64000,
        default_output_tokens=8192,
        context_window=200000,
        supports_thinking=True,
        thinking_param="extended_thinking",
        requires_beta_header=True,
    ),

    # Claude 3.5 series (still supported)
    "claude-sonnet-4-6": ModelConfig(
        model_id="claude-sonnet-4-6",
        provider="anthropic",
        max_output_tokens=8192,
        default_output_tokens=4096,
        context_window=200000,
        supports_thinking=False,
    ),
    "anthropic/claude-sonnet-4-6": ModelConfig(
        model_id="claude-sonnet-4-6",
        provider="anthropic",
        max_output_tokens=8192,
        default_output_tokens=4096,
        context_window=200000,
        supports_thinking=False,
    ),

    # -------------------------------------------------------------------------
    # Google Gemini Models
    # -------------------------------------------------------------------------

    # Gemini 3.1 Pro Preview (Feb 2026 - most advanced reasoning)
    "gemini-3.1-pro-preview": ModelConfig(
        model_id="gemini-3.1-pro-preview",
        provider="google",
        max_output_tokens=65536,
        default_output_tokens=8192,
        context_window=1048576,
        supports_thinking=True,
        thinking_param="thinking_level",
    ),
    "gemini/gemini-3.1-pro-preview": ModelConfig(
        model_id="gemini-3.1-pro-preview",
        provider="google",
        max_output_tokens=65536,
        default_output_tokens=8192,
        context_window=1048576,
        supports_thinking=True,
        thinking_param="thinking_level",
    ),

    # Gemini 3 Flash Preview (cost-effective, frontier-class performance)
    "gemini-3-flash-preview": ModelConfig(
        model_id="gemini-3-flash-preview",
        provider="google",
        max_output_tokens=65536,
        default_output_tokens=8192,
        context_window=1048576,
        supports_thinking=True,
        thinking_param="thinking_level",
    ),
    "gemini/gemini-3-flash-preview": ModelConfig(
        model_id="gemini-3-flash-preview",
        provider="google",
        max_output_tokens=65536,
        default_output_tokens=8192,
        context_window=1048576,
        supports_thinking=True,
        thinking_param="thinking_level",
    ),

    # Gemini 3 Pro (Nov 2025)
    "gemini-3": ModelConfig(
        model_id="gemini-3",
        provider="google",
        max_output_tokens=65536,
        default_output_tokens=8192,
        context_window=1000000,
        supports_thinking=True,
        thinking_param="thinking_level",
    ),
    "google/gemini-3": ModelConfig(
        model_id="gemini-3",
        provider="google",
        max_output_tokens=65536,
        default_output_tokens=8192,
        context_window=1000000,
        supports_thinking=True,
        thinking_param="thinking_level",
    ),

    # Gemini 2.5 series
    "gemini-2.5-pro": ModelConfig(
        model_id="gemini-2.5-pro",
        provider="google",
        max_output_tokens=65536,
        default_output_tokens=8192,
        context_window=1000000,
        supports_thinking=True,
        thinking_param="thinkingBudget",
    ),
    "google/gemini-2.5-pro": ModelConfig(
        model_id="gemini-2.5-pro",
        provider="google",
        max_output_tokens=65536,
        default_output_tokens=8192,
        context_window=1000000,
        supports_thinking=True,
        thinking_param="thinkingBudget",
    ),
    "gemini-2.5-flash": ModelConfig(
        model_id="gemini-2.5-flash",
        provider="google",
        max_output_tokens=65536,
        default_output_tokens=8192,
        context_window=1000000,
        supports_thinking=True,
        thinking_param="thinkingBudget",
    ),
    "google/gemini-2.5-flash": ModelConfig(
        model_id="gemini-2.5-flash",
        provider="google",
        max_output_tokens=65536,
        default_output_tokens=8192,
        context_window=1000000,
        supports_thinking=True,
        thinking_param="thinkingBudget",
    ),
    "gemini-2.5-flash-lite": ModelConfig(
        model_id="gemini-2.5-flash-lite",
        provider="google",
        max_output_tokens=65536,
        default_output_tokens=8192,
        context_window=1000000,
        supports_thinking=True,
        thinking_param="thinkingBudget",
    ),

    # Gemini 2.0 series
    "gemini-2.0-pro": ModelConfig(
        model_id="gemini-2.0-pro",
        provider="google",
        max_output_tokens=8192,
        default_output_tokens=4096,
        context_window=2000000,
        supports_thinking=False,
    ),
    "gemini-2.0-flash": ModelConfig(
        model_id="gemini-2.0-flash",
        provider="google",
        max_output_tokens=8192,
        default_output_tokens=4096,
        context_window=1000000,
        supports_thinking=False,
    ),
    "google/gemini-2.0-flash": ModelConfig(
        model_id="gemini-2.0-flash",
        provider="google",
        max_output_tokens=8192,
        default_output_tokens=4096,
        context_window=1000000,
        supports_thinking=False,
    ),

    # Gemini 1.5 series (still supported)
    "gemini-1.5-pro": ModelConfig(
        model_id="gemini-1.5-pro",
        provider="google",
        max_output_tokens=8192,
        default_output_tokens=4096,
        context_window=2000000,
        supports_thinking=False,
    ),
    "google/gemini-1.5-pro": ModelConfig(
        model_id="gemini-1.5-pro",
        provider="google",
        max_output_tokens=8192,
        default_output_tokens=4096,
        context_window=2000000,
        supports_thinking=False,
    ),
    "gemini-1.5-flash": ModelConfig(
        model_id="gemini-1.5-flash",
        provider="google",
        max_output_tokens=8192,
        default_output_tokens=4096,
        context_window=1000000,
        supports_thinking=False,
    ),
}

# ============================================================================
# Plain Language Thinking Triggers
# ============================================================================

# Maps user phrases to thinking effort levels
# Order matters - more specific patterns first
THINKING_TRIGGERS: list[Tuple[re.Pattern, str]] = [
    # Ultra/Maximum thinking (highest level)
    (re.compile(r'\bultrathink\b', re.I), 'ultra'),
    (re.compile(r'\bultra[\s-]?think(?:ing)?\b', re.I), 'ultra'),
    (re.compile(r'\bmaximum[\s-]?think(?:ing)?\b', re.I), 'ultra'),
    (re.compile(r'\bmax[\s-]?think(?:ing)?\b', re.I), 'ultra'),
    (re.compile(r'\bdeepest[\s-]?think(?:ing)?\b', re.I), 'ultra'),
    (re.compile(r'\bhardest[\s-]?think(?:ing)?\b', re.I), 'ultra'),
    (re.compile(r'\bextreme[\s-]?think(?:ing)?\b', re.I), 'ultra'),
    (re.compile(r'\bfull[\s-]?power\b', re.I), 'ultra'),
    (re.compile(r'\bgo[\s-]?all[\s-]?out\b', re.I), 'ultra'),
    (re.compile(r'\bspare[\s-]?no[\s-]?expense\b', re.I), 'ultra'),
    (re.compile(r'\bno[\s-]?limits?\b', re.I), 'ultra'),
    (re.compile(r'\bunlimited[\s-]?thinking\b', re.I), 'ultra'),

    # High thinking
    (re.compile(r'\bthink[\s-]?hard(?:er)?\b', re.I), 'high'),
    (re.compile(r'\bthink[\s-]?deeply?\b', re.I), 'high'),
    (re.compile(r'\bdeep[\s-]?think(?:ing)?\b', re.I), 'high'),
    (re.compile(r'\breason[\s-]?hard(?:er)?\b', re.I), 'high'),
    (re.compile(r'\breason[\s-]?deeply?\b', re.I), 'high'),
    (re.compile(r'\bdeep[\s-]?reason(?:ing)?\b', re.I), 'high'),
    (re.compile(r'\bcareful(?:ly)?[\s-]?think\b', re.I), 'high'),
    (re.compile(r'\bthink[\s-]?careful(?:ly)?\b', re.I), 'high'),
    (re.compile(r'\bthorough(?:ly)?[\s-]?think\b', re.I), 'high'),
    (re.compile(r'\bthink[\s-]?thorough(?:ly)?\b', re.I), 'high'),
    (re.compile(r'\bextended[\s-]?thinking\b', re.I), 'high'),
    (re.compile(r'\blong[\s-]?think(?:ing)?\b', re.I), 'high'),
    (re.compile(r'\bmore[\s-]?think(?:ing)?\b', re.I), 'high'),
    (re.compile(r'\bextra[\s-]?think(?:ing)?\b', re.I), 'high'),
    (re.compile(r'\btake[\s-]?(?:your[\s-]?)?time\b', re.I), 'high'),
    (re.compile(r'\bdon\'?t[\s-]?rush\b', re.I), 'high'),
    (re.compile(r'\bno[\s-]?rush\b', re.I), 'high'),
    (re.compile(r'\bchain[\s-]?of[\s-]?thought\b', re.I), 'high'),
    (re.compile(r'\bstep[\s-]?by[\s-]?step\b', re.I), 'high'),
    (re.compile(r'\bwork[\s-]?(?:it[\s-]?)?through\b', re.I), 'high'),
    (re.compile(r'\banalyze[\s-]?(?:this[\s-]?)?careful(?:ly)?\b', re.I), 'high'),
    (re.compile(r'\blet[\s-]?me[\s-]?think\b', re.I), 'high'),
    (re.compile(r'\bplease[\s-]?think\b', re.I), 'high'),
    (re.compile(r'\breally[\s-]?think\b', re.I), 'high'),
    (re.compile(r'\bponder\b', re.I), 'high'),
    (re.compile(r'\bdeliberate\b', re.I), 'high'),
    (re.compile(r'\bcontemplat(?:e|ion)\b', re.I), 'high'),
    (re.compile(r'\bmull[\s-]?(?:it[\s-]?)?over\b', re.I), 'high'),
    (re.compile(r'\bmeditat(?:e|ion)\b', re.I), 'high'),
    (re.compile(r'\breflect[\s-]?on\b', re.I), 'high'),
    (re.compile(r'\buse[\s-]?reasoning\b', re.I), 'high'),
    (re.compile(r'\benable[\s-]?thinking\b', re.I), 'high'),
    (re.compile(r'\bturn[\s-]?on[\s-]?thinking\b', re.I), 'high'),
    (re.compile(r'\bwith[\s-]?thinking\b', re.I), 'high'),

    # Medium thinking (default when thinking requested without intensity)
    (re.compile(r'\bthink(?:ing)?\b', re.I), 'medium'),
    (re.compile(r'\breason(?:ing)?\b', re.I), 'medium'),
    (re.compile(r'\banalyz(?:e|ing)\b', re.I), 'medium'),

    # Low thinking (quick/fast modes)
    (re.compile(r'\bquick[\s-]?think(?:ing)?\b', re.I), 'low'),
    (re.compile(r'\bfast[\s-]?think(?:ing)?\b', re.I), 'low'),
    (re.compile(r'\blight[\s-]?think(?:ing)?\b', re.I), 'low'),
    (re.compile(r'\bbrief[\s-]?think(?:ing)?\b', re.I), 'low'),
    (re.compile(r'\bminimal[\s-]?think(?:ing)?\b', re.I), 'low'),
]

# Maps effort levels to provider-specific values
EFFORT_MAPPING = {
    # OpenAI reasoning_effort values
    "openai": {
        "ultra": "high",  # OpenAI max is "high"
        "max": "high",    # Map to OpenAI's highest
        "high": "high",
        "medium": "medium",
        "low": "low",
    },
    # Anthropic budget_tokens (with extended_thinking=True)
    # For adaptive_thinking models (Opus 4.6+), effort is passed directly instead
    "anthropic": {
        "ultra": 64000,   # Maximum budget (legacy models)
        "max": 64000,     # Maximum budget (legacy models)
        "high": 32000,
        "medium": 16000,
        "low": 8000,
    },
    # Google thinkingBudget tokens
    "google": {
        "ultra": 24576,   # Maximum (can overshoot)
        "max": 24576,
        "high": 16384,
        "medium": 8192,
        "low": 4096,
    },
}


# ============================================================================
# Model Aliases - Common short names mapped to valid model IDs
# ============================================================================

MODEL_ALIASES: Dict[str, str] = {
    # Anthropic short names
    "opus": "anthropic/claude-opus-4-6",
    "anthropic/opus": "anthropic/claude-opus-4-6",
    "claude-opus": "anthropic/claude-opus-4-6",
    "sonnet": "anthropic/claude-sonnet-4-6",
    "anthropic/sonnet": "anthropic/claude-sonnet-4-6",
    "claude-sonnet": "anthropic/claude-sonnet-4-6",
    "haiku": "anthropic/claude-haiku-4-5-20251001",
    "anthropic/haiku": "anthropic/claude-haiku-4-5-20251001",
    "claude-haiku": "anthropic/claude-haiku-4-5-20251001",

    # Gemini short/incorrect names
    "gemini-3.1-pro": "gemini/gemini-3.1-pro-preview",
    "gemini-3.1-pro-preview": "gemini/gemini-3.1-pro-preview",
    "gemini-3-flash": "gemini/gemini-3-flash-preview",
    "gemini-3-flash-preview": "gemini/gemini-3-flash-preview",
    "gemini-flash": "gemini/gemini-3-flash-preview",
    "gemini-pro": "gemini/gemini-3.1-pro-preview",
    "gemini-3-pro-preview": "gemini/gemini-3",
    "gemini-3-pro": "gemini/gemini-3",
    "gemini-3": "gemini/gemini-3",
    "gemini-2.5-pro": "gemini/gemini-2.5-pro",
    "gemini-2.5-flash": "gemini/gemini-2.5-flash",

    # OpenAI short names (passthrough with prefix)
    "gpt-5": "gpt-5",
    "gpt-4o": "gpt-4o",

    # GPT-5.4 short names
    "gpt-5.4": "gpt-5.4",
    "gpt-5.4-mini": "gpt-5.4-mini",
}


# ============================================================================
# Registry family refs — "anthropic/opus" resolves to the current model ID
# ============================================================================

# UI/alias provider names mapped to registry provider keys
_FAMILY_PROVIDER_SYNONYMS = {"google": "gemini"}

# OpenAI id shapes litellm routes without a provider prefix (gpt-*, o1/o3/o4
# series, chatgpt-*, fine-tunes). Anything else — e.g. the registry's
# "chat-latest" — must be sent as "openai/<id>" or litellm raises
# BadRequestError("LLM Provider NOT provided").
_OPENAI_INFERABLE_RE = re.compile(r"^(gpt-|chatgpt-|ft:|o\d)")


def _openai_needs_prefix(model_id: str) -> bool:
    return not _OPENAI_INFERABLE_RE.match(model_id)


def parse_family_ref(model: Optional[str]) -> Optional[Tuple[str, str]]:
    """Parse a registry family reference.

    Accepts qualified refs ("anthropic/opus", "google/flash") and bare family
    names unique across providers ("opus", "gpt-mini").

    Returns:
        (registry_provider, family) tuple, or None if not a family ref.
    """
    if not model:
        return None
    s = model.lower().strip()
    try:
        families = model_registry.get_registry().get("families", {}) or {}
    except Exception:
        return None
    if "/" in s:
        prov, fam = s.split("/", 1)
        prov = _FAMILY_PROVIDER_SYNONYMS.get(prov, prov)
        if fam in (families.get(prov) or {}):
            return (prov, fam)
        return None
    matches = [(prov, s) for prov, fams in families.items() if s in (fams or {})]
    if len(matches) == 1:
        return matches[0]
    return None


def resolve_family_ref(model: Optional[str]) -> Optional[str]:
    """Resolve a family ref to the current concrete model ID in litellm format.

    Returns None when `model` is not a family ref or the registry has no
    current ID for it. Never raises (the registry client falls back to the
    bundled snapshot).
    """
    ref = parse_family_ref(model)
    if not ref:
        return None
    prov, fam = ref
    try:
        concrete = (model_registry.get_registry().get("families", {}) or {}).get(prov, {}).get(fam)
    except Exception:
        return None
    if not concrete:
        return None
    if prov in ("anthropic", "gemini"):
        return f"{prov}/{concrete}"
    if prov == "openai" and _openai_needs_prefix(concrete):
        return f"openai/{concrete}"
    return concrete  # litellm infers OpenAI from gpt-*/o*/chatgpt-*


# litellm routes a "provider/model" string to that provider's endpoint, so a
# personality's model_override (set by any guild moderator) picks which host
# the bot's HTTP client talks to: "ollama/x" connects to localhost:11434, and
# other prefixes reach endpoints the operator never chose. Those responses
# feed httpx's decoders (SNYK-PYTHON-HTTPX-23352778 / -23352826, no fix).
# Overrides may only route to the providers ChatMaster supports. "google" is
# ChatMaster's own name for Gemini (normalize_provider); litellm has no route
# for it, so it never reaches the network.
ALLOWED_OVERRIDE_PROVIDERS = frozenset({"openai", "anthropic", "gemini", "google"})


def is_allowed_model_override(model: Optional[str]) -> bool:
    """Return True when a user-supplied model override routes to a supported provider.

    Checks the string litellm will actually receive (after alias and family
    resolution). A prefixed id must name an allowed provider. A bare id is
    routed the way litellm itself would route it (its hosted-model tables:
    "grok-3", "anthropic.claude-..." for Bedrock), and must land on an
    allowed provider; a bare id litellm cannot route is refused (litellm
    would fail on it anyway). Anything containing a URL or whitespace is
    refused.
    """
    if not isinstance(model, str):
        return False
    model = model.strip()  # callers store and use the stripped value
    if not model:
        return False
    if "://" in model or any(ch.isspace() for ch in model):
        return False
    resolved = resolve_model_name(model)
    if not resolved or "://" in resolved:
        return False
    if "/" in resolved:
        provider = resolved.split("/", 1)[0].lower()
        return provider in ALLOWED_OVERRIDE_PROVIDERS
    try:
        import litellm  # type: ignore

        inferred = litellm.get_llm_provider(resolved)[1]
    except Exception:
        return False
    return inferred in _ALLOWED_INFERRED_PROVIDERS


# litellm's names for the allowed providers when it infers them from a bare
# id ("gpt-3.5-turbo-instruct" is OpenAI's completions endpoint).
_ALLOWED_INFERRED_PROVIDERS = frozenset(
    {"openai", "anthropic", "gemini", "text-completion-openai"}
)


def safe_model_override(model: Optional[str]) -> Optional[str]:
    """Return a stored model override if it is allowed, else None (use the default)."""
    if not model:
        return None
    if isinstance(model, str) and is_allowed_model_override(model.strip()):
        return model.strip()
    log.warning(
        "Ignoring model override %r: it does not route to a supported provider (%s)",
        model, ", ".join(sorted(ALLOWED_OVERRIDE_PROVIDERS)),
    )
    return None


def resolve_model_name(model: str) -> str:
    """Resolve model aliases and ensure proper provider prefixes.

    Handles common short names (e.g., 'opus', 'anthropic/opus') and ensures
    Gemini models have the 'gemini/' prefix required by litellm for API-key routing.

    Args:
        model: Model name or alias

    Returns:
        Resolved model identifier suitable for litellm
    """
    if not model:
        return model

    # Registry family refs ("anthropic/opus", bare "sonnet") take precedence
    # over the static alias table so they always track the latest model.
    family_resolved = resolve_family_ref(model)
    if family_resolved:
        log.info(f"Resolved model family ref '{model}' -> '{family_resolved}'")
        return family_resolved

    # Check alias table (case-insensitive)
    model_lower = model.lower().strip()
    for alias, resolved in MODEL_ALIASES.items():
        if model_lower == alias.lower():
            log.info(f"Resolved model alias '{model}' -> '{resolved}'")
            return resolved

    # Ensure bare Gemini model names get the 'gemini/' prefix
    # litellm requires this prefix for API-key routing vs Vertex AI
    if model_lower.startswith("gemini-") and "/" not in model:
        resolved = f"gemini/{model}"
        log.info(f"Added gemini/ prefix: '{model}' -> '{resolved}'")
        return resolved

    # Bare ids litellm can't route (e.g. registry's "chat-latest") get an
    # explicit openai/ prefix when the synced catalog says they're OpenAI.
    if "/" not in model and _openai_needs_prefix(model_lower):
        from app import llm_models

        try:
            info = llm_models.get_model(model)
        except Exception as e:
            log.debug(f"Catalog lookup failed for '{model}': {e}")
            info = None
        if info and info.provider == "openai":
            resolved = f"openai/{model}"
            log.info(f"Added openai/ prefix: '{model}' -> '{resolved}'")
            return resolved

    return model


# Default thinking parameter per provider for catalog-sourced configs.
# Anthropic: any model new enough to be missing from MODEL_CONFIGS is 4.6+,
# which uses adaptive thinking.
_THINKING_PARAM_BY_PROVIDER = {
    "openai": "reasoning_effort",
    "anthropic": "adaptive_thinking",
    "google": "thinkingBudget",
}

# Anthropic models that removed sampling params (temperature/top_p/top_k return
# a 400). Known: Opus 4.7+, Fable 5, Mythos. Used for catalog-sourced configs;
# llm_client also strips temperature defensively on the API error for models
# this pattern doesn't know about yet.
_ANTHROPIC_NO_SAMPLING = re.compile(r"claude-(fable|mythos)|claude-opus-4-(7|8|9)\b")


def _model_supports_temperature(provider: str, model_id: str) -> bool:
    if provider == "anthropic" and _ANTHROPIC_NO_SAMPLING.search(model_id):
        return False
    return True


def _config_from_catalog(model: str) -> Optional[ModelConfig]:
    """Build a ModelConfig from the registry-synced catalog (app.llm_models).

    Covers models the registry publishes before they are hand-added to
    MODEL_CONFIGS. Returns None when the catalog doesn't know the model.
    """
    from app import llm_models

    bare = model.split("/", 1)[1] if "/" in model else model
    try:
        info = llm_models.get_model(bare) or llm_models.get_model(model)
    except Exception as e:
        log.debug(f"Catalog lookup failed for '{model}': {e}")
        return None
    if not info:
        return None

    supports_thinking = bool(info.capabilities.thinking)
    log.info(
        f"Model '{model}' config from registry catalog: "
        f"max_out={info.max_output_tokens}, ctx={info.context_window}, thinking={supports_thinking}"
    )
    return ModelConfig(
        model_id=info.id,
        provider=info.provider,
        max_output_tokens=info.max_output_tokens,
        default_output_tokens=min(8192, info.max_output_tokens),
        context_window=info.context_window,
        supports_thinking=supports_thinking,
        thinking_param=_THINKING_PARAM_BY_PROVIDER.get(info.provider) if supports_thinking else None,
        uses_max_completion_tokens=info.provider == "openai",
        # OpenAI reasoning models (o-series, GPT-5.6+) only accept the default
        # temperature; a custom value returns 400 "Unsupported value".
        supports_temperature=(
            _model_supports_temperature(info.provider, info.id)
            and not (info.provider == "openai" and supports_thinking)
        ),
    )


def get_model_config(model: str) -> ModelConfig:
    """Get configuration for a model, with fallback for unknown models.

    Args:
        model: Model identifier (e.g., "gpt-4o", "anthropic/claude-opus-4-5-20251101")

    Returns:
        ModelConfig for the model, or a default config for unknown models
    """
    # Resolve aliases first
    model = resolve_model_name(model)

    # Try exact match first
    if model in MODEL_CONFIGS:
        return MODEL_CONFIGS[model]

    # Try lowercase match
    model_lower = model.lower()
    for key, config in MODEL_CONFIGS.items():
        if key.lower() == model_lower:
            return config

    # Try matching just the model part after provider prefix
    if "/" in model:
        _, model_name = model.split("/", 1)
        if model_name in MODEL_CONFIGS:
            return MODEL_CONFIGS[model_name]
        for key, config in MODEL_CONFIGS.items():
            if key.lower() == model_name.lower():
                return config

    # Registry-synced catalog fallback: a model the registry publishes (e.g. a
    # new family head like gemini-3.5-flash) carries real token limits and
    # capabilities before anyone hand-adds it to MODEL_CONFIGS.
    catalog_config = _config_from_catalog(model)
    if catalog_config:
        return catalog_config

    # Infer provider and create default config
    provider = "openai"  # default
    if "claude" in model.lower() or "anthropic" in model.lower():
        provider = "anthropic"
    elif "gemini" in model.lower() or "google" in model.lower():
        provider = "google"

    log.warning(f"Unknown model '{model}', using default config for {provider}")

    # Return sensible defaults based on provider
    if provider == "anthropic":
        return ModelConfig(
            model_id=model,
            provider=provider,
            max_output_tokens=8192,
            default_output_tokens=4096,
            context_window=200000,
            supports_temperature=_model_supports_temperature(provider, model),
        )
    elif provider == "google":
        return ModelConfig(
            model_id=model,
            provider=provider,
            max_output_tokens=8192,
            default_output_tokens=4096,
            context_window=1000000,
        )
    else:  # openai
        return ModelConfig(
            model_id=model,
            provider=provider,
            max_output_tokens=16384,
            default_output_tokens=4096,
            context_window=128000,
            uses_max_completion_tokens=True,
        )


def detect_thinking_request(text: str) -> Optional[str]:
    """Detect if user is requesting extended thinking mode.

    Args:
        text: User message text

    Returns:
        Thinking effort level ('ultra', 'high', 'medium', 'low') or None
    """
    for pattern, level in THINKING_TRIGGERS:
        if pattern.search(text):
            log.debug(f"Detected thinking trigger '{pattern.pattern}' -> {level}")
            return level
    return None


def get_thinking_params(model: str, effort: str) -> Dict[str, any]:
    """Get provider-specific parameters for thinking mode.

    Args:
        model: Model identifier
        effort: Effort level ('ultra', 'high', 'medium', 'low')

    Returns:
        Dict of parameters to pass to litellm
    """
    config = get_model_config(model)

    if not config.supports_thinking:
        log.debug(f"Model {model} does not support thinking mode")
        return {}

    provider = config.provider
    params = {}

    if provider == "openai":
        # OpenAI uses reasoning_effort parameter
        params["reasoning_effort"] = EFFORT_MAPPING["openai"].get(effort, "medium")

    elif provider == "anthropic":
        if config.thinking_param == "adaptive_thinking":
            # Opus 4.6+ / Fable: adaptive thinking with effort levels.
            # Pass the Anthropic params straight through litellm — its
            # reasoning_effort translation emits thinking.type.enabled +
            # budget_tokens, which 4.7+ models reject with a 400.
            effort_map = {"ultra": "max", "max": "max", "high": "high",
                          "medium": "medium", "low": "low"}
            params["thinking"] = {"type": "adaptive"}
            params["output_config"] = {"effort": effort_map.get(effort, "high")}
        else:
            # Legacy models: extended_thinking + budget_tokens
            params["reasoning_effort"] = effort  # litellm translates this
            budget = EFFORT_MAPPING["anthropic"].get(effort, 16000)
            params["budget_tokens"] = budget

    elif provider == "google":
        # Google uses thinkingBudget
        # litellm supports this via reasoning_effort
        params["reasoning_effort"] = effort  # litellm translates this

    log.info(f"Thinking params for {model} at {effort}: {params}")
    return params


def get_max_tokens_for_model(model: str, use_maximum: bool = False) -> int:
    """Get appropriate max tokens for a model.

    Args:
        model: Model identifier
        use_maximum: If True, return the absolute maximum; otherwise return default

    Returns:
        Max tokens value
    """
    config = get_model_config(model)
    if use_maximum:
        return config.max_output_tokens
    return config.default_output_tokens


def supports_thinking(model: str) -> bool:
    """Check if a model supports extended thinking mode.

    Args:
        model: Model identifier

    Returns:
        True if thinking mode is supported
    """
    config = get_model_config(model)
    return config.supports_thinking


def get_model_info(model: str) -> str:
    """Get a human-readable description of model capabilities.

    Args:
        model: Model identifier

    Returns:
        Description string
    """
    config = get_model_config(model)
    thinking_status = "with extended thinking" if config.supports_thinking else "standard"
    return (
        f"{config.model_id} ({config.provider}): "
        f"max {config.max_output_tokens:,} tokens, "
        f"{config.context_window:,} context, "
        f"{thinking_status}"
    )


def get_input_context_budget(
    model: str,
    system_prompt_tokens: int = 2000,
    conversation_tokens: int = 0,
    safety_margin: float = 0.1
) -> int:
    """Calculate available input context budget for file content.

    This determines how many tokens are available for file attachments
    after accounting for system prompt, conversation history, and output.

    Args:
        model: Model identifier
        system_prompt_tokens: Estimated tokens for system prompt (default 2000)
        conversation_tokens: Tokens used by conversation history
        safety_margin: Fraction of context to keep as buffer (default 10%)

    Returns:
        Available tokens for file content
    """
    config = get_model_config(model)

    # Reserve space for output
    reserved_output = config.default_output_tokens

    # Apply safety margin to total context
    usable_context = int(config.context_window * (1 - safety_margin))

    # Calculate available budget
    available = usable_context - reserved_output - system_prompt_tokens - conversation_tokens

    # Ensure minimum reasonable budget
    min_budget = 1000  # At least 1K tokens for file content
    available = max(available, min_budget)

    log.debug(
        f"Context budget for {model}: context={config.context_window}, "
        f"reserved_output={reserved_output}, system={system_prompt_tokens}, "
        f"conversation={conversation_tokens}, available={available}"
    )

    return available


def estimate_tokens(text: str) -> int:
    """Rough token estimate (4 chars per token average).

    This is a fast approximation. For precise counts, use tiktoken.

    Args:
        text: Text to estimate tokens for

    Returns:
        Estimated token count
    """
    if not text:
        return 0
    # Rough estimate: 4 characters per token (English average)
    # This is conservative - actual may be fewer tokens
    return len(text) // 4 + 1


def truncate_to_token_budget(text: str, max_tokens: int, preserve_head: bool = True) -> str:
    """Truncate text to fit within a token budget.

    Args:
        text: Text to truncate
        max_tokens: Maximum tokens allowed
        preserve_head: If True, keep the beginning; if False, keep the end

    Returns:
        Truncated text with indicator if truncated
    """
    if not text:
        return text

    estimated = estimate_tokens(text)
    if estimated <= max_tokens:
        return text

    # Calculate character limit (4 chars per token)
    char_limit = max_tokens * 4

    if preserve_head:
        truncated = text[:char_limit]
        return truncated.rstrip() + "\n\n[... Content truncated to fit context limit ...]"
    else:
        truncated = text[-char_limit:]
        return "[... Earlier content truncated ...]\n\n" + truncated.lstrip()
