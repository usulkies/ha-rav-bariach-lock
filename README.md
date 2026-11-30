# Rav-Bariach LockApp — Home Assistant Custom Component (hardened fork)

A Home Assistant custom component for Rav-Bariach LockApp locks that are paired
with a Rav-Bariach Wi-Fi bridge. It talks to the DESI cloud API that the LockApp
mobile app itself uses.

This is a fork of [roeidalm/ha-rav-bariach-lock](https://github.com/roeidalm/ha-rav-bariach-lock)
(MIT), reviewed and hardened for use on a front door. All credit for working
out the API goes to the original author.

## Why this exists

Rav-Bariach's official integration returns no devices for older LockApp locks:
the vendor's third-party API only lists newer lock models. The mobile API has
no such limit, so this component uses it.

```
Home Assistant  →  DESI cloud (desismart.io)  →  Wi-Fi bridge  →  lock (BLE)
```

## What it does

- Lock entity with the state the cloud reports, plus battery and hub-online sensors
- Lock from Home Assistant; unlock only if the unlock policy allows it (see below)
- Cloud polling every 5–60 minutes, and a confirmation read after each command
- Setup through the UI; no YAML

## What changed from upstream

| Area | Upstream | This fork |
|------|----------|-----------|
| Account password | Saved in the config entry and reused for silent re-login | Used once to sign in, never saved; a rejected token asks you to re-authenticate |
| State after a command | Shown as locked/unlocked before the cloud answered, and kept on some failures | Shown as "locking"/"unlocking" until a fresh cloud reading arrives |
| Command ordering | Two commands could reach the cloud out of order | One command at a time per lock |
| Redirects | Followed, carrying the request body | Refused |
| Errors | Could include the server's reply | Fixed text only |
| Unknown or offline readings | Could be reported as "unlocked" | Reported as unknown / unavailable |
| Unlock | Always allowed | Goes through `unlock_policy.py`; refused until you write the policy |
| Timeouts | None of its own | 20 seconds per request; a command that cannot start in time is dropped, not sent late |
| Rate limiting | Ignored | Backs off for the time the cloud asks |

## Installation

Install this fork by copying the reviewed code, not through HACS from another
repository:

1. Copy `custom_components/rav_bariach_lock/` into `config/custom_components/` of your Home Assistant.
2. Restart Home Assistant.
3. **Settings → Devices & Services → Add Integration → Rav-Bariach LockApp**.
4. Sign in with the email and password of your LockApp account, then choose the lock.

The account needs a password. If you normally sign in to the app with Google,
set a password for the account first.

## Unlock policy

The cloud API asks for no code before unlocking, so anything that can call
`lock.unlock` in Home Assistant could open the door. Every unlock therefore
passes through `unlock_permitted()` in
`custom_components/rav_bariach_lock/unlock_policy.py`. As shipped it refuses
every unlock; locking is never restricted.

An optional unlock code (4–8 digits) can be saved in the integration's options.
Supply it as `code:` in the `lock.unlock` service call; the lock card does not
prompt for it, because Home Assistant would then demand a code for locking too,
and locking must always work. The policy is told whether a code is configured
and whether the one supplied was correct. The code is kept as a salted hash and is never shown again; leave the
field blank to keep it, or tick "Remove the saved unlock code".

## Security notes

- The long-lived user token is stored in Home Assistant's config entry
  (`.storage/core.config_entries`), like other integrations' tokens. Protect
  your Home Assistant backups accordingly. The unlock code is stored there as a
  salted hash; a short numeric code can still be guessed from it by someone
  who has the file.
- This uses an unofficial API. The vendor can change or block it at any time.
- State is polled, not pushed. A manual turn of the key shows up at the next poll.

## Development

```
uv venv && uv pip install pytest pytest-asyncio aiohttp pytest-homeassistant-custom-component
pytest
```

The tests run the cloud client against a local fake of the vendor API, and the
integration inside a real Home Assistant core.

## License

MIT, as upstream.
