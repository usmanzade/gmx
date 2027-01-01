import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import adapt

FIXTURE_TEXT = r'''{
  "device_tested": ["13.0.2.0"],
  "targets": [
    {
      "id": "launch",
      "role": "anchor",
      "params": ["android.os.Bundle"],
      "returns": "void",
      "variants": [
        {"class": "org.telegram.ui.LaunchActivity", "method": "onCreate", "versions": ["13.0.2.0"]}
      ]
    },
    {
      "id": "premium",
      "role": "constant",
      "group": "telegram",
      "value": true,
      "params": [],
      "returns": "boolean",
      "marker": "org.telegram.tgnet.TLRPC$User",
      "fingerprint": {
        "owner_field": "org.telegram.tgnet.TLRPC$User",
        "reads_field": ["org.telegram.tgnet.TLRPC$User", "premium"],
        "trusted_on": null
      },
      "variants": [
        {"class": "org.telegram.messenger.v40", "method": "w", "versions": ["13.0.2.0"]}
      ]
    },
    {
      "id": "expire",
      "role": "constant",
      "group": "telegraph",
      "native": true,
      "value": false,
      "params": ["long"],
      "returns": null,
      "variants": [
        {"class": "org.telegram.tgnet.ConnectionsManager", "method": "native_expireFile", "versions": ["13.0.2.0"]}
      ]
    },
    {
      "id": "days",
      "role": "constant",
      "group": "telegraph",
      "native": true,
      "value": 999,
      "params": ["long"],
      "returns": null,
      "variants": [
        {"class": "org.telegram.tgnet.ConnectionsManager", "method": "native_daysFile", "versions": ["13.0.2.0"]}
      ]
    },
    {
      "id": "license",
      "role": "constant",
      "group": "telegraph",
      "native": true,
      "value": true,
      "params": ["long"],
      "returns": null,
      "variants": [
        {"class": "org.telegram.tgnet.ConnectionsManager", "method": "native_checkLicense", "versions": ["13.0.2.0"]}
      ]
    },
    {
      "id": "remove",
      "role": "constant",
      "group": "telegraph",
      "native": true,
      "value": true,
      "params": ["int", "boolean"],
      "returns": null,
      "variants": [
        {"class": "org.telegram.tgnet.ConnectionsManager", "method": "native_removeInstance", "versions": ["13.0.2.0"]}
      ]
    }
  ]
}
'''

USER = "Lorg/telegram/tgnet/TLRPC$User;"
READ = ("iget-boolean", "v0, v0, Lorg/telegram/tgnet/TLRPC$User;->premium Z")

TESTDATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "testdata")
HAS_ANDROGUARD = importlib.util.find_spec("androguard") is not None

def testdata(name):
    with open(os.path.join(TESTDATA, name), "rb") as f:
        return f.read()

def write_zip(path, entries):
    with zipfile.ZipFile(path, "w") as z:
        for name, content in entries.items():
            z.writestr(name, content)
    return path

def apk_bytes(**entries):
    out = io.BytesIO()
    write_zip(out, {name + ".dex": content for name, content in entries.items()})
    return out.getvalue()

def method(name, desc, flags=1, ins=()):
    return adapt.Method(name, desc, flags, lambda: iter(ins))

def premium_class(name, mname, reads=True):
    return adapt.Klass(name, [("currentUser", USER)], [method(mname, "()Z", 1, [READ] if reads else [])])

def conn(natives=True):
    flags = 0x109 if natives else 1
    return adapt.Klass("org.telegram.tgnet.ConnectionsManager", [], [
        method("native_expireFile", "(J)Z", flags), method("native_daysFile", "(J)I", flags),
        method("native_checkLicense", "(J)Z", flags), method("native_removeInstance", "(IZ)V", flags)])

def launch():
    return adapt.Klass("org.telegram.ui.LaunchActivity", [], [method("onCreate", "(Landroid/os/Bundle;)V", 4)])

def index(*classes):
    return {c.name: c for c in classes}

