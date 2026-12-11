import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, ROOT)
import cachelint  # noqa: E402


def run_file(name):
    path = os.path.join(FIX, name)
    with open(path, encoding="utf-8") as fh:
        return cachelint.analyse(name, fh.read())


def rules(name):
    return [f.rule for f in run_file(name)]


class Findings(unittest.TestCase):
    def test_clean(self):
        self.assertEqual(rules("01_clean_pip.yml"), [])

    def test_constant_key(self):
        self.assertEqual(rules("02_constant_key.yml"), ["constant-key"])

    def test_no_hashfiles(self):
        self.assertEqual(rules("03_no_hashfiles.yml"), ["key-no-hashfiles"])

    def test_broad_restore_keys(self):
        fs = run_file("04_broad_restore_keys.yml")
        self.assertEqual([f.rule for f in fs], ["broad-restore-key"] * 2)
        self.assertIn("npm-", fs[1].msg)

    def test_restore_without_save(self):
        self.assertEqual(rules("05_restore_no_save.yml"), ["restore-without-save"])

    def test_restore_save_pair_across_jobs(self):
        self.assertEqual(rules("06_restore_save_pair.yml"), [])

    def test_path_is_checkout(self):
        self.assertEqual(rules("07_path_is_checkout.yml"), ["path-is-checkout"])

    def test_custom_checkout_path(self):
        fs = run_file("08_checkout_custom_path.yml")
        self.assertEqual([f.rule for f in fs], ["path-is-checkout"])
        self.assertIn("src/", fs[0].msg)
        self.assertNotIn("tool'", fs[0].msg.split("path")[1])

    def test_quotes_blocks_comments_clean(self):
        self.assertEqual(rules("12_quoted_and_blocks_clean.yml"), [])

    def test_line_numbers_point_at_the_key(self):
        f = run_file("02_constant_key.yml")[0]
        self.assertEqual(f.line, 11)

    def test_every_finding_has_fix_hint(self):
        for n in sorted(os.listdir(FIX)):
            try:
                fs = run_file(n)
            except cachelint.Unsupported:
                continue
            for f in fs:
                self.assertIn(" Fix: ", str(f))
                self.assertNotIn("\n", str(f))

    def test_no_steps_is_refused(self):
        with self.assertRaises(cachelint.Unsupported):
            cachelint.analyse("x", "name: a\non: push\n")

    def test_version_tag_variants(self):
        txt = ("jobs:\n  a:\n    steps:\n      - uses: actions/cache/save@abc123\n"
               "        with:\n          path: x\n          key: fixed\n")
        self.assertEqual([f.rule for f in cachelint.analyse("x", txt)], ["constant-key"])

    def test_other_actions_ignored(self):
        txt = ("jobs:\n  a:\n    steps:\n      - uses: actions/cache-fake@v1\n"
               "        with:\n          key: fixed\n          path: .\n")
        self.assertEqual(cachelint.analyse("x", txt), [])


def wf(uses="actions/cache@v4", **w):
    lines = "".join("          %s\n" % l for l in w.get("raw", []))
    return ("jobs:\n  b:\n    steps:\n      - uses: %s\n        with:\n%s" % (uses, lines))


