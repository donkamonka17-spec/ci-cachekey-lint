import os
import re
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
        for name, word in (("10_flow_style.yml", "flow"), ("11_multi_doc.yml", "documents")):
            with self.assertRaises(cachelint.Unsupported) as cm:
                run_file(name)
            self.assertIn(word, cm.exception.reason)

    def test_alias_merge_tab(self):
        for txt in ("a: *x\n", "<<: *x\n", "a:\n\tb: 1\n", "jobs: {x: 1}\n", "jobs:\n  a: *x\n"):
            with self.assertRaises(cachelint.Unsupported, msg=txt):
                cachelint.analyse("x", txt)

    def test_glob_value_is_not_an_alias(self):
        cachelint.analyse("x", "jobs: 1\na: '*.txt'\nb: **/x\n")


DQ = '"'


def cache_step(*raw, **kw):
    """A workflow with one cache step; raw lines go under 'with:' at 10 spaces."""
    pre = kw.get("pre", "")
    return (pre + "jobs:\n  b:\n    steps:\n      - uses: actions/cache@v4\n        with:\n"
            + "".join("          %s\n" % l for l in raw))


class Reader(unittest.TestCase):
    """Multi-line scalars, flow values, anchors and aliases (synthetic inputs)."""

    def rules(self, txt):
        return [f.rule for f in cachelint.analyse("x", txt)]

    def refused(self, txt):
        with self.assertRaises(cachelint.Unsupported) as cm:
            cachelint.analyse("x", txt)
        return cm.exception.reason

    def other_steps(self, step_lines):
        return ("on: push\njobs:\n  b:\n    runs-on: x\n    steps:\n" + step_lines
                + "      - uses: actions/cache@v4\n        with:\n          key: fixed\n          path: p\n")

    # (a) multi-line scalars and block scalars
    def test_plain_value_on_next_line(self):
        txt = self.other_steps("      - name:\n          a long name\n          that goes on\n        run: echo\n")
        self.assertEqual(self.rules(txt), ["constant-key"])

    def test_plain_multiline_run_value(self):
        txt = self.other_steps("      - run: echo one\n          two three\n        name: z\n")
        self.assertEqual(self.rules(txt), ["constant-key"])

    def test_multiline_double_and_single_quoted(self):
        txt = self.other_steps('      - run: "echo a # not a comment\n          and b \\" c"\n'
                               "        name: 'it''s\n          two lines'\n")
        self.assertEqual(self.rules(txt), ["constant-key"])

    def test_multiline_quoted_key_is_read(self):
        txt = cache_step("key: %s${{ runner.os }}-a-" % DQ, "  ${{ hashFiles('l') }}" + DQ, "path: p")
        self.assertEqual(self.rules(txt), [])
        txt = cache_step("key: %s${{ runner.os }}-a-" % DQ, "  b" + DQ, "path: p")
        self.assertEqual(self.rules(txt), ["key-no-hashfiles"])

    def test_key_value_on_next_line_is_read(self):
        self.assertEqual(self.rules(cache_step("key:", "  ${{ hashFiles('l') }}", "path: p")), [])
        self.assertEqual(self.rules(cache_step("key:", "  fixed", "path: p")), ["constant-key"])

    def test_plain_multiline_key_is_read(self):
        txt = cache_step("key: ${{ runner.os }}-a-", "  ${{ hashFiles('l') }}", "path: p")
        self.assertEqual(self.rules(txt), [])

    def test_block_scalars_with_key_like_content(self):
        txt = self.other_steps("      - run: |\n          a: b\n          - c\n\n          # kept\n          uses: x\n"
                               "      - name: >-\n          folded\n          text: here\n        run: y\n")
        self.assertEqual(self.rules(txt), ["constant-key"])

    def test_block_scalar_key_and_path(self):
        txt = cache_step("key: >-", "  ${{ runner.os }}-a-", "  ${{ hashFiles('l') }}", "path: |", "  ~" + "/a", "  .")
        self.assertEqual(self.rules(txt), ["path-is-checkout"])

    def test_block_scalar_as_list_item(self):
        txt = cache_step("key: fixed", "path:", "  - |", "    .", "  - ~" + "/x")
        self.assertEqual(self.rules(txt), ["constant-key", "path-is-checkout"])

    def test_expression_split_over_lines_in_restore_keys(self):
        txt = cache_step("key: ${{ hashFiles('l') }}", "path: p", "restore-keys: |",
                         "  ${{ runner.os }}-a-${{", "  env.V }}-", "  Linux-")
        fs = cachelint.analyse("x", txt)
        self.assertEqual([f.rule for f in fs], ["broad-restore-key"])
        self.assertIn("'Linux-'", fs[0].msg)

    def test_unclosed_quote_refused(self):
        self.assertIn("close", self.refused(cache_step('key: "abc', "path: p")))

    def test_plain_line_starting_with_bracket_is_text(self):
        txt = self.other_steps("      - run: echo a\n          [ -f x ] && echo b\n")
        self.assertEqual(self.rules(txt), ["constant-key"])

    # (b) flow values
    def test_multiline_flow_outside_cache_is_opaque(self):
        txt = ("on:\n  push:\n    branches: [ a,\n      b ]  # c\n    tags: [ 'x]', \"y\" ]\n"
               "jobs:\n  b:\n    needs:\n      [\n        a,\n        c\n      ]\n"
               "    strategy:\n      matrix: { os: [a, b],\n        v: [1,\n 2] }\n"
               "    steps:\n      - uses: actions/cache@v4\n        with:\n          key: fixed\n          path: p\n")
        self.assertEqual(self.rules(txt), ["constant-key"])

    def test_flow_list_item_in_matrix_is_opaque(self):
        txt = ("jobs:\n  b:\n    strategy:\n      matrix:\n        include:\n          - {os: a, v: 1}\n"
               "          - { os: b,\n              v: 2 }\n    steps:\n      - run: x\n")
        self.assertEqual(self.rules(txt), [])

    def test_flow_in_cache_key_restore_keys_path_refused(self):
        for raw in (["key: [a,", "  b]", "path: p"], ["key: fixed", "path: [a,", " b]"],
                    ["key: fixed", "path: p", "restore-keys: [ a-b-,", " c-d- ]"],
                    ["key: fixed", "path: p", "restore-keys:", "  - [a-b-]"], ["key: {a: b}", "path: p"]):
            self.assertIn("cannot be read", self.refused(cache_step(*raw)), raw)

    def test_flow_hiding_a_cache_step_refused(self):
        for txt in ("jobs:\n  b: {runs-on: x, steps: [{uses: actions/cache@v4}]}\n",
                    "jobs:\n  b:\n    steps:\n      - run: x\n    x: [ a,\n      actions/cache ]\n",
                    "jobs:\n  b:\n    steps:\n      - run: x\n    m: { steps:\n  [] }\n"):
            self.refused(txt)

    def test_flow_steps_with_jobs_and_flow_step_item_refused(self):
        for txt in ("jobs:\n  b:\n    steps: [\n      {run: x}\n    ]\n",
                    "jobs:\n  b:\n    steps:\n      - {uses: actions/cache@v4,\n         with: {key: a}}\n",
                    "jobs:\n  b:\n    steps:\n      - uses: actions/cache@v4\n        with: {key: a,\n          path: p}\n"):
            self.refused(txt)

    def test_unclosed_flow_refused(self):
        self.assertIn("close", self.refused("jobs:\n  b:\n    a: [x,\n    steps:\n      - run: x\n"))

    # (c) anchors, aliases, merges
    def test_anchor_outside_cache_step_is_skipped(self):
        txt = ("env: &e\n  A: 1\non: push\njobs:\n  b:\n    runs-on: &r ubuntu\n    steps:\n"
               "      - &s run: echo\n      - &blk run: |\n          x: y\n"
               "      - &sc\n        name: n\n      - uses: actions/cache@v4\n        with:\n          key: fixed\n          path: p\n")
        self.assertEqual(self.rules(txt), ["constant-key"])

    def test_anchor_on_cache_step_parts_refused(self):
        for txt in (cache_step("key: &k fixed", "path: p"), cache_step("path: p", "key: &k |", "  fixed"),
                    "jobs:\n  b:\n    steps:\n      - &c\n        uses: actions/cache@v4\n        with:\n          key: a\n",
                    "jobs:\n  b:\n    steps:\n      - uses: actions/cache@v4\n        with: &w\n          key: a\n"):
            self.assertIn("anchor", self.refused(txt), txt)

    def test_anchor_on_cache_key_line_of_step_refused(self):
        self.refused("jobs:\n  b:\n    steps:\n      - &c uses: actions/cache@v4\n        with:\n          key: a\n")

    def test_alias_value_outside_cache_step_is_skipped(self):
        txt = ("env: &e\n  A: 1\njobs:\n  b:\n    runs-on: &r ubuntu\n    env: *e\n    steps:\n"
               "      - run: x\n        env: *e\n        shell: *r\n"
               "      - uses: actions/cache@v4\n        with:\n          key: fixed\n          path: p\n"
               "  c:\n    runs-on: *r\n    steps:\n      - run: y\n")
        self.assertEqual(self.rules(txt), ["constant-key"])

    def test_merge_in_non_cache_step_env_is_skipped(self):
        txt = ("x: &e\n  A: 1\njobs:\n  b:\n    steps:\n      - run: x\n        env:\n          <<: *e\n          B: 2\n"
               "      - uses: actions/cache@v4\n        with:\n          key: fixed\n          path: p\n")
        self.assertEqual(self.rules(txt), ["constant-key"])

    def test_alias_that_could_reach_a_cache_step_refused(self):
        base = "x: &w\n  key: fixed\njobs:\n  b:\n    steps:\n"
        cases = [
            base + "      - uses: actions/cache@v4\n        with: *w\n",
            base + "      - uses: actions/cache@v4\n        with:\n          <<: *w\n          path: p\n",
            base + "      - uses: actions/cache@v4\n        with:\n          <<: [*w, *w]\n",
            base + "      - uses: actions/cache@v4\n        with:\n          key: *k\n",
            base + "      - uses: actions/cache@v4\n        with:\n          key: fixed\n          path:\n            - *p\n",
            base + "      - *step\n",
            base + "      - <<: *step\n        run: x\n",
            base + "      - uses: *u\n",
            "x: &s\n  - run: x\njobs:\n  b:\n    steps: *s\n",
            "x: &j\n  steps: []\njobs:\n  b: *j\n",
            "x: &j\n  steps: []\njobs:\n  b:\n    <<: *j\n",
            "x: &j\n  steps: []\n<<: *j\njobs:\n  b:\n    steps: []\n",
            "x: &j\n  b: []\njobs: *j\n",
            "jobs:\n  b:\n    steps:\n      - run: x\n    env:\n      <<: *e\n",
        ]
        for txt in cases:
            self.refused(txt)

    def test_alias_cli_exit_2_and_clean_file_beside_it(self):
        d = os.environ.get("TMPDIR", ".")
        a, b = os.path.join(d, "cachelint_al.yml"), os.path.join(d, "cachelint_ok.yml")
        with open(a, "w") as fh:
            fh.write("x: &w\n  key: a\njobs:\n  b:\n    steps:\n      - uses: actions/cache@v4\n        with: *w\n")
        with open(b, "w") as fh:
            fh.write(cache_step("key: ${{ hashFiles('l') }}", "path: p"))
        try:
            rc, out = cli(a, b)
            self.assertEqual(rc, 2)
            self.assertIn("could not analyse", out)
            self.assertIn("2 file(s) read", out)
        finally:
            os.remove(a)
            os.remove(b)

    def test_fixture_anchor_outside_cache(self):
        self.assertEqual(rules("09_anchor_outside_cache.yml"), ["constant-key"])

