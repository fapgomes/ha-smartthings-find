# Changelog

## 2.6.1 — 2026-12-20

### Fixed

- **Reconfigure and re-authentication reload the entry once (#7).** After a
  successful Reconfigure or re-authentication, the entry was set up twice in
  a row, which asked Samsung for the device list once more than needed, and
  Home Assistant 2026.12 logged a warning about the integration. The entry
  is now reloaded once, also when it was not running because its sign-in
  had failed. Thanks to @neilbrencode for reporting it and for pointing out
  the fix.

## 2.6.0 — 2026-12-20

### Added

- **More than one Samsung account (#6, #8).** Each Samsung account is now
  its own entry, so another account can be added with **Add hub**. Adding an
  account that is already set up is refused. Re-authentication, Reconfigure
  and a new cookie in the options only accept the entry's own account. Entity
  unique IDs and device identifiers do not change, so dashboards, automations
  and history are kept. An entry from an earlier version is matched to its
  account when it starts, with no reload. An entry that cannot be matched yet
  keeps working and is matched on a later start. The README explains how to
  add another account.
- **Devices that move to another account.** A device keeps its entities in
  the entry that has them until it is deleted there. The other entry then
  adds it at its next update, with no reload. Meanwhile the old entry does
  not count it as missing, so it neither renews its session nor asks for a
  new cookie because of it. A SmartTag shared between two set-up accounts is
  shown in each entry, as each account lists it.
- **Diagnostics:** `account_identified` and `entry_identity_matches`, as
  booleans only.
- **Home Assistant tests** in `tests_ha/`, with their own requirements;
  `tests/` still runs without Home Assistant.

### Fixed

- **A deleted device that Samsung lists again** gets its entities back
  without a reload.
- **A new device found by an update that then fails** is added at the next
  update instead of waiting for a reload.
- **Deleting a device while an update waits for its snapshot** no longer
  makes that update fail.

Thanks to @neilbrencode for adding support for more than one account and
for the tests that found the fixes above (#8).

## 2.5.1 — 2026-12-19

### Changed

- **A tag the website stops returning still gets a few new sessions.**
  With the Samsung Account sign-in, a SmartTag the SmartThings Find website
  used to return, but that only the SmartThings API returns now, is shown
  from the API meanwhile, as in 2.5.0. A degraded website session is one
  cause, and a new session brings the tag back with its actions (ring,
  location request), so Home Assistant now still signs in a new session for
  it, at most every 30 minutes and up to three times per tag. If the tag
  comes back, it has all its actions again; if not, which is what happens on
  accounts where Samsung moved the tags out of the website for good (#5),
  the log says so once and the tag stays on the SmartThings API. The count
  starts over after a restart. Diagnostics show how many tags are still
  being retried and how many were left to the API.

## 2.5.0 — 2026-12-19

### Added

- **SmartTags that the SmartThings Find website no longer lists (#5).** On
  some accounts Samsung stopped returning the SmartTags in the website's
  device list; they only show in the Samsung Find app. With the **Samsung
  Account** sign-in, the integration now also reads the account's tags (your
  own and those shared with you) from the SmartThings API, as the app does,
  and shows the ones the website leaves out, with their last known position,
  accuracy, time and battery. Tags the website does return keep working as
  before, and keep the same device and history if they later move to the
  SmartThings API. Tags read from the SmartThings API have no actions yet
  (ring, location request), and a tag with end-to-end encryption turned on
  may show no position. Browser Cookie header entries are unchanged: a cookie
  cannot reach that API.
- **Diagnostics:** a `smartthings` section with counts only (tags listed,
  linked to the website's devices, served from the API, whether the Find app
  was found on the account, result codes and the last error).

### Changed

- **Sign-in steps:** the README and the sign-in dialog describe the
  `Failed to load resource: net::ERR_UNKNOWN_URL_SCHEME` Console message,
  where the address is the link on the right, and how to copy it (#2).

### Fixed

- **Devices found after start-up get the right sensors.** A SmartTag that
  appeared while Home Assistant was running got the network and lock sensors
  meant for phones, tablets and watches.

## 2.4.2 — 2026-12-13

### Added

- **Diagnostics show what each device list of the account holds.** A new
  `device_lists` section gives, for every list Samsung returns (your own
  devices and `childrenDeviceList`, the family members' devices), the number
  of entries and of devices per type, with no identifiers. It tells a session
  that stopped returning SmartTags from tags that belong to another account
  (#5).
- **README:** why a Browser Cookie header session keeps ending, and that the
  Samsung Account method renews it by itself (#2).

### Fixed

- **Diagnostics no longer include the Wi-Fi BSSID.** Samsung repeats each
  operation's details in a text field (`extraFromDM`) that the key-based
  redaction could not reach, so a diagnostics download showed the BSSID of
  the Wi-Fi network where each device was last located. That field is now
  redacted, together with the device's `uuid`, `ospSeq` and `deviceAddress`.
  If you attached diagnostics from an earlier version to a public issue,
  consider removing them.

## 2.4.1 — 2026-12-11

### Fixed

- **Samsung Account sign-in instructions that work in current browsers.**
  Chrome and Edge now block the `ms-app://` redirect before it becomes a
  network request, so the address no longer shows in the developer tools'
  **Network** tab (#1). The README and the sign-in dialog now point to the
  **Console**, where the browser logs `Failed to launch 'ms-app://…'`, with
  the redirect's `location` response header as a fallback and the Browser
  Cookie header method as the last resort. Thanks to @Jakeler for finding out
  where the address went and for the fix (#4).
- **The sign-in field accepts the whole copied text.** Pasting the full
  Console message or the `location: ms-app://…` header line now works; until
  now only the bare address was accepted.

## 2.4.0 — 2026-11-29

### Added

- **Automatic location requests back off while a device stays put.** With the
  new *Maximum automatic update interval* above the automatic update
  interval, the time between automatic requests to a device doubles each time
  it answers from the same place (or does not answer), up to that maximum,
  and returns to the automatic update interval as soon as it moves. The new
  *Movement distance* (150 m by default) sets how far counts as moving; a
  position within its own accuracy never does. The default maximum of 0 keeps
  the interval fixed, as before. With an automatic interval of 120 s and a
  maximum of 1200 s, the location history gets a point every 2 minutes while
  moving and a request at most every 20 minutes while still. The current
  interval of each device is in the diagnostics.

### Fixed

- **No more old positions recorded as new after a failed update.** A failed
  update (a DNS error, for instance) made the trackers unavailable, and the
  recovery wrote the unchanged position again with a new timestamp, so the
  history showed it as a new point. Trackers now keep their position through
  failed updates, apply the maximum position age while updates keep failing,
  and become unavailable only when Samsung refuses the session for good.

## 2.3.3 — 2026-10-25

### Fixed

- **Diagnostics no longer include the Wi-Fi network or device names.** The
  diagnostics download now hides `bssid`, `ssid`, `name` and `modelName`, as
  it already did for the coordinates. A Wi-Fi BSSID can be looked up in public
  databases to find where a device is, and device names are often personal
  names.

## 2.3.2 — 2026-10-24

### Changed

- **Validation on GitHub.** Every push now runs the HACS Action and hassfest,
  as required for inclusion in the HACS default list.

## 2.3.1 — 2026-10-11

### Fixed

- **Clear instructions to copy the `ms-app://` address.** At the end of the
  Samsung Account sign-in the browser shows nothing, so there is no error
  message to copy the address from. The sign-in dialog and the README now
  explain how to find it: developer tools → **Network** with *Preserve log*,
  filter `ms-app`, **Copy URL**.

## 2.3.0 — 2026-10-11

### Added

- **Sign in with the Samsung Account; the session renews itself.** Sign in
  once on Samsung's page and paste the `ms-app://` address the browser could
  not open. Home Assistant keeps the resulting authorization and starts a new
  SmartThings Find session whenever Samsung ends the current one, or stops
  returning some devices (at most every 30 minutes), instead of asking for a
  new cookie. It only asks to sign in again if Samsung revokes the
  authorization.
- Adding, re-authenticating and reconfiguring the integration now offer
  *Samsung Account* or *Browser Cookie header*. **Reconfigure** switches an
  existing entry between the two.

### Changed

- The cookie method is unchanged. Entries created with the Samsung Account
  of upstream v1.4.0/1.4.1 now ask to sign in again (they asked for a cookie).
- Diagnostics also redact the account authorization.

## 2.2.1 — 2026-10-09

### Fixed

- **Network no longer drops to `unknown` after an offline finding.** A
  position relayed by a nearby Galaxy device (`OFFLINE_LOC`) carries no
  network, so a newer one left the sensor `unknown` until *Update location*
  was pressed. The sensor now shows *Offline finding* for these positions.

## 2.2.0 — 2026-10-07

### Fixed

- **The tracker no longer overrides other trackers in a `person`.** Home
  Assistant writes every tracker update, so each poll gave an unchanged (even
  hours old) position a new `last_updated`; `person` follows the most recently
  updated GPS tracker, so it kept switching between home and away. The tracker
  now only writes its state when the position changes.

### Added

- `switch` Automatic location update, per device: active mode for that device
  only. The SmartTag and other-device modes in the options are now defaults
  for devices without a choice.
- Option *Automatic update interval* (default 300 s): minimum time between
  automatic location requests to the same device. *Update location* restarts
  it.
- Option *Maximum position age* (minutes, default 0 = no limit): an older
  position is dropped (tracker `unknown`), so `person` uses its other
  trackers.

### Changed

- Active mode no longer asks on every update, but at most once per automatic
  update interval (with the defaults, about every 6 minutes instead of 2).

## 2.1.1 — 2026-09-30

### Fixed

- Last known position, battery, connection, lock and request result survive
  restarts. Samsung's snapshot does not always repeat them (a watch's answer
  to Update location, for instance), so they were lost on restart.

## 2.1.0 — 2026-09-29

### Added

- `binary_sensor` Connected, from the last connection check.
- `binary_sensor` Lock: the screen lock at the last connection check (verified
  to follow the phone being locked and unlocked), plus remote lock.
- Diagnostic sensors Network (with the Wi-Fi BSSID) and Last request result.
- `location_type` attribute on the tracker (`basic` or `last`).

## 2.0.0 — 2026-09-29

Complete rewrite, compatible with the config entries and entities of
upstream 1bobby-git/HA-SmartThings-Find v1.4.4: replace the upstream
integration in HACS (without deleting it in Home Assistant) and the existing
entities, automations and history keep working.

### Fixed

- **Update location now works for phones, watches and earbuds.** It sends
  `CHECK_CONNECTION` + `LOCATION` like the website; `CHECK_CONNECTION_WITH_LOCATION`
  is only sent to SmartTags. Upstream sent the tag operation to every device,
  which non-tag devices ignore.
- **Battery for watches and phones.** The answer is read from
  `getOperationResult.do`, with the real percentage; upstream only read the
  cached snapshot, so watch batteries stayed unknown.
- Running operations (`oprnStsCd` 2100) and results of earlier requests are no
  longer taken as the answer to a new request.

### Added

- Current SmartTag location from `getTagLocation.do` after a request.
- Degraded session detection: when known devices stop being returned while the
  cookie is still accepted, Home Assistant asks for a new cookie.
- Devices no longer returned by Samsung can be deleted from Home Assistant.
- Buttons are unavailable when Samsung does not offer the action for a device
  (e.g. *Stop ring* on SmartTags).
- Diagnostics with the raw API responses, cookie, user IDs and coordinates
  redacted.
- English and Portuguese translations.

### Changed

- Reauthentication is requested only after 3 rejected update cycles in a row,
  with retries at setup; commands (ring, locate) are never replayed.
- Session keepalive runs only when the update interval is longer than it.
- Cookie-only authentication: the Samsung Account method and the
  `samsung-re-find` dependency are gone.
