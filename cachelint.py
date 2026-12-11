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


def esc(s):
    """Make text taken from a file name or file content safe to print on one line.

    Printable ASCII (space to tilde, backslash included) is kept as is. Every other
    character becomes a backslash escape: \\xNN for code points below 256 (and for the
    bytes Python smuggles into a name as lone surrogates), \\uNNNN above that, \\UNNNNNNNN
    beyond the BMP. Newline, CR, ESC and BEL can no longer start a fake output line or
    drive a terminal. A literal backslash is not doubled, so the mapping is not reversible."""
    out = []
    for ch in str(s):
        o = ord(ch)
        if 0x20 <= o <= 0x7E:
            out.append(ch)
        elif o < 0x100:
            out.append("\\x%02x" % o)
        elif 0xDC80 <= o <= 0xDCFF:
            out.append("\\x%02x" % (o - 0xDC00))
        elif o < 0x10000:
            out.append("\\u%04x" % o)
        else:
            out.append("\\U%08x" % o)
    return "".join(out)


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
    skip = False
    ind = len(s) - len(s.lstrip(" "))
    ks = ind  # where the key (or a bare value) starts, after indentation and any '- ' prefixes
    while True:
        m = DASH_PREFIX.match(s[ks:])
        if not m:
            break
        ks += m.end()
        ks += len(s[ks:]) - len(s[ks:].lstrip(" "))
    vs = ind + value_start(s[ind:])
    flow = s[vs:vs + 1] in ("[", "{")
    for i, ch in enumerate(s):
        if skip:
            skip = False
        elif quote:
            if ch == "\\" and quote == '"':
                skip = True
            elif ch == quote:
                quote = None
        elif ch in "\"'":
            # a quote opens a quoted scalar only at the start of a key or of a value; inside
            # a plain scalar it is just a character. Inside [ ] / { } it opens after , : [ {
            if i == ks or i == vs or (flow and i > vs and s[i - 1] in " \t:[{,"):
                quote = ch
        elif ch == "#" and (i == 0 or s[i - 1] in " \t"):
            return s[:i]
    return s


BLOCK_START = re.compile(r"^(?P<pre>(?:- +)*)(?P<key>[^\s#][^:]*?)\s*:\s+(?:&[A-Za-z0-9_-]+\s+)?[|>][-+0-9]*\s*$")
BLOCK_ITEM = re.compile(r"^(?P<pre>(?:- +)+)(?:&[A-Za-z0-9_-]+\s+)?[|>][-+0-9]*\s*$")
BLOCK_TAIL = re.compile(r"\s+[|>][-+0-9]*\s*$")
KEY_PREFIX = re.compile(r"""^(?:"[^"]*"|'[^']*'|[^\s'"\[\]{}&*!|>%@`,#-][^:]*?|-[^\s:][^:]*?)\s*:(?:\s+|$)""")
DASH_PREFIX = re.compile(r"^-(?:\s+|$)")
ANCHOR_PREFIX = re.compile(r"^&[A-Za-z0-9_-]+(?:\s+|$)")
MAX_JOIN = 2000  # most physical lines joined into one multi-line quoted scalar or flow value


MAX_LINE = 10000  # longer lines are refused: nested "- - - ..." scanning is quadratic


def value_start(t):
    """Index in t where the value of a 'key:' / '- ' prefix begins (0 for a bare line)."""
    p = 0
    while True:
        m = DASH_PREFIX.match(t[p:])
        if not m:
            break
        p += m.end()
    m = KEY_PREFIX.match(t[p:])
    if m:
        p += m.end()
    m = ANCHOR_PREFIX.match(t[p:])
    if m:
        p += m.end()
    return p