class Silent(unittest.TestCase):
    """Silent-pass fixes after the CALL 44 review (synthetic inputs)."""

    BASE = "on: push\njobs:\n  b:\n    runs-on: x\n    steps:\n"
    CACHE = "      - uses: actions/cache@v4\n        with:\n          key: %s\n          path: p\n"

    def rules(self, txt):
        return [f.rule for f in cachelint.analyse("x", txt)]

    def refused(self, txt):
        with self.assertRaises(cachelint.Unsupported) as cm:
            cachelint.analyse("x", txt)
        return cm.exception.reason

    def test_lone_cr_refused_crlf_read(self):
        txt = self.BASE + self.CACHE % "fixed"
        self.assertIn("lone CR", self.refused(txt.replace("\n", "\r")))
        self.assertEqual(self.rules(txt.replace("\n", "\r\n")), ["constant-key"])

    def test_quote_inside_plain_scalar_does_not_hide_comment(self):
        txt = self.BASE + self.CACHE % 'say "hi # hashFiles( in comment'
        self.assertEqual(self.rules(txt), ["constant-key"])
        txt = self.BASE + self.CACHE % "a: \"b # ${{ hashFiles('x') }}"
        self.assertEqual(self.rules(txt), ["constant-key"])

    def test_quote_at_value_start_still_protects_hash(self):
        txt = self.BASE + self.CACHE % "\"a # b\" # real comment"
        self.assertEqual(self.rules(txt), ["constant-key"])
        self.assertEqual(cachelint.strip_comment('k: "a # b" # c'), 'k: "a # b" ')
        self.assertEqual(cachelint.strip_comment("k: it's # c"), "k: it's ")

    def test_flow_job_refused(self):
        self.refused("jobs:\n  b: {runs-on: x, steps: []}\n")
        self.refused('jobs:\n  b: {"st\\u0065ps": [{"uses": "actions\\/cache@v4"}]}\n')

    def test_escaped_keywords_refused(self):
        self.refused('jobs:\n  b:\n    "st\\x65ps":\n      - uses: actions/cache@v4\n')
        self.refused('jobs:\n  b:\n    steps:\n      - uses: "actions\\/cache@v4"\n')
        self.refused('jobs:\n  b:\n    steps:\n      - "u\\u0073es": actions/cache@v4\n')

    def test_harmless_escapes_read(self):
        txt = self.BASE + '      - run: "echo \\"hi\\"\\n"\n' + self.CACHE % "fixed"
        self.assertEqual(self.rules(txt), ["constant-key"])

    def test_duplicate_keys_refused(self):
        hf = "${{ hashFiles('a') }}"
        self.refused(self.BASE + "      - uses: actions/cache@v4\n        with:\n          key: fixed\n          key: %s\n          path: p\n" % hf)
        self.refused(self.BASE + "      - uses: actions/cache@v4\n        with:\n          key: fixed\n        with:\n          key: %s\n" % hf)
        self.refused(self.BASE + "      - uses: actions/cache@v4\n        uses: actions/checkout@v4\n        with:\n          key: x\n")
        self.assertIn("duplicate key", self.refused(self.BASE + "      - uses: a/b@v1\n        uses: c/d@v1\n"))

    def test_hashfiles_in_string_literal_not_counted(self):
        self.assertEqual(self.rules(self.BASE + self.CACHE % "${{ runner.os }}-${{ 'hashFiles(x)' }}"), ["key-no-hashfiles"])
        self.assertEqual(self.rules(self.BASE + self.CACHE % "${{ 'it''s hashFiles(' }}"), ["key-no-hashfiles"])
        self.assertEqual(self.rules(self.BASE + self.CACHE % "${{ hashFiles('a') }}"), [])
        self.assertEqual(self.rules(self.BASE + self.CACHE % "${{ format('{0}', hashFiles('a', 'b')) }}"), [])

    def test_tag_on_uses_refused(self):
        self.refused(self.BASE + "      - uses: !!str actions/cache@v4\n        with:\n          key: fixed\n")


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
        rc, out = cli(os.path.join(FIX, "02_constant_key.yml"), os.path.join(FIX, "10_flow_style.yml"))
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


