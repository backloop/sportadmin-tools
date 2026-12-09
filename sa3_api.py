#!/usr/bin/python3
"""Read-only client for the Sportadmin 3 ("SA3") web API.

Since December 2026 SportAdmin's member-group pages (Matcher, Kallelser,
Närvaro) are React pages that load everything through gRPC-Web calls to
office.sportadmin.se/club/<package>.<Service>/<Method>, framed protobuf
over HTTP POST. Calling those directly replaces the old DOM scraping of
the Blazor/classic-ASP pages, which no longer exist.

Two deliberate choices:

- **No protobuf dependency.** The site's .proto schemas are embedded in its
  JS bundle, but we only need a few dozen fields. MESSAGES below spells out
  exactly those (field number -> name/type), and the small codec in this
  file encodes requests and decodes responses with them. A field the site
  adds later is skipped automatically; a field it renumbers shows up as a
  missing value, not a crash. Field numbers were taken from the bundle's
  embedded FileDescriptorProtos (packages club.web and
  club.web.activityedit) on 2026-12-09.

- **Read-only by construction.** call() refuses any method whose name does
  not start with "Get", so no bug here can change data on the site. Login
  is the browser's job (Playwright, like before); after it, one plain GET
  of a /club document sets the CSRF cookie the API wants, without loading
  a member-group page (those record a "current group" preference on load).
"""

import base64
import logging
import struct
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)

LOCAL_TZ = ZoneInfo("Europe/Stockholm")
BASE = "https://office.sportadmin.se"
LOGIN_URL = "https://identity.sportadmin.se/identity/account/login"

CLUB = "club.web.GrpcClubWebService"
ACTIVITY_EDIT = "club.web.activityedit.GrpcClubWebActivityEditService"


# --- schema ---------------------------------------------------------------
# Each message: {field_number: (name, kind[, message_name])}. kind is one of
# int, bool, str, msg, rep_msg, rep_int, rep_str. Wrapper types
# (google.protobuf.Int32Value etc.) and Timestamp are ordinary messages here
# and get unwrapped by the helpers below.