def advance(s, i, quote, depth, flow):
    """Scan s from index i with the given quote/bracket state.
    Returns (quote, depth, cut); cut is where a comment starts outside quotes, else None."""
    n = len(s)
    while i < n:
        ch = s[i]
        if quote:
            if ch == "\\" and quote == '"':
                i += 2
                continue
            if ch == quote:
                if quote == "'" and i + 1 < n and s[i + 1] == "'":
                    i += 2
                    continue
                quote = None
        elif ch == "#" and (i == 0 or s[i - 1] in " \t"):
            return quote, depth, i
        elif flow and ch in "\"'" and (i == 0 or s[i - 1] in " \t:[{,"):
            quote = ch
        elif flow and ch in "[{":
            depth += 1
        elif flow and ch in "]}":
            depth -= 1
        i += 1
    return quote, depth, None


def tokenize(text):
    text = text.replace("\r\n", "\n")
    if "\r" in text:
        raise Unsupported(text[:text.index("\r")].count("\n") + 1,
                          "lone CR line ending (old Mac style); convert the file to LF or CRLF")
    lines = text.split("\n")
    for k, ln in enumerate(lines):
        if len(ln) > MAX_LINE:
            raise Unsupported(k + 1, "line longer than %d characters" % MAX_LINE)
    entries = []
    docs = 0
    seen_content = False
    prev_open = False  # previous entry was 'key:' or '-' with nothing after it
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
        mi = BLOCK_ITEM.match(t) if not m else None
        if m or mi:
            keycol = indent + len(m.group("pre")) if m else indent + len(mi.group("pre").rstrip()) - 1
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
            entries.append(Entry(indent, BLOCK_TAIL.sub("", t), no, "\n".join(parts)))
            prev_open = False
            continue
        vs = value_start(t)
        c = t[vs:vs + 1]
        # a multi-line quoted scalar or flow value; a lone line (no key or dash before it)
        # is joined only right after a 'key:' or '-' that has no value of its own
        if c and c in "\"'[{" and (vs > 0 or prev_open):
            if c in "\"'":
                q, d, _ = advance(t, vs + 1, c, 0, False)
                flow = False
            else:
                q, d, _ = advance(t, vs, None, 0, True)
                flow = True
            joined = 0
            while q or d > 0:
                if i >= n or joined >= MAX_JOIN:
                    raise Unsupported(no, "quoted or flow value that does not close")
                cont = lines[i].rstrip("\r")
                i += 1
                joined += 1
                q, d, cut = advance(cont, 0, q, d, flow)
                if cut is not None:
                    cont = cont[:cut]
                if cont.strip():
                    t = t + " " + cont.strip()
        entries.append(Entry(indent, t, no))
        prev_open = t.endswith(":") or t == "-"
    return entries


# ------------------------------------------------------------------- parser

KEY_RE = re.compile(r"""^(?P<k>"[^"]*"|'[^']*'|[^\s'"\[\]{}&*!|>%@`,#-][^:]*?|-[^\s:][^:]*?)\s*:(?:\s+(?P<v>.*))?$""")
ANCHOR_DEF = re.compile(r"^&[A-Za-z0-9_-]+(?:\s+|$)")
FLOW_KEYS = ("steps", "with", "jobs")
FLOW_HIDES_STEPS = re.compile(r"actions/cache|\bsteps[\"']?\s*:|\bjobs[\"']?\s*:", re.I)


class Flow(str):
    """Text of an inline [ ] or { } value, kept opaque. Refused if a cache step needs it."""


class Alias(str):
    """An unquoted value that starts with '*' (an alias, or a glob). Opaque; see hazards()."""


ESC_RE = re.compile(r"\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|.)", re.S)
ESC_SIMPLE = {"0": "\0", "a": "\a", "b": "\b", "t": "\t", "n": "\n", "v": "\v", "f": "\f",
              "r": "\r", "e": "\x1b", " ": " ", "N": "\x85", "_": "\xa0", "L": "\u2028", "P": "\u2029"}
KEYWORDS = re.compile(r"steps|uses|jobs|runs|with|key|path|actions|cache|hashfiles|restore", re.I)


def decode_escapes(s):
    def one(m):
        g = m.group(1)
        if g[0] in "xuU" and len(g) > 1:
            try:
                return chr(int(g[1:], 16))
            except (ValueError, OverflowError):
                return g
        return ESC_SIMPLE.get(g, g)
    return ESC_RE.sub(one, s)


