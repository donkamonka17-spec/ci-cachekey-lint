#!/usr/bin/env python3
"""ci-cachekey-lint: read-only lint of actions/cache steps in workflow files.

Python standard library only. Reads files; writes nothing. It uses its own small
line-based reader for a subset of block-style YAML (see README, "What it does not
cover"). A file it cannot read faithfully is reported as "could not analyse" and
never counted as clean.

Exit codes: 0 no findings, 1 findings, 2 bad input or a file that could not be
analysed (2 wins over 1).
"""
import argparse
import os
import re
import sys

__version__ = "0.1.0"


class Unsupported(Exception):
    def __init__(self, line, reason):
        Exception.__init__(self, reason)
        self.line = line
        self.reason = reason


# ---------------------------------------------------------------- tokenizer

class Entry(object):
    __slots__ = ("indent", "text", "no", "block")

    def __init__(self, indent, text, no, block=None):
        self.indent = indent
        self.text = text
        self.no = no
        self.block = block  # str for a block scalar (| or >) started on this line


def strip_comment(s):
    """Remove a trailing ' #...' comment that is outside quotes."""
    quote = None
    for i, ch in enumerate(s):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            # a quote opens a quoted scalar only at the start of a token
            if i == 0 or s[i - 1] in " \t:[{,-":
                quote = ch
        elif ch == "#" and (i == 0 or s[i - 1] in " \t"):
            return s[:i]
    return s


BLOCK_START = re.compile(r"^(?P<pre>(?:- +)*)(?P<key>[^\s#][^:]*?)\s*:\s+[|>][-+0-9]*\s*$")


MAX_LINE = 10000  # longer lines are refused: nested "- - - ..." scanning is quadratic


def tokenize(text):
    lines = text.split("\n")
    for k, ln in enumerate(lines):
        if len(ln) > MAX_LINE:
            raise Unsupported(k + 1, "line longer than %d characters" % MAX_LINE)
    entries = []
    docs = 0
    seen_content = False
    i = 0
    n = len(lines)
    while i < n:
        raw = lines[i].rstrip("\r")
        no = i + 1
        i += 1
        if "\t" in raw[: len(raw) - len(raw.lstrip(" \t"))]:
            raise Unsupported(no, "tab in indentation")
        body = strip_comment(raw).rstrip()
        if not body.strip():
            continue
        indent = len(body) - len(body.lstrip(" "))
        t = body.strip()
        if t.startswith("%") and not seen_content:
            continue
        if t == "---" or t.startswith("--- ") or t == "...":
            if seen_content:
                raise Unsupported(no, "multiple YAML documents in one file")
            continue
        seen_content = True
        m = BLOCK_START.match(t)
        if m:
            keycol = indent + len(m.group("pre"))
            parts = []
            while i < n:
                nxt = lines[i].rstrip("\r")
                if not nxt.strip():
                    parts.append("")
                    i += 1
                    continue
                ind = len(nxt) - len(nxt.lstrip(" "))
                if ind <= keycol:
                    break
                parts.append(nxt.strip())
                i += 1
            while parts and parts[-1] == "":
                parts.pop()
            entries.append(Entry(indent, re.sub(r"\s*:\s+[|>][-+0-9]*\s*$", ":", t),
                                 no, "\n".join(parts)))
            continue
        entries.append(Entry(indent, t, no))
    return entries


# ------------------------------------------------------------------- parser

KEY_RE = re.compile(r"""^(?P<k>"[^"]*"|'[^']*'|[^\s'"\[\]{}&*!|>%@`,#-][^:]*?|-[^\s:][^:]*?)\s*:(?:\s+(?P<v>.*))?$""")
ANCHOR_RE = re.compile(r"^[&*][A-Za-z0-9_-]+(\s|$)")
FLOW_KEYS = ("steps", "with", "jobs")


def unquote(s):
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1]
    return s


