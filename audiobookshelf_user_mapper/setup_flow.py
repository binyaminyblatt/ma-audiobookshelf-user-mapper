"""Setup flow for the Audiobookshelf User Mapper plugin."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import aiohttp
from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import ConfigEntryType

from music_assistant.constants import CONF_VERIFY_SSL
from music_assistant.models.setup_flow import SetupFlowError

if TYPE_CHECKING:
    from music_assistant.models.setup_flow import SetupSession

CONF_ABS_URL = "abs_url"
CONF_ABS_API_KEY = "abs_api_key"

_ENTRIES = (
    ConfigEntry(
        key=CONF_ABS_URL,
        type=ConfigEntryType.STRING,
        label="Audiobookshelf Server URL",
        description="Base URL of your Audiobookshelf server (e.g. http://192.168.68.106:13378).",
        default_value="http://192.168.68.106:13378",
        required=True,
    ),
    ConfigEntry(
        key=CONF_ABS_API_KEY,
        type=ConfigEntryType.SECURE_STRING,
        label="Audiobookshelf Admin API Key",
        description="Admin API key used to list users and mint per-user API keys (a root key is required if you also want to map the root account).",
        required=True,
    ),
    ConfigEntry(
        key=CONF_VERIFY_SSL,
        type=ConfigEntryType.BOOLEAN,
        label="Verify SSL Certificate",
        required=False,
        advanced=True,
        default_value=False,
    ),
)


async def _validate_abs_connection(
    session: SetupSession, url: str, api_key: str, verify_ssl: bool
) -> None:
    """Verify the Audiobookshelf URL and admin API key can list users."""
    clean_url = url.strip().rstrip("/")
    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with session.mass.http_session.get(
            f"{clean_url}/api/users",
            headers={"Authorization": f"Bearer {api_key.strip()}"},
            ssl=verify_ssl,
            timeout=timeout,
        ) as resp:
            if resp.status in (401, 403):
                raise SetupFlowError("Authentication failed: check your Audiobookshelf API key (admin or root required).")
            if resp.status >= 400:
                raise SetupFlowError(f"Audiobookshelf returned HTTP {resp.status} for /api/users.")
            data = await resp.json()
            if not isinstance(data, dict) or "users" not in data:
                raise SetupFlowError("Unexpected response from Audiobookshelf /api/users.")
    except SetupFlowError:
        raise
    except (aiohttp.ClientError, TimeoutError) as err:
        raise SetupFlowError(f"Could not connect to Audiobookshelf at {clean_url}: {err}") from err


async def run_setup(session: SetupSession) -> None:
    """Collect Audiobookshelf connection details and validate them."""
    errors: dict[str, str | SetupFlowError] | None = None
    setup_data = dict(session.context.setup_data)
    while True:
        entries = [
            replace(entry, value=setup_data.get(entry.key, entry.value)) for entry in _ENTRIES
        ]
        submitted = await session.form(entries, step_id="user", errors=errors, last_step=True)
        setup_data.update(submitted)
        try:
            url = str(setup_data.get(CONF_ABS_URL) or "").strip().rstrip("/")
            api_key = str(setup_data.get(CONF_ABS_API_KEY) or "").strip()
            verify_ssl = bool(setup_data.get(CONF_VERIFY_SSL, False))
            if not url or not api_key:
                raise SetupFlowError("Both Audiobookshelf URL and API key are required.")
            await _validate_abs_connection(session, url, api_key, verify_ssl)
            setup_data[CONF_ABS_URL] = url
            setup_data[CONF_ABS_API_KEY] = api_key
            await session.finish(setup_data)
            return
        except SetupFlowError as err:
            errors = {"base": err}