def check_escapes(s, no):
    """Refuse a double-quoted text whose backslash escapes spell a keyword (steps, uses,
    actions/cache, ...) that is not visible in the raw text."""
    if "\\" in s:
        dec = decode_escapes(s)
        if len(KEYWORDS.findall(dec)) > len(KEYWORDS.findall(s)) or ("actions/cache" in dec.lower() and "actions/cache" not in s.lower()):
            raise Unsupported(no, "escape sequence in a quoted value that spells a keyword (steps, uses, actions/cache, ...)")


def unquote(s, no=0):
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        if s[0] == '"':
            check_escapes(s[1:-1], no)
            # only \" and \\ are decoded; other escapes stay as written
            return re.sub(r'\\(["\\])', r"\1", s[1:-1])
        return s[1:-1].replace("''", "'")
    return s


NOT_KEY_VALUE = "line is not 'key: value'"
EXPLICIT_KEY = " (explicit '? key' syntax is not supported)"


def is_explicit_key(text):
    return text == "?" or text.startswith("? ")


class Parser(object):
    def __init__(self, entries):
        self.e = entries
        self.n = len(entries)
        self.anchor_lines = set()

    def parse(self):
        if not self.e:
            return {}
        node, i = self.node(0, self.e[0].indent)
        if i < self.n:
            raise Unsupported(self.e[i].no, "unexpected indentation")
        return node

    def is_dash(self, ent):
        return ent.text == "-" or ent.text.startswith("- ")

    def strip_anchor(self, s, no):
        """Drop a leading '&name' marker (recorded by line); return the rest."""
        m = ANCHOR_DEF.match(s)
        if m:
            self.anchor_lines.add(no)
            return s[m.end():].strip()
        return s

    def node(self, i, indent):
        ent = self.e[i]
        if self.is_dash(ent):
            return self.seq(i, indent)
        return self.map(i, indent)

    def seq(self, i, indent):
        out = []
        while i < self.n and self.e[i].indent == indent and self.is_dash(self.e[i]):
            ent = self.e[i]
            rest = self.strip_anchor(ent.text[1:].lstrip(), ent.no)
            offset = len(ent.text) - len(rest)
            if not rest:
                if ent.block is not None:
                    val, i = ent.block, i + 1
                elif i + 1 < self.n and self.e[i + 1].indent > indent:
                    val, i = self.node(i + 1, self.e[i + 1].indent)
                else:
                    val, i = "", i + 1
                out.append((val, ent.no))
                continue
            if KEY_RE.match(rest):
                self.e[i] = Entry(indent + offset, rest, ent.no, ent.block)
                val, i = self.map(i, indent + offset)
            elif rest[0] == "-" and (rest == "-" or rest.startswith("- ")):
                self.e[i] = Entry(indent + offset, rest, ent.no, ent.block)
                val, i = self.seq(i, indent + offset)
            else:
                val, i = self.scalar(rest, ent.no, None, i + 1, indent)
            out.append((val, ent.no))
        return out, i

    def scalar(self, text, no, key, i, indent):
        """A value on one line (plus continuation lines for plain text)."""
        if text.startswith("*"):
            return Alias(text), i
        if text[:1] in ("{", "["):
            if key in FLOW_KEYS:
                raise Unsupported(no, "flow style (inline { } or [ ]) for '%s'" % key)
            if FLOW_HIDES_STEPS.search(text):
                raise Unsupported(no, "flow style value that mentions actions/cache, steps or jobs")
            check_escapes(text, no)
            val, i = self.plain(text, no, i, indent)
            return Flow(val), i
        return self.plain(text, no, i, indent)

    def plain(self, text, no, i, indent):
        """A scalar, plus continuation lines indented deeper than its parent."""
        val = unquote(text, no)
        while i < self.n and self.e[i].indent > indent and not self.is_dash(self.e[i]) \
                and not KEY_RE.match(self.e[i].text):
            val += " " + self.e[i].text
            i += 1
        return val, i

    def map(self, i, indent):
        out = {}
        while i < self.n and self.e[i].indent == indent and not self.is_dash(self.e[i]):
            ent = self.e[i]
            if is_explicit_key(ent.text):
                raise Unsupported(ent.no, NOT_KEY_VALUE + EXPLICIT_KEY)
            m = KEY_RE.match(ent.text)
            if not m:
                raise Unsupported(ent.no, NOT_KEY_VALUE)
            key = unquote(m.group("k"), ent.no)
            if key in out:
                raise Unsupported(ent.no, "duplicate key '%s' (GitHub rejects it; a reader may keep either)" % key)
            if key == "<<" and "<<" in out:
                key = "<<%d" % ent.no
            v = self.strip_anchor((m.group("v") or "").strip(), ent.no)
            if ent.block is not None:
                out[key] = (ent.block, ent.no)
                i += 1
            elif v:
                val, i = self.scalar(v, ent.no, key, i + 1, indent)
                out[key] = (val, ent.no)
            else:
                nxt = self.e[i + 1] if i + 1 < self.n else None
                if nxt is not None and nxt.indent > indent:
                    if is_explicit_key(nxt.text):
                        raise Unsupported(nxt.no, NOT_KEY_VALUE + EXPLICIT_KEY)
                    if self.is_dash(nxt) or KEY_RE.match(nxt.text):
                        val, i = self.node(i + 1, nxt.indent)
                    elif nxt.text[0] in "&!":
                        raise Unsupported(nxt.no, "anchor or tag on its own continuation line")
                    else:
                        # a plain or quoted scalar that starts on the line after its key
                        val, i = self.scalar(nxt.text, nxt.no, key, i + 2, indent)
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
        return esc("%s:%d: [%s] %s. Fix: %s" % (self.path, self.line, self.rule, self.msg, self.fix))