def data(trusted=None):
    d = json.loads(FIXTURE_TEXT)
    if trusted:
        target(d, "premium")["fingerprint"]["trusted_on"] = trusted
    return d

def target(d, target_id):
    return next(t for t in d["targets"] if t["id"] == target_id)

def result(results, target_id):
    return next(r for r in results if r["id"] == target_id)

def current_build(*extra):
    return index(premium_class("org.telegram.messenger.v40", "w"), conn(), launch(), *extra)

class AnalyzeTests(unittest.TestCase):
    def test_same_names_only_record_version(self):
        d = data()
        res = adapt.analyze(d, current_build(), "13.1.0.0")
        self.assertTrue(all(r["status"] == "OK" for r in res))
        premium = target(d, "premium")
        self.assertEqual(len(premium["variants"]), 1)
        self.assertEqual(premium["variants"][0]["versions"], ["13.0.2.0", "13.1.0.0"])
        self.assertEqual(premium["fingerprint"]["trusted_on"], "13.1.0.0")
        self.assertEqual(adapt.render_java(d), adapt.render_java(data()))

    def test_rerun_on_recorded_build_changes_nothing(self):
        d = data(trusted="13.0.2.0")
        before = adapt.dump_json(d)
        res = adapt.analyze(d, current_build(), "13.0.2.0")
        self.assertTrue(all(r["status"] == "OK" for r in res))
        self.assertEqual(adapt.dump_json(d), before)

    def test_untrusted_fingerprint_never_relocates(self):
        d = data()
        res = adapt.analyze(d, index(premium_class("org.telegram.messenger.zz9", "q"), conn(), launch()), "13.1.0.0")
        self.assertEqual(result(res, "premium")["status"], "MISSING")
        self.assertIsNone(target(d, "premium")["fingerprint"]["trusted_on"])

    def test_trusted_fingerprint_relocates_once(self):
        d = data(trusted="13.0.2.0")
        moved = index(premium_class("org.telegram.messenger.zz9", "q"), conn(), launch())
        res = adapt.analyze(d, moved, "13.1.0.0")
        self.assertEqual(result(res, "premium")["status"], "MOVED")
        self.assertEqual([(v["class"], v["method"]) for v in target(d, "premium")["variants"]],
                         [("org.telegram.messenger.zz9", "q"), ("org.telegram.messenger.v40", "w")])
        self.assertIn('{"org.telegram.messenger.zz9", "q"}, {"org.telegram.messenger.v40", "w"}', adapt.render_java(d))
        res = adapt.analyze(d, moved, "13.1.1.0")
        self.assertEqual(result(res, "premium")["status"], "OK")
        self.assertEqual(len(target(d, "premium")["variants"]), 2)

    def test_ambiguous_and_suspect_change_nothing(self):
        d = data(trusted="13.0.2.0")
        two = index(premium_class("org.telegram.messenger.a1", "q"), premium_class("org.telegram.messenger.b2", "r"), conn(), launch())
        self.assertEqual(result(adapt.analyze(d, two, "13.1.0.0"), "premium")["status"], "AMBIGUOUS")
        sus = index(premium_class("org.telegram.messenger.v40", "w", reads=False),
                    premium_class("org.telegram.messenger.b2", "r"), conn(), launch())
        self.assertEqual(result(adapt.analyze(d, sus, "13.1.0.0"), "premium")["status"], "SUSPECT")
        self.assertEqual(len(target(d, "premium")["variants"]), 1)

    def test_fingerprint_on_a_later_variant_is_suspect(self):
        d = data(trusted="13.0.2.0")
        target(d, "premium")["variants"].insert(0, {"class": "hlb", "method": "v", "versions": ["13.4.6.3"]})
        before = adapt.dump_json(target(d, "premium"))
        res = result(adapt.analyze(d, current_build(premium_class("hlb", "v", reads=False)), "14.0.0.0"), "premium")
        self.assertEqual(res["status"], "SUSPECT")
        self.assertIn("hlb#v matches by signature, but the fingerprint finds: org.telegram.messenger.v40#w", res["detail"])
        self.assertEqual(adapt.dump_json(target(d, "premium")), before)

    def test_unsafe_candidate_name_is_refused(self):
        d = data(trusted="13.0.2.0")
        evil = premium_class("org.telegram.messenger.a1", 'q"; evil();//')
        res = adapt.analyze(d, index(evil, conn(), launch()), "13.1.0.0")
        self.assertEqual(result(res, "premium")["status"], "MISSING")
        self.assertNotIn("evil", adapt.render_java(d))

    def test_native_checks(self):
        res = adapt.analyze(data(), current_build_without_natives(), "x.1")
        self.assertEqual(result(res, "expire")["status"], "MISSING")
        self.assertEqual(result(res, "launch")["status"], "OK")

    def test_marker_must_exist(self):
        no_marker = adapt.Klass("org.telegram.messenger.v40", [], [method("w", "()Z", 1)])
        res = adapt.analyze(data(), index(no_marker, conn(), launch()), "x.1")
        self.assertEqual(result(res, "premium")["status"], "MISSING")

