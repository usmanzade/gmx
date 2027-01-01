import argparse
import json
import os
import re
import struct
import sys
import tempfile
import zipfile
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGETS_JSON = os.path.join(ROOT, "targets.json")
JAVA_OUT = os.path.join(ROOT, "app/src/main/java/com/usmanzade/gmx/Targets.java")
SUPPORTED_MD = os.path.join(ROOT, "SUPPORTED.md")
PROPS = os.path.join(ROOT, "gradle.properties")

ACC_STATIC, ACC_NATIVE, ACC_ABSTRACT = 0x8, 0x100, 0x400
PRIM = {"void": "V", "boolean": "Z", "int": "I", "long": "J", "byte": "B",
        "short": "S", "char": "C", "float": "F", "double": "D"}
PROBLEMS = {"SUSPECT", "AMBIGUOUS", "MISSING"}
DEX_NAME = re.compile(r"classes\d*\.dex")
BASE_APKS = ("base.apk", "splits/base-master.apk", "base-master.apk")
SAFE_NAME = re.compile(r"[A-Za-z0-9_.$]+")
SAFE_VERSION = re.compile(r"[A-Za-z0-9._-]{1,40}")

def to_desc(java_type):
    dims = 0
    while java_type.endswith("[]"):
        dims += 1
        java_type = java_type[:-2]
    base = PRIM.get(java_type) or "L" + java_type.replace(".", "/") + ";"
    return "[" * dims + base

def param_desc(params):
    return "(" + "".join(to_desc(p) for p in params) + ")"

def java_name(class_desc):
    return class_desc[1:-1].replace("/", ".")

def quiet_androguard():
    from loguru import logger
    logger.remove()

class Method:
    __slots__ = ("name", "desc", "flags", "ins")

    def __init__(self, name, desc, flags, ins):
        self.name, self.desc, self.flags, self.ins = name, desc, flags, ins

class Klass:
    __slots__ = ("name", "fields", "methods")

    def __init__(self, name, fields, methods):
        self.name, self.fields, self.methods = name, fields, methods

def dex_table(dex, header_offset, row):
    size, offset = struct.unpack_from("<II", dex, header_offset)
    return struct.iter_unpack(row, dex[offset:offset + size * struct.calcsize(row)])

def read_descriptor(dex, offset):
    while dex[offset] & 0x80:
        offset += 1
    return dex[offset + 1:dex.index(0, offset + 1)].decode("utf-8", "replace")

def dex_is_relevant(dex, class_descs, field_descs):
    strings = [offset for offset, in dex_table(dex, 0x38, "<I")]
    types = [read_descriptor(dex, strings[index]) for index, in dex_table(dex, 0x40, "<I")]
    defined = {index for index, in dex_table(dex, 0x60, "<I28x")}
    if any(types[index] in class_descs for index in defined):
        return True
    return any(types[type_index] in field_descs and owner in defined
               for owner, type_index in dex_table(dex, 0x50, "<HH4x"))

def read_method(method):
    def instructions():
        if method.get_code():
            for ins in method.get_instructions():
                yield ins.get_name(), ins.get_output()
    return Method(method.get_name(), method.get_descriptor().replace(" ", ""), method.get_access_flags(), instructions)

def read_dex(dex, class_descs, field_descs):
    quiet_androguard()
    from androguard.core.dex import DEX

    for c in DEX(dex).get_classes():
        fields = [(f.get_name(), f.get_descriptor()) for f in c.get_fields()]
        if c.get_name() in class_descs or any(desc in field_descs for _, desc in fields):
            yield Klass(java_name(c.get_name()), fields, [read_method(m) for m in c.get_methods()])

def load_index(apk_path, class_descs, field_descs):
    index = {}
    with zipfile.ZipFile(apk_path) as z:
        names = sorted(n for n in z.namelist() if DEX_NAME.fullmatch(n))
        if not names:
            raise SystemExit("no classes*.dex in " + apk_path)
        for name in names:
            dex = z.read(name)
            if dex_is_relevant(dex, class_descs, field_descs):
                index.update((klass.name, klass) for klass in read_dex(dex, class_descs, field_descs))
                print("scanned", name, file=sys.stderr, flush=True)
    return index

def wanted_from(data):
    classes, fields = set(), set()
    for t in data["targets"]:
        classes.update(to_desc(v["class"]) for v in t["variants"])
        if t.get("fingerprint"):
            fields.add(to_desc(t["fingerprint"]["owner_field"]))
    return classes, fields