def sval(m, key, lines_ok=False):
    """String value of a key. A YAML list of plain strings is joined by newlines when
    lines_ok (restore-keys, path); any other non-string value is refused, never ignored."""
    v = m.get(key)
    if v is None:
        return None, None
    opaque = (Flow, Alias)
    if isinstance(v[0], opaque) or (isinstance(v[0], list) and any(isinstance(x, opaque) for x, _ in v[0])):
        raise Unsupported(v[1], "'%s' is an inline [ ] / { } value or an alias, which cannot be read" % key)
    if isinstance(v[0], str):
        return v[0], v[1]
    if lines_ok and isinstance(v[0], list) and all(isinstance(x, str) for x, _ in v[0]):
        return "\n".join(x for x, _ in v[0]), v[1]
    raise Unsupported(v[1], "'%s' is not a plain string or (for restore-keys, path) a list of strings" % key)


def hash_in_expr(s):
    """hashFiles( outside any '...' string literal inside a ${{ }} expression."""
    return any(re.search(r"hashFiles\(", re.sub(r"'(?:[^']|'')*'", "''", e), re.I)
               for e in re.findall(r"\$\{\{.*?\}\}", s, re.S))


def join_exprs(s):
    """Fold line breaks inside each ${{ }} so a multi-line expression stays on one line."""
    return re.sub(r"\$\{\{.*?\}\}", lambda m: squash(m.group(0)), s, flags=re.S)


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
            for line in join_exprs(rk).split("\n"):
                line = squash(line)
                if line and len(segments(line)) <= 1:
                    findings.append(Finding(path, rkno, "broad-restore-key",
                                            "restore-keys prefix '%s' has one segment and matches almost any key (%s)" % (line, where),
                                            "lengthen it to at least two segments, e.g. ${{ runner.os }}-NAME-"))
        cp, cpno = sval(w, "path", True)
        if cp is not None:
            for line in join_exprs(cp).split("\n"):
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


