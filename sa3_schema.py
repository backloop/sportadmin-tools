#!/usr/bin/python3
"""Download, verify and archive Sportadmin 3's API schema.

The scraper runs this at the start of every scrape (check_and_archive), and
it can be run alone:

    pipenv run python3 sa3_schema.py              # log in, check, archive
    pipenv run python3 sa3_schema.py --js-dir D   # from saved *.js bundles

SportAdmin's club pages are built with connect-es / protobuf-es v2, whose
generated code embeds every .proto file as a base64 FileDescriptorProto
(`fileDesc("Cg…", [deps])`, under a minified name). This GETs the club
app's entry script and every chunk it references (plain asset fetches - no
page is rendered, nothing is written on the site), decodes those
descriptors, and then:

- **checks** the hand-written schema the scraper actually uses
  (sa3_handwritten.py) against them, field by field. A field the scraper
  reads that was renumbered, retyped or removed stops the scrape. If no
  descriptors can be found at all (SportAdmin changed how it builds its
  JS), the scrape goes ahead unverified with a warning - the hand-written
  codec doesn't need them.
- **archives** the full schema locally, never in git, under
  <archive>/<download time>_<hash>/ (sa3.binpb, readable proto/*.proto,
  SOURCE.txt), only when it differs from the previous download, and logs
  every download in <archive>/downloads.log. <archive>/latest points at the
  newest; `diff -r` two versions' proto/ to see what SportAdmin changed.

protobuf-es strips each embedded file's `dependency` list (the imports are
passed as JS variables instead) and its default json_names, so the imports
are rebuilt here from the types each file references. Well-known types the
bundle doesn't carry come from the protobuf package's own copies.
"""

import argparse
import base64
import glob
import hashlib
import logging
import os
import re
import sys
from datetime import datetime

from google.protobuf import descriptor_pb2, descriptor_pool, message_factory, text_format
# Imported for their side effect: they put the well-known types in the
# default pool, the fallback for any google/protobuf file the bundle lacks.
from google.protobuf import (any_pb2, api_pb2, duration_pb2, empty_pb2,  # noqa: F401
                             field_mask_pb2, source_context_pb2, struct_pb2,
                             timestamp_pb2, type_pb2, wrappers_pb2)

import sa3_handwritten

log = logging.getLogger(__name__)

# The club app's HTML shell; its <script src> is the entry bundle. The same
# document sa3_api.Sa3Client.login GETs for the CSRF cookie.
CLUB_DOC = "/club/attendance/callings?isoffice=1"
ASSETS = "/club/assets/"
ENTRY_RE = re.compile(r'src="(/club/assets/[\w.\-]+\.js)"')
# Vite chunk references: import("./x-hash.js") and __vite__mapDeps lists of
# "assets/x-hash.js".
CHUNK_RE = re.compile(r'["\'`](?:\./|/club/assets/|assets/)([\w.\-]+\.js)["\'`]')
# A protobuf-es embedded file: `X=fileDesc("Cg…",[deps])` with minified
# names. The base64 starts with field 1 (name) of FileDescriptorProto - tag
# 0x0a encodes as "C". [deps] are the variables holding the imported files.
DESC_RE = re.compile(r'(?:([\w$]+)=[\w$]+\()?"(C[A-Za-z0-9+/]{30,}={0,2})"(?:,\[([\w$,]*)\])?')


class SchemaMismatch(RuntimeError):
    """The site's schema contradicts a field the scraper reads."""


# --- fetching -------------------------------------------------------------

