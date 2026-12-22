# Audiobookshelf User Mapper for Music Assistant

A Music Assistant plugin that maps **Music Assistant users** to **Audiobookshelf users**, automatically minting per-user Audiobookshelf API keys and provisioning isolated, private `audiobookshelf` music sources so household members never overwrite each other's listening progress.

## Features

- **Centralized User Mapping:** Map each Music Assistant user to one or more Audiobookshelf users from a dynamic multi-select dropdown (or enable **Auto-map matching usernames**).
- **Many-to-Many Support:**
  - Map multiple Music Assistant users to the same Audiobookshelf account (disambiguated as `Audiobookshelf (<abs_user> · <ma_user>)`).
  - Map one Music Assistant user to multiple Audiobookshelf accounts.
- **Automatic Per-User Key Minting & Cleanup:**
  - Uses a single Audiobookshelf **Admin** API key (`POST /api/api-keys`) to mint dedicated per-user keys—no need to ask household members for their passwords. *(A **Root** API key is only needed if you also want to map the `root` account.)*
  - Checks `GET /api/api-keys` and revokes stale orphan keys before minting, preventing duplicate keys.
  - Automatically revokes minted keys when a user is unmapped.
- **Strict Per-User Access Control:**
  - Each provisioned `audiobookshelf` music source is locked to `owner = <ma_user>`, `sharing = private`, and `shared_playback = never`.
  - Plugin configuration is restricted to Music Assistant **admins** (`Scope.CONFIG_PROVIDERS_WRITE`).
- **Self-Healing:** Re-provisions managed sources if a key is revoked (`last_error`) and propagates `hide_empty_podcasts` and naming updates.

## Requirements

- **Music Assistant** `>= 2.11`
- **Audiobookshelf** `>= 2.26.0` (with API key support)
- An **Audiobookshelf Admin API key** (or **Root** API key if mapping the `root` account).

## Installation (Dev Providers)

1. Copy the `audiobookshelf_user_mapper/` folder into your Music Assistant dev providers directory (e.g. `/data/dev_providers/audiobookshelf_user_mapper/`).
2. Start Music Assistant with:
   - Environment variable: `PYTHONDEVMODE=1`
   - Command argument: `--dev-providers-dir /data/dev_providers`
3. In Music Assistant, go to **Settings → Providers → Add Provider → Plugins → Audiobookshelf User Mapper**.
4. Enter your Audiobookshelf URL and Admin (or Root) API key.
5. Open **Audiobookshelf User Mapper** settings, map your users, and click **Save**.