class Round2(unittest.TestCase):
    def rules(self, txt):
        return [f.rule for f in cachelint.analyse("x", txt)]

    def test_uses_case_insensitive(self):
        self.assertEqual(self.rules(wf("Actions/Cache@v4", raw=["key: fixed", "path: p"])), ["constant-key"])
        self.assertEqual(self.rules(wf("ACTIONS/CACHE/Restore@v4", raw=["key: fixed", "path: p"])),
                         ["constant-key", "restore-without-save"])

    def test_checkout_case_insensitive(self):
        txt = ("jobs:\n  b:\n    steps:\n      - uses: Actions/Checkout@v4\n        with:\n          path: src\n"
               "      - uses: actions/cache@v4\n        with:\n          key: ${{ hashFiles('a') }}\n          path: src\n")
        self.assertEqual(self.rules(txt), ["path-is-checkout"])

    def test_restore_keys_list_is_read(self):
        txt = wf(raw=["key: ${{ runner.os }}-a-${{ hashFiles('l') }}", "path: p", "restore-keys:", "  - Linux-", "  - ${{ runner.os }}-a-"])
        fs = cachelint.analyse("x", txt)
        self.assertEqual([f.rule for f in fs], ["broad-restore-key"])
        self.assertIn("'Linux-'", fs[0].msg)

    def test_path_list_is_read(self):
        txt = wf(raw=["key: ${{ hashFiles('l') }}", "path:", "  - .", "  - ~" + "/x"])
        self.assertEqual(self.rules(txt), ["path-is-checkout"])

    def test_key_list_or_map_refused(self):
        for raw in (["key:", "  - a", "  - b", "path: p"], ["key:", "  a: b", "path: p"]):
            with self.assertRaises(cachelint.Unsupported) as cm:
                cachelint.analyse("x", wf(raw=raw))
            self.assertIn("key", cm.exception.reason)

    def test_restore_keys_list_of_maps_refused(self):
        with self.assertRaises(cachelint.Unsupported):
            cachelint.analyse("x", wf(raw=["key: a", "restore-keys:", "  - a: b"]))

    def test_no_jobs_refused(self):
        for txt in ("", "\n\n", "# only a comment\n", "name: x\non: push\n", "- a\n- b\n", "a: 1\n"):
            with self.assertRaises(cachelint.Unsupported, msg=repr(txt)) as cm:
                cachelint.analyse("x", txt)
            self.assertIn("no jobs", cm.exception.reason)

    def test_no_jobs_cli_exit_2(self):
        d = os.path.join(os.environ.get("TMPDIR", "."), "cachelint_empty.yml")
        with open(d, "wb") as fh:
            fh.write(b"")
        try:
            rc, out = cli(d)
            self.assertEqual(rc, 2)
            self.assertIn("could not analyse: no jobs", out)
        finally:
            os.remove(d)

    def test_jobs_without_cache_still_clean(self):
        self.assertEqual(self.rules("jobs:\n  b:\n    steps:\n      - run: x\n"), [])

    def test_composite_steps_count(self):
        self.assertEqual(self.rules("runs:\n  using: composite\n  steps:\n    - run: x\n"), [])

    def test_hashfiles_only_inside_expression(self):
        self.assertEqual(self.rules(wf(raw=["key: ${{ runner.os }}-hashFiles(x)", "path: p"])), ["key-no-hashfiles"])
        self.assertEqual(self.rules(wf(raw=["key: hashFiles(x)-${{ runner.os }}", "path: p"])), ["key-no-hashfiles"])
        self.assertEqual(self.rules(wf(raw=["key: ${{ runner.os }}-${{ hashFiles('a', 'b') }}", "path: p"])), [])

    def test_long_dash_line_is_linear_or_refused(self):
        import time
        t0 = time.time()
        with self.assertRaises(cachelint.Unsupported) as cm:
            cachelint.analyse("x", "- " * 100000 + "\n")
        self.assertIn("longer", cm.exception.reason)
        self.assertLess(time.time() - t0, 5)

    def test_long_line_under_cap_is_fast(self):
        import time
        t0 = time.time()
        try:
            cachelint.analyse("x", "- " * (cachelint.MAX_LINE // 2) + "\n")
        except (cachelint.Unsupported, RecursionError):
            pass
        self.assertLess(time.time() - t0, 5)


class Unreadable(unittest.TestCase):
    def test_unsupported(self):
        for name, word in (("09_anchors.yml", "anchor"), ("10_flow_style.yml", "flow"),
                           ("11_multi_doc.yml", "documents")):
            with self.assertRaises(cachelint.Unsupported) as cm:
                run_file(name)
            self.assertIn(word, cm.exception.reason)

    def test_alias_merge_tab(self):
        for txt in ("a: *x\n", "<<: *x\n", "a:\n\tb: 1\n", "jobs: {x: 1}\n"):
            with self.assertRaises(cachelint.Unsupported, msg=txt):
                cachelint.analyse("x", txt)

    def test_glob_value_is_not_an_alias(self):
        cachelint.analyse("x", "jobs: 1\na: '*.txt'\nb: **/x\n")


def cli(*args):
    p = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "cachelint.py")] + list(args),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    return p.returncode, p.stdout


class Cli(unittest.TestCase):
    def test_exit_codes(self):
        self.assertEqual(cli(os.path.join(FIX, "01_clean_pip.yml"))[0], 0)
        self.assertEqual(cli(os.path.join(FIX, "02_constant_key.yml"))[0], 1)
        self.assertEqual(cli(os.path.join(FIX, "nope.yml"))[0], 2)

    def test_unreadable_wins_over_findings(self):
        rc, out = cli(os.path.join(FIX, "02_constant_key.yml"), os.path.join(FIX, "09_anchors.yml"))
        self.assertEqual(rc, 2)
        self.assertIn("could not analyse", out)
        self.assertIn("[constant-key]", out)

    def test_directory(self):
        rc, out = cli(FIX)
        self.assertEqual(rc, 2)
        self.assertIn("12 file(s) read", out)

    def test_only_plain_format(self):
        self.assertEqual(cli("--format", "plain", os.path.join(FIX, "01_clean_pip.yml"))[0], 0)
        self.assertEqual(cli("--format", "json", os.path.join(FIX, "01_clean_pip.yml"))[0], 2)

    def test_non_utf8(self):
        d = os.path.join(os.environ.get("TMPDIR", "."), "cachelint_bad.yml")
        with open(d, "wb") as fh:
            fh.write(b"a: \xff\xfe\n")
        try:
            self.assertEqual(cli(d)[0], 2)
        finally:
            os.remove(d)


if __name__ == "__main__":
    unittest.main()