def fetch_bundles(client):
    """{url: text} of the club app's entry script and every chunk it
    references, fetched through a logged-in sa3_api.Sa3Client."""
    html = client.get_text(CLUB_DOC)
    queue = ENTRY_RE.findall(html)
    if not queue:
        raise RuntimeError(f"no entry script in {CLUB_DOC}")
    texts = {}
    while queue:
        url = queue.pop()
        if url in texts:
            continue
        texts[url] = client.get_text(url)
        queue += [ASSETS + name for name in CHUNK_RE.findall(texts[url])]
    log.info("fetched %d scripts, %d kB", len(texts), sum(map(len, texts.values())) // 1000)
    return texts


def read_bundles(js_dir):
    return {path: open(path, encoding="utf-8", errors="replace").read()
            for path in sorted(glob.glob(os.path.join(js_dir, "*.js")))}


def save_bundles(texts, js_dir):
    os.makedirs(js_dir, exist_ok=True)
    for url, text in texts.items():
        with open(os.path.join(js_dir, os.path.basename(url)), "w", encoding="utf-8") as f:
            f.write(text)


# --- decoding -------------------------------------------------------------

def find_descriptors(texts):
    """{file name: FileDescriptorProto} for every embedded descriptor.

    A bundle can carry two different copies of one file (two versions of a
    library, e.g. protovalidate's validate.proto); the copy kept is the one
    the other descriptors import, by its JS variable."""
    copies = {}        # name -> {bytes: (fd, {(url, var)})}
    imported = set()   # (url, var) named in some descriptor's deps array
    for url, text in texts.items():
        for m in DESC_RE.finditer(text):
            var, b64, deps = m.groups()
            try:
                data = base64.b64decode(b64 + "=" * (-len(b64) % 4))  # protobuf-es drops padding
                fd = descriptor_pb2.FileDescriptorProto.FromString(data)
            except Exception:
                continue
            if not fd.name.endswith(".proto") or not (fd.message_type or fd.enum_type
                                                       or fd.service or fd.extension):
                continue
            copies.setdefault(fd.name, {}).setdefault(data, (fd, set()))[1].add((url, var))
            imported.update((url, d) for d in (deps or "").split(",") if d)
    found = {}
    for name, versions in copies.items():
        if len(versions) > 1:
            used = [fd for fd, where in versions.values() if where & imported]
            if len(used) != 1:
                raise RuntimeError(f"{name}: {len(versions)} different copies in the bundle "
                                   f"and {len(used)} of them imported - can't tell which is meant")
            log.debug("%s: %d different copies in the bundle; keeping the imported one",
                     name, len(versions))
            found[name] = used[0]
        else:
            found[name] = next(iter(versions.values()))[0]
    return found


def _defined(fd):
    """Fully qualified (leading-dot) names of every type and extension fd defines."""
    out = set()
    prefix = "." + fd.package if fd.package else ""

    def walk(scope, messages, enums, extensions):
        out.update(f"{scope}.{e.name}" for e in enums)
        out.update(f"{scope}.{x.name}" for x in extensions)
        for m in messages:
            out.add(f"{scope}.{m.name}")
            walk(f"{scope}.{m.name}", m.nested_type, m.enum_type, m.extension)

    walk(prefix, fd.message_type, fd.enum_type, fd.extension)
    return out


def _all_options(fd):
    """(options message full name, options) for every options message in fd."""
    yield "google.protobuf.FileOptions", fd.options

    def message(m):
        yield "google.protobuf.MessageOptions", m.options
        for f in list(m.field) + list(m.extension):
            yield "google.protobuf.FieldOptions", f.options
        for o in m.oneof_decl:
            yield "google.protobuf.OneofOptions", o.options
        for e in m.enum_type:
            yield from enum(e)
        for n in m.nested_type:
            yield from message(n)

    def enum(e):
        yield "google.protobuf.EnumOptions", e.options
        for v in e.value:
            yield "google.protobuf.EnumValueOptions", v.options

    for m in fd.message_type:
        yield from message(m)
    for e in fd.enum_type:
        yield from enum(e)
    for f in fd.extension:
        yield "google.protobuf.FieldOptions", f.options
    for s in fd.service:
        yield "google.protobuf.ServiceOptions", s.options
        for meth in s.method:
            yield "google.protobuf.MethodOptions", meth.options


def _field_numbers(data):
    """Top-level field numbers present in a serialized message."""
    nums, i = set(), 0
    while i < len(data):
        key, i = _varint(data, i)
        num, wire = key >> 3, key & 7
        nums.add(num)
        if wire == 0:
            _, i = _varint(data, i)
        elif wire == 1:
            i += 8
        elif wire == 2:
            n, i = _varint(data, i)
            i += n
        elif wire == 5:
            i += 4
        else:
            break
    return nums


def _varint(buf, i):
    shift = result = 0
    while True:
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        shift += 7
        if b < 0x80:
            return result, i


def _references(fd):
    """Fully qualified type names fd uses: field types, extendees, RPC types."""
    refs = set()

    def message(m):
        for f in list(m.field) + list(m.extension):
            refs.update(x for x in (f.type_name, f.extendee) if x)
        for n in m.nested_type:
            message(n)

    for m in fd.message_type:
        message(m)
    for f in fd.extension:
        refs.update(x for x in (f.type_name, f.extendee) if x)
    for s in fd.service:
        for meth in s.method:
            refs.update((meth.input_type, meth.output_type))
    return refs


def resolve(files):
    """Add missing well-known-type files, rebuild every file's imports, and
    return the files in dependency order. Raises on unresolvable types."""
    files = dict(files)
    while True:
        owner = {name: fname for fname, fd in files.items() for name in _defined(fd)}
        missing = {r for fd in files.values() for r in _references(fd) if r not in owner}
        wkt = sorted(r for r in missing if r.startswith(".google.protobuf."))
        if not wkt:
            break
        for name in wkt:
            src = descriptor_pool.Default().FindMessageTypeByName(name[1:]).file \
                if _is_message(name) else descriptor_pool.Default().FindEnumTypeByName(name[1:]).file
            if src.name in files:
                continue
            fd = descriptor_pb2.FileDescriptorProto()
            src.CopyToProto(fd)
            log.debug("%s not in the bundle - using the protobuf package's copy", fd.name)
            files[fd.name] = fd
    unresolved = sorted({r for fd in files.values() for r in _references(fd) if r not in owner})
    if unresolved:
        raise RuntimeError("types referenced but not defined anywhere in the bundle: "
                           + ", ".join(unresolved))

    # Custom options (e.g. buf.validate rules) are extensions: an options
    # message carrying field N needs the file that defines extension N.
    extensions = {}
    for fname, fd in files.items():
        for x in _extensions(fd):
            extensions[(x.extendee.lstrip("."), x.number)] = fname

    for fname, fd in files.items():
        deps = {owner[r] for r in _references(fd) if r in owner}
        for kind, opts in _all_options(fd):
            for num in _field_numbers(opts.SerializeToString()):
                if (kind, num) in extensions:
                    deps.add(extensions[(kind, num)])
        deps.discard(fname)
        del fd.dependency[:]
        fd.dependency.extend(sorted(deps))

    ordered, done = [], set()

    def visit(fname, path=()):
        if fname in done:
            return
        if fname in path:
            raise RuntimeError("import cycle: " + " -> ".join(path + (fname,)))
        for dep in files[fname].dependency:
            visit(dep, path + (fname,))
        done.add(fname)
        ordered.append(files[fname])

    for fname in sorted(files):
        visit(fname)
    return ordered


def _is_message(name):
    try:
        descriptor_pool.Default().FindMessageTypeByName(name[1:])
        return True
    except KeyError:
        return False


def _extensions(fd):
    out = list(fd.extension)

    def walk(messages):
        for m in messages:
            out.extend(m.extension)
            walk(m.nested_type)

    walk(fd.message_type)
    return out


def build_pool(ordered):
    pool = descriptor_pool.DescriptorPool()
    for fd in ordered:
        pool.Add(fd)
    return pool


# --- .proto text ----------------------------------------------------------

FDP = descriptor_pb2.FieldDescriptorProto


class ProtoPrinter:
    """Render FileDescriptorProtos as .proto source. Good enough to read and
    diff; the runtime uses sa3.binpb, never these files."""

    def __init__(self, pool):
        self.pool = pool
        self._options_cls = {}

    def options(self, kind, opts):
        """Options as ["name = value", ...], custom extensions included."""
        data = opts.SerializeToString()
        if not data:
            return []
        cls = self._options_cls.get(kind)
        if cls is None:
            try:  # the pool's own copy knows its custom-option extensions
                cls = message_factory.GetMessageClass(self.pool.FindMessageTypeByName(kind))
            except KeyError:  # no file uses custom options: standard ones only
                cls = getattr(descriptor_pb2, kind.rsplit(".", 1)[1])
            self._options_cls[kind] = cls
        msg = cls.FromString(data)
        out = []
        for field, value in msg.ListFields():
            if field.name == "map_entry":
                continue
            name = f"({field.full_name})" if field.is_extension else field.name
            if field.is_repeated:
                out += [f"{name} = {self.value(field, v)}" for v in value]
            else:
                out.append(f"{name} = {self.value(field, value)}")
        return out

    @staticmethod
    def value(field, v):
        if field.message_type is not None:
            return "{ " + text_format.MessageToString(v, as_one_line=True,
                                                      descriptor_pool=None) + " }"
        if field.enum_type is not None:
            ev = field.enum_type.values_by_number.get(v)
            return ev.name if ev else str(v)
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, str):
            return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
        return str(v)

    def file(self, fd):
        lines = [f"// {fd.name}",
                 "// Reconstructed by sa3_schema.py from the descriptor embedded",
                 "// in SportAdmin's club web bundle, for reading and diffing. The",
                 "// sa3.binpb next to proto/ holds the same schema.",
                 ""]
        if fd.syntax == "editions":
            lines.append(f'edition = "{descriptor_pb2.Edition.Name(fd.edition)[8:]}";')
        else:
            lines.append(f'syntax = "{fd.syntax or "proto2"}";')
        self.syntax = fd.syntax or "proto2"
        if fd.package:
            lines += ["", f"package {fd.package};"]
        if fd.dependency:
            lines.append("")
            lines += [f'import "{d}";' for d in fd.dependency]
        opts = self.options("google.protobuf.FileOptions", fd.options)
        if opts:
            lines.append("")
            lines += [f"option {o};" for o in opts]
        self.package = fd.package
        body = []
        for e in fd.enum_type:
            body.append(self.enum(e, 0))
        for m in fd.message_type:
            body.append(self.message(m, 0))
        body += self.extends(fd.extension, 0)
        for s in fd.service:
            body.append(self.service(s))
        for block in body:
            lines += ["", block]
        return "\n".join(lines) + "\n"

    def type_name(self, name):
        name = name.lstrip(".")
        if self.package and name.startswith(self.package + "."):
            return name[len(self.package) + 1:]
        return name

    def field(self, f, ind, message=None):
        pad = "  " * ind
        if f.type in (FDP.TYPE_MESSAGE, FDP.TYPE_ENUM, FDP.TYPE_GROUP):
            ftype = self.type_name(f.type_name)
        else:
            ftype = FDP.Type.Name(f.type)[5:].lower()
        label = ""
        entry = self.map_entry(f, message)
        if entry is not None:
            k, v = entry.field[0], entry.field[1]
            ftype = f"map<{FDP.Type.Name(k.type)[5:].lower()}, " + (
                self.type_name(v.type_name) if v.type_name else FDP.Type.Name(v.type)[5:].lower()) + ">"
        elif f.label == FDP.LABEL_REPEATED:
            label = "repeated "
        elif self.syntax == "proto2":
            label = "required " if f.label == FDP.LABEL_REQUIRED else "optional "
        elif f.proto3_optional:
            label = "optional "
        opts = self.options("google.protobuf.FieldOptions", f.options)
        if f.HasField("default_value"):
            opts.insert(0, f"default = {f.default_value!r}" if f.type == FDP.TYPE_STRING
                        else f"default = {f.default_value}")
        if f.HasField("json_name"):
            opts.insert(0, f'json_name = "{f.json_name}"')
        tail = f" [{', '.join(opts)}]" if opts else ""
        return f"{pad}{label}{ftype} {f.name} = {f.number}{tail};"

    @staticmethod
    def map_entry(f, message):
        if message is None or f.label != FDP.LABEL_REPEATED or not f.type_name:
            return None
        short = f.type_name.rsplit(".", 1)[-1]
        for n in message.nested_type:
            if n.name == short and n.options.map_entry:
                return n
        return None

    def message(self, m, ind):
        pad = "  " * ind
        lines = [f"{pad}message {m.name} {{"]
        lines += [f"{pad}  option {o};" for o in self.options("google.protobuf.MessageOptions",
                                                               m.options)]
        real_oneofs = {f.oneof_index for f in m.field
                       if f.HasField("oneof_index") and not f.proto3_optional}
        printed_oneofs = set()
        for f in m.field:
            if f.HasField("oneof_index") and f.oneof_index in real_oneofs:
                if f.oneof_index in printed_oneofs:
                    continue
                printed_oneofs.add(f.oneof_index)
                o = m.oneof_decl[f.oneof_index]
                lines.append(f"{pad}  oneof {o.name} {{")
                lines += [f"{pad}    option {x};" for x in
                          self.options("google.protobuf.OneofOptions", o.options)]
                lines += [self.field(g, ind + 2, m) for g in m.field
                          if g.HasField("oneof_index") and g.oneof_index == f.oneof_index]
                lines.append(f"{pad}  }}")
            else:
                lines.append(self.field(f, ind + 1, m))
        lines += self.reserved(m.reserved_range, m.reserved_name, ind + 1, exclusive_end=True)
        for e in m.enum_type:
            lines.append(self.enum(e, ind + 1))
        for n in m.nested_type:
            if not n.options.map_entry:
                lines.append(self.message(n, ind + 1))
        lines += self.extends(m.extension, ind + 1)
        lines.append(f"{pad}}}")
        return "\n".join(lines)

    @staticmethod
    def reserved(ranges, names, ind, exclusive_end):
        pad = "  " * ind
        out = []
        parts = []
        for r in ranges:
            end = r.end - 1 if exclusive_end else r.end
            parts.append(str(r.start) if end == r.start else
                         f"{r.start} to {'max' if end >= 536870911 else end}")
        if parts:
            out.append(f"{pad}reserved {', '.join(parts)};")
        if names:
            out.append(f"{pad}reserved {', '.join(repr(n).replace(chr(39), chr(34)) for n in names)};")
        return out

    def enum(self, e, ind):
        pad = "  " * ind
        lines = [f"{pad}enum {e.name} {{"]
        lines += [f"{pad}  option {o};" for o in self.options("google.protobuf.EnumOptions",
                                                               e.options)]
        for v in e.value:
            opts = self.options("google.protobuf.EnumValueOptions", v.options)
            tail = f" [{', '.join(opts)}]" if opts else ""
            lines.append(f"{pad}  {v.name} = {v.number}{tail};")
        lines += self.reserved(e.reserved_range, e.reserved_name, ind + 1, exclusive_end=False)
        lines.append(f"{pad}}}")
        return "\n".join(lines)

    def extends(self, extensions, ind):
        pad = "  " * ind
        by_extendee = {}
        for x in extensions:
            by_extendee.setdefault(x.extendee, []).append(x)
        return [f"{pad}extend {self.type_name(extendee)} {{\n"
                + "\n".join(self.field(x, ind + 1) for x in xs) + f"\n{pad}}}"
                for extendee, xs in by_extendee.items()]

    def service(self, s):
        lines = [f"service {s.name} {{"]
        lines += [f"  option {o};" for o in self.options("google.protobuf.ServiceOptions",
                                                          s.options)]
        for m in s.method:
            rpc = (f"  rpc {m.name}({'stream ' if m.client_streaming else ''}"
                   f"{self.type_name(m.input_type)}) returns "
                   f"({'stream ' if m.server_streaming else ''}{self.type_name(m.output_type)})")
            opts = self.options("google.protobuf.MethodOptions", m.options)
            if opts:
                lines.append(rpc + " {")
                lines += [f"    option {o};" for o in opts]
                lines.append("  }")
            else:
                lines.append(rpc + ";")
        lines.append("}")
        return "\n".join(lines)