def current_build_without_natives():
    return index(premium_class("org.telegram.messenger.v40", "w"), conn(natives=False), launch())

class GeneratedFileTests(unittest.TestCase):
    def test_json_layout_is_stable(self):
        self.assertEqual(adapt.dump_json(json.loads(FIXTURE_TEXT)), FIXTURE_TEXT)

    def test_java_contains_groups(self):
        java = adapt.render_java(data())
        self.assertIn('new Target("premium", "telegram", Boolean.TRUE, false,', java)
        self.assertIn('new Target("remove", "telegraph", Boolean.TRUE, true,', java)
        self.assertIn('new Target("launch", null, null, false,', java)

    def test_repository_files_are_in_sync(self):
        d = adapt.load_data()
        self.assertEqual(adapt.read_text(adapt.JAVA_OUT), adapt.render_java(d))
        self.assertEqual(adapt.read_text(adapt.SUPPORTED_MD), adapt.render_supported(d))
        self.assertEqual(adapt.read_text(adapt.TARGETS_JSON), adapt.dump_json(d))
        for t in d["targets"]:
            self.assertTrue(t["variants"], t["id"])
            self.assertTrue(all(v["versions"] for v in t["variants"]), t["id"])

    def test_bump_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "gradle.properties")
            with open(path, "w") as f:
                f.write("a=1\nGMX_VERSION_NAME=1.0.0\nGMX_VERSION_CODE=100\n")
            old, adapt.PROPS = adapt.PROPS, path
            try:
                self.assertEqual(adapt.bump_version(), "1.0.1")
                self.assertEqual(adapt.bump_version(), "1.0.2")
            finally:
                adapt.PROPS = old
            self.assertEqual(adapt.read_text(path), "a=1\nGMX_VERSION_NAME=1.0.2\nGMX_VERSION_CODE=102\n")

class JsonErrorTests(unittest.TestCase):

    def explain(self, text):
        try:
            json.loads(text)
        except json.JSONDecodeError as err:
            return adapt.describe_json_error(text, err)
        self.fail("text is valid JSON")

    def test_trailing_comma_in_object(self):
        msg = self.explain('{\n  "a": 1,\n}\n')
        self.assertIn("trailing comma at line 2, column 9", msg)
        self.assertIn('  2 |   "a": 1,', msg)

    def test_trailing_comma_in_array(self):
        self.assertIn("trailing comma at line 1, column 9", self.explain('{"a": [1,]}'))

    def test_comma_inside_a_string_is_not_a_trailing_comma(self):
        msg = self.explain('{"a": "x,}"')
        self.assertIn("not valid JSON", msg)
        self.assertNotIn("trailing comma", msg)

    def test_other_errors_keep_line_and_column(self):
        msg = self.explain('{\n  "a": ,\n}\n')
        self.assertIn("not valid JSON", msg)
        self.assertIn("line 2", msg)

    def test_conflict_marker(self):
        msg = self.explain('{\n  "a": 1,\n<<<<<<< HEAD\n  "b": 2\n}\n')
        self.assertIn("merge-conflict marker at line 3", msg)

    def test_load_data_reports_instead_of_tracing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "targets.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write('{"a": 1,}')
            old, adapt.TARGETS_JSON = adapt.TARGETS_JSON, path
            try:
                with self.assertRaises(SystemExit) as ctx:
                    adapt.load_data()
            finally:
                adapt.TARGETS_JSON = old
        self.assertIn("not valid JSON", str(ctx.exception))