def check_scalar(s, no, key=None):
    if s.startswith(("'", '"')):
        return
    if ANCHOR_RE.match(s):
        raise Unsupported(no, "anchor or alias (%s)" % s.split()[0])
    if key in FLOW_KEYS and s[:1] in "{[":
        raise Unsupported(no, "flow style (inline { } or [ ]) for '%s'" % key)


class Parser(object):
    def __init__(self, entries):
        self.e = entries
        self.n = len(entries)

    def parse(self):
        if not self.e:
            return {}
        node, i = self.node(0, self.e[0].indent)
        if i < self.n:
            raise Unsupported(self.e[i].no, "unexpected indentation")
        return node

    def is_dash(self, ent):
        return ent.text == "-" or ent.text.startswith("- ")

    def node(self, i, indent):
        ent = self.e[i]
        if self.is_dash(ent):
            return self.seq(i, indent)
        return self.map(i, indent)

    def seq(self, i, indent):
        out = []
        while i < self.n and self.e[i].indent == indent and self.is_dash(self.e[i]):
            ent = self.e[i]
            rest = ent.text[1:].lstrip()
            offset = len(ent.text) - len(rest)
            if not rest:
                if i + 1 < self.n and self.e[i + 1].indent > indent:
                    val, i = self.node(i + 1, self.e[i + 1].indent)
                else:
                    val, i = "", i + 1
                out.append((val, ent.no))
                continue
            if rest[0] == "{":
                raise Unsupported(ent.no, "flow style mapping in a list item")
            check_scalar(rest, ent.no)
            if KEY_RE.match(rest) and not rest.startswith(("'", '"')) or \
                    (rest[0] in "\"'" and KEY_RE.match(rest)):
                self.e[i] = Entry(indent + offset, rest, ent.no, ent.block)
                val, i = self.map(i, indent + offset)
            elif rest[0] == "-" and (rest == "-" or rest.startswith("- ")):
                self.e[i] = Entry(indent + offset, rest, ent.no, ent.block)
                val, i = self.seq(i, indent + offset)
            else:
                val, i = self.plain(rest, ent.no, i + 1, indent)
            out.append((val, ent.no))
        return out, i

    def plain(self, text, no, i, indent):
        """A scalar, plus continuation lines indented deeper than its parent."""
        val = unquote(text)
        while i < self.n and self.e[i].indent > indent and not self.is_dash(self.e[i]) \
                and not KEY_RE.match(self.e[i].text):
            val += " " + self.e[i].text
            i += 1
        return val, i

    def map(self, i, indent):
        out = {}
        while i < self.n and self.e[i].indent == indent and not self.is_dash(self.e[i]):
            ent = self.e[i]
            if ent.text.startswith("<<"):
                raise Unsupported(ent.no, "merge key '<<'")
            m = KEY_RE.match(ent.text)
            if not m:
                raise Unsupported(ent.no, "line is not 'key: value'")
            key = unquote(m.group("k"))
            v = m.group("v")
            if ent.block is not None:
                out[key] = (ent.block, ent.no)
                i += 1
            elif v is not None and v.strip():
                check_scalar(v.strip(), ent.no, key)
                val, i = self.plain(v.strip(), ent.no, i + 1, indent)
                out[key] = (val, ent.no)
            else:
                nxt = self.e[i + 1] if i + 1 < self.n else None
                if nxt is not None and nxt.indent > indent:
                    val, i = self.node(i + 1, nxt.indent)
                elif nxt is not None and nxt.indent == indent and self.is_dash(nxt):
                    val, i = self.seq(i + 1, indent)
                else:
                    val, i = "", i + 1
                out[key] = (val, ent.no)
        return out, i


# ----------------------------------------------------------------- analysis

CACHE_RE = re.compile(r"^actions/cache(?:/(?P<sub>restore|save))?(?:@\S*)?$", re.I)
CHECKOUT_RE = re.compile(r"^actions/checkout(?:@\S*)?$", re.I)