def span(node, no):
    """Lowest and highest source line in a parsed subtree."""
    lo = hi = no
    stack = [node]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            items = list(x.values())
        elif isinstance(x, list):
            items = x
        else:
            continue
        for v, n in items:
            lo, hi = min(lo, n), max(hi, n)
            stack.append(v)
    return lo, hi


def contains_alias(node):
    if isinstance(node, Alias):
        return True
    if isinstance(node, dict):
        return any(k.startswith("<<") or contains_alias(v) for k, (v, _) in node.items())
    if isinstance(node, list):
        return any(contains_alias(v) for v, _ in node)
    return False


def hazards(tree, anchor_lines):
    """Refuse (Unsupported) what could hide or alter a cache step: aliases and merge keys
    near steps/jobs or inside a cache step, anchors on a cache step. Anchors and aliases
    elsewhere are skipped."""
    def visit(node, key, kind, in_step, no):
        if isinstance(node, Alias):
            if kind in ("step", "job") or key in ("steps", "jobs", "runs"):
                raise Unsupported(no, "alias for a step, a job or a step list")
            return
        if isinstance(node, Flow):
            if kind == "step":
                raise Unsupported(no, "inline [ ] / { } value used as a step")
            if kind == "job":
                raise Unsupported(no, "a job written in flow style ({ } or [ ]); its steps cannot be read")
            return
        if isinstance(node, dict):
            cache = False
            if kind == "step":
                u = node.get("uses")
                if u and isinstance(u[0], Alias):
                    raise Unsupported(u[1], "alias used as 'uses'")
                if u and isinstance(u[0], str) and u[0].lstrip().startswith("!"):
                    raise Unsupported(u[1], "tag (!!...) on 'uses'")
                cache = bool(u and isinstance(u[0], str) and CACHE_RE.match(u[0].strip()))
                if cache:
                    lo, hi = span(node, no)
                    if contains_alias(node):
                        raise Unsupported(no, "alias or merge key inside an actions/cache step")
                    hit = [a for a in anchor_lines if lo <= a <= hi]
                    if hit:
                        raise Unsupported(min(hit), "anchor inside an actions/cache step")
                    return
            for k, (v, n) in node.items():
                if k.startswith("<<") and not in_step:
                    raise Unsupported(n, "merge key '<<' outside a step that is not a cache step")
                if k == "jobs" and isinstance(v, dict):
                    ck = "jobs"
                elif kind == "jobs":
                    ck = "job"
                elif k == "steps" and isinstance(v, list):
                    ck = "steps"
                else:
                    ck = "other"
                visit(v, k, ck, in_step or kind == "step", n)
        elif isinstance(node, list):
            for v, n in node:
                visit(v, key, "step" if kind == "steps" else "other", in_step, n)

    visit(tree, None, "top", False, 1)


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
    parser = Parser(tokenize(text))
    tree = parser.parse()
    hazards(tree, parser.anchor_lines)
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


class _Parser(argparse.ArgumentParser):
    """ArgumentParser whose usage errors print the message through esc(), so an odd
    command-line argument cannot put raw control characters on stderr."""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, "%s: error: %s\n" % (self.prog, esc(message)))


def main(argv=None):
    ap = _Parser(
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
        print(esc(b))
        rc = 2
    total = 0
    for f in files:
        try:
            with open(f, "rb") as fh:
                text = fh.read().decode("utf-8")
        except (OSError, UnicodeDecodeError) as e:
            print(esc("%s: could not read: %s" % (f, e.__class__.__name__)))
            rc = 2
            continue
        try:
            found = analyse(f, text)
        except Unsupported as u:
            print(esc("%s:%d: could not analyse: %s" % (f, u.line, u.reason)))
            rc = 2
            continue
        except RecursionError:
            print(esc("%s: could not analyse: nesting too deep" % f))
            rc = 2
            continue
        for x in found:
            print(esc(x))
        total += len(found)
    if rc == 0 and total:
        rc = 1
    print("%d file(s) read, %d finding(s)%s" % (len(files), total,
          ", some input could not be analysed" if rc == 2 else ""))
    return rc


if __name__ == "__main__":
    sys.exit(main())
