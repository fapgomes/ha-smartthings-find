<p align="center">
  <img src="custom_components/smartthings_find/brand/logo@2x.png" alt="SmartThings Find" width="420">
</p>

<p align="center">
  <a href="https://github.com/fapgomes/ha-smartthings-find/releases"><img src="https://img.shields.io/github/v/release/fapgomes/ha-smartthings-find?style=flat-square&label=Release" alt="Release"></a>
  <a href="https://hacs.xyz"><img src="https://img.shields.io/badge/HACS-Default-41BDF5?style=flat-square" alt="HACS Default"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/fapgomes/ha-smartthings-find?style=flat-square&label=License" alt="License"></a>
</p>

# SmartThings Find for Home Assistant

Brings the location and battery of the Samsung devices registered in
[SmartThings Find](https://smartthingsfind.samsung.com) into Home Assistant:
phones, tablets, watches, earbuds and SmartTags. It can also make them ring
and ask them for their current position.

> [!NOTE]
> Samsung has no public API for SmartThings Find. This integration uses the
> website's session. Signed in with the Samsung Account, it starts a new
> session by itself whenever Samsung ends one; signed in with a browser
> `Cookie` header, Home Assistant asks for a new cookie instead.

## Installation

### With HACS (recommended)

[![Open the repository in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=fapgomes&repository=ha-smartthings-find&category=integration)

The integration is in the HACS default list, so there is no repository to
add:

1. In HACS, search for **SmartThings Find** (or click the button above).
2. Download it and restart Home Assistant.

### Manual

Copy the `custom_components/smartthings_find` folder of this repository to
`<config>/custom_components/` and restart Home Assistant.

## Configuration

[![Add the integration to Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=smartthings_find)

Or go to **Settings → Devices & services → Add integration → SmartThings
Find**, and choose how to sign in.

### Samsung Account (recommended)

You sign in once; Home Assistant keeps the resulting authorization and signs
in a new SmartThings Find session whenever Samsung ends the current one.

At the end of the sign-in, Samsung sends the browser to an address starting
with `ms-app://`, meant for Samsung's Windows app. A normal browser cannot
open it and **shows nothing**: the page just stays as it is. That address
is what Home Assistant needs. It appears in the **Console** of the browser's
developer tools, and sometimes in the **Network** tab. Use a computer with
Chrome, Edge or Firefox:

1. In the dialog, choose **Samsung Account**. Copy the sign-in link it shows
   (right-click → *Copy link*), but do not open it yet.
2. Open a new browser tab, press **F12** (or `Ctrl`+`Shift`+`I`; on a Mac
   `Cmd`+`Option`+`I`) and open the **Console** tab of the developer tools.
   Turn on **Preserve log** (Chrome/Edge: ⚙ → **Preferences** → **Console** →
   **Preserve log**; Firefox: ⚙ → **Persist Logs**), so the message is not
   cleared when the page changes.
3. Paste the link in that tab's address bar and sign in to your Samsung
   account, with the second factor if asked. Keep using this tab: developer
   tools only see the tab where they are open.
4. When the sign-in ends, type `ms-app` in the Console's filter. Chrome and
   Edge log `Not allowed to launch 'ms-app://…'` or
   `Failed to launch 'ms-app://…'`. Copy the whole address from that message
   (right-click → **Copy string contents**, or select the address). They can
   also log `Failed to load resource: net::ERR_UNKNOWN_URL_SCHEME`, with the
   address as the link on the right of the message: right-click the link →
   **Copy link address**. If the filter hides that message, clear the filter
   and look among the red errors.
5. If the Console shows nothing, open **Network** and turn on **Preserve
   log**. Clear the filter, select the last request to `account.samsung.com`
   and look for `location: ms-app://…` under **Response Headers**. A
   `ms-app://` request marked *(canceled)* or *(failed)* also works; copy its
   URL.
6. Back in Home Assistant, paste it in the field and submit **right away**:
   the link is valid for 15 minutes and the code in the address for a few
   minutes only. If it was too slow, the dialog shows a new link; start
   again from step 3.

> [!TIP]
> If neither the Console nor the Network tab shows an `ms-app://` address,
> the browser dropped the redirect before the developer tools saw it. Use the
> **Browser Cookie header** method below instead; it is a supported fallback.
> You can switch methods later with **Reconfigure**.

Your password and second factor are only typed on Samsung's page. The
authorization is stored in the config entry; treat a Home Assistant backup
like a password. If Samsung ever revokes it, Home Assistant asks you to sign
in again.

> [!NOTE]
> The sign-in uses the protocol of Samsung's own apps, as implemented by
> [samsung-re-find](https://github.com/charlesbel/samsung-re-find). How long
> Samsung keeps the authorization valid is not known.

On some accounts the SmartThings Find website no longer lists the SmartTags,
which only appear in the Samsung Find app. With the Samsung Account, Home
Assistant also reads the account's tags from the SmartThings API, as the app
does, and shows the ones the website leaves out, with their last known
position and battery. Tags shared with you are included. Those tags have no
actions yet (ring, location request), and a tag with end-to-end encryption
turned on may show no position. A cookie cannot reach that API.

### Browser Cookie header

1. On a computer, open a **private browser window** and sign in to
   [smartthingsfind.samsung.com](https://smartthingsfind.samsung.com).
2. Open the developer tools (F12) → **Network** and reload the page.
3. Select the `chkLogin.do` request and copy its complete `Cookie` request
   header.
4. Close the private window **without signing out**, and do not use that
   session in the browser again.

> [!IMPORTANT]
> Do not share one session between the browser and Home Assistant: Samsung
> may end it. Treat the cookie like a password, since it gives access to your
> devices' locations while the session is active.

### More than one Samsung account

Each Samsung account is its own entry: on the integration page, use **Add
hub** and sign in with the other account. Sign in from a private browser
window, or after signing out of the Samsung account in that browser:
otherwise Samsung's sign-in page may continue with the account that is
already signed in there. Every entry is called *SmartThings Find*; rename
them (⋮ → **Rename**) to tell them apart.

The same account cannot be added twice, and an entry only accepts a new
sign-in (re-authentication, **Reconfigure** or a new cookie in the options)
from the account it already belongs to.

### Options

| Option | Default | Description |
|---|---|---|
| Update interval | 120 s | How often the devices are read |
| Session keepalive | 180 s | Only used when the update interval is longer than this |
| Default SmartTag mode | Passive | Active asks the tag for its position automatically |
| Default mode for other devices | Passive | Active asks for the position and battery automatically (uses the device's battery) |
| Automatic update interval | 300 s | Minimum time between automatic requests to the same device; rounded up to the next update |
| Maximum automatic update interval | 0 (fixed) | While a device stays put, the time between automatic requests doubles up to this value; it returns to the automatic update interval as soon as the device moves |
| Movement distance | 150 m | A new position farther than this (or than its accuracy) from the previous one counts as movement |
| Maximum position age | 0 (no limit) | Minutes after which the tracker stops reporting an old position (state `unknown`) |

The modes are only defaults: each device has an *Automatic location update*
switch that overrides them, so active mode can be turned on for one phone
without waking every device in the account. A press of *Update location*
also restarts that device's automatic interval.

**Location history.** Samsung only keeps the last position, so the history in
Home Assistant has one point per answered request. For a detailed track with
little battery use, set the automatic update interval to 120 s and the
maximum to 1200 s: a device that moves is asked every 2 minutes, and one that
stays put every 4, 8, 16 and then 20 minutes.

**Using the tracker in a `person`.** Samsung keeps the last position of a
device that is off, offline or not asked for a while, and that position can
be hours old. With the maximum position age set (for example 30 minutes), an
old position is dropped and `person` uses its other trackers instead. The
tracker only writes its state when the position changes, so an unchanged
position never looks newer than the companion app's.

The cookie can be replaced in the options. **Reconfigure** switches between
the Samsung Account and a cookie.

## Entities

For each device:

| Entity | Description |
|---|---|
| `device_tracker` | Last known position, with its time and source as attributes |
| `sensor` Battery | Battery level (see below) |
| `sensor` Last update | When the device last reported its position to Samsung |
| `button` Ring / Stop ring | Makes the device ring, or stops it |
| `button` Update location | Asks the device for its position and battery and waits for the answer |
| `switch` Automatic location update | Configuration: active mode for this device (see Options) |
| `binary_sensor` Connected | Whether the device answered its last connection check (`checked_at` attribute) |
| `binary_sensor` Lock | Screen lock at the last connection check (on = unlocked), with `remote_locked` (locked through SmartThings Find) and `checked_at`; phones, tablets and watches only |
| `sensor` Network | Diagnostic: network used for the last position (e.g. `wifi`), Wi-Fi BSSID as attribute; not created for SmartTags |
| `sensor` Last request result | Diagnostic: `success`, `pending` or `failed` for the most recent operation, with Samsung's codes as attributes |

The tracker also has a `location_type` attribute: `basic` for a fresh fix,
`last` when Samsung only has the last known position.

### What to expect

- **Update location** sends the same requests as the website and waits for
  the device to answer. Phones usually answer within 10 seconds, watches can
  take around 30 seconds. While waiting, the *Last update* sensor shows a
  progress icon and its `location_request` attribute is `pending`; it ends as
  `ok` or `timeout`.
- **Battery:** phones and watches report the real percentage when they answer
  a location request. Samsung's cached data and SmartTags only report steps
  (100, 50, 15 or 5 %).
- **SmartTags from the SmartThings API** (see
  [Samsung Account](#samsung-account-recommended)) show the position Samsung
  last received from any nearby Galaxy device; their buttons and *Automatic
  location update* are unavailable. When the website stops returning a tag it
  used to return, the tag is shown from the SmartThings API meanwhile, and
  Home Assistant also tries up to three new sessions (30 minutes apart) to get
  it back from the website with its actions.
- **SmartTags cannot be stopped remotely.** Samsung does not offer it, so
  *Stop ring* is unavailable for tags: they stop on their own after a while,
  or when you press the tag's button. The same applies to any button whose
  action Samsung does not offer for a device.
- **Connected** and **Lock** are refreshed only when the device answers a
  connection check: on every *Update location*, or on every automatic
  request when the device's *Automatic location update* is on. In between they keep the last answer; see `checked_at`.
- A device that is off, out of coverage or not linked to SmartThings Find
  keeps its last known position, which may be old (see the `location_time`
  attribute).

## Migrating from 1bobby-git/HA-SmartThings-Find

This integration uses the same domain (`smartthings_find`) and the same
entity identifiers, so it can replace the original one without losing
entities, automations or history:

1. In HACS, remove the `1bobby-git/HA-SmartThings-Find` repository. **Do not
   delete** the integration in Settings → Devices & services.
2. Install this integration with HACS (see [Installation](#installation))
   and restart.
3. The existing entry now runs the new code. If the session has expired,
   use **Reauthenticate** and sign in with the Samsung Account (or a new
   cookie).

To start from scratch, also delete the old integration before adding it
again. The entities may then get different IDs.

## Troubleshooting

- **No `ms-app://` address after the Samsung Account sign-in:** the browser
  can block the redirect before it becomes a network request. Check the
  **Console** with **Preserve log** turned on (see the sign-in steps above),
  then the last `302` response's `location` header in **Network**. If neither
  shows the address, use the **Browser Cookie header** method; it does not
  depend on the browser opening the `ms-app://` link.
- **The cookie session ends every day or so:** with a cookie, Home Assistant
  only has that one session. It keeps it alive, but once Samsung ends it, it
  cannot start a new one and asks for a new cookie. Switch to the **Samsung
  Account** method with **Reconfigure** (or in the re-authentication dialog):
  it signs in a new session by itself. If you keep the cookie, take it from a
  private window and close it without signing out (see
  [Browser Cookie header](#browser-cookie-header)).
- **Devices that disappear:** Samsung sometimes keeps accepting a session but
  stops returning some devices. The integration detects this and signs in a
  new session (Samsung Account, at most every 30 minutes) or asks for a new
  cookie. With more than one entry, it first waits until the other entries
  have updated, since the device may have moved to one of their accounts (at
  most 30 minutes, or two update intervals of an entry that updates less
  often). A SmartTag the SmartThings API still returns stays visible
  meanwhile, and new sessions stop after three tries for it. A device you
  removed from your Samsung account on purpose can be deleted from its device
  page in Home Assistant.
- **SmartTags missing:** if your tags show in the Samsung Find app but not on
  the SmartThings Find website, use the **Samsung Account** method
  (**Reconfigure**): it reads them from the SmartThings API. The `smartthings`
  section of the diagnostics shows how many tags the API returned, whether the
  Find app was found on the account and the last error. A tag device left
  from before, which no longer updates, can be deleted from its device page.
- **"This Samsung account is already set up":** another entry already uses
  that account. With two entries for one account, the one that cannot start
  says so; delete the entry you do not use.
- **"This is a different Samsung account":** an entry only accepts a sign-in
  from its own account. To add another account, use **Add hub** instead.
- **A device that moved to another Samsung account:** its old entry keeps it
  as unavailable, and does not ask for a new sign-in because of it while
  the other account's entry gets it. Delete it from the old entry's device
  page, and it appears under the account it belongs to now at that entry's
  next update. A SmartTag that the other account gets only from the
  SmartThings API appears there at once, as its own device, and the old
  entry signs in a new session (or asks for a new cookie) until the tag is
  deleted there: that API also lists tags only shared with an account, so
  it cannot show a move. While the old account's SmartThings API still
  returns the tag (for up to 30 minutes after the move, or as long as the
  tag is shared with it), the old entry keeps it updated and it cannot be
  deleted there yet.
- **A SmartTag shared between your accounts:** each account's entry shows
  it as that account lists it, as the Samsung Find app does, so it can
  appear twice: once from SmartThings Find in the owner's entry, and once
  from the SmartThings API in the other. When both accounts get it only
  from the SmartThings API, it appears once, in the entry that found it
  first.
- **Diagnostics:** on the integration page, ⋮ → **Download diagnostics**.
  They include the API responses, with the cookie, the account
  authorization, user IDs and coordinates redacted.
- **Debug logs:**

  ```yaml
  logger:
    logs:
      custom_components.smartthings_find: debug
  ```

## Development

```sh
python3 -m pytest tests
```

The API client (`api.py`), the Samsung Account sign-in (`account.py`) and the
SmartThings API client (`smartthings.py`) do not depend on Home Assistant.
The tests run against a local server that simulates Samsung, with no account
or cookie.

The config flow, setup and entities are tested with Home Assistant in
`tests_ha/`, which has its own requirements. Home Assistant does not run on
Windows; on Linux or macOS, in a virtual environment:

```sh
python3 -m pip install -r tests_ha/requirements.txt
python3 -m pytest tests_ha
```

`tools/extract_site_js.py` downloads the website's public JavaScript and
lists the endpoints and operations it uses.

## Support the project

If this project is useful to you, consider buying me a coffee to help keep it going:

[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-fapgomes-FFDD00?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/fapgomes)

## Credits and license

Rewritten from the work of
[1bobby-git/HA-SmartThings-Find](https://github.com/1bobby-git/HA-SmartThings-Find).
Reading SmartTags from the SmartThings API follows the approach of
[PixelShober/HA-SmartThings-Find](https://github.com/PixelShober/HA-SmartThings-Find)
(MIT).
[MIT](LICENSE) license. Unofficial project, not affiliated with Samsung.
SmartThings is a trademark of Samsung Electronics.