class DexTests(unittest.TestCase):
    def relevant(self, name, classes=(), fields=()):
        return adapt.dex_is_relevant(testdata(name), {adapt.to_desc(c) for c in classes}, {adapt.to_desc(f) for f in fields})

    def test_defined_class_makes_a_dex_relevant(self):
        self.assertTrue(self.relevant("graph.dex", classes=["org.telegram.ui.LaunchActivity"]))
        self.assertFalse(self.relevant("unrelated.dex", classes=["org.telegram.ui.LaunchActivity"]))

    def test_referenced_class_does_not(self):
        self.assertFalse(self.relevant("graph.dex", classes=["android.os.Bundle"]))

    def test_field_type_makes_a_dex_relevant(self):
        self.assertTrue(self.relevant("graph.dex", fields=["org.telegram.tgnet.TLRPC$User"]))
        self.assertFalse(self.relevant("unrelated.dex", fields=["org.telegram.tgnet.TLRPC$User"]))

class FileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    def bundle(self, name, *with_code, without_code=()):
        entries = {n: apk_bytes(resources=b"") for n in without_code}
        entries.update({n: apk_bytes(classes=b"") for n in with_code})
        return write_zip(os.path.join(self.tmp, name), entries)

    def base_of(self, path):
        out = os.path.join(self.tmp, "out")
        return os.path.relpath(adapt.find_base_apk(path, out), out).replace(os.sep, "/")

    def test_base_apk_layouts(self):
        self.assertEqual(self.base_of(self.bundle("a.apks", "base.apk", without_code=["config.arm64.apk"])), "base.apk")
        self.assertEqual(self.base_of(self.bundle("b.apks", "splits/base-master.apk", without_code=["splits/base-xxhdpi.apk"])),
                         "splits/base-master.apk")
        self.assertEqual(self.base_of(self.bundle("c.apkm", "only.apk")), "only.apk")

    def test_plain_apk_needs_no_extension(self):
        path = write_zip(os.path.join(self.tmp, "graph-build"), {"classes.dex": b""})
        self.assertEqual(adapt.find_base_apk(path, self.tmp), path)

    def test_split_without_code_is_never_the_base(self):
        path = self.bundle("a.apks", "base-master_2.apk", without_code=["base-xxhdpi.apk"])
        self.assertEqual(self.base_of(path), "base-master_2.apk")

    def test_base_wins_over_a_feature_with_code(self):
        self.assertEqual(self.base_of(self.bundle("a.apks", "a-feature.apk", "base.apk")), "base.apk")

    def test_bundle_without_code(self):
        with self.assertRaisesRegex(SystemExit, "no APK with code"):
            self.base_of(self.bundle("a.apks", without_code=["config.apk"]))

    def test_version_order(self):
        self.assertEqual(sorted(["13.0.10.0", "13.0.2.0", "13.0.9.1"], key=adapt.vkey),
                         ["13.0.2.0", "13.0.9.1", "13.0.10.0"])

