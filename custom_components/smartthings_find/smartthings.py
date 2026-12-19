"""SmartTags from the SmartThings platform API.

On some accounts SmartThings Find's ``getDeviceList.do`` no longer returns
the SmartTags, while the Samsung Find app still shows them: it reads them
from the SmartThings API. With a Samsung Account grant the same API is
reachable: the master token mints a SmartThings token, which lists the
account's tags and, through the Find app installed on the account, their
last known positions. Like ``api.py``, this module has no Home Assistant
imports so it can be tested on its own.
"""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import aiohttp
from yarl import URL

try:
    from . import account as _account
    from .account import AccountGrant
    from .api import (
        StfAuthError,
        StfConnectionError,
        StfError,
        StfLocation,
        parse_battery,
    )
except ImportError:  # tests import the module on its own
    import account as _account  # type: ignore[no-redef]
    from account import AccountGrant  # type: ignore[no-redef]
    from api import (  # type: ignore[no-redef]
        StfAuthError,
        StfConnectionError,
        StfError,
        StfLocation,
        parse_battery,
    )

# Identity of the SmartThings Android app, as the Find plugin sends it.
ST_CLIENT_ID = "6iado3s6jc"
ST_SCOPE = "iot.client"
ST_APP_VERSION = "1.8.21.28"
ST_DEVICE_MODEL = "Google Pixel 8 Pro"
ST_OS = "Android 14"
ST_USER_AGENT = (
    f"Android/OneApp/{ST_APP_VERSION}/Main ({ST_DEVICE_MODEL}; Android 14/14) "
    "SmartKit/4.423.1"
)

CLIENT_URL = URL("https://client.smartthings.com/")
API_URL = URL("https://api.smartthings.com/")
DEVICE_LIST_QUERY = {
    "includeAllowedActions": "true",
    "includeMfuLocations": "true",
    "includeUserDevices": "false",
    "excludeLocationDevices": "false",
    "includeGroups": "true",
    "includeHidden": "true",
    "exclusiveToHidden": "false",
}
# A token is renewed this long before it expires.
TOKEN_MARGIN = timedelta(minutes=10)
DEFAULT_TOKEN_LIFETIME = 3600
LIST_INTERVAL = timedelta(minutes=30)
# After a failure an operation waits this long; after a refused token or
# sign-in, the whole SmartThings part does (the master token also renews
# the STF session, so it is not spent on retries).
RETRY_INTERVAL = LIST_INTERVAL
# A network error or a busy server is retried sooner.
CONNECTION_RETRY_INTERVAL = timedelta(minutes=5)
REQUEST_TIMEOUT = 15
REFUSED_BACKOFF = timedelta(hours=6)
MAX_PAGES = 20
RECOVERED = "SmartThings API works again"

TAG_OCF_TYPE = "x.com.st.d.tag"
FIND_PLUGIN_ID = "com.samsung.android.plugin.fme"
GEOLOCATION_URI = "/trackers/geolocation"
OPERATION = "SMARTTHINGS"


@dataclass(slots=True, frozen=True)
class StTag:
    """A SmartTag as the SmartThings device list describes it."""

    device_id: str
    name: str
    model: str
    # End-to-end encryption: positions probably arrive encrypted.
    encrypted: bool