MESSAGES = {
    "Timestamp": {1: ("seconds", "int"), 2: ("nanos", "int")},
    "IntValue": {1: ("value", "int")},
    "BoolValue": {1: ("value", "bool")},
    "StringValue": {1: ("value", "str")},

    # GrpcClubWebService/GetGroupGamesContext
    "GetGroupGamesPageContextRequest": {1: ("period_id", "msg", "IntValue")},
    "GetGroupGamesPageContextResponse": {
        1: ("groups", "rep_msg", "GroupGamesPageGroupOption"),
        2: ("periods", "rep_msg", "GroupGamesPagePeriodOption"),
        3: ("selected_period_id", "int"),
    },
    "GroupGamesPageGroupOption": {
        1: ("group_id", "int"), 2: ("name", "str"), 3: ("period_name", "str"),
        4: ("activity_count", "int"), 5: ("period_id", "int"),
    },
    "GroupGamesPagePeriodOption": {
        1: ("period_id", "int"), 2: ("name", "str"), 3: ("is_active", "bool"),
    },

    # GrpcClubWebService/GetGroupGamesPageData
    "GetGroupGamesPageDataRequest": {
        1: ("group_id", "int"), 3: ("skip", "int"), 4: ("take", "int"),
        5: ("sort_param", "str"), 6: ("sort_order", "str"),
    },
    "GetGroupGamesPageDataResponse": {
        1: ("total_count", "int"),
        2: ("rows", "rep_msg", "GroupGamePageRow"),
        3: ("collections", "rep_msg", "GroupGamePageCollection"),
    },
    "GroupGamePageRow": {
        1: ("activity_id", "int"), 2: ("group_id", "int"),
        3: ("collection_id", "int"),
        4: ("activity_from", "str"), 5: ("activity_to", "str"),
        6: ("location_name", "str"),
        7: ("home_team", "str"), 8: ("away_team", "str"),
        11: ("match_number", "msg", "StringValue"),
        12: ("external_match_id", "msg", "StringValue"),
        13: ("external_cup_id", "msg", "StringValue"),
        15: ("home_score", "msg", "IntValue"),
        16: ("away_score", "msg", "IntValue"),
        17: ("is_cancelled", "bool"),
        19: ("place_updated_at", "msg", "StringValue"),
        21: ("activity_type_name", "str"),
    },
    "GroupGamePageCollection": {
        1: ("collection_id", "int"), 2: ("name", "str"), 3: ("activity_count", "int"),
    },

    # GrpcClubWebService/GetGroupCallings
    "GetGroupCallingsRequest": {
        1: ("groupId", "int"), 2: ("activityType", "int"),
        3: ("onlyUpcoming", "bool"), 4: ("onlyWithCost", "bool"),
        5: ("page", "int"), 6: ("pageSize", "int"),
    },
    "GetGroupCallingsResponse": {
        1: ("rows", "rep_msg", "GroupCallingRow"), 2: ("totalCount", "int"),
    },
    "GroupCallingRow": {
        1: ("activityId", "int"), 2: ("legacyActivityId", "int"),
        3: ("from", "msg", "Timestamp"), 4: ("to", "msg", "Timestamp"),
        5: ("name", "str"), 6: ("place", "str"),
        7: ("activityTypeCategory", "int"),
        9: ("hasCalling", "bool"),
        10: ("attending", "int"), 12: ("notAttending", "int"),
        14: ("notResponded", "int"),
        25: ("isCancelled", "bool"),
    },

    # GrpcClubWebActivityEditService/GetCallingEditPage
    "CallingActivityRequest": {1: ("legacyActivityId", "int"), 2: ("activityId", "int")},
    "GetCallingEditPageResponse": {
        1: ("activityId", "int"), 2: ("legacyActivityId", "int"),
        3: ("groupId", "int"), 5: ("activityName", "str"),
        6: ("activityType", "int"),
        7: ("from", "msg", "Timestamp"), 8: ("to", "msg", "Timestamp"),
        9: ("place", "str"), 10: ("description", "str"),
        19: ("isHomeGame", "bool"), 20: ("localTeam", "str"),
        21: ("opponentTeam", "str"), 22: ("opponentOrganizationId", "int"),
        23: ("isGameCancelled", "bool"),
        24: ("homeScore", "msg", "IntValue"), 25: ("awayScore", "msg", "IntValue"),
        31: ("users", "rep_msg", "CallingEditUser"),
        44: ("preReportingEnabled", "bool"),
        45: ("attendanceConfirmed", "bool"),
    },
    "CallingEditUser": {
        1: ("userId", "int"), 2: ("firstName", "str"), 3: ("lastName", "str"),
        4: ("birthYear", "str"), 5: ("status", "int"), 6: ("comment", "str"),
        7: ("preReportComment", "str"),
        10: ("answeredAt", "msg", "Timestamp"),
        14: ("isTemporary", "bool"), 15: ("isLeader", "bool"),
        16: ("isBothLeaderAndMember", "bool"),
        17: ("hasPreReport", "msg", "BoolValue"),
        18: ("preReportAnswer", "msg", "BoolValue"),
        24: ("hasCalling", "bool"),
    },

    # GrpcClubWebService/GetAttendancePageData
    "GetAttendancePageDataRequest": {1: ("periodId", "int"), 2: ("groupId", "int")},
    "GetAttendancePageDataResponse": {
        1: ("activities", "rep_msg", "AttendanceActivity"),
        2: ("members", "rep_msg", "AttendanceMember"),
        3: ("temporaryMembers", "rep_msg", "AttendanceMember"),
        4: ("leaders", "rep_msg", "AttendanceMember"),
        5: ("temporaryLeaders", "rep_msg", "AttendanceMember"),
        7: ("marks", "rep_msg", "AttendanceMark"),
    },
    "AttendanceActivity": {
        1: ("legacyActivityId", "int"), 2: ("saActivityId", "int"),
        3: ("from", "msg", "Timestamp"), 4: ("to", "msg", "Timestamp"),
        5: ("name", "str"), 6: ("activityTypeLabel", "str"),
        7: ("category", "int"), 8: ("isConfirmed", "bool"),
        12: ("matchCancelled", "bool"),
    },
    "AttendanceMember": {
        1: ("userId", "int"), 2: ("firstName", "str"), 3: ("lastName", "str"),
        4: ("isLeader", "bool"), 5: ("isTemporary", "bool"), 6: ("hasQuit", "bool"),
        16: ("birthYear", "int"),
    },
    "AttendanceMark": {
        1: ("legacyActivityId", "int"), 2: ("userId", "int"),
        3: ("isAttending", "bool"), 4: ("isLeader", "bool"),
    },
}

