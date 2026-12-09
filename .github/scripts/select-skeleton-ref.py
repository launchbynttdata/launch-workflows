#!/usr/bin/env python3
"""Choose the skeleton release that update-from-skeleton may apply.

Left to itself, copier takes the newest version tag in the skeleton repository
and, with --trust, runs that tag's tasks. Anyone who can push to the skeleton can
create a tag on an unreviewed commit, so this picks the newest version tag whose
commit is on the skeleton's main branch, which only reviewed merges reach. The
workflow passes the result to copier as --vcs-ref.

copier update also renders, and runs the tasks of, the version the answers file
records as `_commit`, so that has to be a version tag on main too. copier recopy
renders only the release it's given, so --recopy skips that check; it's how a
repository whose recorded version fails it gets repaired. The answers file is read
with PyYAML's safe loader, as copier reads it, and refused if it gives any key
more than once, a top-level key isn't printable ASCII, or a plain line-by-line
reading of `_src_path` or `_commit` would give a different value, so what a
person reads in the file is what copier uses.

The tags are checked in <clone> and copier fetches the skeleton again; that relies
on the skeleton's tag rules, which don't let anyone move or delete a tag.

  select-skeleton-ref.py --answers .copier-answers.yml --skeleton <clone> [--prereleases] [--recopy]

<clone> is a clone of the skeleton with all tags fetched. Prints the chosen tag.
Tags whose commit isn't on main are skipped with a warning. Exits 1, with the
reason on stderr, when the answers file can't be read unambiguously, names
another source, or (without --recopy) records a version that isn't a version tag
on main, when no version tag on main qualifies, or when the choice is older than
the version the repository records (a recopy from a recorded version that isn't a
version tag on main has nothing to compare with, so it may move to an older one).
Needs the `packaging` and `pyyaml` libraries (copier uses both).
"""
import argparse
import os
import subprocess
import sys

import yaml
from packaging.version import InvalidVersion, Version

OFFICIAL_SOURCE = "launchbynttdata/launch-terraform-skeleton"
SOURCE_FORMS = (
    f"gh:{OFFICIAL_SOURCE}",
    f"https://github.com/{OFFICIAL_SOURCE}",
    f"git@github.com:{OFFICIAL_SOURCE}",
)


class UniqueKeyLoader(yaml.SafeLoader):
    """PyYAML's safe loader, refusing a mapping that gives a key more than once."""


def construct_unique_mapping(loader, node, deep=False):
    loader.flatten_mapping(node)
    seen = []
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=True)
        if key in seen:
            raise yaml.constructor.ConstructorError(None, None, f"{key!r} is given more than once",
                                                    key_node.start_mark)
        seen.append(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, construct_unique_mapping)


def line_values(text):
    """The top-level scalar values of an answers file, read line by line."""
    values = {}
    for line in text.split("\n"):
        if line[:1] in (" ", "\t", "#", "-") or ":" not in line:
            continue
        key, _, value = line.partition(":")
        values[key.strip()] = value.strip().strip("'\"")
    return values


def answers(path, keys=("_src_path", "_commit")):
    """`_src_path` and `_commit` from a copier answers file, as copier reads them.

    Raises ValueError when the file can't be read or isn't a mapping, gives any key
    more than once or a key that isn't printable ASCII, or gives one of `keys` as
    something other than a string, or differently when read line by line. Of the
    two, a key not in `keys` is returned only if it's a string, unchecked.
    """
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise ValueError(f"{path} can't be read: {e}") from None
    try:
        data = yaml.load(raw, Loader=UniqueKeyLoader)
        text = raw.decode("utf-8-sig")
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        raise ValueError(f"{path} can't be read: {e}") from None
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a mapping")
    if not all(isinstance(k, str) and k.isascii() and k.isprintable() for k in data):
        raise ValueError(f"{path} has a key that isn't printable ASCII")
    lines = line_values(text)
    values = {}
    for key in ("_src_path", "_commit"):
        value = data.get(key)
        if key not in keys:
            if isinstance(value, str):
                values[key] = value
            continue
        hint = "; a recopy rewrites it from the selected release" if key == "_commit" else ""
        if not isinstance(value, str):
            raise ValueError(f"{path} has no string {key}{hint}")
        if lines.get(key) != value:
            raise ValueError(f"{path} gives {key} differently to a YAML parser and to a line-by-line reading{hint}")
        values[key] = value
    return values


