"""One-shot: normalize existing research artifact folders + titles in place.

Brings the back-catalog up to the current naming rules (see artifacts.py):
  - folder name = cleaned title slug (drops the old <date>-<videoid>- prefix)
  - collapses doubled "_youtube/<channel>/_youtube/<channel>/" paths
  - rewrites meta.json "title" to the cleaned form, preserving the original as
    "title_raw" when cleaning changed it

Reuses artifacts.artifact_dir_for so a migrated folder is byte-identical to what
a fresh run would produce today. Dry-run by default; pass --apply to move.

It does NOT merge the same video that lives under two different TOPIC folders
(e.g. the IBM memory video under both ai-engineering/ and rag-memory/): those
are deliberate topic placements. Such cross-topic duplicates are reported.

Usage:
    python scripts/normalize_research_vault.py <research-root>            # dry run
    python scripts/normalize_research_vault.py <research-root> --apply    # do it
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ARTIFACTS_PY = REPO / "backend" / "modules" / "research" / "artifacts.py"


def _load_artifacts(root: Path):
    spec = importlib.util.spec_from_file_location("research_artifacts", ARTIFACTS_PY)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.OUTPUT_DIR = root  # point the module's dedup check at the live vault
    return m


def _topic_before_youtube(rel: Path) -> str:
    parts = rel.parts
    if "_youtube" in parts:
        return "/".join(parts[: parts.index("_youtube")])
    return "/".join(parts[:-1])  # no namespace; treat the parent as the topic


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Normalize research vault folders + titles")
    ap.add_argument("root", help="research-output root (holds the topic folders)")
    ap.add_argument("--apply", action="store_true", help="actually move + rewrite (default: dry run)")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"Not a directory: {root}", file=sys.stderr)
        return 2

    a = _load_artifacts(root)

    metas = sorted(root.rglob("meta.json"))
    plans = []          # (old_rel, new_rel, title_changed, title_raw, clean_title)
    target_sources: dict[str, list[str]] = {}

    for meta_path in metas:
        old_dir = meta_path.parent
        old_rel = old_dir.relative_to(root)
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"WARN unreadable meta, skipped: {old_rel} ({e})", file=sys.stderr)
            continue

        title_raw = meta.get("title") or ""
        # If title_raw was already preserved on a prior run, clean from THAT.
        original = meta.get("title_raw") or title_raw
        clean = a.clean_title(original) or original
        video_id = meta.get("video_id") or ""
        channel = meta.get("channel_title") or ""
        topic = _topic_before_youtube(old_rel)

        new_rel = a.artifact_dir_for(video_id, clean, channel, topic)

        target_sources.setdefault(new_rel.as_posix(), []).append(old_rel.as_posix())
        plans.append((old_rel, new_rel, clean, original))

    # Collision check: two different source dirs mapping to the same target.
    collisions = {t: srcs for t, srcs in target_sources.items() if len(srcs) > 1}

    print(f"root: {root}")
    print(f"artifacts found: {len(plans)}\n")
    moves = noops = 0
    for old_rel, new_rel, clean, original in plans:
        if old_rel == new_rel:
            tag = "ok (already normal)"
            noops += 1
        else:
            tag = "MOVE"
            moves += 1
        title_note = "" if clean == original else f'  title: "{original[:40]}" -> "{clean[:40]}"'
        print(f"[{tag}] {old_rel.as_posix()}")
        if old_rel != new_rel:
            print(f"        -> {new_rel.as_posix()}")
        if title_note:
            print(f"       {title_note}")

    if collisions:
        print("\n!! cross-target collisions (NOT auto-merged, resolve manually):")
        for tgt, srcs in collisions.items():
            print(f"   {tgt}  <=  {srcs}")

    print(f"\nsummary: {moves} move(s), {noops} already-normal"
          + (f", {len(collisions)} collision(s)" if collisions else ""))

    if not args.apply:
        print("\nDRY RUN. Re-run with --apply to perform the moves + meta rewrites.")
        return 0

    # ── Apply ────────────────────────────────────────────────────────────────
    print("\napplying...")
    for old_rel, new_rel, clean, original in plans:
        old_dir = root / old_rel
        new_dir = root / new_rel
        # Rewrite meta.json title in place first (works whether or not we move).
        meta_path = old_dir / "meta.json"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["title"] = clean
            if original != clean:
                meta["title_raw"] = original
            meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception as e:
            print(f"  WARN meta rewrite failed for {old_rel}: {e}", file=sys.stderr)

        if old_rel == new_rel:
            continue
        if new_dir.exists():
            print(f"  SKIP move (target exists): {new_rel.as_posix()}", file=sys.stderr)
            continue
        new_dir.parent.mkdir(parents=True, exist_ok=True)
        old_dir.rename(new_dir)
        print(f"  moved {old_rel.as_posix()} -> {new_rel.as_posix()}")

    # Prune now-empty directories left behind (the doubled _youtube chains).
    pruned = 0
    for d in sorted(root.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()
            pruned += 1
    print(f"pruned {pruned} empty dir(s)")
    print("done. regenerate the index with build_research_corpus.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