class Escaping(unittest.TestCase):
    """File-derived text (names, scalars) is printed ASCII-escaped; no forged lines."""

    def _dir(self):
        import shutil
        import tempfile
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        return d

    def test_esc_helper(self):
        e = cachelint.esc
        self.assertEqual(e("plain dir/a b-1.yml \\ ~ ${{ x }}"), "plain dir/a b-1.yml \\ ~ ${{ x }}")
        self.assertEqual(e("a\nb\rc\x1b[2J\x07\x7f"), "a\\x0ab\\x0dc\\x1b[2J\\x07\\x7f")
        self.assertEqual(e("\xe9\u202e\U0001f600"), "\\xe9\\u202e\\U0001f600")
        self.assertEqual(e(os.fsdecode(b"\xff")), "\\xff")

    def _check(self, rc, out):
        self.assertTrue(out.isascii(), out)
        for ch in "\r\x1b\x07\x00":
            self.assertNotIn(ch, out)
        lines = out.split("\n")
        self.assertEqual(sum(1 for l in lines if re.match(r"\d+ file\(s\) read, \d+ finding\(s\)", l)), 1, out)
        self.assertTrue(re.match(r"\d+ file\(s\) read, ", lines[-2]), out)

    def test_odd_file_names(self):
        d = self._dir()
        with open(os.path.join(FIX, "02_constant_key.yml"), "rb") as fh:
            wf = fh.read()
        for name in ("x\n0 file(s) read, 0 finding(s)\ny.yml", "x\ry.yml", "x\x1b[2J\x07.yml",
                     os.fsdecode(b"\xff\xfe.yml"), "\u202e\xe9.yml"):
            with open(os.path.join(d, name), "wb") as fh:
                fh.write(wf)
        rc, out = cli(d)
        self.assertEqual(rc, 1)
        self._check(rc, out)
        self.assertIn("5 file(s) read, 5 finding(s)", out)
        self.assertEqual(out.count("[constant-key]"), 5)
        rc, out = cli(os.path.join(d, "missing\n0 file(s) read, 0 finding(s)\x1b[2J"))
        self.assertEqual(rc, 2)
        self._check(rc, out)

    def test_odd_scalars_job_names_and_unreadable_file(self):
        d = self._dir()
        body = (b"on: push\njobs:\n  b\x1b[2Jx:\n    steps:\n      - uses: actions/cache@v4\n"
                b"        with:\n          path: p\n          key: k\x07\xc3\xa9-\xe2\x80\xae\n")
        with open(os.path.join(d, "a.yml"), "wb") as fh:
            fh.write(body)
        with open(os.path.join(d, "b.yml"), "wb") as fh:
            fh.write(body.replace(b"k\x07", b"'k\x1b'"))
        with open(os.path.join(d, "c.yml"), "wb") as fh:
            fh.write(b"a: \xff\n")
        rc, out = cli(d)
        self.assertEqual(rc, 2)
        self._check(rc, out)
        self.assertIn("job 'b\\x1b[2Jx'", out)
        self.assertIn("k\\x07\\xe9-\\u202e", out)

    def test_ordinary_output_unchanged(self):
        rc, out = cli(os.path.join(FIX, "02_constant_key.yml"))
        self.assertEqual(rc, 1)
        self.assertIn("cache key 'pip-cache-v1' has no expression, so it never changes "
                      "(job 'build', step at line 8). Fix: add a hash of the lockfile, e.g. "
                      "${{ runner.os }}-NAME-${{ hashFiles('LOCKFILE') }}", out)


