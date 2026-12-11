import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path


def _drop_logger_names(*names: str) -> logging.Filter:
    class _F(logging.Filter):
        def filter(self, record: logging.LogRecord) -> int:
            return 0 if record.name in names else 1
    return _F()


def _suppress_discord_reconnection_errors() -> logging.Filter:
    """Filter out Discord connection/reconnection error tracebacks from console.

    Suppresses noisy connection error stack traces that Discord.py logs during
    network issues. These are expected and Discord handles them with automatic
    reconnection, so showing full tracebacks in the console is just noise.

    File logs still capture these for debugging purposes.
    """
    class _ReconnectionFilter(logging.Filter):
        def filter(self, record: logging.LogRecord) -> int:
            # Only filter ERROR-level messages from discord.client or discord.gateway
            if record.levelno != logging.ERROR:
                return 1
            if not record.name.startswith("discord."):
                return 1

            # Check the message content
            msg = record.getMessage()

            # Suppress common reconnection error messages
            if any(phrase in msg for phrase in [
                "Attempting a reconnect",
                "Cannot connect to host",
                "getaddrinfo failed",
                "ClientConnectorDNSError",
                "ClientConnectionResetError",
                "Failed to connect to Discord"
            ]):
                return 0

            # Also check exception info if present
            if record.exc_info:
                exc_type = record.exc_info[0]
                if exc_type and exc_type.__name__ in [
                    "ClientConnectorDNSError",
                    "ClientConnectionResetError",
                    "ClientConnectorError",
                    "gaierror"
                ]:
                    return 0

            return 1
    return _ReconnectionFilter()


def setup_logging(log_file: str | None = None) -> None:
    """Configure logging with quiet console and rotating file handlers.

    Key behaviors:
    - Console outputs warnings+ only (to real stderr).
    - File captures info+ with rotation.
    - Avoid redirect loops by not touching real stderr used by logging internals.
    - Dedicated llm.interactions logger writes to a sibling file.
    """
    root = logging.getLogger()
    root.setLevel(logging.INFO)

    # Clear any pre-existing handlers to avoid duplicates across runs/tests
    for h in list(root.handlers):
        root.removeHandler(h)

    # Console: warnings+ to the original stderr (not redirected), minimal noise
    console = logging.StreamHandler(getattr(sys, "__stderr__", sys.stderr))
    console.setLevel(logging.WARNING)
    console.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    # Drop very chatty pseudo-loggers from console
    console.addFilter(_drop_logger_names("stdout", "llm.interactions"))
    # Suppress Discord reconnection error tracebacks from console (still logged to file)
    console.addFilter(_suppress_discord_reconnection_errors())
    root.addHandler(console)

    # In production avoid logging internals spewing to stderr on handler errors
    logging.raiseExceptions = False
    # Ensure logging fallback writes to real stderr if ever used
    logging.lastResort = logging.StreamHandler(getattr(sys, "__stderr__", sys.stderr))

    # Optional rotating file handler
    if log_file:
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=3, encoding='utf-8')
        fh.setLevel(logging.INFO)
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        root.addHandler(fh)

        # Dedicated LLM interactions logger to sibling file to avoid flooding main log
        try:
            base = Path(log_file)
            interactions_path = base.with_name(base.stem + "_llm.log")
            ih = RotatingFileHandler(str(interactions_path), maxBytes=2_000_000, backupCount=3, encoding='utf-8')
            ih.setLevel(logging.INFO)
            ih.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
            llm_logger = logging.getLogger("llm.interactions")
            llm_logger.setLevel(logging.INFO)
            llm_logger.propagate = False
            llm_logger.handlers.clear()
            llm_logger.addHandler(ih)
        except Exception as e:
            root.warning("Failed to set up LLM interactions logger: %s", e)

    # Capture warnings issued via the warnings module into logging
    logging.captureWarnings(True)
