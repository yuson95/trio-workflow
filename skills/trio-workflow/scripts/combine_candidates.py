#!/usr/bin/env python3
"""Merge several review candidates into one throwaway tree for one heavy check.

A review round with two or more code candidates runs its full check once, on a
detached worktree that holds them all (review.md check tiers, pre-merge recheck).
Candidates merge in the order given, each as a merge commit on the detached
HEAD; nothing is pushed and no branch moves.

Conflicts are resolved only in files the project names:
  --entries PATH:KEY   a JSON file whose object at KEY maps names to entries,
                       such as a provenance manifest; merged entry by entry,
                       each side keeps its own entries. Entries both sides
                       changed take the candidate's and are listed.
  --generated PATH     a file an --after command regenerates; a conflict keeps
                       the combined side until then.
Any other conflict aborts that candidate's merge and marks it ALONE: it gets
its own heavy check.

  --after "CMD"        run in the tree after all merges, in order, through the
                       shell, with TRIO_COMBINE_BASE set to the base commit (to
                       regenerate or re-record files). Changes are committed.

Usage:
  combine_candidates.py --repo DIR --base COMMIT --out NEW_DIR
      [--entries PATH:KEY]... [--generated PATH]... [--after CMD]... CANDIDATE...

Exit codes: 0 every candidate merged; 3 tree built, some candidates ALONE;
1 an --after command failed (tree left for inspection); 2 usage or git error.
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


class GitError(Exception):
    pass


def git(tree, *args, check=True):
    done = subprocess.run(["git", *args], cwd=tree, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and done.returncode:
        raise GitError(f"git {' '.join(args)} failed: {(done.stderr or done.stdout).strip()}")
    return done


def _object_at(tree, rev, path, key):
    done = git(tree, "show", f"{rev}:{path}", check=False)
    if done.returncode:
        return {}, {}
    data = json.loads(done.stdout)
    return data, data.get(key, {}) if key else data


def merge_entries(tree, path, key, base, ours, theirs):
    """Three-way merge of one JSON object entry by entry; returns names both sides changed."""
    _, old = _object_at(tree, base, path, key)
    whole, mine = _object_at(tree, ours, path, key)
    _, other = _object_at(tree, theirs, path, key)
    merged, both = dict(mine), []
    for name in [*mine, *(n for n in other if n not in mine), *(n for n in old if n not in mine and n not in other)]:
        before, now, incoming = old.get(name), mine.get(name), other.get(name)
        if incoming == before or incoming == now:
            continue
        if now != before:
            both.append(name)
        if incoming is None:
            merged.pop(name, None)
        else:
            merged[name] = incoming
    result = {**whole, key: merged} if key else merged
    (Path(tree) / path).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return both


def merge_candidate(tree, candidate, entries, generated):
    head = git(tree, "rev-parse", "HEAD").stdout.strip()
    base = git(tree, "merge-base", head, candidate).stdout.strip()
    done = git(tree, "merge", "--no-ff", "--no-edit", "-m", f"review-combine: merge {candidate}", candidate, check=False)
    if done.returncode == 0:
        return "MERGED", [], []
    conflicts = git(tree, "diff", "--name-only", "--diff-filter=U").stdout.split()
    others = [path for path in conflicts if path not in entries and path not in generated]
    if not conflicts or others:
        git(tree, "merge", "--abort", check=False)
        return "ALONE", others or [(done.stderr or done.stdout).strip()[:200]], []
    both = []
    for path in conflicts:
        if path in entries:
            both += [f"{path}:{name}" for name in merge_entries(tree, path, entries[path], base, head, candidate)]
        else:
            git(tree, "checkout", "--ours", "--", path)
    git(tree, "add", "--", *conflicts)
    git(tree, "commit", "--no-edit", "-m", f"review-combine: merge {candidate} (bookkeeping resolved)")
    return "MERGED", conflicts, both


def _utf8_output():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def main(argv=None):
    _utf8_output()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", required=True, help="any checkout of the repository")
    parser.add_argument("--base", required=True, help="commit the combined tree starts from")
    parser.add_argument("--out", required=True, help="new directory for the throwaway worktree")
    parser.add_argument("--entries", action="append", default=[], metavar="PATH:KEY")
    parser.add_argument("--generated", action="append", default=[], metavar="PATH")
    parser.add_argument("--after", action="append", default=[], metavar="CMD")
    parser.add_argument("candidates", nargs="+")
    args = parser.parse_args(argv)
    entries = dict(item.rsplit(":", 1) if ":" in item else (item, "") for item in args.entries)
    out = Path(args.out)
    if out.exists():
        parser.exit(2, f"COMBINE refused: {out} exists; give a new directory\n")
    try:
        base = git(args.repo, "rev-parse", args.base).stdout.strip()
        git(args.repo, "worktree", "add", "--detach", str(out), base)
        rows = []
        for candidate in args.candidates:
            sha = git(out, "rev-parse", "--short=8", candidate).stdout.strip()
            rows.append((candidate, sha, *merge_candidate(out, candidate, entries, set(args.generated))))
    except GitError as error:
        parser.exit(2, f"COMBINE error: {error}\n")
    failed = None
    for command in args.after:
        done = subprocess.run(command, shell=True, cwd=out, env={**os.environ, "TRIO_COMBINE_BASE": base})
        if done.returncode:
            failed = f"{command} exited {done.returncode}"
            break
    if failed is None and git(out, "status", "--porcelain").stdout.strip():
        git(out, "add", "-A")
        git(out, "commit", "-m", "review-combine: files the after commands changed")
    head = git(out, "rev-parse", "--short=8", "HEAD").stdout.strip()
    print(f"COMBINED tree={out} base={base[:8]} head={head}")
    for candidate, sha, state, files, both in rows:
        detail = f"  conflicts: {', '.join(files)}" if files else ""
        print(f"  {state} {candidate} {sha}{detail}")
        for name in both:
            print(f"    both changed, candidate's entry kept: {name}")
    if failed:
        print(f"COMBINE after-command failed: {failed}; tree left as is")
        return 1
    return 3 if any(row[2] == "ALONE" for row in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