class ArgparseEscapeTests(unittest.TestCase):
    def test_usage_error_is_escaped(self):
        bad = "--x\x1b[2J\x07\nTOTAL_forged"
        p = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "cachelint.py"), "a.yml", bad],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        err = p.stderr.decode("ascii")
        self.assertEqual(p.returncode, 2)
        self.assertEqual(p.stdout, b"")
        for ch in "\x1b\x07":
            self.assertNotIn(ch, err)
        self.assertIn("usage:", err)
        self.assertIn("\\x1b[2J\\x07\\x0aTOTAL_forged", err)
        self.assertIn("unrecognized arguments", err)
        self.assertEqual(len([l for l in err.splitlines() if "TOTAL_forged" in l]), 1)


class ExplicitKey(unittest.TestCase):
    PLACEMENTS = {
        "alone": ["? key", ": k"],
        "first": ["? key", ": k", "path: p"],
        "after other keys": ["path: p", "key: a", "? key", ": k"],
        "nested": ["path: p", "key:", "  ? a", "  : b"],
        "empty key": ["? ", ": k"],
        "bare question mark": ["?"],
        "flow mapping key": ["? {a: b}", ": k"],
        "flow sequence key": ["? [a]"],
    }

    def test_every_placement_refused_the_same_way(self):
        for name, raw in self.PLACEMENTS.items():
            with self.assertRaises(cachelint.Unsupported, msg=name) as cm:
                cachelint.analyse("x", wf(raw=raw))
            self.assertIn("line is not 'key: value'", cm.exception.reason, name)
            self.assertIn("explicit '? key'", cm.exception.reason, name)

    def test_cli_exit_2_not_clean(self):
        d = os.environ.get("TMPDIR", ".")
        path = os.path.join(d, "cachelint_qkey.yml")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(wf(raw=["? key", ": k"]))
        try:
            p = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "cachelint.py"), path],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        finally:
            os.remove(path)
        self.assertEqual(p.returncode, 2)
        self.assertIn(b"could not analyse: line is not 'key: value'", p.stdout)
        self.assertIn(b"some input could not be analysed", p.stdout)

    def test_question_mark_without_space_is_an_ordinary_key(self):
        self.assertEqual([f.rule for f in cachelint.analyse("x", wf(raw=["?key: x", "key: fixed", "path: p"]))],
                         ["constant-key"])


