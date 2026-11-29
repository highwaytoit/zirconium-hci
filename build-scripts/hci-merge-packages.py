#!/usr/bin/env python3
"""Resolve only mechanical mkosi Packages= and DNF exclude= list conflicts.

Do not guess about scripts, section changes, or non-package settings.
"""
import re
import subprocess
import sys
from pathlib import PurePosixPath


PACKAGE = re.compile(r"^[ \t]+([@A-Za-z0-9_][A-Za-z0-9_+.@:/=-]*)[ \t]*\n?$")
ASSIGNMENT = re.compile(r"^[A-Za-z][A-Za-z0-9]*[ \t]*=")


def git(*args):
    return subprocess.check_output(("git", *args))


def parse_packages(blob):
    text = blob.decode("utf-8")
    if "\r" in text:
        raise ValueError("CRLF is not supported")
    lines = text.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.strip() == "Packages="]
    if len(starts) != 1:
        raise ValueError("Expected exactly one Packages= assignment")
    start = starts[0]
    end = start + 1
    packages = []
    while end < len(lines):
        m = PACKAGE.fullmatch(lines[end])
        if not m:
            break
        packages.append(m.group(1))
        end += 1
    if not packages or len(set(packages)) != len(packages):
        raise ValueError("Packages list is empty or contains duplicates")
    # All remaining content, including other keys and comments, must be
    # identical in base, ours and theirs before merging any package list.
    return "".join(lines[:start + 1]), packages, "".join(lines[end:])


def merge(base, ours, theirs):
    bp, b, bs = parse_packages(base)
    op, o, os = parse_packages(ours)
    tp, t, ts = parse_packages(theirs)
    if (bp, bs) != (op, os) or (bp, bs) != (tp, ts):
        raise ValueError("Non-package mkosi configuration changed")
    removed_locally = set(b) - set(o)
    added_locally = set(o) - set(b)
    result = [package for package in t if package not in removed_locally]
    for package in o:
        if package in added_locally and package not in result:
            at = next((i for i, p in enumerate(result) if p.casefold() > package.casefold()), len(result))
            result.insert(at, package)
    content = tp + "".join("    " + p + "\n" for p in result) + ts
    return content.encode("utf-8"), added_locally, removed_locally


DNF_PATH = "mkosi.sandbox/etc/dnf/dnf.conf"
DNF_TOKEN = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.+*?:-]*$")


def parse_dnf_excludes(blob):
    text = blob.decode("utf-8")
    if "\r" in text or not text.endswith("\n"):
        raise ValueError("Expected LF-terminated DNF configuration")
    lines = text.splitlines(keepends=True)
    sections = [line.strip() for line in lines if line.lstrip().startswith("[")]
    if sections != ["[main]"]:
        raise ValueError("Expected a single DNF [main] section")
    starts = [i for i, line in enumerate(lines)
              if re.match(r"^\s*(?:exclude|excludepkgs)\s*=", line, re.I)]
    if len(starts) != 1 or not lines[starts[0]].startswith("exclude="):
        raise ValueError("Expected exactly one plain DNF exclude= assignment")
    at = starts[0]
    if not any(line.strip() == "[main]" for line in lines[:at]):
        raise ValueError("DNF exclude= must be in [main]")
    if at + 1 < len(lines) and lines[at + 1].startswith((" ", "\t")) and lines[at + 1].strip():
        raise ValueError("Multiline DNF exclude= is not supported")
    tokens = lines[at][len("exclude="):].split()
    if not tokens or len(tokens) != len(set(tokens)) or not all(DNF_TOKEN.fullmatch(p) for p in tokens):
        raise ValueError("Empty, duplicate or complex DNF exclude= tokens")
    return "".join(lines[:at]), tokens, "".join(lines[at + 1:])


def merge_dnf_excludes(base, ours, theirs):
    bp, b, bs = parse_dnf_excludes(base)
    op, o, os = parse_dnf_excludes(ours)
    tp, t, ts = parse_dnf_excludes(theirs)
    if (bp, bs) != (op, os) or (bp, bs) != (tp, ts):
        raise ValueError("Non-exclude DNF configuration changed")
    added_locally = set(o) - set(b)
    removed_locally = set(b) - set(o)
    result = [p for p in t if p not in removed_locally]
    result.extend(p for p in o if p in added_locally and p not in result)
    if not result:
        raise ValueError("Merged DNF exclusion list is empty")
    return (tp + "exclude=" + " ".join(result) + "\n" + ts).encode("utf-8"), added_locally, removed_locally


def allowed(path):
    if path == DNF_PATH:
        return True
    parts = PurePosixPath(path).parts
    if not path.endswith(".conf"):
        return False
    if len(parts) >= 4 and parts[0] == "mkosi.conf.d" and "mkosi.conf.d" in parts[1:]:
        return True
    if len(parts) >= 6 and parts[0] == "mkosi.profiles" and "mkosi.conf.d" in parts[2:]:
        return True
    return False


def resolve():
    raw = git("ls-files", "-u", "-z")
    if not raw:
        raise ValueError("git apply failed without an unmerged index entry")
    unmerged = {}
    for entry in filter(None, raw.split(b"\0")):
        meta, name = entry.split(b"\t", 1)
        mode, sha, stage = meta.decode("ascii").split(" ")
        unmerged.setdefault(name.decode("utf-8"), {})[int(stage)] = (mode, sha)
    # Compute all resolutions before writing anything. If any path is unsafe,
    # leave every conflict unmerged for human review.
    resolved = []
    for path, stages in unmerged.items():
        if not allowed(path) or set(stages) != {1, 2, 3}:
            raise ValueError(f"Manual resolution required: {path} (unsupported path or stages)")
        if any(mode != "100644" for mode, _ in stages.values()):
            raise ValueError(f"Manual resolution required: {path} (non-regular file)")
        try:
            merger = merge_dnf_excludes if path == DNF_PATH else merge
            content, added, removed = merger(
                *(git("cat-file", "blob", stages[s][1]) for s in (1, 2, 3))
            )
        except (UnicodeError, ValueError) as exc:
            raise ValueError(f"Manual resolution required: {path}: {exc}") from exc
        resolved.append((path, content, added, removed))
    for path, content, added, removed in resolved:
        with open(path, "wb") as out:
            out.write(content)
        subprocess.check_call(("git", "add", "--", path))
        kind = "DNF exclude-list" if path == DNF_PATH else "package-list"
        print(f"Safe {kind} merge: {path}")
        print(f"  Preserved HCI additions: {', '.join(sorted(added)) or '(none)'}")
        print(f"  Preserved HCI removals: {', '.join(sorted(removed)) or '(none)'}")
    if git("ls-files", "-u", "-z"):
        raise ValueError("Conflicts remain after attempted package merge")
    print(f"Resolved {len(resolved)} strictly list-only conflict(s)")


if __name__ == "__main__":
    try:
        resolve()
    except (ValueError, subprocess.CalledProcessError, OSError) as e:
        print(f"::error::{e}", file=sys.stderr)
        sys.exit(1)
