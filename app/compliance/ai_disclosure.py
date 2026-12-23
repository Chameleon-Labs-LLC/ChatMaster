"""
AI Identity Disclosure System

Implements SB-243 (California), BOT Act (Federal), and EU AI Act requirements
for transparent AI identity disclosure.

Laws Addressed:
- SB-243 (California): AI disclosure on first interaction
- BOT Act: Automated system disclosure
- EU AI Act (Art. 52): Limited-risk AI transparency
"""

import logging
from datetime import datetime, timedelta
from typing import Optional
import discord
from app.storage import Storage
from app.time_utils import utcnow, now_iso
from app.command_validator import command_hidden, strip_hidden_commands

log = logging.getLogger("compliance.disclosure")

# Multi-language disclosure templates
DISCLOSURE_TEMPLATES = {
    "en": {
        "title": "🤖 AI Assistant Notice",
        "body": (
            "**This is an AI-powered assistant**\n\n"
            "• I am an automated chatbot using large language models (LLMs)\n"
            "• I am not a real person, doctor, therapist, or licensed professional\n"
            "• My responses may contain errors and should not be relied upon for critical decisions\n"
            "• I cannot provide medical, legal, or financial advice\n"
            "• Conversations may be logged for safety and moderation purposes\n\n"
            "**Need help?** Type `/help` for available commands\n"
            "**Privacy:** Type `/privacy info` to learn about data handling"
        ),
        # Said instead of the line above where /privacy is not available to
        # the member (PR 128): the privacy information stays.
        "privacy_ask": "**Privacy:** Ask a moderator or administrator how your data is handled",
        "short": "🤖 **AI Assistant**: I'm an automated chatbot, not a human professional.",
        "help_notice": (
            "\n\n**AI Notice:** This bot uses AI language models. "
            "It is not a substitute for professional advice."
        )
    },
    "es": {  # Spanish
        "title": "🤖 Aviso de Asistente IA",
        "body": (
            "**Este es un asistente impulsado por IA**\n\n"
            "• Soy un chatbot automatizado que usa modelos de lenguaje grandes (LLMs)\n"
            "• No soy una persona real, médico, terapeuta o profesional licenciado\n"
            "• Mis respuestas pueden contener errores y no deben usarse para decisiones críticas\n"
            "• No puedo proporcionar asesoramiento médico, legal o financiero\n"
            "• Las conversaciones pueden registrarse por seguridad y moderación\n\n"
            "**¿Necesitas ayuda?** Escribe `/help` para comandos disponibles\n"
            "**Privacidad:** Escribe `/privacy info` para información sobre datos"
        ),
        # Said instead of the line above where /privacy is not available to
        # the member (PR 128): the privacy information stays.
        "privacy_ask": "**Privacidad:** Pregunta a un moderador o administrador cómo se tratan tus datos",
        "short": "🤖 **Asistente IA**: Soy un chatbot automatizado, no un profesional humano.",
        "help_notice": (
            "\n\n**Aviso de IA:** Este bot usa modelos de lenguaje IA. "
            "No es un sustituto del asesoramiento profesional."
        )
    },
    "fr": {  # French
        "title": "🤖 Avis d'Assistant IA",
        "body": (
            "**Ceci est un assistant alimenté par l'IA**\n\n"
            "• Je suis un chatbot automatisé utilisant de grands modèles de langage (LLMs)\n"
            "• Je ne suis pas une personne réelle, un médecin, un thérapeute ou un professionnel agréé\n"
            "• Mes réponses peuvent contenir des erreurs et ne doivent pas être utilisées pour des décisions critiques\n"
            "• Je ne peux pas fournir de conseils médicaux, juridiques ou financiers\n"
            "• Les conversations peuvent être enregistrées à des fins de sécurité et de modération\n\n"
            "**Besoin d'aide?** Tapez `/help` pour les commandes disponibles\n"
            "**Confidentialité:** Tapez `/privacy info` pour en savoir plus sur la gestion des données"
        ),
        # Said instead of the line above where /privacy is not available to
        # the member (PR 128): the privacy information stays.
        "privacy_ask": "**Confidentialité:** Demandez à un modérateur ou à un administrateur comment vos données sont traitées",
        "short": "🤖 **Assistant IA**: Je suis un chatbot automatisé, pas un professionnel humain.",
        "help_notice": (
            "\n\n**Avis IA:** Ce bot utilise des modèles de langage IA. "
            "Il ne remplace pas un conseil professionnel."
        )
    },
    "de": {  # German
        "title": "🤖 KI-Assistenten-Hinweis",
        "body": (
            "**Dies ist ein KI-gestützter Assistent**\n\n"
            "• Ich bin ein automatisierter Chatbot, der große Sprachmodelle (LLMs) verwendet\n"
            "• Ich bin keine echte Person, kein Arzt, Therapeut oder lizenzierter Fachmann\n"
            "• Meine Antworten können Fehler enthalten und sollten nicht für kritische Entscheidungen verwendet werden\n"
            "• Ich kann keine medizinische, rechtliche oder finanzielle Beratung geben\n"
            "• Gespräche können zu Sicherheits- und Moderationszwecken protokolliert werden\n\n"
            "**Hilfe benötigt?** Geben Sie `/help` ein für verfügbare Befehle\n"
            "**Datenschutz:** Geben Sie `/privacy info` ein für Informationen zur Datenverarbeitung"
        ),
        # Said instead of the line above where /privacy is not available to
        # the member (PR 128): the privacy information stays.
        "privacy_ask": "**Datenschutz:** Fragen Sie einen Moderator oder Administrator, wie Ihre Daten verarbeitet werden",
        "short": "🤖 **KI-Assistent**: Ich bin ein automatisierter Chatbot, kein menschlicher Fachmann.",
        "help_notice": (
            "\n\n**KI-Hinweis:** Dieser Bot verwendet KI-Sprachmodelle. "
            "Er ist kein Ersatz für professionelle Beratung."
        )
    },
    "pt": {  # Portuguese
        "title": "🤖 Aviso de Assistente de IA",
        "body": (
            "**Este é um assistente com tecnologia de IA**\n\n"
            "• Sou um chatbot automatizado usando grandes modelos de linguagem (LLMs)\n"
            "• Não sou uma pessoa real, médico, terapeuta ou profissional licenciado\n"
            "• Minhas respostas podem conter erros e não devem ser usadas para decisões críticas\n"
            "• Não posso fornecer aconselhamento médico, jurídico ou financeiro\n"
            "• Conversas podem ser registradas para fins de segurança e moderação\n\n"
            "**Precisa de ajuda?** Digite `/help` para comandos disponíveis\n"
            "**Privacidade:** Digite `/privacy info` para saber sobre o tratamento de dados"
        ),
        # Said instead of the line above where /privacy is not available to
        # the member (PR 128): the privacy information stays.
        "privacy_ask": "**Privacidade:** Pergunte a um moderador ou administrador como seus dados são tratados",
        "short": "🤖 **Assistente de IA**: Sou um chatbot automatizado, não um profissional humano.",
        "help_notice": (
            "\n\n**Aviso de IA:** Este bot usa modelos de linguagem de IA. "
            "Não é um substituto para aconselhamento profissional."
        )
    }
}