class CommandTests(unittest.TestCase):
    PROPS = "GMX_VERSION_NAME=1.0.0\nGMX_VERSION_CODE=100\n"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        for name in ("TARGETS_JSON", "JAVA_OUT", "SUPPORTED_MD", "PROPS"):
            patch = mock.patch.object(adapt, name, self.path(name))
            patch.start()
            self.addCleanup(patch.stop)
        self.save(data(trusted="13.0.2.0"))
        adapt.write_if_changed(adapt.PROPS, self.PROPS)
        self.assertEqual(self.run_main("gen")[0], 0)

    def path(self, name):
        return os.path.join(self.tmp, name)

    def save(self, d):
        adapt.write_if_changed(adapt.TARGETS_JSON, adapt.dump_json(d))

    def snapshot(self):
        return [adapt.read_text(p) for p in (adapt.TARGETS_JSON, adapt.JAVA_OUT, adapt.SUPPORTED_MD, adapt.PROPS)]

    def run_main(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            return adapt.main(list(argv)), out.getvalue()

    def analyze(self, build, *flags, version="14.0.0.0"):
        apk = write_zip(self.path("graph-build"), {"classes.dex": b""})
        with mock.patch.object(adapt, "load_index", return_value=build):
            return self.run_main("analyze", apk, "--version", version, *flags)

    def test_without_apply_nothing_is_written(self):
        before = self.snapshot()
        self.assertEqual(self.analyze(current_build())[0], 0)
        self.assertEqual(self.snapshot(), before)

    def test_known_targets_record_the_build_without_a_release(self):
        code, out = self.analyze(current_build(), "--apply")
        self.assertEqual(code, 0)
        self.assertIn("no release needed", out)
        self.assertIn("14.0.0.0", adapt.read_text(adapt.SUPPORTED_MD))
        self.assertEqual(adapt.read_text(adapt.PROPS), self.PROPS)
        self.assertIn("Already on the list", self.analyze(current_build(), "--apply")[1])

    def test_moved_target_bumps_the_module(self):
        code, out = self.analyze(index(premium_class("zz9", "q"), conn(), launch()), "--apply")
        self.assertEqual(code, 0)
        self.assertIn("Module goes to 1.0.1", out)
        self.assertIn('{"zz9", "q"}', adapt.read_text(adapt.JAVA_OUT))
        self.assertEqual(self.run_main("gen", "--check")[0], 0)

    def test_problem_target_writes_only_the_report(self):
        before = self.snapshot()
        report = self.path("report.md")
        two = index(premium_class("a1", "q"), premium_class("b2", "r"), conn(), launch())
        code, out = self.analyze(two, "--apply", "--report", report)
        self.assertEqual(code, 2)
        self.assertIn("nothing was written", out)
        self.assertIn("**AMBIGUOUS** `premium`: candidates: a1#q, b2#r", adapt.read_text(report))
        self.assertEqual(self.snapshot(), before)

    def test_unreadable_files_are_explained(self):
        broken = self.path("broken.apks")
        adapt.write_if_changed(broken, "not a zip")
        for path in (broken, self.path("missing.apks")):
            with self.assertRaisesRegex(SystemExit, "^adapt: "):
                self.run_main("analyze", path)

    def test_stale_generated_files_are_reported(self):
        adapt.write_if_changed(adapt.SUPPORTED_MD, "old")
        code, out = self.run_main("gen", "--check")
        self.assertEqual(code, 1)
        self.assertIn("SUPPORTED_MD", out)

    def test_apk_without_dex(self):
        path = write_zip(self.path("empty.apk"), {"resources.arsc": b""})
        with self.assertRaisesRegex(SystemExit, "no APK with code"):
            self.run_main("analyze", path, "--version", "1")

    @unittest.skipUnless(HAS_ANDROGUARD, "androguard is not installed")
    def test_real_dex_end_to_end(self):
        base = apk_bytes(classes=testdata("unrelated.dex"), classes2=testdata("graph.dex"))
        path = write_zip(self.path("graph.apks"), {"base.apk": base})
        code, out = self.run_main("analyze", path, "--version", "14.0.0.0", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("**OK**"), 6)
        self.assertNotIn("fingerprint found", out)

    @unittest.skipUnless(HAS_ANDROGUARD, "androguard is not installed")
    def test_real_dex_fingerprint(self):
        path = write_zip(self.path("graph.apk"), {"classes.dex": testdata("graph.dex")})
        d = data()
        with redirect_stderr(io.StringIO()):
            found = adapt.load_index(path, *adapt.wanted_from(d))
        self.assertEqual(adapt.fingerprint_candidates(found, target(d, "premium")), [("org.telegram.messenger.v40", "w")])

if __name__ == "__main__":
    unittest.main()
