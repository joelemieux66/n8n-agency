"""Build a searchable index of the YouTube research deep dives.

Walks every BREAKDOWN-deep.md under the research-output root, pairs it with its
meta.json, and emits one corpus.json with a compact, queryable record per video:
video_id, title, channel, technique tags, and the structured numeric values the
deep dive extracted. An MCP agent (or a human) can then pull design recipes by
what they're trying to do ("show me the chamfer dives", "what clearance did the
hinge videos use") without re-reading every markdown file.

Pure stdlib: no API calls, no deps. Deterministic, so it is safe to re-run after
every new dive. Read-only over the vault; only corpus.json is written.

Dedup: the vault has a few videos indexed twice (earlier runs left a doubled
path segment, e.g. .../product-design-online/_youtube/product-design-online/).
We keep, per video_id, the richest record (most numeric rows; tie-break shortest
path) so the index has one clean row per video.

Usage:
    python scripts/build_research_corpus.py <research-output-root> [-o corpus.json]
    python scripts/build_research_corpus.py <root> --print     # stdout, don't write
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

# Fusion / CAD operation vocabulary. Matched as whole words against the command
# sequence + title so the index is searchable by "what operation does this teach".
# Multi-word entries are checked as phrases; the tag is the normalized key.
TECHNIQUE_VOCAB: dict[str, list[str]] = {
    "extrude": ["extrude"],
    "revolve": ["revolve"],
    "sweep": ["sweep"],
    "loft": ["loft"],
    "chamfer": ["chamfer"],
    "fillet": ["fillet"],
    "hole": ["hole command", "hole feature", "counterbore", "countersink"],
    "thread": ["thread"],
    "shell": ["shell"],
    "mirror": ["mirror"],
    "combine": ["combine"],
    "pattern": ["pattern"],
    "offset-face": ["offset face"],
    "project": ["project geometry", "projection link", "project command"],
    "joint": ["joint"],
    "construction-plane": ["construction plane", "midplane", "offset plane"],
    "polygon": ["polygon"],
    "sketch": ["sketch"],
    "print-in-place": ["print in place", "print-in-place"],
    "draft": ["draft angle", "taper"],
}

# Domain detection from the vault path + video tags.
DOMAIN_HINTS = {
    "cad-fusion": ["fusion", "3d-printing", "3d printing", "cad"],
    "ai": ["ai-engineering", "agent-memory", "rag-memory", "rag", "llm", "agent"],
}

_NONE_RE = re.compile(r"^\s*none observed\.?\s*$", re.I)


def _read_json(p: Path) -> dict[str, Any]:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _section(md: str, header: str) -> str:
    """Return the body of a '## <header>' section up to the next '## ' header."""
    # Match the header line loosely (it may carry a parenthetical, e.g.
    # "## Conflicts with established practice (if any)").
    pat = re.compile(r"^##\s+" + re.escape(header) + r".*$", re.I | re.M)
    m = pat.search(md)
    if not m:
        return ""
    start = m.end()
    nxt = re.search(r"^##\s+", md[start:], re.M)
    return md[start: start + nxt.start()] if nxt else md[start:]


def _parse_numeric_table(section: str) -> list[dict[str, str]]:
    """Parse the | Value | Units | What it controls | Why | Certainty | table."""
    rows: list[dict[str, str]] = []
    for line in section.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 5:
            continue
        head = cells[0].lower()
        if head in ("value", "") or set(cells[0]) <= {"-", ":", " "}:
            continue  # header row or |---| separator
        rows.append({
            "value": cells[0],
            "units": cells[1],
            "controls": cells[2],
            "why": cells[3],
            "certainty": cells[4],
        })
    return rows


def _technique_tags(md: str, title: str) -> list[str]:
    haystack = (_section(md, "Command / tool sequence") + "\n" + title).lower()
    tags = []
    for tag, phrases in TECHNIQUE_VOCAB.items():
        for ph in phrases:
            if " " in ph:
                if ph in haystack:
                    tags.append(tag)
                    break
            elif re.search(rf"\b{re.escape(ph)}\b", haystack):
                tags.append(tag)
                break
    return tags


def _domain(rel_path: str, video_tags: list[str]) -> str:
    blob = (rel_path + " " + " ".join(video_tags)).lower()
    for dom, hints in DOMAIN_HINTS.items():
        if any(h in blob for h in hints):
            return dom
    return "other"


def _has_content(section: str) -> bool:
    body = section.strip()
    return bool(body) and not _NONE_RE.match(body)


def build_record(deep: Path, root: Path) -> dict[str, Any] | None:
    md = deep.read_text(encoding="utf-8")
    meta = _read_json(deep.parent / "meta.json")
    video_id = meta.get("video_id") or ""
    rel = deep.relative_to(root).as_posix()
    if not video_id:
        # Fall back to the folder name's <date>-<id>-<slug> shape.
        m = re.match(r"\d{4}-\d{2}-\d{2}-([A-Za-z0-9_-]{6,})-", deep.parent.name)
        video_id = m.group(1) if m else deep.parent.name

    video_tags = meta.get("tags") or []
    numeric = _parse_numeric_table(_section(md, "Numeric specifications"))
    return {
        "video_id": video_id,
        "title": meta.get("title") or "",
        "channel": meta.get("channel_title") or "",
        "url": meta.get("url") or "",
        "duration_seconds": meta.get("duration_seconds"),
        "domain": _domain(rel, video_tags),
        "technique_tags": _technique_tags(md, meta.get("title") or ""),
        "video_tags": video_tags,
        "numeric_values": numeric,
        "has_conflicts": _has_content(_section(md, "Conflicts with established practice")),
        "transcript_noise_flagged": _has_content(_section(md, "Transcript noise observed")),
        "deep_lines": md.count("\n") + 1,
        "deep_path": rel,
        "scraped_at": meta.get("scraped_at") or "",
    }


def dedupe(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One record per video_id: keep the richest (most numeric rows), then the
    shortest deep_path (the non-doubled vault location)."""
    best: dict[str, dict[str, Any]] = {}
    for r in records:
        vid = r["video_id"]
        cur = best.get(vid)
        if cur is None:
            best[vid] = r
            continue
        key_new = (len(r["numeric_values"]), -len(r["deep_path"]))
        key_cur = (len(cur["numeric_values"]), -len(cur["deep_path"]))
        if key_new > key_cur:
            best[vid] = r
    return sorted(best.values(), key=lambda r: (r["domain"], r["channel"], r["title"]))


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Index research deep dives into corpus.json")
    ap.add_argument("root", help="research-output root (the dir holding the domain folders)")
    ap.add_argument("-o", "--out", default="", help="output path (default: <root>/corpus.json)")
    ap.add_argument("--print", dest="to_stdout", action="store_true", help="print to stdout, do not write")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"Not a directory: {root}", file=sys.stderr)
        return 2

    deeps = sorted(root.rglob("BREAKDOWN-deep.md"))
    records = []
    for d in deeps:
        try:
            rec = build_record(d, root)
            if rec:
                records.append(rec)
        except Exception as e:  # one bad file must not sink the index
            print(f"WARN skipped {d}: {type(e).__name__}: {e}", file=sys.stderr)

    deduped = dedupe(records)
    corpus = {
        "generated_from": str(root),
        "dive_count": len(deduped),
        "raw_file_count": len(deeps),
        "dives": deduped,
    }
    payload = json.dumps(corpus, indent=2, ensure_ascii=False)

    if args.to_stdout:
        print(payload)
    else:
        out = Path(args.out) if args.out else (root / "corpus.json")
        out.write_text(payload, encoding="utf-8")
        print(f"wrote {out} | {len(deduped)} dives from {len(deeps)} files "
              f"({len(deeps) - len(deduped)} dup(s) collapsed)")
        tag_hist: dict[str, int] = {}
        for r in deduped:
            for t in r["technique_tags"]:
                tag_hist[t] = tag_hist.get(t, 0) + 1
        top = sorted(tag_hist.items(), key=lambda kv: (-kv[1], kv[0]))
        print("technique tags:", ", ".join(f"{t}({n})" for t, n in top) or "(none)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