@dataclass(slots=True)
class StGeo:
    """What ``/trackers/geolocation`` says about one tag."""

    device_id: str
    result_code: str
    location: StfLocation | None
    battery: int | None
    raw: dict[str, Any]
    # When the newest position (and its battery) was reported.
    reported_at: datetime | None = None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def parse_tags(items: Iterable[Any], user_id: str) -> list[StTag]:
    """The tags in a SmartThings device list that belong to ``user_id``.

    A tag counts when the user onboarded it or it is shared with them; other
    household members' tags in the same location stay out.
    """
    tags = []
    for item in items:
        if not isinstance(item, dict) or item.get("ocfDeviceType") != TAG_OCF_TYPE:
            continue
        device_id = _text(item.get("deviceId"))
        if not device_id:
            continue
        meta = _dict(_dict(item.get("bleD2D")).get("metadata"))
        owner = _dict(meta.get("onboardedBy")).get("saGuid")
        shareable = _dict(meta.get("shareable"))
        members = shareable.get("members") if shareable.get("enabled") is True else None
        shared = isinstance(members, list) and any(
            _dict(member).get("saGuid") == user_id for member in members
        )
        if owner != user_id and not shared:
            continue
        tags.append(
            StTag(
                device_id=device_id,
                name=_text(item.get("label")) or _text(item.get("name")) or device_id,
                model=_text(_dict(meta.get("vendor")).get("modelName")) or "SmartTag",
                encrypted=_dict(meta.get("e2eEncryption")).get("enabled") is True,
            )
        )
    return tags


