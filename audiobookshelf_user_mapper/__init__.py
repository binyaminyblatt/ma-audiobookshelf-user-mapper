"""Audiobookshelf User Mapper plugin for Music Assistant."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiohttp
from music_assistant_models.auth import UserRole
from music_assistant_models.config_entries import ConfigEntry, ConfigValueOption
from music_assistant_models.enums import ConfigEntryType, ProviderSharing, SharedPlayback
from music_assistant_models.errors import SetupFailedError

from music_assistant.constants import CONF_VERIFY_SSL
from music_assistant.models.plugin import PluginProvider

if TYPE_CHECKING:
    from music_assistant_models.auth import User
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType

CONF_ABS_URL = "abs_url"
CONF_ABS_API_KEY = "abs_api_key"
CONF_HIDE_EMPTY_PODCASTS = "hide_empty_podcasts"
CONF_AUTO_MAP_MATCHING = "auto_map_matching"
CONF_REMOVE_ON_UNINSTALL = "remove_on_uninstall"
STATE_FILENAME = "audiobookshelf_user_mapper_state.json"
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=20)


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> ProviderInstanceType:
    """Initialize the Audiobookshelf User Mapper plugin."""
    return AudiobookshelfUserMapperProvider(mass, manifest, config, set())


class AudiobookshelfUserMapperProvider(PluginProvider):
    """Plugin that maps Music Assistant users to Audiobookshelf users."""

    _abs_url: str = ""
    _abs_api_key: str = ""
    _verify_ssl: bool = False
    _sync_lock: asyncio.Lock

    @property
    def _state_file(self) -> Path:
        """Return portable state file path inside Music Assistant's storage directory."""
        return Path(self.mass.storage_path) / STATE_FILENAME

    async def handle_async_init(self) -> None:
        """Validate setup configuration."""
        self._sync_lock = asyncio.Lock()
        self._abs_url = str(self.get_setup_value(CONF_ABS_URL) or "").strip().rstrip("/")
        self._abs_api_key = str(self.get_setup_value(CONF_ABS_API_KEY) or "").strip()
        self._verify_ssl = bool(self.get_setup_value(CONF_VERIFY_SSL, False))
        if not self._abs_url or not self._abs_api_key:
            raise SetupFailedError("Audiobookshelf URL and Admin API key must be configured.")

    async def loaded_in_mass(self) -> None:
        """Provision mapped Audiobookshelf instances after load or config save."""
        await super().loaded_in_mass()
        self.mass.create_task(self._sync_mappings())

    async def unload(self, is_removed: bool = False) -> None:
        """Handle plugin unload and optional cleanup on removal."""
        if is_removed and bool(self.config.get_value(CONF_REMOVE_ON_UNINSTALL, False)):
            state = self._load_state()
            for entry in list(state.get("managed", {}).values()):
                await self._remove_managed_instance(entry)
            if self._state_file.is_file():
                self._state_file.unlink(missing_ok=True)
        await super().unload(is_removed)

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return dynamic per-user multi-select mapping dropdowns."""
        entries: list[ConfigEntry] = [
            ConfigEntry(
                key=CONF_AUTO_MAP_MATCHING,
                type=ConfigEntryType.BOOLEAN,
                label="Auto-map matching usernames",
                description=(
                    "Automatically map any unconfigured Music Assistant user to an "
                    "Audiobookshelf user with the same username."
                ),
                default_value=False,
                required=False,
            ),
            ConfigEntry(
                key=CONF_HIDE_EMPTY_PODCASTS,
                type=ConfigEntryType.BOOLEAN,
                label="Hide Empty Podcasts on Provisioned Instances",
                default_value=True,
                required=False,
            ),
            ConfigEntry(
                key=CONF_REMOVE_ON_UNINSTALL,
                type=ConfigEntryType.BOOLEAN,
                label="Remove Managed Sources When Plugin Is Uninstalled",
                default_value=False,
                advanced=True,
                required=False,
            ),
        ]

        ma_users = await self._get_mappable_ma_users()
        abs_users = await self._fetch_abs_users_safe()

        options: list[ConfigValueOption] = []
        for abs_user in sorted(abs_users, key=lambda u: str(u.get("username", "")).lower()):
            uid = str(abs_user.get("id") or "")
            uname = str(abs_user.get("username") or uid)
            utype = str(abs_user.get("type") or "user")
            if uid:
                options.append(ConfigValueOption(title=f"{uname} ({utype})", value=uid))

        for ma_user in ma_users:
            display = ma_user.display_name or ma_user.username
            label = (
                f"Audiobookshelf user(s) for {display} ({ma_user.username})"
                if display != ma_user.username
                else f"Audiobookshelf user(s) for {ma_user.username}"
            )
            entries.append(
                ConfigEntry(
                    key=f"map_{ma_user.user_id}",
                    type=ConfigEntryType.STRING,
                    label=label,
                    options=options,
                    multi_value=True,
                    default_value=[],
                    required=False,
                )
            )
        return tuple(entries)

    async def _get_mappable_ma_users(self) -> list[User]:
        """Return enabled non-service Music Assistant users."""
        users = await self.mass.webserver.auth.list_users()
        return [
            u
            for u in users
            if u.enabled and u.role != UserRole.SERVICE and u.username != "homeassistant"
        ]

    async def _fetch_abs_users(self) -> list[dict[str, Any]]:
        """Fetch all users from Audiobookshelf."""
        async with self.mass.http_session.get(
            f"{self._abs_url}/api/users",
            headers={"Authorization": f"Bearer {self._abs_api_key}"},
            ssl=self._verify_ssl,
            timeout=REQUEST_TIMEOUT,
        ) as resp:
            resp.raise_for_status()
            payload = await resp.json()
            users = payload.get("users", []) if isinstance(payload, dict) else []
            return [u for u in users if isinstance(u, dict) and u.get("id")]

    async def _fetch_abs_users_safe(self) -> list[dict[str, Any]]:
        """Fetch Audiobookshelf users without crashing config rendering on error."""
        if not self._abs_url or not self._abs_api_key:
            return []
        try:
            return await self._fetch_abs_users()
        except Exception as err:
            self.logger.warning("Failed to fetch Audiobookshelf users: %s", err)
            return []

    async def _fetch_abs_api_keys(self) -> list[dict[str, Any]]:
        """Fetch existing API keys metadata from Audiobookshelf."""
        try:
            async with self.mass.http_session.get(
                f"{self._abs_url}/api/api-keys",
                headers={"Authorization": f"Bearer {self._abs_api_key}"},
                ssl=self._verify_ssl,
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                if resp.status >= 400:
                    return []
                payload = await resp.json()
                keys = payload.get("apiKeys", []) if isinstance(payload, dict) else []
                return [k for k in keys if isinstance(k, dict)]
        except Exception as err:
            self.logger.warning("Failed to list existing ABS API keys: %s", err)
            return []

    async def _mint_abs_api_key(
        self,
        abs_user_id: str,
        key_name: str,
        legacy_key_name: str,
        existing_keys: list[dict[str, Any]],
    ) -> tuple[str | None, str]:
        """Revoke any stale orphan keys with the same name, then mint a fresh key."""
        for key in existing_keys:
            k_id = str(key.get("id") or "")
            k_name = str(key.get("name") or "")
            k_uid = str(key.get("userId") or "")
            if k_id and k_uid == abs_user_id and k_name in (key_name, legacy_key_name):
                self.logger.info("Revoking stale Audiobookshelf key %s (%s)", k_name, k_id)
                await self._revoke_abs_api_key(k_id)

        async with self.mass.http_session.post(
            f"{self._abs_url}/api/api-keys",
            headers={"Authorization": f"Bearer {self._abs_api_key}"},
            json={"name": key_name, "userId": abs_user_id, "isActive": True},
            ssl=self._verify_ssl,
            timeout=REQUEST_TIMEOUT,
        ) as resp:
            resp.raise_for_status()
            payload = await resp.json()
            key_obj = payload if isinstance(payload, dict) else {}
            if isinstance(nested := key_obj.get("apiKey"), dict):
                key_obj = nested
            secret = str(key_obj.get("apiKey") or "")
            key_id = str(key_obj.get("id") or "") or None
            if not secret:
                raise RuntimeError("Audiobookshelf /api/api-keys did not return an apiKey secret.")
            return key_id, secret

    async def _revoke_abs_api_key(self, key_id: str | None) -> None:
        """Best-effort revoke of a previously minted Audiobookshelf API key."""
        if not key_id:
            return
        try:
            async with self.mass.http_session.delete(
                f"{self._abs_url}/api/api-keys/{key_id}",
                headers={"Authorization": f"Bearer {self._abs_api_key}"},
                ssl=self._verify_ssl,
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                if resp.status >= 400 and resp.status != 404:
                    self.logger.warning("Failed to revoke ABS key %s: HTTP %s", key_id, resp.status)
        except Exception as err:
            self.logger.warning("Error revoking ABS key %s: %s", key_id, err)

    def _load_state(self) -> dict[str, Any]:
        """Load persisted mapping state from disk."""
        if self._state_file.is_file():
            try:
                data = json.loads(self._state_file.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("managed"), dict):
                    return data
            except Exception as err:
                self.logger.warning("Failed to read state file %s: %s", self._state_file, err)
        return {"managed": {}}

    def _save_state(self, state: dict[str, Any]) -> None:
        """Persist mapping state atomically."""
        self._state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        tmp.replace(self._state_file)

    async def _remove_managed_instance(self, entry: dict[str, Any]) -> None:
        """Remove a managed Audiobookshelf provider instance and revoke its key."""
        instance_id = entry.get("instance_id")
        if instance_id:
            try:
                await self.mass.config.remove_provider_config(instance_id)
                self.logger.info("Removed managed Audiobookshelf instance %s", instance_id)
            except KeyError:
                pass
            except Exception as err:
                self.logger.warning("Failed removing instance %s: %s", instance_id, err)
        await self._revoke_abs_api_key(entry.get("api_key_id"))

    def _read_mapped_abs_ids(self, ma_user_id: str) -> list[str]:
        """Read mapped Audiobookshelf user IDs (supports both list and legacy string)."""
        raw = self.config.get_value(f"map_{ma_user_id}")
        if isinstance(raw, list):
            return [str(x).strip() for x in raw if str(x).strip()]
        if isinstance(raw, str) and raw.strip():
            return [raw.strip()]
        return []

    async def _sync_mappings(self) -> None:
        """Reconcile configured user mappings with Audiobookshelf provider instances."""
        async with self._sync_lock:
            try:
                abs_users = await self._fetch_abs_users()
            except Exception as err:
                self.logger.error("Cannot sync Audiobookshelf mappings; API fetch failed: %s", err)
                return

            abs_by_id = {str(u["id"]): u for u in abs_users}
            abs_by_name = {
                str(u.get("username") or "").strip().lower(): str(u["id"])
                for u in abs_users
                if u.get("username")
            }
            ma_users = await self._get_mappable_ma_users()
            ma_by_id = {u.user_id: u for u in ma_users}

            existing_configs = {
                c.instance_id: c
                for c in await self.mass.config.get_provider_configs(
                    provider_domain="audiobookshelf"
                )
            }
            existing_abs_keys = await self._fetch_abs_api_keys()
            hide_empty_podcasts = bool(self.config.get_value(CONF_HIDE_EMPTY_PODCASTS, True))
            auto_map_matching = bool(self.config.get_value(CONF_AUTO_MAP_MATCHING, False))
            state = self._load_state()
            managed: dict[str, dict[str, Any]] = state["managed"]

            desired_pairs: set[tuple[str, str]] = set()
            for ma_user_id, ma_user in ma_by_id.items():
                explicit = self._read_mapped_abs_ids(ma_user_id)
                if explicit:
                    for abs_user_id in explicit:
                        if abs_user_id in abs_by_id:
                            desired_pairs.add((ma_user_id, abs_user_id))
                        else:
                            self.logger.warning(
                                "Mapped Audiobookshelf user %s for MA user %s not found; skipping",
                                abs_user_id,
                                ma_user.username,
                            )
                elif auto_map_matching:
                    matched_id = abs_by_name.get(ma_user.username.strip().lower())
                    if matched_id:
                        desired_pairs.add((ma_user_id, matched_id))

            abs_usage_counts = Counter(abs_id for _, abs_id in desired_pairs)

            # Remove any managed entries no longer in desired_pairs (handles unmapping & legacy keys)
            for key in list(managed):
                entry = managed[key]
                pair = (str(entry.get("ma_user_id") or key), str(entry.get("abs_user_id") or ""))
                if pair not in desired_pairs:
                    await self._remove_managed_instance(managed.pop(key))

            # Provision or verify each desired (ma_user_id, abs_user_id) pair
            for ma_user_id, abs_user_id in sorted(desired_pairs):
                state_key = f"{ma_user_id}::{abs_user_id}"
                ma_user = ma_by_id[ma_user_id]
                abs_username = str(abs_by_id[abs_user_id].get("username") or abs_user_id)
                expected_name = (
                    f"Audiobookshelf ({abs_username} · {ma_user.username})"
                    if abs_usage_counts[abs_user_id] > 1
                    else f"Audiobookshelf ({abs_username})"
                )
                current = managed.get(state_key)

                if current and current.get("instance_id") in existing_configs:
                    inst_id = current["instance_id"]
                    conf = existing_configs[inst_id]
                    if conf.last_error:
                        self.logger.warning(
                            "Managed instance %s (%s) has error (%s); re-provisioning",
                            inst_id,
                            expected_name,
                            conf.last_error,
                        )
                        await self._remove_managed_instance(managed.pop(state_key))
                    else:
                        updates: dict[str, Any] = {}
                        if conf.name != expected_name:
                            updates["name"] = expected_name
                        if conf.values.get("hide_empty_podcasts") != hide_empty_podcasts:
                            updates["hide_empty_podcasts"] = hide_empty_podcasts
                        if updates:
                            await self.mass.config.save_provider_config(
                                "audiobookshelf", updates, instance_id=inst_id
                            )
                        if (
                            conf.access is None
                            or conf.access.owner != ma_user_id
                            or conf.access.sharing != ProviderSharing.PRIVATE
                            or conf.access.shared_playback != SharedPlayback.NEVER
                        ):
                            await self.mass.config.set_provider_access(
                                inst_id,
                                sharing=ProviderSharing.PRIVATE,
                                owner=ma_user_id,
                                shared_users=[],
                                shared_playback=SharedPlayback.NEVER,
                            )
                        continue

                if current:
                    await self._remove_managed_instance(managed.pop(state_key))

                key_name = f"Music Assistant ({ma_user.username} -> {abs_username})"
                legacy_key_name = f"Music Assistant ({ma_user.username})"
                try:
                    key_id, secret = await self._mint_abs_api_key(
                        abs_user_id, key_name, legacy_key_name, existing_abs_keys
                    )
                    new_conf = await self.mass.config._create_provider_instance(
                        "audiobookshelf",
                        values={
                            "hide_empty_podcasts": hide_empty_podcasts,
                        },
                        setup_data={
                            "url": self._abs_url,
                            "username": None,
                            "password": None,
                            "api_token": self.mass.config.encrypt_string(secret),
                            "token": None,
                            "verify_ssl": self._verify_ssl,
                        },
                    )
                    await self.mass.config.save_provider_config(
                        "audiobookshelf",
                        {"name": expected_name},
                        instance_id=new_conf.instance_id,
                    )
                    await self.mass.config.set_provider_access(
                        new_conf.instance_id,
                        sharing=ProviderSharing.PRIVATE,
                        owner=ma_user_id,
                        shared_users=[],
                        shared_playback=SharedPlayback.NEVER,
                    )
                    managed[state_key] = {
                        "ma_user_id": ma_user_id,
                        "abs_user_id": abs_user_id,
                        "abs_username": abs_username,
                        "instance_id": new_conf.instance_id,
                        "api_key_id": key_id,
                    }
                    self.logger.info(
                        "Provisioned Audiobookshelf instance %s (%s) for MA user %s",
                        new_conf.instance_id,
                        expected_name,
                        ma_user.username,
                    )
                except Exception as err:
                    self.logger.error(
                        "Failed provisioning Audiobookshelf for MA user %s -> ABS user %s: %s",
                        ma_user.username,
                        abs_username,
                        err,
                    )

            self._save_state(state)
