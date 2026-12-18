import asyncio, sys, logging, argparse, os, threading

# litellm in its default DEV mode calls dotenv.load_dotenv() on import,
# silently overriding the process environment (e.g. DISCORD_TOKEN) with
# whatever a local .env contains. Token/key resolution must stay
# deterministic: real environment variables first, then config.yaml.
# Must be set before any import that pulls in litellm.
os.environ.setdefault("LITELLM_MODE", "PRODUCTION")

from app.logging_setup import setup_logging
from app.config import AppConfig, command_scope_problem
from app.discord_client import start_discord_bot


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ChatMaster Discord bot")
    parser.add_argument("--scope", choices=["guild", "global"], help="Override command scope for this run")
    parser.add_argument("--headless", action="store_true",
                        help="Run without an interactive console (default behavior; accepted for launcher compatibility)")
    return parser


async def amain(scope_override: str | None = None) -> int:
    cfg = AppConfig.load()
    if scope_override:
        cfg.discord.command_scope = scope_override
    setup_logging(cfg.app.log_path)
    # Log basic config context without secrets
    from app.version import VERSION
    logging.info("Starting ChatMaster v%s (scope=%s, guild_id=%s)", VERSION, cfg.discord.command_scope, cfg.discord.guild_id)

    # Initialize LLM thread pool for multi-LLM support
    try:
        from app.llm_pool import initialize_pool
        pool_size = getattr(cfg.llm, 'pool_size', 10)
        initialize_pool(pool_size=pool_size)
        logging.info("Initialized LLM thread pool with %d workers", pool_size)
    except Exception as e:
        logging.error("Failed to initialize LLM thread pool: %s", e)
        # Continue anyway - single-LLM mode will still work
    try:
        logging.info("Supervised mode: %s", "yes" if os.environ.get("CHATMASTER_SUPERVISED") == "1" else "no")
    except Exception:
        pass
    logging.info("Discord token source: %s", "env:DISCORD_TOKEN" if os.environ.get("DISCORD_TOKEN") else "config.yaml")

    # Log unhandled exceptions
    def _excepthook(exc_type, exc, tb):
        logging.critical("Uncaught exception", exc_info=(exc_type, exc, tb))
    sys.excepthook = _excepthook

    # Route uncaught exceptions from threads into logging (Python 3.8+)
    try:
        def _thread_excepthook(args: threading.ExceptHookArgs):  # type: ignore[name-defined]
            try:
                logging.error("Uncaught thread exception", exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
            except Exception:
                pass
        threading.excepthook = _thread_excepthook  # type: ignore[attr-defined]
    except Exception:
        pass

    # Log unraisable exceptions (e.g., in object __del__)
    try:
        def _unraisablehook(unraisable):
            try:
                logging.error("Unraisable exception: %s", getattr(unraisable, 'msg', ''), exc_info=(unraisable.exc_type, unraisable.exc_value, unraisable.exc_traceback))
            except Exception:
                pass
        sys.unraisablehook = _unraisablehook  # type: ignore[attr-defined]
    except Exception:
        pass

    if not cfg.discord.token:
        logging.error("Discord token missing; cannot run bot.")
        return 1

    # After --scope: `--scope global` is the deliberate way to run with no
    # guild id (public issue 48).
    problem = command_scope_problem(cfg.discord.command_scope, cfg.discord.guild_id)
    if problem:
        logging.error(problem)
        return 1

    # Set asyncio exception handler to log unexpected errors
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda _loop, ctx: logging.error("Async exception: %s", ctx.get("message"), exc_info=ctx.get("exception")))
    await start_discord_bot(cfg)
    return 0


if __name__ == "__main__":
    args = build_arg_parser().parse_args()

    try:
        exit_code = asyncio.run(amain(scope_override=args.scope))
    except KeyboardInterrupt:
        exit_code = 0
    sys.exit(exit_code)