def disclosure_body(templates: dict, hidden=None) -> str:
    """A notice's body without lines naming a command ``hidden`` keeps from
    the member. The privacy line is replaced, not dropped: where /privacy
    can't be used, it tells them to ask a moderator or administrator."""
    body = templates["body"]
    if not hidden:
        return body
    if command_hidden("privacy", hidden):
        body = "\n".join(templates["privacy_ask"] if "/privacy" in line else line
                         for line in body.split("\n"))
    return strip_hidden_commands(body, hidden)


class AIDisclosureManager:
    """Manages AI identity disclosures to comply with transparency laws."""

    def __init__(self, storage: Storage, default_language: str = "en"):
        """
        Initialize the AI Disclosure Manager.

        Args:
            storage: Database storage instance
            default_language: Default language code (ISO 639-1)
        """
        self.storage = storage
        self.default_language = default_language
        self._disclosure_cache: dict[tuple[str, str], bool] = {}  # (user_id, type) -> shown

    def _detect_user_locale(self, user: discord.User | discord.Member) -> str:
        """
        Detect user's preferred language from Discord locale.

        Args:
            user: Discord user or member

        Returns:
            Language code (ISO 639-1), defaults to 'en' if not supported
        """
        # Discord provides locale attribute for users
        if hasattr(user, "locale") and user.locale:
            # Extract primary language from locale (e.g., 'en-US' -> 'en')
            lang = str(user.locale).split("-")[0].split("_")[0].lower()
            if lang in DISCLOSURE_TEMPLATES:
                return lang
        return self.default_language

    async def should_show_disclosure(
        self,
        user_id: str,
        guild_id: Optional[str],
        disclosure_type: str
    ) -> bool:
        """
        Check if disclosure should be shown to user.

        Args:
            user_id: Discord user ID
            guild_id: Discord guild ID (None for DMs)
            disclosure_type: Type of disclosure ('first_dm', 'first_guild', 'persona_switch', 'help_command')

        Returns:
            True if disclosure should be shown
        """
        # Check cache first
        cache_key = (user_id, disclosure_type)
        if cache_key in self._disclosure_cache:
            return not self._disclosure_cache[cache_key]

        # Check database
        async with self.storage.get_connection() as db:
            cursor = await db.execute(
                "SELECT COUNT(*) FROM ai_disclosures WHERE user_id = ? AND disclosure_type = ?",
                (user_id, disclosure_type)
            )
            count = (await cursor.fetchone())[0]

        shown = count > 0
        self._disclosure_cache[cache_key] = shown
        return not shown

    async def record_disclosure(
        self,
        user_id: str,
        guild_id: Optional[str],
        channel_id: str,
        disclosure_type: str,
        language: str,
        acknowledged: bool = False
    ) -> None:
        """
        Record that a disclosure was shown to a user.

        Args:
            user_id: Discord user ID
            guild_id: Discord guild ID (None for DMs)
            channel_id: Discord channel ID
            disclosure_type: Type of disclosure
            language: Language code used
            acknowledged: Whether user acknowledged the disclosure
        """
        now = utcnow().isoformat()
        async with self.storage.get_connection() as db:
            await db.execute(
                """INSERT INTO ai_disclosures
                   (user_id, guild_id, channel_id, disclosure_type, language, acknowledged, shown_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (user_id, guild_id, channel_id, disclosure_type, language, int(acknowledged), now)
            )
            await db.commit()

        # Update cache
        self._disclosure_cache[(user_id, disclosure_type)] = True
        log.info(f"AI disclosure recorded: user={user_id}, type={disclosure_type}, lang={language}")

    def get_disclosure_embed(
        self,
        language: str = "en",
        disclosure_type: str = "first_dm",
        hidden=None,
    ) -> discord.Embed:
        """
        Get formatted disclosure embed for display.

        Args:
            language: Language code
            disclosure_type: Type of disclosure
            hidden: Commands the server keeps from the member where the
                notice is shown (#112): a line naming one is left out, and
                the privacy line then says to ask a moderator (PR 128)

        Returns:
            Discord embed with disclosure content
        """
        templates = DISCLOSURE_TEMPLATES.get(language, DISCLOSURE_TEMPLATES["en"])
        embed = discord.Embed(
            title=templates["title"],
            description=disclosure_body(templates, hidden),
            color=discord.Color.blue(),
            timestamp=utcnow()
        )
        embed.set_footer(text="AI Transparency Notice • Required by law")
        return embed

    def get_short_disclosure(self, language: str = "en") -> str:
        """
        Get short inline disclosure text.

        Args:
            language: Language code

        Returns:
            Short disclosure string
        """
        templates = DISCLOSURE_TEMPLATES.get(language, DISCLOSURE_TEMPLATES["en"])
        return templates["short"]

    def get_help_notice(self, language: str = "en") -> str:
        """
        Get disclosure notice for /help command output.

        Args:
            language: Language code

        Returns:
            Help command notice string
        """
        templates = DISCLOSURE_TEMPLATES.get(language, DISCLOSURE_TEMPLATES["en"])
        return templates["help_notice"]

    async def show_disclosure_if_needed(
        self,
        user: discord.User | discord.Member,
        channel: discord.abc.Messageable,
        disclosure_type: str = "first_dm",
        hidden=None,
    ) -> bool:
        """
        Show disclosure to user if they haven't seen it yet.

        Args:
            user: Discord user
            channel: Channel to send disclosure in
            disclosure_type: Type of disclosure
            hidden: Commands the server keeps from the user in ``channel``

        Returns:
            True if disclosure was shown
        """
        user_id = str(user.id)
        guild_id = str(channel.guild.id) if hasattr(channel, "guild") and channel.guild else None
        channel_id = str(channel.id)

        # Check if disclosure needed
        if not await self.should_show_disclosure(user_id, guild_id, disclosure_type):
            return False

        # Detect language
        language = self._detect_user_locale(user)

        # Send disclosure
        embed = self.get_disclosure_embed(language, disclosure_type, hidden=hidden)
        try:
            await channel.send(embed=embed)
            await self.record_disclosure(user_id, guild_id, channel_id, disclosure_type, language)
            log.info(f"AI disclosure shown to user {user_id} in {language}")
            return True
        except discord.DiscordException as e:
            log.error(f"Failed to send AI disclosure to user {user_id}: {e}")
            return False

    async def get_disclosure_stats(
        self,
        days: int = 30
    ) -> dict:
        """
        Get disclosure statistics for reporting.

        Args:
            days: Number of days to look back

        Returns:
            Dictionary with disclosure statistics
        """
        cutoff = ((utcnow() - timedelta(days=days))
                  .replace(hour=0, minute=0, second=0, microsecond=0)
                  .isoformat())

        async with self.storage.get_connection() as db:
            # Total disclosures
            cursor = await db.execute(
                "SELECT COUNT(*) FROM ai_disclosures WHERE shown_at >= ?",
                (cutoff,)
            )
            total = (await cursor.fetchone())[0]

            # By type
            cursor = await db.execute(
                "SELECT disclosure_type, COUNT(*) FROM ai_disclosures WHERE shown_at >= ? GROUP BY disclosure_type",
                (cutoff,)
            )
            by_type = dict(await cursor.fetchall())

            # By language
            cursor = await db.execute(
                "SELECT language, COUNT(*) FROM ai_disclosures WHERE shown_at >= ? GROUP BY language",
                (cutoff,)
            )
            by_language = dict(await cursor.fetchall())

            # Acknowledgment rate
            cursor = await db.execute(
                "SELECT COUNT(*) FROM ai_disclosures WHERE shown_at >= ? AND acknowledged = 1",
                (cutoff,)
            )
            acknowledged = (await cursor.fetchone())[0]

        return {
            "total_disclosures": total,
            "by_type": by_type,
            "by_language": by_language,
            "acknowledged": acknowledged,
            "acknowledgment_rate": acknowledged / total if total > 0 else 0.0,
            "period_days": days
        }