# method -> (service, request message, response message)
METHODS = {
    "GetGroupGamesContext": (CLUB, "GetGroupGamesPageContextRequest",
                             "GetGroupGamesPageContextResponse"),
    "GetGroupGamesPageData": (CLUB, "GetGroupGamesPageDataRequest",
                              "GetGroupGamesPageDataResponse"),
    "GetGroupCallings": (CLUB, "GetGroupCallingsRequest", "GetGroupCallingsResponse"),
    "GetAttendancePageData": (CLUB, "GetAttendancePageDataRequest",
                              "GetAttendancePageDataResponse"),
    "GetCallingEditPage": (ACTIVITY_EDIT, "CallingActivityRequest",
                           "GetCallingEditPageResponse"),
}

# CallingEditUser.status, from the club bundle (const {NotInvited:0,
# Attending:1, NotAttending:2, NoResponse:10}), in the old UI's words.
CALLING_STATUS = {1: "Kommer", 2: "Kommer ej", 10: "Ej svarat", 0: "Ej kallad"}

# AttendanceActivity.category enum (AttendanceActivityCategory) and
# GroupCallingRow.activityTypeCategory - same numbering.
CATEGORY = {0: "unspecified", 1: "training", 2: "competition", 3: "other",
            4: "meeting", 5: "multiday"}


# --- codec ----------------------------------------------------------------

def _varint(n):
    if n < 0:
        n += 1 << 64  # int32/int64 negatives are 10-byte two's complement
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _read_varint(buf, i):
    shift = result = 0
    while True:
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        shift += 7
        if b < 0x80:
            return result, i


def encode(msg_name, values):
    schema = MESSAGES[msg_name]
    by_name = {spec[0]: (num, spec) for num, spec in schema.items()}
    out = bytearray()
    for key, value in values.items():
        num, spec = by_name[key]
        kind = spec[1]
        if value is None:
            continue
        if kind in ("int", "bool"):
            out += _varint(num << 3) + _varint(int(value))
        elif kind == "str":
            data = value.encode("utf-8")
            out += _varint(num << 3 | 2) + _varint(len(data)) + data
        elif kind == "msg":
            data = encode(spec[2], value)
            out += _varint(num << 3 | 2) + _varint(len(data)) + data
        else:
            raise ValueError(f"encoding {kind} not supported ({msg_name}.{key})")
    return bytes(out)


def _signed(n):
    return n - (1 << 64) if n >= 1 << 63 else n


def decode(msg_name, buf):
    """Decode buf as msg_name. Fields not in MESSAGES are skipped; repeated
    fields always come back as lists (empty if absent), others only when
    present (proto3: an absent scalar is its zero value - use .get())."""
    schema = MESSAGES[msg_name]
    out = {spec[0]: [] for spec in schema.values() if spec[1].startswith("rep_")}
    i = 0
    while i < len(buf):
        key, i = _read_varint(buf, i)
        num, wire = key >> 3, key & 7
        if wire == 0:
            raw, i = _read_varint(buf, i)
        elif wire == 2:
            n, i = _read_varint(buf, i)
            raw, i = buf[i:i + n], i + n
        elif wire == 1:
            raw, i = struct.unpack_from("<q", buf, i)[0], i + 8
        elif wire == 5:
            raw, i = struct.unpack_from("<i", buf, i)[0], i + 4
        else:
            raise ValueError(f"unsupported wire type {wire} in {msg_name}")
        spec = schema.get(num)
        if spec is None:
            continue
        name, kind = spec[0], spec[1]
        if kind == "int":
            out[name] = _signed(raw)
        elif kind == "bool":
            out[name] = bool(raw)
        elif kind == "str":
            out[name] = raw.decode("utf-8")
        elif kind == "msg":
            out[name] = decode(spec[2], raw)
        elif kind == "rep_msg":
            out[name].append(decode(spec[2], raw))
        elif kind == "rep_int":
            out[name].append(_signed(raw))
        elif kind == "rep_str":
            out[name].append(raw.decode("utf-8"))
    return out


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