def variant_matches(index, target, variant):
    klass = index.get(variant["class"])
    if klass is None:
        return False
    prefix = param_desc(target["params"])
    ret = None if target.get("returns") is None else to_desc(target["returns"])
    for m in klass.methods:
        if m.name != variant["method"] or not m.desc.startswith(prefix):
            continue
        if ret is not None and m.desc[len(prefix):] != ret:
            continue
        if target.get("native") and not m.flags & ACC_NATIVE:
            continue
        marker = target.get("marker")
        if marker and not any(d == to_desc(marker) for _, d in klass.fields):
            continue
        return True
    return False

def fingerprint_candidates(index, target):
    fp = target["fingerprint"]
    owner = to_desc(fp["owner_field"])
    needle = "%s->%s " % (to_desc(fp["reads_field"][0]), fp["reads_field"][1])
    want = param_desc(target["params"]) + to_desc(target["returns"])
    found = []
    for klass in index.values():
        if not any(d == owner for _, d in klass.fields):
            continue
        for m in klass.methods:
            if m.desc != want or m.flags & (ACC_STATIC | ACC_NATIVE | ACC_ABSTRACT):
                continue
            if any(op.startswith("iget") and needle in out for op, out in m.ins()):
                found.append((klass.name, m.name))
    return sorted(found)

def vkey(version):
    return [(0, int(x), "") if x.isdigit() else (1, 0, x) for x in re.split(r"[.\-]", version)]

def add_version(variant, version):
    if version not in variant["versions"]:
        variant["versions"] = sorted(variant["versions"] + [version], key=vkey)

def fmt(cands):
    return ", ".join("%s#%s" % c for c in cands) or "none"

def check_known(target, variant, cands, version):
    known = (variant["class"], variant["method"])
    name = fmt([known])
    fp = target.get("fingerprint")
    notes = []
    if fp and known not in cands:
        if fp.get("trusted_on"):
            return "SUSPECT", name + " matches by signature, but the fingerprint finds: " + fmt(cands), notes
        notes.append("fingerprint does not describe the known target (finds: %s); relocation stays disabled" % fmt(cands))
    elif len(cands) > 1:
        notes.append("fingerprint found %d candidates (%s); not enough to trust it" % (len(cands), fmt(cands)))
    elif fp and not fp.get("trusted_on"):
        fp["trusted_on"] = version
        notes.append("fingerprint confirmed the known target on %s: relocation enabled" % version)
    add_version(variant, version)
    return "OK", name, notes

def relocate(target, cands, version):
    fp = target.get("fingerprint")
    if not fp:
        return "MISSING", "no variant matches", []
    if not fp.get("trusted_on"):
        return ("MISSING", "no variant matches; fingerprint candidates: " + fmt(cands),
                ["fingerprint is not trusted yet, so no relocation was attempted"])
    if len(cands) > 1:
        return "AMBIGUOUS", "candidates: " + fmt(cands), []
    if not cands:
        return "MISSING", "no variant matches; fingerprint candidates: none", []
    cls, method = cands[0]
    if not SAFE_NAME.fullmatch(cls) or not SAFE_NAME.fullmatch(method):
        return "MISSING", "candidate has unexpected characters in its name", []
    target["variants"].insert(0, {"class": cls, "method": method, "versions": [version]})
    return "MOVED", fmt(cands), []

def analyze(data, index, version):
    results = []
    for t in data["targets"]:
        cands = fingerprint_candidates(index, t) if t.get("fingerprint") else []
        variant = next((v for v in t["variants"] if variant_matches(index, t, v)), None)
        status, detail, notes = check_known(t, variant, cands, version) if variant else relocate(t, cands, version)
        results.append({"id": t["id"], "status": status, "detail": detail, "notes": notes})
    return results

def has_problems(results):
    return any(r["status"] in PROBLEMS for r in results)

def const_name(target_id):
    return re.sub(r"[^A-Za-z0-9]", "_", target_id).upper()

def jstr(s):
    return '"%s"' % s.replace("\\", "\\\\").replace('"', '\\"')

