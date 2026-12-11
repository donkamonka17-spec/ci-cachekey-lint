# ci-cachekey-lint

A read-only lint for `actions/cache` steps in GitHub Actions workflow files. It reads
workflows and prints one line per finding, each with a fix hint. It never writes or
changes a file and makes no network calls. One script, Python standard library only
(it has its own small line-based reader instead of a YAML library).

## Usage

    python3 cachelint.py FILE_OR_DIR [FILE_OR_DIR ...] [--format plain]

A directory means the `.yml` and `.yaml` files directly inside it (not recursive), for
example `.github/workflows`. `plain` is the only output format.

Exit codes: 0 no findings; 1 findings; 2 bad input (missing or unreadable file, not UTF-8,
bad options) or a file the reader could not analyse. 2 wins over 1.

Output, one line per finding:

    FILE:LINE: [rule] what is wrong (job, step line). Fix: what to do

Text taken from the files you scan is printed escaped so that a crafted name cannot fake an output line or drive a terminal: Control characters and non-ASCII characters in file names, job names, cache keys, paths and reader messages are shown as `\xNN` (`\uNNNN` and `\UNNNNNNNN` for higher code points); printable ASCII, including the backslash, is unchanged. Ordinary names print exactly as before; the escape is not reversible (a literal backslash is not doubled). Command-line usage errors that quote an argument go through the same escape.

## Findings

Checked for steps that use `actions/cache`, `actions/cache/restore` or `actions/cache/save`
(any `@ref`), reading `with: key`, `restore-keys` and `path`.

| rule | meaning |
| --- | --- |
| `constant-key` | the key has no `${{ }}` expression, so it never changes |
| `key-no-hashfiles` | the key has an expression but no `hashFiles(`, so it does not follow a lockfile |
| `broad-restore-key` | a `restore-keys` line has one segment (`Linux-`, `${{ runner.os }}-`) and matches almost any key; not checked for `save` |
| `restore-without-save` | `actions/cache/restore` whose exact key is not the key of any `actions/cache/save` in the same file |
| `path-is-checkout` | a cache path is the workspace (`.`, `**`, `${{ github.workspace }}`) or the `path:` of an `actions/checkout` step in the same job |

Segments are counted by splitting on `-` after replacing each `${{ ... }}` with a
placeholder, so `${{ runner.os }}-pip-` has two segments and is accepted.

## What it reads, and what it cannot

The reader handles block-style YAML: nested maps, lists, comments, and these forms that
real workflows use:

- multi-line plain scalars (a value on the line after its key, or continued on deeper lines),
  multi-line single- or double-quoted scalars, and block scalars (`|`, `>`, with `-`, `+`,
  digits), also as list items
- inline `[ ]` and `{ }` values, also when they span lines (`branches: [ a,` then `b ]`,
  `matrix: { ... }`, list items like `- {os: a}`). They are read as opaque text and skipped,
  unless the key is `key`, `restore-keys` or `path` of a cache step (see below)
- anchors (`&name`) anywhere outside an `actions/cache` step: the marker is dropped and the
  value is read in place
- alias values (`*name`) that cannot reach a cache step, for example `runs-on: *r` or
  `env: *e`; merge keys (`<<:`) only inside a step that is not a cache step

It cannot parse, and says so with `could not analyse` (exit 2, the whole file, never counted
as clean):

- inline `[ ]` / `{ }` as the value of `steps`, `with` or `jobs`, as a step, as the value of a
  cache step's `key`, `restore-keys` or `path`, or any inline value that mentions
  `actions/cache`, `steps:` or `jobs:` (it could hide a cache step); a quote or bracket that
  never closes
- an anchor anywhere inside an `actions/cache` step (including on its `with:`)
- an alias or merge key that could reach a cache step: inside a cache step, as a whole step
  (`- *name`), as `uses`, as the value of `steps`, `jobs` or `runs`, as a job, a merge key in
  a step itself, in a job, in `jobs` or at the top level (a workflow that shares steps
  through aliases, as a large one may, is refused)
