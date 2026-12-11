"""LLM provider authentication checks (API keys, or gcloud ADC for Vertex AI)."""
import subprocess
import platform
import os
import logging
from typing import Optional, Tuple

log = logging.getLogger("llm.auth")

# Check if Google Cloud AI Platform is available
try:
    from google.auth import default as google_auth_default
    from google.auth.exceptions import DefaultCredentialsError
    GOOGLE_AUTH_AVAILABLE = True
except ImportError:
    google_auth_default = None
    DefaultCredentialsError = Exception
    GOOGLE_AUTH_AVAILABLE = False


def find_gcloud_command() -> Optional[str]:
    """Find the gcloud command on various platforms."""
    system = platform.system()

    # On Windows, try where.exe first
    if system == "Windows":
        try:
            result = subprocess.run(
                ["where.exe", "gcloud"],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.returncode == 0:
                paths = result.stdout.strip().split('\n')
                if paths and paths[0]:
                    return paths[0]
        except Exception:
            pass

        # Try common Windows installation paths
        common_paths = [
            r"C:\Program Files\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd",
            r"C:\Program Files (x86)\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd",
            os.path.expanduser(r"~\AppData\Local\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd"),
        ]
        for path in common_paths:
            if os.path.exists(path):
                return path

    # On WSL, check for both Linux gcloud and Windows gcloud
    elif "microsoft" in platform.uname().release.lower():
        # First try Linux gcloud
        try:
            result = subprocess.run(
                ["which", "gcloud"],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.returncode == 0:
                return result.stdout.strip()
        except Exception:
            pass

        # Then try Windows gcloud from WSL
        wsl_paths = [
            "/mnt/c/Program Files/Google/Cloud SDK/google-cloud-sdk/bin/gcloud.cmd",
            "/mnt/c/Program Files (x86)/Google/Cloud SDK/google-cloud-sdk/bin/gcloud.cmd",
        ]
        # Also check user directories
        if os.path.exists("/mnt/c/Users/"):
            for user_dir in os.listdir("/mnt/c/Users/"):
                user_gcloud = f"/mnt/c/Users/{user_dir}/AppData/Local/Google/Cloud SDK/google-cloud-sdk/bin/gcloud.cmd"
                if os.path.exists(user_gcloud):
                    wsl_paths.append(user_gcloud)

        for path in wsl_paths:
            if os.path.exists(path):
                return path

    # Default Unix/Linux/Mac
    else:
        try:
            result = subprocess.run(
                ["which", "gcloud"],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.returncode == 0:
                return result.stdout.strip()
        except Exception:
            pass

    return None


def check_anthropic_auth() -> Tuple[bool, str]:
    """Check if Anthropic authentication is configured.

    Supports two modes (in priority order):
    1. API Key (for API Console access)
    2. Vertex AI (via gcloud ADC)

    Returns:
        (is_authenticated, status_message)
    """
    # Method 1: Check API key (highest priority for production)
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if api_key:
        # Validate format (Anthropic keys start with 'sk-ant-')
        if api_key.startswith("sk-ant-"):
            return True, "✓ Authenticated with ANTHROPIC_API_KEY (API Console)"
        else:
            return False, "ANTHROPIC_API_KEY found but format is invalid (should start with 'sk-ant-')"

    # Method 2: Check if gcloud can provide credentials via Vertex AI
    if GOOGLE_AUTH_AVAILABLE:
        try:
            creds, project = google_auth_default()
            if creds:
                return True, "✓ Using Google Cloud ADC (Vertex AI Claude access)"
        except Exception:
            pass

    return False, ("✗ Anthropic not authenticated. Choose one method:\n"
                   "  1. API Key: Set ANTHROPIC_API_KEY=sk-ant-xxx... (console.anthropic.com)\n"
                   "  2. Vertex AI: Run 'gcloud auth application-default login'")


def check_gemini_auth() -> Tuple[bool, str]:
    """Check if Google Gemini is authenticated.

    Returns:
        (is_authenticated, status_message)
    """
    # Check GEMINI_API_KEY environment variable first
    api_key = os.environ.get("GEMINI_API_KEY")
    if api_key:
        if api_key.startswith("AIza"):
            return True, "Authenticated with GEMINI_API_KEY environment variable"
        else:
            return False, "GEMINI_API_KEY found but format is invalid (should start with 'AIza')"

    # Check if gcloud is authenticated for Vertex AI
    if not GOOGLE_AUTH_AVAILABLE:
        return False, "Google Cloud AI Platform library not installed. Run: pip install google-cloud-aiplatform"

    try:
        gcloud_cmd = find_gcloud_command()
        if not gcloud_cmd:
            return False, ("Google Cloud CLI not found. Either:\n"
                          "1. Set GEMINI_API_KEY environment variable, or\n"
                          "2. Install gcloud CLI: https://cloud.google.com/sdk/docs/install")

        # Check authentication status
        result = subprocess.run(
            [gcloud_cmd, "auth", "application-default", "print-access-token"],
            capture_output=True,
            text=True,
            timeout=10,
            shell=(platform.system() == "Windows")
        )

        if result.returncode == 0:
            # Get project ID
            project_result = subprocess.run(
                [gcloud_cmd, "config", "get-value", "project"],
                capture_output=True,
                text=True,
                timeout=5,
                shell=(platform.system() == "Windows")
            )
            project_id = project_result.stdout.strip() if project_result.returncode == 0 else "unknown"

            if project_id and project_id != "(unset)":
                return True, f"Authenticated with Google Cloud (Project: {project_id})"
            else:
                return True, "Authenticated with Google Cloud (No project set)"
        else:
            return False, ("Not authenticated with Google Cloud. Please either:\n"
                          "1. Set GEMINI_API_KEY environment variable, or\n"
                          "2. Run: gcloud auth application-default login")
    except subprocess.TimeoutExpired:
        return False, "Timeout checking gcloud authentication"
    except Exception as e:
        return False, f"Error checking authentication: {str(e)}"


def setup_gemini_auth_headless() -> Tuple[bool, str]:
    """Attempt to set up Gemini authentication in headless mode.

    This is a secure approach that:
    1. Checks for GEMINI_API_KEY in environment
    2. Falls back to Google Cloud ADC if available
    3. Does NOT expose credentials in logs

    Returns:
        (success, message)
    """
    # Check if already authenticated
    is_auth, msg = check_gemini_auth()
    if is_auth:
        return True, msg

    # In headless mode, we can't do interactive auth
    # User must set environment variables or use gcloud ADC
    return False, ("Gemini not authenticated. In headless mode, please:\n"
                   "1. Set GEMINI_API_KEY environment variable, or\n"
                   "2. Authenticate gcloud before starting bot:\n"
                   "   gcloud auth application-default login")


def setup_anthropic_auth_headless() -> Tuple[bool, str]:
    """Attempt to set up Anthropic authentication in headless mode.

    Supports an API key or Vertex AI.

    Returns:
        (success, message)
    """
    is_auth, msg = check_anthropic_auth()
    if is_auth:
        return True, msg

    return False, ("Anthropic not authenticated. In headless mode, choose one:\n"
                   "  1. Set ANTHROPIC_API_KEY=sk-ant-xxx... (recommended)\n"
                   "  2. Use 'gcloud auth application-default login' for Vertex AI")


def log_auth_status():
    """Log authentication status for all LLM providers."""
    providers = {
        "Anthropic": check_anthropic_auth(),
        "Google Gemini": check_gemini_auth(),
    }

    log.info("=" * 60)
    log.info("LLM Provider Authentication Status")
    log.info("=" * 60)

    for provider, (is_auth, msg) in providers.items():
        status = "✓ Authenticated" if is_auth else "✗ Not Authenticated"
        log.info(f"{provider}: {status}")
        if not is_auth:
            # Only log first line of error message to keep it concise
            log.info(f"  {msg.split(chr(10))[0]}")

    log.info("=" * 60)
