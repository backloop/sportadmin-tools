"""The hand-written Sportadmin 3 schema and wire codec the scraper uses.

MESSAGES spells out only the fields the scraper reads, as
{field_number: (name, kind[, message_name])}, with kind one of int, bool,
str, msg, rep_msg, rep_int, rep_str. Wrapper types (google.protobuf.Int32Value
etc.) and Timestamp are ordinary messages here; sa3_api's helpers unwrap
them. METHODS maps each method the scraper calls to its service and
request/response messages. Field numbers were first taken from the site's
embedded FileDescriptorProtos on 2026-12-09.

This is deliberately all of the API the public repo carries. The site's
full schema is downloaded at the start of every scrape and check_against()
compares every entry here with it (sa3_schema.py); a field the site adds
is skipped by decode(), and one it renumbers, retypes or removes stops the
scrape there.
"""

import struct

CLUB = "club.web.GrpcClubWebService"
ACTIVITY_EDIT = "club.web.activityedit.GrpcClubWebActivityEditService"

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



# --- cross-check ----------------------------------------------------------

# Descriptor field types this codec decodes correctly as "int": plain
# varints. sint* (zigzag) and fixed*/float/double would need other handling.
_VARINT_TYPES = {"TYPE_INT32", "TYPE_INT64", "TYPE_UINT32", "TYPE_UINT64", "TYPE_ENUM"}


def _kind(field):
    """The MESSAGES kind a descriptor field would need, or None if this codec
    has no kind for it."""
    from google.protobuf import descriptor_pb2
    t = descriptor_pb2.FieldDescriptorProto.Type.Name(field.type)
    base = ("int" if t in _VARINT_TYPES else "bool" if t == "TYPE_BOOL"
            else "str" if t == "TYPE_STRING" else "msg" if t == "TYPE_MESSAGE" else None)
    if base is None:
        return None
    if field.is_repeated:
        return "rep_" + base
    return base


def check_against(pool):
    """Compare MESSAGES and METHODS with a descriptor pool (the site's schema,
    in sa3_schema/). Returns a list of human-readable problems; empty means
    every field this codec reads has the same number, name and wire type in
    the pool."""
    problems = []
    seen = set()

    def walk(hand_name, desc):
        if (hand_name, desc.full_name) in seen:
            return
        seen.add((hand_name, desc.full_name))
        for num, spec in MESSAGES[hand_name].items():
            name, kind = spec[0], spec[1]
            where = f"{hand_name}.{name} (#{num}, {desc.full_name})"
            field = desc.fields_by_number.get(num)
            if field is None:
                problems.append(f"{where}: no field #{num} in the schema")
                continue
            if field.name != name:
                problems.append(f"{where}: the schema calls #{num} {field.name!r}")
            if _kind(field) != kind:
                problems.append(f"{where}: kind {kind!r} but the schema has "
                                f"{_kind(field) or field.type!r}")
            if kind in ("msg", "rep_msg") and field.message_type is not None:
                walk(spec[2], field.message_type)

    for method, (service, req, resp) in METHODS.items():
        try:
            m = pool.FindServiceByName(service).methods_by_name[method]
        except KeyError:
            problems.append(f"{service}/{method}: not in the schema")
            continue
        walk(req, m.input_type)
        walk(resp, m.output_type)
    return problems

