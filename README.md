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

## What it cannot read

The reader handles block-style YAML: nested maps, lists, quoted scalars, comments, and
block scalars (`|`, `>`). It cannot parse, and says so with `could not analyse` (exit 2,
the whole file, never counted as clean):

- anchors and aliases (`&name`, `*name`) and merge keys (`<<:`)
- flow style for `jobs`, `steps` or `with` (`steps: [{...}]`), and `{...}` list items
- more than one YAML document in a file (`---` after content)
- a file with no `jobs` or `steps` key at all (empty, comments only, not a workflow): `could not analyse: no jobs`, never clean
- `key`, `restore-keys` or `path` given in a form it cannot read: `key` as a list or map, a list of maps; (lists of plain strings are read for `restore-keys` and `path`)
- any line longer than 10000 characters (guards against quadratic time on long runs of `- `)
- explicit `? key` syntax (reported as a line that is not `key: value`)
- tabs in indentation, and lines that are not `key: value` or list items where a mapping is expected

Not detected as a problem: flow style elsewhere (`branches: [main]` is read as plain text and
ignored), multi-line quoted scalars, and a few other corners of YAML.
Those may be misread without a warning; the reader is not a full YAML parser. An unquoted
value that looks like an alias (`*name`) is reported as unreadable even when it is a glob.

## What it does not cover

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

This tool has been validated only on hand-written synthetic workflows (35 tests) and on two
real workflow sets that contain no actions/cache usage, so zero findings there prove only
the absence of false positives on those files. False-positive rates on real-world workflows
are unmeasured. The lowest supported Python version is untested: only local Python 3.14 has
been used; CI is configured but has not been run.

## Tests

    python3 -I -m unittest discover -s tests -v

The 12 files in `tests/fixtures` are hand-written synthetic workflows (clean, one per
finding, and three unreadable ones: anchor, flow style, multiple documents). Further cases
(case, lists, no jobs, hashFiles text, long lines) are built inline in the test file.