def official(src_path):
    src = src_path.strip().rstrip("/")
    if src.endswith(".git"):
        src = src[: -len(".git")]
    return src in SOURCE_FORMS


def git(clone, *args, check=True):
    return subprocess.run(["git", "-C", clone, *args], check=check, capture_output=True, text=True)


def version(text):
    try:
        return Version(text)
    except InvalidVersion:
        return None


def warn(message):
    prefix = "::warning::" if os.environ.get("GITHUB_ACTIONS") == "true" else "warning: "
    print(f"{prefix}{message}", file=sys.stderr)


def commit_of(clone, ref):
    """The commit that exactly `ref`, a full ref name, points at; None if it's missing or not a commit."""
    found = git(clone, "show-ref", "--verify", "--hash", ref, check=False)
    if found.returncode != 0:
        return None
    return git(clone, "rev-parse", "--verify", "--quiet", f"{found.stdout.strip()}^{{commit}}",
               check=False).stdout.strip() or None


def on_branch(clone, tag, branch_commit):
    commit = commit_of(clone, f"refs/tags/{tag}")
    return commit is not None and git(clone, "merge-base", "--is-ancestor", commit, branch_commit,
                                      check=False).returncode == 0


def select(answers_path, clone, prereleases, branch="refs/remotes/origin/main", recopy=False):
    """Return (tag, skipped). Raises ValueError with the reason when nothing may be applied.

    `branch` and the tags are resolved as exact full ref names, so one can't stand in for another.
    With `recopy`, `_commit` isn't checked, because copier recopy renders only the selected release;
    it's used only to refuse a downgrade from a recorded version that is a version tag on the branch.
    """
    branch_commit = commit_of(clone, branch)
    if branch_commit is None:
        raise ValueError(f"{branch} isn't in {clone}")
    values = answers(answers_path, ("_src_path",) if recopy else ("_src_path", "_commit"))
    src = values["_src_path"]
    if not official(src):
        raise ValueError(f"{answers_path} names source {src!r}, not {OFFICIAL_SOURCE}")
    tags = [t for t in git(clone, "tag", "--list").stdout.split() if t]
    recorded = values.get("_commit")
    current = version(recorded) if recorded is not None else None
    if current is not None and not on_branch(clone, recorded, branch_commit):
        current = None
    if current is None and not recopy:
        raise ValueError(f"{answers_path} records version {recorded!r}, which is not a version tag on {branch}; "
                         "a recopy rewrites it from the selected release")
    candidates = sorted(
        ((v, t) for t in tags for v in [version(t)] if v is not None and (prereleases or not v.is_prerelease)),
        reverse=True,
    )
    chosen, skipped = None, []
    for v, tag in candidates:
        if on_branch(clone, tag, branch_commit):
            chosen = (v, tag)
            break
        skipped.append(tag)
    if chosen is None:
        raise ValueError(f"no {'version' if prereleases else 'stable version'} tag of the skeleton is on {branch}")
    if current is not None and chosen[0] < current:
        raise ValueError(f"the newest skeleton tag on {branch} is {chosen[1]}, older than this "
                         f"repository's {values['_commit']}; not downgrading")
    return chosen[1], skipped


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--answers", required=True)
    ap.add_argument("--skeleton", required=True, help="a clone of the skeleton with all tags fetched")
    ap.add_argument("--prereleases", action="store_true")
    ap.add_argument("--recopy", action="store_true", help="the release will be recopied, not updated")
    args = ap.parse_args(argv)
    try:
        tag, skipped = select(args.answers, args.skeleton, args.prereleases, recopy=args.recopy)
    except ValueError as e:
        print(f"select-skeleton-ref: {e}", file=sys.stderr)
        return 1
    for t in skipped:
        warn(f"skipped skeleton tag {t}: it doesn't point at a commit on the skeleton's main branch")
    print(tag)
    return 0


if __name__ == "__main__":
    sys.exit(main())