class Finding(object):
    def __init__(self, path, line, rule, msg, fix):
        self.path, self.line, self.rule, self.msg, self.fix = path, line, rule, msg, fix

    def __str__(self):
        return "%s:%d: [%s] %s. Fix: %s" % (self.path, self.line, self.rule, self.msg, self.fix)


def sval(m, key, lines_ok=False):
    """String value of a key. A YAML list of plain strings is joined by newlines when
    lines_ok (restore-keys, path); any other non-string value is refused, never ignored."""
    v = m.get(key)
    if v is None:
        return None, None
    if isinstance(v[0], str):
        return v[0], v[1]
    if lines_ok and isinstance(v[0], list) and all(isinstance(x, str) for x, _ in v[0]):
        return "\n".join(x for x, _ in v[0]), v[1]
    raise Unsupported(v[1], "'%s' is not a plain string or (for restore-keys, path) a list of strings" % key)


def hash_in_expr(s):
    return any(re.search(r"hashFiles\(", e, re.I) for e in re.findall(r"\$\{\{.*?\}\}", s, re.S))


def squash(s):
    return re.sub(r"\s+", " ", s).strip()


def segments(prefix):
    p = re.sub(r"\$\{\{.*?\}\}", "X", prefix)
    return [s for s in p.split("-") if s != ""]


def normpath(p):
    p = re.sub(r"\s+", "", p.strip().strip("\"'"))
    while p.startswith("./"):
        p = p[2:]
    p = p.rstrip("/")
    return p if p else "."


WORKSPACE_FORMS = {".", "*", "**", "${{github.workspace}}", "$GITHUB_WORKSPACE", "${GITHUB_WORKSPACE}"}


def lint_steps(path, steps, job, findings, saved_keys):
    checkout_dirs = set()
    for item, _ in steps:
        if not isinstance(item, dict):
            continue
        uses, _ = sval(item, "uses")
        if uses and CHECKOUT_RE.match(uses.strip()):
            w = item.get("with")
            d = ""
            if w and isinstance(w[0], dict):
                d, _ = sval(w[0], "path")
                d = d or ""
            if "${{" not in d:
                checkout_dirs.add(normpath(d) if d else ".")
    for item, no in steps:
        if not isinstance(item, dict):
            continue
        uses, uno = sval(item, "uses")
        m = CACHE_RE.match(uses.strip()) if uses else None
        if not m:
            continue
        sub = (m.group("sub") or "").lower() or None
        w = item.get("with")
        w = w[0] if w and isinstance(w[0], dict) else {}
        key, kno = sval(w, "key")
        where = "job '%s', step at line %d" % (job, uno)
        if key is not None:
            k = squash(key)
            if "${{" not in k:
                findings.append(Finding(path, kno, "constant-key",
                                        "cache key '%s' has no expression, so it never changes (%s)" % (k, where),
                                        "add a hash of the lockfile, e.g. ${{ runner.os }}-NAME-${{ hashFiles('LOCKFILE') }}"))
            elif not hash_in_expr(k):
                findings.append(Finding(path, kno, "key-no-hashfiles",
                                        "cache key '%s' has no hashFiles() expression (%s)" % (k, where),
                                        "include hashFiles('LOCKFILE') so the cache changes when dependencies change"))
        rk, rkno = sval(w, "restore-keys", True)
        if rk is not None and sub != "save":
            for line in rk.split("\n"):
                line = squash(line)
                if line and len(segments(line)) <= 1:
                    findings.append(Finding(path, rkno, "broad-restore-key",
                                            "restore-keys prefix '%s' has one segment and matches almost any key (%s)" % (line, where),
                                            "lengthen it to at least two segments, e.g. ${{ runner.os }}-NAME-"))
        cp, cpno = sval(w, "path", True)
        if cp is not None:
            for line in cp.split("\n"):
                line = line.strip()
                if not line or line.startswith("!"):
                    continue
                norm = normpath(line)
                if norm in WORKSPACE_FORMS or norm in checkout_dirs:
                    findings.append(Finding(path, cpno, "path-is-checkout",
                                            "cache path '%s' is the checkout directory (%s)" % (line, where),
                                            "cache only the dependency or build folder, not the whole checkout"))
        if sub == "restore" and key is not None:
            findings.append(("restore", squash(key), Finding(
                path, kno, "restore-without-save",
                "actions/cache/restore with key '%s' has no actions/cache/save with the same key in this file (%s)" % (squash(key), where),
                "add an actions/cache/save step with the same key, or use actions/cache, or ignore this if another workflow saves it")))
        if sub == "save" and key is not None:
            saved_keys.add(squash(key))