def jvalue(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "Boolean.TRUE" if v else "Boolean.FALSE"
    return "Integer.valueOf(%d)" % v

def render_java(data):
    lines = [
        "package com.usmanzade.gmx;",
        "",
        "final class Targets {",
        "    private Targets() {}",
        "",
    ]
    constants, anchor = [], None
    for t in data["targets"]:
        name = const_name(t["id"])
        params = "new String[] {%s}" % ", ".join(jstr(p) for p in t["params"])
        variants = "new String[][] {%s}" % ", ".join(
            "{%s, %s}" % (jstr(v["class"]), jstr(v["method"])) for v in t["variants"])
        group = jstr(t["group"]) if t["role"] != "anchor" else "null"
        lines.append("    static final Target %s = new Target(%s, %s, %s, %s, %s, %s, %s,\n            %s);" % (
            name, jstr(t["id"]), group, jvalue(t.get("value")), "true" if t.get("native") else "false",
            params, jstr(t["returns"]) if t.get("returns") else "null",
            jstr(t["marker"]) if t.get("marker") else "null", variants))
        if t["role"] == "anchor":
            anchor = name
        else:
            constants.append(name)
    lines += ["",
              "    static final Target[] CONSTANTS = {%s};" % ", ".join(constants),
              "",
              "    static final Target ANCHOR = %s;" % (anchor or "null"), "}", ""]
    return "\n".join(lines)

def render_supported(data):
    versions = sorted({v for t in data["targets"] for var in t["variants"] for v in var["versions"]},
                      key=vkey, reverse=True)
    tested = set(data.get("device_tested", []))
    head = ["Graph build"] + [t["id"] for t in data["targets"]] + ["device-tested"]
    rows = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for ver in versions:
        cells = []
        for t in data["targets"]:
            var = next((v for v in t["variants"] if ver in v["versions"]), None)
            cells.append("`%s#%s`" % (var["class"].rsplit(".", 1)[-1], var["method"]) if var else "-")
        rows.append("| %s | %s | %s |" % (ver, " | ".join(cells), "yes" if ver in tested else "static only"))
    return "# Supported Graph Messenger builds\n\n" + "\n".join(rows) + "\n"

def write_if_changed(path, text):
    if os.path.exists(path) and read_text(path) == text:
        return False
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return True

def bump_version():
    text = read_text(PROPS)
    name = re.search(r"^GMX_VERSION_NAME=(.+)$", text, re.M).group(1).strip()
    code = int(re.search(r"^GMX_VERSION_CODE=(\d+)$", text, re.M).group(1))
    parts = name.split(".")
    while len(parts) < 3:
        parts.append("0")
    parts[2] = str(int(parts[2]) + 1)
    new_name = ".".join(parts)
    text = re.sub(r"^GMX_VERSION_NAME=.+$", "GMX_VERSION_NAME=" + new_name, text, flags=re.M)
    text = re.sub(r"^GMX_VERSION_CODE=\d+$", "GMX_VERSION_CODE=%d" % (code + 1), text, flags=re.M)
    with open(PROPS, "w", encoding="utf-8") as f:
        f.write(text)
    return new_name

def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()

def _scalar(v):
    return json.dumps(v, ensure_ascii=False)

def _inline(v):
    if isinstance(v, dict):
        return "{" + ", ".join("%s: %s" % (_scalar(k), _inline(x)) for k, x in v.items()) + "}"
    if isinstance(v, list):
        return "[" + ", ".join(_inline(x) for x in v) + "]"
    return _scalar(v)

def _flat(d):
    return all(not isinstance(x, dict) and
               (not isinstance(x, list) or all(not isinstance(y, (dict, list)) for y in x))
               for x in d.values())

def _dump(v, depth):
    pad = "  " * depth
    if isinstance(v, dict):
        items = ["%s  %s: %s" % (pad, _scalar(k), _dump(x, depth + 1)) for k, x in v.items()]
        return "{\n" + ",\n".join(items) + "\n" + pad + "}"
    if isinstance(v, list):
        if all(not isinstance(x, (dict, list)) for x in v):
            return _inline(v)
        items = [pad + "  " + (_inline(x) if isinstance(x, dict) and _flat(x) else _dump(x, depth + 1))
                 for x in v]
        return "[\n" + ",\n".join(items) + "\n" + pad + "]"
    return _scalar(v)

def dump_json(data):
    return _dump(data, 0) + "\n"

CONFLICT_MARKER = re.compile(r"^(<{7}|={7}|>{7})(\s|$)")

def find_trailing_comma(text):
    in_string = escaped = False
    comma = None
    line, col = 1, 0
    for ch in text:
        col += 1
        if ch == "\n":
            line, col = line + 1, 0
            continue
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string, comma = True, None
        elif ch == ",":
            comma = (line, col)
        elif ch in "}]":
            if comma:
                return comma
        elif not ch.isspace():
            comma = None
    return None

def _excerpt(lines, first, last):
    return ["  %d | %s" % (n, lines[n - 1][:100]) for n in range(max(1, first), min(len(lines), last) + 1)]

def describe_json_error(text, err, name="targets.json"):
    lines = text.splitlines()
    for number, line in enumerate(lines, 1):
        if CONFLICT_MARKER.match(line):
            return ("%s contains a merge-conflict marker at line %d (%s). Resolve the conflict, remove the "
                    "<<<<<<<, ======= and >>>>>>> lines, and commit again." % (name, number, line.strip()[:40]))
    comma = find_trailing_comma(text)
    if comma:
        out = ["%s is not valid JSON: trailing comma at line %d, column %d (a comma right before a closing "
               "brace or bracket). Remove it." % (name, comma[0], comma[1])]
        return "\n".join(out + _excerpt(lines, comma[0] - 1, comma[0] + 1))
    out = ["%s is not valid JSON: %s at line %d, column %d." % (name, err.msg, err.lineno, err.colno)]
    return "\n".join(out + _excerpt(lines, err.lineno - 1, err.lineno))

def load_data():
    text = read_text(TARGETS_JSON)
    try:
        return json.loads(text)
    except json.JSONDecodeError as err:
        raise SystemExit(describe_json_error(text, err))

def has_code(bundle, name):
    with bundle.open(name) as f, zipfile.ZipFile(f) as apk:
        return "classes.dex" in apk.namelist()

def find_base_apk(path, tmp):
    if path.lower().endswith(".apk"):
        return path
    with zipfile.ZipFile(path) as z:
        apks = [n for n in z.namelist() if n.lower().endswith(".apk")]
        apks.sort(key=lambda n: (n not in BASE_APKS, not os.path.basename(n).startswith("base")))
        pick = next((n for n in apks if has_code(z, n)), None)
        if pick is None:
            raise SystemExit("no APK with code in %s (found: %s)" % (path, ", ".join(apks) or "no apks"))
        return z.extract(pick, tmp)

def apk_version(apk_path):
    quiet_androguard()
    from androguard.core.apk import APK
    return APK(apk_path).get_androidversion_name()

def render_report(version, results, applied, new_version, record_changed):
    out = ["## Graph Messenger %s" % version, ""]
    for r in results:
        out.append("- **%s** `%s`: %s" % (r["status"], r["id"], r["detail"]))
        out.extend("  - %s" % n for n in r["notes"])
    out.append("")
    if has_problems(results):
        out.append("**Needs a human:** nothing was written, sort out the targets that are not OK or MOVED first")
        return "\n".join(out) + "\n"
    if any(r["status"] == "MOVED" for r in results):
        out.append("Moved targets were found by fingerprint and have never seen a phone, try them on one before release")
    if new_version:
        out.append("Module goes to %s" % new_version)
    elif applied and record_changed:
        out.append("Same hooks, one more build on the list, no release needed")
    elif applied:
        out.append("Already on the list, nothing to do")
    return "\n".join(out) + "\n"

def apply(data):
    write_if_changed(TARGETS_JSON, dump_json(data))
    write_if_changed(SUPPORTED_MD, render_supported(data))
    return bump_version() if write_if_changed(JAVA_OUT, render_java(data)) else None

def cmd_analyze(args):
    data = load_data()
    before = dump_json(data)
    with tempfile.TemporaryDirectory() as tmp:
        apk = find_base_apk(args.file, tmp)
        version = args.version or apk_version(apk)
        if not version or not SAFE_VERSION.fullmatch(version):
            raise SystemExit("unusable versionName %r; pass --version" % version)
        results = analyze(data, load_index(apk, *wanted_from(data)), version)

    applied = args.apply and not has_problems(results)
    new_version = apply(data) if applied else None
    report = render_report(version, results, applied, new_version, dump_json(data) != before)
    print(report)
    if args.report:
        write_if_changed(args.report, report)
    return 2 if has_problems(results) else 0

def cmd_gen(args):
    data = load_data()
    java, md = render_java(data), render_supported(data)
    if args.check:
        stale = [p for p, t in ((JAVA_OUT, java), (SUPPORTED_MD, md))
                 if not os.path.exists(p) or read_text(p) != t]
        if stale:
            print("out of date (run: python3 tools/adapt.py gen): " + ", ".join(os.path.relpath(p, ROOT) for p in stale))
            return 1
        return 0
    write_if_changed(JAVA_OUT, java)
    write_if_changed(SUPPORTED_MD, md)
    return 0

def main(argv=None):
    p = argparse.ArgumentParser(prog="adapt.py")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("analyze", help="check a Graph Messenger build against targets.json")
    a.add_argument("file", help=".apks, .apkm or .apk file")
    a.add_argument("--apply", action="store_true", help="record the build, relocate moved targets, regenerate files")
    a.add_argument("--report", help="write the report to this file")
    a.add_argument("--version", help="override the versionName read from the APK")
    g = sub.add_parser("gen", help="regenerate Targets.java and SUPPORTED.md from targets.json")
    g.add_argument("--check", action="store_true", help="only verify that the generated files are current")
    args = p.parse_args(argv)
    try:
        return cmd_analyze(args) if args.cmd == "analyze" else cmd_gen(args)
    except (OSError, zipfile.BadZipFile, zlib.error, struct.error) as err:
        raise SystemExit("adapt: %s" % err)

if __name__ == "__main__":
    sys.exit(main())