def _float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _timestamp_ms(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_geolocations(payload: Any) -> dict[str, StGeo]:
    """Parse the ``execute`` answer of ``/trackers/geolocation`` by device ID."""
    items = _dict(_dict(payload).get("message")).get("items")
    if not isinstance(items, list):
        return {}
    result = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        device_id = _text(item.get("deviceId"))
        if not device_id:
            continue
        positions = [
            position
            for position in item.get("geolocations") or []
            if isinstance(position, dict)
        ]
        newest = max(
            positions,
            key=lambda position: _timestamp_ms(position.get("lastUpdateTime")) or 0,
            default=None,
        )
        location = None
        battery = None
        reported_at = None
        if newest is not None:
            battery = parse_battery(newest.get("battery"))
            latitude = _float(newest.get("latitude"))
            longitude = _float(newest.get("longitude"))
            stamp = _timestamp_ms(newest.get("lastUpdateTime"))
            if stamp:
                reported_at = datetime.fromtimestamp(stamp / 1000, tz=timezone.utc)
            if latitude is not None and longitude is not None and reported_at:
                location = StfLocation(
                    latitude=latitude,
                    longitude=longitude,
                    accuracy=_float(newest.get("accuracy")),
                    reported_at=reported_at,
                    operation=OPERATION,
                    location_type="last",
                )
        result[device_id] = StGeo(
            device_id=device_id,
            result_code=str(item.get("resultCode") or ""),
            location=location,
            battery=battery,
            raw=item,
            reported_at=reported_at,
        )
    return result


def accept_language(language: str | None, country: str | None) -> str:
    """``Accept-Language`` from Home Assistant's language and country."""
    language = (language or "").strip()
    if "-" in language:
        return language
    if not language:
        language = "en"
    if country:
        return f"{language}-{country.strip().upper()}"
    return "en-US" if language == "en" else language


def time_zone_offset(now: datetime) -> str:
    """``UTC+HH:MM`` for an aware datetime, as the Find plugin sends it."""
    offset = now.utcoffset()
    minutes = int(offset.total_seconds() // 60) if offset is not None else 0
    sign = "+" if minutes >= 0 else "-"
    hours, rest = divmod(abs(minutes), 60)
    return f"UTC{sign}{hours:02d}:{rest:02d}"


def execute_body(
    *,
    grant_user_id: str,
    token: str,
    mobile_id: str,
    language: str,
    uri: str,
    now: datetime,
    extra: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Body of an ``installedapps/{id}/execute`` call to the Find plugin."""
    return {
        "client": {
            "displayMode": "LIGHT",
            "language": language,
            "mobileDeviceId": mobile_id,
            "os": "Android",
            "samsungAccountId": grant_user_id,
            "supportedTemplates": [f"BASIC_V{index}" for index in range(1, 8)],
            "timeZoneOffset": time_zone_offset(now),
            "version": ST_APP_VERSION,
        },
        "parameters": {
            "requester": grant_user_id,
            "requesterToken": token,
            "clientType": "aPlugin",
            "clientVersion": "1",
            "method": "GET",
            "uri": uri,
            "extraUri": None,
            "encodedHeaders": "",
            "encodedBody": "",
            **(extra or {}),
        },
    }


# --- HTTP -----------------------------------------------------------------


@dataclass(slots=True)
class StToken:
    """A SmartThings access token (kept in memory only)."""

    access_token: str
    expires_at: datetime


def create_st_session() -> aiohttp.ClientSession:
    """A session for the SmartThings API: no cookies, the app's User-Agent."""
    return aiohttp.ClientSession(
        cookie_jar=aiohttp.DummyCookieJar(),
        timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
        headers={"User-Agent": ST_USER_AGENT},
    )


class StRejectedError(StfError):
    """SmartThings refused the token (HTTP 401/403).

    Not an :class:`StfAuthError`: the SmartThings part must never make the
    entry ask for a new sign-in.
    """


async def async_st_token(
    session: aiohttp.ClientSession,
    grant: AccountGrant,
    *,
    now: datetime | None = None,
) -> StToken:
    """Mint a SmartThings token from the account's master token."""
    issued = now or datetime.now(timezone.utc)
    server = _account.trusted_auth_server(grant.auth_server_url)
    verifier = _account._urlsafe_random(32)[:43]
    params = {
        "response_type": "code",
        "client_id": ST_CLIENT_ID,
        "scope": ST_SCOPE,
        "code_challenge": _account._code_challenge(verifier),
        "code_challenge_method": "S256",
        "userauth_token": grant.userauth_token,
        "serviceType": "M",
        "childAccountSupported": "Y",
        "physical_address_text": grant.device_id,
        "login_id": grant.login_id,
    }
    authorize = f"{server}/auth/oauth2/v2/authorize"
    step = "SmartThings authorization"
    data = await _account._get_json(session, authorize, step=step, params=params)
    if not data.get("code") and data.get("privacyAccepted") == "N":
        params.pop("login_id")
        data = await _account._get_json(session, authorize, step=step, params=params)
    code = data.get("code")
    if not code:
        raise _account.AccountAuthError(f"{step}: Samsung did not issue a code")

    step = "SmartThings token"
    try:
        async with session.post(
            f"{server}/auth/oauth2/token",
            data={
                "grant_type": "authorization_code",
                "client_id": ST_CLIENT_ID,
                "code": str(code),
                "code_verifier": verifier,
                "physical_address_text": grant.device_id,
            },
            allow_redirects=False,
        ) as resp:
            status = resp.status
            body = await resp.text()
    except (aiohttp.ClientError, TimeoutError) as err:
        raise StfConnectionError(f"{step}: {type(err).__name__}") from err
    token = _account._json_body(status, body, step)
    access = token.get("access_token")
    if not access:
        raise _account.AccountAuthError(f"{step}: no access token in the response")
    try:
        lifetime = int(
            token.get("access_token_expires_in")
            or token.get("expires_in")
            or DEFAULT_TOKEN_LIFETIME
        )
    except (TypeError, ValueError):
        lifetime = DEFAULT_TOKEN_LIFETIME
    return StToken(str(access), issued + timedelta(seconds=lifetime))


class StClient:
    """SmartThings API calls with a token minted from the account grant."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        grant: AccountGrant,
        *,
        client_url: URL = CLIENT_URL,
        api_url: URL = API_URL,
        language: str = "en-US",
    ) -> None:
        self._session = session
        self._grant = grant
        self._client_url = client_url
        self._api_url = api_url
        self._language = language
        self._token: StToken | None = None

    @property
    def session(self) -> aiohttp.ClientSession:
        return self._session

    async def close(self) -> None:
        await self._session.close()

    async def _access_token(self, *, renew: bool = False) -> str:
        now = datetime.now(timezone.utc)
        if renew or self._token is None or self._token.expires_at - now < TOKEN_MARGIN:
            self._token = await async_st_token(self._session, self._grant, now=now)
        return self._token.access_token

    def _headers(self, token: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.smartthings+json;v=1",
            "Accept-Language": self._language,
            "User-Agent": ST_USER_AGENT,
            "X-St-Client-Appversion": ST_APP_VERSION,
            "X-St-Client-Devicemodel": ST_DEVICE_MODEL,
            "X-St-Client-Os": ST_OS,
            "X-St-Correlation": str(uuid.uuid4()),
        }

    async def _call(
        self, method: str, url: URL, step: str, *, body: Any = None
    ) -> dict[str, Any]:
        """One request; on a refused token, one more with a new token."""
        for renew in (False, True):
            token = await self._access_token(renew=renew)
            payload = body(token) if callable(body) else body
            try:
                async with self._session.request(
                    method,
                    url,
                    json=payload,
                    headers=self._headers(token),
                    allow_redirects=False,
                ) as resp:
                    status = resp.status
                    text = await resp.text()
            except (aiohttp.ClientError, TimeoutError) as err:
                raise StfConnectionError(f"{step}: {type(err).__name__}") from err
            if status in (401, 403):
                continue
            if status == 429 or status >= 500:
                raise StfConnectionError(f"{step}: HTTP {status}")
            if status != 200:
                raise StfError(f"{step}: HTTP {status}")
            try:
                data = json.loads(text)
            except json.JSONDecodeError as err:
                raise StfError(f"{step}: invalid JSON") from err
            if not isinstance(data, dict):
                raise StfError(f"{step}: unexpected response")
            return data
        raise StRejectedError(f"{step}: SmartThings refused the token (HTTP {status})")

    async def _pages(self, url: URL, step: str) -> list[Any]:
        """Every item of a paged list; next pages only on the same server."""
        items: list[Any] = []
        seen: set[URL] = set()
        next_url: URL | None = url
        while next_url is not None and next_url not in seen and len(seen) < MAX_PAGES:
            seen.add(next_url)
            data = await self._call("GET", next_url, step)
            page = data.get("items")
            if isinstance(page, list):
                items.extend(page)
            href = _dict(_dict(data.get("_links")).get("next")).get("href")
            next_url = None
            if isinstance(href, str) and href:
                candidate = URL(href)
                if (candidate.scheme, candidate.host, candidate.port) == (
                    url.scheme,
                    url.host,
                    url.port,
                ):
                    next_url = candidate
        return items

    async def list_tags(self) -> list[StTag]:
        url = (self._client_url / "devices").with_query(DEVICE_LIST_QUERY)
        return parse_tags(await self._pages(url, "SmartThings devices"), self._grant.user_id)

    async def find_app_id(self) -> str | None:
        """The account's installed Find app, which answers location queries."""
        url = (self._api_url / "installedapps").with_query({"allowed": "true"})
        for item in await self._pages(url, "SmartThings installed apps"):
            if _dict(_dict(item).get("ui")).get("pluginId") == FIND_PLUGIN_ID:
                app_id = _text(_dict(item).get("installedAppId"))
                if app_id:
                    return app_id
        return None

    async def tag_locations(self, app_id: str, ids: Sequence[str]) -> dict[str, StGeo]:
        """Last known positions of ``ids``, in one call."""
        step = "SmartThings locations"

        def body(token: str) -> dict[str, Any]:
            return execute_body(
                grant_user_id=self._grant.user_id,
                token=token,
                mobile_id=self._grant.device_id,
                language=self._language,
                uri=GEOLOCATION_URI,
                now=datetime.now().astimezone(),
                extra={"stDids": ",".join(ids)},
            )

        url = self._api_url / "installedapps" / app_id / "execute"
        data = await self._call("POST", url, step, body=body)
        inner = data.get("statusCode")
        if inner not in (None, 200, "200"):
            raise StfError(f"{step}: status {inner} {data.get('errorCode') or ''}".strip())
        return parse_geolocations(data)


@dataclass(slots=True)
class _Operation:
    """Error and retry state of one kind of SmartThings request."""

    error: str | None = None
    retry_at: datetime | None = None


class StSource:
    """The SmartThings side of one entry: cached tag list, app and errors.

    Never raises :class:`StfError`: a failure is recorded per operation
    (tag list, Find app lookup, locations), the last good tag list is kept,
    the operation waits before trying again, and :meth:`take_log_event`
    tells the caller what to log: a warning once per new error, and an info
    line when the operation that failed works again.
    """

    def __init__(self, client: StClient, *, list_interval: timedelta = LIST_INTERVAL) -> None:
        self.client = client
        self._list_interval = list_interval
        self._tags: dict[str, StTag] = {}
        self.listed_at: datetime | None = None
        self._app_id: str | None = None
        self.app_found: bool | None = None
        self.result_codes: dict[str, str] = {}
        self._ops = {name: _Operation() for name in ("list", "app", "locations")}
        self._refused_until: datetime | None = None
        self._events: list[tuple[str, str]] = []

    @property
    def last_error(self) -> str | None:
        errors = [op.error for op in self._ops.values() if op.error]
        return "; ".join(errors) if errors else None

    @property
    def cached_tags(self) -> dict[str, StTag]:
        """The last good tag list, without a request."""
        return dict(self._tags)

    def take_log_event(self) -> tuple[str, str] | None:
        """The next ``(level, text)`` to log once, or None."""
        return self._events.pop(0) if self._events else None

    def _may_try(self, name: str, now: datetime) -> bool:
        if self._refused_until is not None and now < self._refused_until:
            return False
        retry_at = self._ops[name].retry_at
        return retry_at is None or now >= retry_at

    def _failed(self, name: str, now: datetime, error: Exception | str) -> None:
        op = self._ops[name]
        text = error if isinstance(error, str) else str(error) or type(error).__name__
        if isinstance(error, (StfAuthError, StRejectedError)):
            self._refused_until = now + REFUSED_BACKOFF
        op.retry_at = now + (
            CONNECTION_RETRY_INTERVAL
            if isinstance(error, StfConnectionError)
            else RETRY_INTERVAL
        )
        if text != op.error:
            self._events.append(("warning", text))
        op.error = text

    def _succeeded(self, name: str) -> None:
        op = self._ops[name]
        if op.error is not None:
            self._events.append(("info", RECOVERED))
        op.error = None
        op.retry_at = None
        self._refused_until = None

    async def tags(self, now: datetime) -> dict[str, StTag]:
        """The account's tags, listed again when the list is old."""
        if (
            self.listed_at is None or now - self.listed_at >= self._list_interval
        ) and self._may_try("list", now):
            try:
                tags = await self.client.list_tags()
            except StfError as err:
                self._failed("list", now, err)
            else:
                self._tags = {tag.device_id: tag for tag in tags}
                self.listed_at = now
                self._succeeded("list")
        return dict(self._tags)

    async def locations(self, ids: Sequence[str], now: datetime) -> dict[str, StGeo]:
        """Last known positions of ``ids``; empty without the Find app or on error."""
        if not ids:
            return {}
        if self._app_id is None:
            if not self._may_try("app", now):
                return {}
            try:
                self._app_id = await self.client.find_app_id()
            except StfError as err:
                self._failed("app", now, err)
                return {}
            self.app_found = self._app_id is not None
            if self._app_id is None:
                self._failed(
                    "app", now, "The SmartThings Find app is not installed on the account"
                )
                return {}
            self._succeeded("app")
        if not self._may_try("locations", now):
            return {}
        try:
            geos = await self.client.tag_locations(self._app_id, ids)
        except StfError as err:
            self._failed("locations", now, err)
            if not isinstance(err, StfConnectionError):
                # The app may have been reinstalled: look it up again next time.
                self._app_id = None
            return {}
        self.result_codes = {device_id: geo.result_code for device_id, geo in geos.items()}
        self._succeeded("locations")
        return geos