def walk(node, job, path, findings, saved_keys):
    if isinstance(node, dict):
        for k, (v, _) in node.items():
            if k == "jobs" and isinstance(v, dict):
                for jid, (jv, _) in v.items():
                    walk(jv, jid, path, findings, saved_keys)
            elif k == "steps" and isinstance(v, list):
                lint_steps(path, v, job, findings, saved_keys)
            else:
                walk(v, job, path, findings, saved_keys)
    elif isinstance(node, list):
        for v, _ in node:
            walk(v, job, path, findings, saved_keys)


def has_jobs(node):
    if isinstance(node, dict):
        return "jobs" in node or "steps" in node or any(has_jobs(v) for v, _ in node.values())
    if isinstance(node, list):
        return any(has_jobs(v) for v, _ in node)
    return False


def analyse(path, text):
    """Return the list of Findings for one file; raise Unsupported if unreadable."""
    tree = Parser(tokenize(text)).parse()
    raw = []
    saved = set()
    if not has_jobs(tree):
        raise Unsupported(1, "no jobs: no 'jobs' or 'steps' key found")
    walk(tree, "?", path, raw, saved)
    out = []
    for f in raw:
        if isinstance(f, tuple):
            if f[1] in saved:
                continue
            f = f[2]
        out.append(f)
    out.sort(key=lambda f: (f.line, f.rule))
    return out


# ---------------------------------------------------------------------- CLI

def collect(args):
    files, bad = [], []
    for a in args:
        if os.path.isdir(a):
            names = sorted(x for x in os.listdir(a) if x.endswith((".yml", ".yaml")))
            if not names:
                bad.append("%s: no .yml or .yaml files in this directory" % a)
            files.extend(os.path.join(a, x) for x in names)
        elif os.path.isfile(a):
            files.append(a)
        else:
            bad.append("%s: not found" % a)
    return files, bad


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="cachelint.py",
        description="Lint actions/cache steps in GitHub Actions workflow files (read-only).")
    ap.add_argument("paths", nargs="+", metavar="FILE_OR_DIR",
                    help="workflow files, or directories holding .yml/.yaml files")
    ap.add_argument("--format", choices=["plain"], default="plain")
    ap.add_argument("--version", action="version", version="cachelint " + __version__)
    ns = ap.parse_args(argv)
    files, bad = collect(ns.paths)
    rc = 0
    for b in bad:
        print(b)
        rc = 2
    total = 0
    for f in files:
        try:
            with open(f, "rb") as fh:
                text = fh.read().decode("utf-8")
        except (OSError, UnicodeDecodeError) as e:
            print("%s: could not read: %s" % (f, e.__class__.__name__))
            rc = 2
            continue
        try:
            found = analyse(f, text)
        except Unsupported as u:
            print("%s:%d: could not analyse: %s" % (f, u.line, u.reason))
            rc = 2
            continue
        except RecursionError:
            print("%s: could not analyse: nesting too deep" % f)
            rc = 2
            continue
        for x in found:
            print(x)
        total += len(found)
    if rc == 0 and total:
        rc = 1
    print("%d file(s) read, %d finding(s)%s" % (len(files), total,
          ", some input could not be analysed" if rc == 2 else ""))
    return rc


if __name__ == "__main__":
    sys.exit(main())
