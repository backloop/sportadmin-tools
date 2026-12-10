#!/usr/bin/python3
"""Read-only client for the Sportadmin 3 ("SA3") web API.

Since December 2026 SportAdmin's member-group pages (Matcher, Kallelser,
Närvaro) are React pages that load everything through gRPC-Web calls to
office.sportadmin.se/club/<package>.<Service>/<Method>, framed protobuf
over HTTP POST. Calling those directly replaces the old DOM scraping of
the Blazor/classic-ASP pages, which no longer exist.

Two deliberate choices:

- **A minimal, hand-written schema.** The site's full .proto schema is
  embedded in its JS bundle, but this repo carries only the few dozen
  fields the scraper reads (sa3_handwritten.py), with a small wire codec.
  Every scrape first downloads the site's current schema and checks those
  fields against it (sa3_schema.py), so a renumbered or removed field stops
  the scrape instead of silently reading as empty. The full schema is only
  archived locally, never committed.

- **Read-only by construction.** call() refuses any method whose name does
  not start with "Get", so no bug here can change data on the site. Login
  is the browser's job (Playwright, like before); after it, one plain GET
  of a /club document sets the CSRF cookie the API wants, without loading
  a member-group page (those record a "current group" preference on load).
"""

import base64
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from sa3_handwritten import METHODS, decode, encode

log = logging.getLogger(__name__)

LOCAL_TZ = ZoneInfo("Europe/Stockholm")
BASE = "https://office.sportadmin.se"
LOGIN_URL = "https://identity.sportadmin.se/identity/account/login"

# CallingEditUser.status, from the club bundle (const {NotInvited:0,
# Attending:1, NotAttending:2, NoResponse:10}), in the old UI's words.
CALLING_STATUS = {1: "Kommer", 2: "Kommer ej", 10: "Ej svarat", 0: "Ej kallad"}

# AttendanceActivity.category enum (AttendanceActivityCategory) and
# GroupCallingRow.activityTypeCategory - same numbering.
CATEGORY = {0: "unspecified", 1: "training", 2: "competition", 3: "other",
            4: "meeting", 5: "multiday"}


# --- helpers --------------------------------------------------------------

def unwrap(wrapper):
    """google.protobuf.*Value message -> its value, or None when absent."""
    if wrapper is None:
        return None
    return wrapper.get("value", wrapper.get("value"))


def wrapped_bool(wrapper):
    """BoolValue: None when the field is absent, else the (default-False)
    value - the distinction matters for hasPreReport."""
    if wrapper is None:
        return None
    return wrapper.get("value", False)


def to_local(ts):
    """Timestamp message -> aware datetime in Europe/Stockholm, or None."""
    if not ts:
        return None
    return datetime.fromtimestamp(ts.get("seconds", 0), tz=timezone.utc).astimezone(LOCAL_TZ)


def grpc_frame(payload):
    return b"\x00" + len(payload).to_bytes(4, "big") + payload


def grpc_unframe(raw):
    """Return the first data frame's payload; raise on a missing body."""
    i = 0
    while i + 5 <= len(raw):
        flag, n = raw[i], int.from_bytes(raw[i + 1:i + 5], "big")
        if not flag & 0x80:
            return raw[i + 5:i + 5 + n]
        i += 5 + n
    raise RuntimeError("gRPC-Web response carried no data frame")


# --- client ---------------------------------------------------------------

class ApiError(RuntimeError):
    pass


_FETCH_JS = """async ([url, b64, settingId]) => {
  const m = document.cookie.match(/(?:^|;\\s*)sa-csrf-echo=([^;]+)/);
  const headers = {'content-type': 'application/grpc-web+proto', 'x-grpc-web': '1',
                   'x-user-agent': 'connect-es/2.1.1'};
  if (m) headers['x-sa-csrf'] = decodeURIComponent(m[1]);
  if (settingId) headers['x-sa-user-setting-id'] = settingId;
  const body = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
  const r = await fetch(url, {method: 'POST', headers, body});
  const buf = new Uint8Array(await r.arrayBuffer());
  let s = ''; for (const x of buf) s += String.fromCharCode(x);
  return [r.status, r.headers.get('grpc-status'), r.headers.get('grpc-message'), btoa(s)];
}"""


class Sa3Client:
    """Owns a Playwright browser context: logs in like a person, then makes
    API calls from inside the logged-in page (so cookies, origin and CSRF
    are exactly the site's own)."""

    def __init__(self, playwright, headless=True):
        self.browser = playwright.chromium.launch(headless=headless)
        self.context = self.browser.new_context()
        self.page = self.context.new_page()
        self.setting_id = None
        self.calls = 0

    def login(self, email, password):
        page = self.page
        page.on("request", self._sniff_setting_id)
        page.goto(LOGIN_URL)
        page.locator("#loginemail").fill(email)
        page.locator("#loginpass").fill(password)
        page.locator("#loginbutton, form button[type=submit]").first.click()
        # The SA3 home page; its left menu is the first stable landmark.
        page.get_by_text("Medlemsgrupper").first.wait_for(timeout=60000)
        page.wait_for_timeout(2000)
        # A plain GET (no script execution) of a /club document is what sets
        # the club app's sa-csrf-echo cookie.
        page.evaluate("async () => (await fetch('/club/attendance/callings?isoffice=1')).text()")
        if not self.setting_id:
            raise ApiError("could not learn x-sa-user-setting-id from the logged-in page")
        log.info("logged in (user setting %s)", self.setting_id)

    def get_text(self, path):
        """GET a same-site document or asset (e.g. a JS bundle) as text."""
        return self.page.evaluate(
            "async (u) => { const r = await fetch(u);"
            " if (!r.ok) throw new Error(u + ': HTTP ' + r.status); return await r.text(); }",
            path)

    def _sniff_setting_id(self, request):
        sid = request.headers.get("x-sa-user-setting-id")
        if sid and not self.setting_id:
            self.setting_id = sid

    def call(self, method, **request):
        if not method.startswith("Get"):
            raise ApiError(f"refusing non-read method {method!r}")
        service, req_name, resp_name = METHODS[method]
        payload = grpc_frame(encode(req_name, request))
        url = f"{BASE}/club/{service}/{method}"
        status, grpc_status, grpc_message, data = self.page.evaluate(
            _FETCH_JS, [url, base64.b64encode(payload).decode(), self.setting_id])
        self.calls += 1
        if status != 200 or (grpc_status not in (None, "0")):
            raise ApiError(f"{method}{request}: HTTP {status}, grpc-status "
                           f"{grpc_status} {grpc_message!r}")
        return decode(resp_name, grpc_unframe(base64.b64decode(data)))

    def close(self):
        self.context.close()
        self.browser.close()