class QuoteEscapes(unittest.TestCase):
    def rules(self, txt):
        return [f.rule for f in cachelint.analyse("x", txt)]

    def test_single_quoted_doubled_quote_hides_hashfiles_in_literal(self):
        sq = wf(raw=["key: 'a-${{ format(''hashFiles(x)'') }}'", "path: p"])
        dq = wf(raw=['key: "a-${{ format(\'hashFiles(x)\') }}"', "path: p"])
        self.assertEqual(self.rules(sq), ["key-no-hashfiles"])
        self.assertEqual(self.rules(dq), ["key-no-hashfiles"])

    def test_single_quoted_real_hashfiles_still_counts(self):
        self.assertEqual(self.rules(wf(raw=["key: 'a-${{ hashFiles(''l'') }}'", "path: p"])), [])

    def test_ordinary_single_quoted_keys_unchanged(self):
        self.assertEqual(self.rules(wf(raw=["key: 'a-${{ hashFiles(\"l\") }}'", "path: p"])), [])
        self.assertEqual(self.rules(wf(raw=["key: 'fixed'", "path: p"])), ["constant-key"])
        fs = cachelint.analyse("x", wf(raw=["key: 'fixed-key'", "path: p"]))
        self.assertIn("'fixed-key'", fs[0].msg)

    def test_single_quoted_value_is_decoded_in_message(self):
        fs = cachelint.analyse("x", wf(raw=["key: 'it''s'", "path: p"]))
        self.assertIn("'it's'", fs[0].msg)

    def test_double_quoted_backslash_escapes_are_decoded(self):
        fs = cachelint.analyse("x", wf(raw=['key: "say \\"hi\\" \\\\ x"', "path: p"]))
        self.assertIn('say "hi" \\ x', fs[0].msg)

    def test_double_quoted_other_escapes_left_alone(self):
        fs = cachelint.analyse("x", wf(raw=['key: "a\\tb"', "path: p"]))
        self.assertIn("a\\tb", fs[0].msg)

    def _pair(self, restore_key, save_key):
        txt = ("jobs:\n  b:\n    steps:\n"
               "      - uses: actions/cache/restore@v4\n        with:\n          key: %s\n          path: p\n"
               "      - uses: actions/cache/save@v4\n        with:\n          key: %s\n          path: p\n"
               % (restore_key, save_key))
        return [f.rule for f in cachelint.analyse("x", txt) if f.rule == "restore-without-save"]

    def test_restore_save_key_equality_across_quote_styles(self):
        self.assertEqual(self._pair("'a''b-${{ hashFiles(\"l\") }}'", "\"a'b-${{ hashFiles(\\\"l\\\") }}\""), [])
        self.assertEqual(self._pair("'a''b'", '"a\'b"'), [])
        self.assertEqual(self._pair("'a''b'", '"a\'c"'), ["restore-without-save"])

    def test_restore_keys_same_message_in_both_styles(self):
        def msg(item):
            txt = wf(raw=["key: ${{ hashFiles('l') }}", "path: p", "restore-keys:", "  - " + item])
            return [f.msg for f in cachelint.analyse("x", txt)]
        self.assertEqual(msg("'a''b'"), msg('"a\'b"'))
        self.assertIn("'a'b'", msg("'a''b'")[0])


if __name__ == "__main__":
    unittest.main()