- more than one YAML document in a file (`---` after content)
- a file with no `jobs` or `steps` key at all (empty, comments only, not a workflow): `could not analyse: no jobs`, never clean
- `key`, `restore-keys` or `path` given in a form it cannot read: `key` as a list or map, a list of maps; (lists of plain strings are read for `restore-keys` and `path`)
- any line longer than 10000 characters (guards against quadratic time on long runs of `- `)
- explicit `? key` syntax (reported as a line that is not `key: value`)
- lone CR (old Mac) line endings; a duplicate key in one mapping (GitHub rejects it, and a
  reader could keep either value); a job written in flow style (`b: { ... }`); a tag (`!!str`)
  on `uses`; a double-quoted scalar whose escapes (`\u0073`, `\x`, `\/`) spell `steps`, `uses`,
  `actions/cache` or similar words that are not visible in the raw text
- tabs in indentation, and lines that are not `key: value` or list items where a mapping is expected

Not detected as a problem: tags anywhere except on `uses` (`!!str` on a `key` or `with` value, an explicit `!!map`), a line that starts like a quoted or inline value
inside a plain multi-line scalar when it is not right after an empty `key:`, and a few other
corners of YAML. Those may be misread without a warning; the reader is not a full YAML parser.
An unquoted value that starts with `*` is read as an alias even when it is a glob; that is
refused only where an alias could matter (a cache step's `key`, `restore-keys` or `path`).

## What it does not cover

- A quote opens a quoted scalar only at the start of a key or value (or inside `[ ]`/`{ }`);
  inside a plain scalar it is an ordinary character, as in YAML.
- `hashFiles(` inside a single-quoted string literal in an expression is not counted; nothing else of
  the expression language is parsed (a `}}` inside a string literal still ends the expression early).
- Escapes are checked by comparing keyword counts before and after decoding; unusual spellings
  (for example a keyword split across a quoted and an unquoted part of one key) are not caught.
- No expression evaluation. `hashFiles(...)` is recognised by text, but only inside a `${{ }}` expression (case-insensitive); `uses:` is matched case-insensitively like GitHub does; a key built from a
  step output that itself holds a hash is reported as `key-no-hashfiles` (a false positive).
- It does not check that the hashed file exists, that the key is unique across jobs, or that
  the `path` is the right folder for the tool.
- `restore-without-save` looks only in the same file; a key saved by another workflow, or by
  a run of another branch, is reported anyway. Keys are compared as text after whitespace
  is squeezed.
- `path-is-checkout` compares normalised text only; it does not follow `working-directory`,
  symlinks or parents of the checkout (`..`). A path that is a parent of the checkout is not found.
- Known gaps: a `path` that is the workspace written with a trailing backslash or in Windows form is not matched by `path-is-checkout`; a file that starts with a byte-order mark (BOM) may print its first job name as `?`.
- Composite actions (`runs: steps:`) are read like workflows; reusable-workflow `with:` inputs
  are not followed. Cache use hidden in a called action is invisible.
- Other caching actions (setup-node `cache:`, setup-python `cache:`, third-party caches) are ignored.
- Not checked: missing `key`, cache size and eviction, security of cache poisoning across
  branches, action version pinning.

## Validation status

The tests are hand-written synthetic workflows (61 tests). Real files were only a small
anecdote: two earlier real workflow sets with no actions/cache usage, and 7 public workflow
files fetched once (kept outside this repo). On those 7, 4 had no cache step, 1 was refused
(steps shared by aliases), and the 2 with cache steps were read: 5 findings in one file
before a line-splitting fix and 4 after, none judged real (one unsure), 0 in the other. That
is not a false-positive rate; false-positive rates on real-world workflows are unmeasured. The lowest supported Python version is untested: only local Python 3.14 has
been used; CI is configured but has not been run.

## Tests

    python3 -I -m unittest discover -s tests -v

The 12 files in `tests/fixtures` are hand-written synthetic workflows (clean, one per
finding, an anchor outside a cache step, and two unreadable ones: flow style, multiple documents). Further cases
(case, lists, no jobs, hashFiles text, long lines, multi-line scalars, inline values, anchors, aliases) are built inline in the test file.
