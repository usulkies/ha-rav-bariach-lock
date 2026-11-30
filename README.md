# Rav-Bariach LockApp for Home Assistant (hardened fork)

A Home Assistant custom integration for Rav-Bariach LockApp door locks that are
paired with a Rav-Bariach Wi-Fi bridge. It talks to the same DESI cloud API that
the LockApp mobile app uses.

```
Home Assistant  →  DESI cloud (desismart.io)  →  Wi-Fi bridge  →  lock (BLE)
```

This is a fork of [roeidalm/ha-rav-bariach-lock](https://github.com/roeidalm/ha-rav-bariach-lock)
(MIT). The original author worked out the API; this fork was security-reviewed
and reworked for use on a front door.

> **Unofficial.** Not affiliated with or endorsed by Rav-Bariach or DESI. It
> uses an undocumented API that the vendor can change or block at any time, and
> it comes with no warranty. You are putting software between the internet and
> your front door: read the [security notes](#security-notes) first.

## Do you need this?

Rav-Bariach publishes an
[official integration](https://github.com/Rav-Bariach-Locks/rav-bariach-home-assistant).
Use it if it lists your lock.

For older LockApp locks it signs in successfully and then shows no devices. The
vendor's third-party API only returns newer lock models; the maintainers of the
[DESI integration it is based on](https://github.com/Desi-Smart-RD/desi-home-assistant)
list the supported models and confirm that older series are left out. The mobile
API has no such limit, which is why the app can still lock such a door remotely,
and why this integration can too.

## How the three compare

| | Official integration | Upstream (roeidalm) | This fork |
|---|---|---|---|
| Older LockApp locks | Not listed | Yes | Yes |
| Sign-in | OAuth page, security code | Email + password | Email + password |
| Sign-in, checked 30 Nov 2026 | Works | Fails: the cloud rejects its empty registration token | Works |
| Account password | Not stored | Stored in Home Assistant | Used once, never stored |
| State updates | Push | Polling | Polling |
| State after a command | — | Assumed, even after some failures | "Locking…" while it reads the door back; then the cloud's reading if it is known to be newer than the command, otherwise the command marked as assumed, or "unknown" when the two disagree and their order cannot be told |
| Who can unlock | Anyone, with the security code | Anyone, no code | Only calls made by Home Assistant users you choose; optional code |
| Host without IPv6 | — | Connection can fail | Retries once over IPv4 |
| Two commands at once | — | Could reach the cloud out of order | One at a time, in order; an unlock that a newer command overtook, or any command that cannot start in time, is dropped rather than sent late |
| Tests | None | None | More than 170, half of them inside a real Home Assistant core |

## Requirements

- A LockApp lock paired with a Wi-Fi bridge that is online. If the app cannot
  lock the door remotely, neither can this.
- A **separate LockApp account for Home Assistant**, with a password. See
  [Use a second account](#use-a-second-account) for why.
- Home Assistant 2024.12 or newer.

### Use a second account

The cloud keeps one signed-in session per account. If Home Assistant signs in
with the account you use in the app, the app is signed out at once. Sign in to
the app again and Home Assistant's sign-in stops working about 40 minutes
later, when it next renews its session, and the lock goes unavailable until
you re-authenticate, which signs the app out again.

Give Home Assistant its own account instead:

1. In the app, register a second account with an email address and a password.
   A plus-address of your own mailbox works (`you+ha@example.com`).
2. Signed in as yourself, invite that address to the lock as a permanent user,
   and add it as a user of the Wi-Fi bridge with permission for the lock.
3. Signed in as the new account, accept the invitation, and check that the lock
   can be locked remotely from the app.
4. Sign back in to the app as yourself. Use the new account only in Home
   Assistant.

The same applies between people: two phones on one account sign each other
out. Each person needs their own account and an invitation.

## Installation

Install a tagged release by copying it, so the code on your Home Assistant is
exactly the code you chose:

1. Download a [release](https://github.com/usulkies/ha-rav-bariach-lock/releases).
2. Copy `custom_components/rav_bariach_lock/` into `config/custom_components/`.
3. Restart Home Assistant.

It can also be added to HACS as a custom repository. If you do, turn off
automatic updates for it and read the changes before each update.

## Setup

1. **Settings → Devices & Services → Add Integration → Rav-Bariach LockApp**.
2. Sign in with the email and password of your LockApp account.
3. Choose the lock.

You get a lock entity, battery, lock state and hub-online sensors, a refresh
button, and controls for polling (every 5–60 minutes, or off).

## Unlocking

The cloud API asks for no code before unlocking, so this integration decides
for itself, in one place, whether an unlock may be sent. **Locking is never
restricted.**

Open the integration's **Configure** dialog:

- **Who may unlock** — the Home Assistant users allowed to unlock. These are
  the people who can log in to your Home Assistant (Settings → People), not
  LockApp accounts; someone without a Home Assistant login cannot be listed. Nobody is
  allowed until you choose someone. Each unlock must come from a call made by
  one of them. An automation that fires on its own has no user behind it and is
  refused, even when something an allowed user did triggered it. A user who is
  later disabled or deleted stops being allowed, and permission is checked
  again just before the unlock is sent.
- **Unlock code** (optional) — 4–8 digits an allowed user must also supply.
  While a code is set and the door is not shown as unlocked, the lock card
  asks for it when you press Unlock, unless a default code is set on the entity, in which case
  Home Assistant sends that without asking. In an action, pass it as `code`:

  ```yaml
  action: lock.unlock
  target:
    entity_id: lock.your_lock
  data:
    code: "4812"
  ```

  Locking never needs the code, from the card or from an action.

  The saved code is kept as a salted hash and the settings dialog never shows
  it again. Leave the field blank to keep it; tick "Remove the saved unlock
  code" to drop it. After five wrong codes in a row from one user, code entry
  is refused for that user for five minutes.

  A code you type into an action is ordinary action data to Home Assistant: it
  stays in any script you save it in, and appears in traces and in Home
  Assistant's internal event for that call. Do not put it in scripts or
  dashboards that other people can read.

The list says who made the call, not that a person is standing at a screen.
Things that act as an allowed user count as that user: a script they start, a
voice assistant linked to their account, a tool holding their access token, a
wall tablet left logged in as them. Use the code, or a separate Home Assistant
user that is not on the list, where that matters. Do not set a default code on
the lock entity: Home Assistant would then add it to every call.

## Troubleshooting

- **"Cannot connect to DESI cloud API".** Home Assistant could not open a
  connection; the log says why. The cloud publishes IPv6 addresses, and a
  Home Assistant host without a working IPv6 route can fail there. The
  integration retries once over IPv4, so this should now be rare.
- **The lock became unavailable and Home Assistant asks to re-authenticate.**
  Something else signed in with the same account. See
  [Use a second account](#use-a-second-account).
- **Unlock is refused.** Nobody is on the unlock list until you add them, the
  call did not come from a listed user, or a code is required and was not given.
- **The lock shows the wrong position.** See
  [How much to trust the position](#how-much-to-trust-the-position). Sending
  the command you want again is always allowed, whatever is shown.

## How much to trust the position

Some locks, older LockApp models among them, are driven by the Wi-Fi bridge
over a one-way radio link. The bridge can tell such a lock to move; it cannot
ask whether it did. For these locks:

- The cloud only learns the real position when the LockApp app reads the
  lock's info. Between those moments it keeps repeating the last one, however
  old, and a command sent since does not change it.
- After a command the cloud accepted, this integration therefore shows the
  commanded position and marks it as **assumed** (`assumed_state: true` on
  the lock entity and on the lock state sensor). It means "the bridge was told
  to do this", not "the bolt moved".
- The cloud's reading takes over again once it carries lock info that this
  integration can tell is newer than the command. It tells by comparing the
  cloud's own info stamps, which leaves three cases:
  - The reading still carries the info the cloud had before the command. It
    is known to be older, so the commanded position stays, assumed, even
    though the reading says otherwise. This is the usual case.
  - The reading carries info first seen after the command, which may have
    reached the cloud just before it or just after. If it agrees with the
    command the position stays assumed; if it contradicts it the position is
    **unknown**.
  - The reading carries info newer than a reading taken after the command.
    It is believed, and the assumed mark goes away.
- A command that may or may not have been delivered (no answer, a server
  error, a reply the integration does not recognise, a call cancelled after
  it was sent) also makes the position **unknown**. It is not
  sent again. Newer lock info or another command settles it.
- The same caution applies without a command: a reading that carries older
  info than one already seen, or no stamp at all, and contradicts it is shown
  as unknown rather than believed, and so is the same info reported with two
  different positions.
- A turn of the key or the thumb-turn is not seen at all until the app next
  reads the lock.
- The lock event and the last action sensor only report changes the cloud
  observed. A command sent from Home Assistant does not fire them by itself.
- What is remembered is kept across restarts, in
  `.storage/rav_bariach_lock.<entry id>`: the direction of the last accepted
  command, the position last read from the cloud and the cloud's info stamps,
  nothing else. It is deleted with the integration. Saving is best effort: if
  a write fails, a restart brings back what was last saved successfully.
- With an unlock code set, the card asks for it unless the position shown is
  "unlocked". If the card shows "unlocked" but the door is in fact locked,
  press Lock first; the card will then ask for the code.

Do not build anything that depends on the door being locked on this state
alone. An automation that locks the door on a schedule is fine: it sends the
command whatever the state says.

## Security notes

- **What is stored.** The cloud's long-lived user token sits in Home
  Assistant's config entry (`.storage/core.config_entries`), like other
  integrations' tokens. Anyone who can read that file or a backup of it can
  control the lock through the cloud. The unlock code is stored as a salted
  hash; a short numeric code can still be guessed from it by someone holding
  the file. The account password is not stored.
- **What it contacts.** Only `desismart.io`, over HTTPS. Redirects are refused.
- **What it does not protect against.** Anyone with administrator access to
  your Home Assistant can change who may unlock. Secure Home Assistant itself.
- **Truthfulness over convenience.** After a command the entity shows
  "locking"/"unlocking" while it reads the door back: usually well under half
  a minute, longer if the cloud is slow to answer. It then shows the cloud's
  reading when that is known to be newer than the command, otherwise the
  command marked as assumed or "unknown", and "unavailable" if the readings
  failed. A command the
  cloud accepted is not proof that the door moved. See
  [How much to trust the position](#how-much-to-trust-the-position).
- **A lying cloud.** The door's position comes from the vendor's cloud. A
  compromised cloud could report "locked" for an open door. It cannot make
  this integration send an unlock.
- **Supply chain.** Install from a tagged release and review updates. This
  repository is one person's fork.

Found a security problem? Please report it privately through GitHub's
"Report a vulnerability" on this repository rather than in a public issue.

## Development

```
uv venv && uv pip install pytest pytest-asyncio aiohttp pytest-homeassistant-custom-component
pytest
```

The tests run the cloud client against a local fake of the vendor API, and the
integration inside a real Home Assistant core. They do not contact the vendor,
so they cannot show that the vendor's API still behaves as the fake does.

## License

MIT, as upstream. See [LICENSE](LICENSE).