# --- archive --------------------------------------------------------------

def serialize(ordered):
    return descriptor_pb2.FileDescriptorSet(file=ordered).SerializeToString(deterministic=True)


def write_schema(ordered, pool, out_dir):
    """out_dir/sa3.binpb and out_dir/proto/<file>.proto (out_dir must be new)."""
    os.makedirs(out_dir)
    with open(os.path.join(out_dir, "sa3.binpb"), "wb") as f:
        f.write(serialize(ordered))
    printer = ProtoPrinter(pool)
    for fd in ordered:
        path = os.path.join(out_dir, "proto", fd.name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(printer.file(fd))


def load_files(binpb):
    with open(binpb, "rb") as f:
        return list(descriptor_pb2.FileDescriptorSet.FromString(f.read()).file)


def _inventory(files):
    """(methods, {(message, number): field signature}, {(enum, number): name})."""
    methods, fields, values = set(), {}, {}

    def enum(scope, e):
        for v in e.value:
            values[(f"{scope}.{e.name}", v.number)] = v.name

    def message(scope, m):
        name = f"{scope}.{m.name}"
        for f in m.field:
            fields[(name, f.number)] = (f.name, f.type, f.type_name, f.label)
        for e in m.enum_type:
            enum(name, e)
        for n in m.nested_type:
            message(name, n)

    for fd in files:
        for s in fd.service:
            methods.update(f"{fd.package}.{s.name}/{m.name}" for m in s.method)
        for m in fd.message_type:
            message(fd.package, m)
        for e in fd.enum_type:
            enum(fd.package, e)
    return methods, fields, values


def summarize_changes(old, new):
    """Lines describing how schema `new` differs from `old` (file lists)."""
    (om, of, ov), (nm, nf, nv) = _inventory(old), _inventory(new)
    out = []
    for sign, names in (("+", sorted(nm - om)), ("-", sorted(om - nm))):
        if names:
            shown = ", ".join(n.rsplit("/", 1)[1] for n in names[:5])
            out.append(f"{sign}{len(names)} method(s): {shown}"
                       + (f" (+{len(names) - 5} more)" if len(names) > 5 else ""))
    for what, o, n in (("fields", of, nf), ("enum values", ov, nv)):
        added = len(n.keys() - o.keys())
        removed = len(o.keys() - n.keys())
        changed = sum(1 for k in n.keys() & o.keys() if n[k] != o[k])
        if added or removed or changed:
            out.append(f"{what}: +{added} added, -{removed} removed, {changed} changed")
    return out or ["no differences in methods, fields or enum values"]


def archive(ordered, pool, urls, archive_dir, now):
    """Log this download and store the schema if it differs from the latest
    stored one. Returns (status, version dir, previous version dir), status
    one of "first", "unchanged", "changed"."""
    data = serialize(ordered)
    digest = hashlib.sha256(data).hexdigest()[:12]
    os.makedirs(archive_dir, exist_ok=True)
    stamp = now.strftime("%Y-%m-%dT%H-%M-%S")
    with open(os.path.join(archive_dir, "downloads.log"), "a", encoding="utf-8") as f:
        f.write(f"{now.isoformat(timespec='seconds')} {digest} {' '.join(sorted(urls))}\n")
    latest = os.path.join(archive_dir, "latest")
    previous = os.path.realpath(latest) if os.path.exists(latest) else None
    if previous and previous.endswith("_" + digest):
        return "unchanged", previous, previous
    path = os.path.join(archive_dir, f"{stamp}_{digest}")
    write_schema(ordered, pool, path)
    with open(os.path.join(path, "SOURCE.txt"), "w", encoding="utf-8") as f:
        f.write(f"downloaded: {now.isoformat(timespec='seconds')}\n"
                f"sha256 of sa3.binpb: {hashlib.sha256(data).hexdigest()}\n"
                "bundles:\n" + "".join(f"  {u}\n" for u in sorted(urls)))
    tmp = latest + ".tmp"
    if os.path.lexists(tmp):
        os.remove(tmp)
    os.symlink(os.path.basename(path), tmp)
    os.replace(tmp, latest)
    return ("changed" if previous else "first"), path, previous


# --- check ----------------------------------------------------------------

def check_and_archive(texts, archive_dir, now=None):
    """Extract the schema from bundle texts, archive it, and verify the
    hand-written schema against it. Raises SchemaMismatch if a field the
    scraper reads disagrees; returns False (after a warning) if the bundle
    carried no usable schema, True if verified."""
    now = now or datetime.now().astimezone()
    try:
        files = find_descriptors(texts)
        if not files:
            raise RuntimeError("no embedded descriptors in the bundle")
        ordered = resolve(files)
        pool = build_pool(ordered)
    except Exception as e:
        log.warning("could not read the API schema from the site (%s) - SportAdmin may "
                    "have changed how it builds its JS. Going ahead unverified with the "
                    "hand-written schema.", e)
        return False
    methods = sum(len(s.method) for fd in ordered for s in fd.service)
    status, path, previous = archive(ordered, pool, texts.keys(), archive_dir, now)
    if status == "first":
        log.info("API schema: %d files, %d methods, archived in %s", len(ordered), methods, path)
    elif status == "unchanged":
        log.info("API schema unchanged (%d methods; %s)", methods, os.path.basename(path))
    else:
        log.info("API schema changed since %s - archived %s:", os.path.basename(previous),
                 os.path.basename(path))
        for line in summarize_changes(load_files(os.path.join(previous, "sa3.binpb")), ordered):
            log.info("  %s", line)
    problems = sa3_handwritten.check_against(pool)
    if problems:
        raise SchemaMismatch("the site's API schema no longer matches the fields the scraper "
                             "reads (sa3_handwritten.py):\n  " + "\n  ".join(problems))
    log.info("hand-written schema verified: every field the scraper reads matches")
    return True


def verify(client, archive_dir):
    """The scraper's pre-flight: fetch the bundle through the logged-in
    client, archive and check (see check_and_archive). Only SchemaMismatch
    is raised; failing to fetch the bundle is a warning."""
    try:
        texts = fetch_bundles(client)
    except Exception as e:
        log.warning("could not fetch the club app's JS to check the API schema (%s) - "
                    "going ahead unverified with the hand-written schema.", e)
        return False
    return check_and_archive(texts, archive_dir)


# --- main -----------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--credentials", default=None)
    ap.add_argument("--archive", default=None,
                    help="archive directory (default: sa3_schema/ next to the database)")
    ap.add_argument("--js-dir", help="read saved *.js bundles from here instead of logging in")
    ap.add_argument("--save-js", metavar="DIR", help="also save the fetched bundles here")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s",
                        stream=sys.stderr)
    archive_dir = args.archive or default_archive()

    if args.js_dir:
        texts = read_bundles(args.js_dir)
    else:
        from playwright.sync_api import sync_playwright
        from credentials import load_credentials
        import sa3_api
        email, password = load_credentials(args.credentials)
        with sync_playwright() as pw:
            client = sa3_api.Sa3Client(pw)
            try:
                client.login(email, password)
                texts = fetch_bundles(client)
            finally:
                client.close()
        if args.save_js:
            save_bundles(texts, args.save_js)
    try:
        verified = check_and_archive(texts, archive_dir)
    except SchemaMismatch as e:
        sys.exit(str(e))
    sys.exit(0 if verified else 2)


def default_archive():
    """sa3_schema/ next to the scraper's database (git-ignored output_scraper/)."""
    from settings import load_settings
    db = load_settings().get("SCRAPER_DB", "").strip() or os.path.join("output_scraper",
                                                                        "sportadmin.db")
    return os.path.join(os.path.dirname(db) or ".", "sa3_schema")


if __name__ == "__main__":
    main()
