"""Audit JaCoCo coverage gaps and PIT surviving/non-killed mutations."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys
from xml.etree import ElementTree as ET

from compare_pit import STATUSES, read_report_details


def _load_source_lines(src_root: Path | None) -> dict[str, list[str]]:
    if src_root is None:
        return {}
    if not src_root.is_dir():
        raise ValueError(f"source root does not exist: {src_root}")
    cache: dict[str, list[str]] = {}
    for file in src_root.rglob("*.java"):
        rel = file.relative_to(src_root).as_posix()
        cache[rel] = file.read_text(encoding="utf-8", errors="replace").splitlines()
    return cache


def _source_snippet(src_cache: dict[str, list[str]], rel_path: str, line_no: int) -> str:
    lines = src_cache.get(rel_path)
    if not lines or line_no < 1 or line_no > len(lines):
        return ""
    return lines[line_no - 1].strip()


def _class_to_rel_path(mutated_class: str, source_file: str) -> str:
    pkg = mutated_class.rsplit(".", 1)[0].replace(".", "/") if "." in mutated_class else ""
    return f"{pkg}/{source_file}" if pkg else source_file


def audit_jacoco(path: Path, src_cache: dict[str, list[str]], class_filter: str = "") -> dict:
    root = ET.parse(path).getroot()
    if root.tag != "report":
        raise ValueError(f"{path}: expected JaCoCo XML report")

    totals = {}
    for counter in root.findall("counter"):
        kind = counter.attrib["type"]
        missed = int(counter.attrib["missed"])
        covered = int(counter.attrib["covered"])
        if not kind or kind in totals or min(covered, missed) < 0:
            raise ValueError(f"{path}: invalid or duplicate JaCoCo counter {kind!r}")
        total = covered + missed
        totals[kind] = {
            "covered": covered,
            "missed": missed,
            "total": total,
            "pct": round(100.0 * covered / total, 4) if total else None,
        }

    if not any(stat["total"] for stat in totals.values()):
        raise ValueError(f"{path}: no measurable JaCoCo counters")

    file_gaps = []
    line_gaps = []
    for pkg in root.iter("package"):
        pkg_name = pkg.attrib["name"]
        for sf in pkg.findall("sourcefile"):
            rel = f"{pkg_name}/{sf.attrib['name']}" if pkg_name else sf.attrib["name"]
            qualified = rel.removesuffix(".java").replace("/", ".")
            if class_filter and class_filter not in rel and class_filter not in qualified:
                continue
            missed_branches = 0
            missed_lines = 0
            for line in sf.findall("line"):
                nr = int(line.attrib["nr"])
                mi = int(line.attrib["mi"])
                ci = int(line.attrib["ci"])
                mb = int(line.attrib["mb"])
                cb = int(line.attrib["cb"])
                if nr < 1 or min(mi, ci, mb, cb) < 0:
                    raise ValueError(f"{path}: invalid line counters at {rel}:{nr}")
                if mb > 0 or (mi > 0 and ci == 0):
                    missed_branches += mb
                    if ci == 0 and mi > 0:
                        missed_lines += 1
                    line_gaps.append({
                        "file": rel,
                        "line": nr,
                        "missed_branches": mb,
                        "covered_branches": cb,
                        "missed_instructions": mi,
                        "covered_instructions": ci,
                        "code": _source_snippet(src_cache, rel, nr),
                    })
            if missed_branches > 0 or missed_lines > 0:
                file_gaps.append({
                    "file": rel,
                    "missed_branches": missed_branches,
                    "missed_lines": missed_lines,
                })

    file_gaps.sort(key=lambda item: (-item["missed_branches"], -item["missed_lines"], item["file"]))
    line_gaps.sort(key=lambda item: (item["file"], item["line"]))
    return {
        "totals": totals,
        "file_gaps": file_gaps,
        "line_gaps": line_gaps,
    }


def audit_pit(
    path: Path,
    src_cache: dict[str, list[str]],
    statuses: set[str],
    class_filter: str = "",
) -> dict:
    entries, meta = read_report_details(path)
    status_counts = Counter(entries.values())
    detected_count = sum(item["detected"] for item in meta.values())
    per_file: Counter[str] = Counter()
    items = []

    for identity, status in entries.items():
        if status not in statuses:
            continue
        rel = _class_to_rel_path(identity.class_name, identity.source)
        if class_filter and class_filter not in rel and class_filter not in identity.class_name:
            continue

        per_file[rel] += 1
        items.append({
            "file": rel,
            "class": identity.class_name,
            "method": identity.method,
            "line": identity.line,
            "status": status,
            "mutator": identity.mutator.rsplit(".", 1)[-1],
            "description": identity.description,
            "indexes": list(identity.indexes),
            "code": _source_snippet(src_cache, rel, identity.line),
        })

    total = len(entries)
    killed = status_counts.get("KILLED", 0)
    run_errors = status_counts.get("RUN_ERROR", 0)
    mem_errors = status_counts.get("MEMORY_ERROR", 0)
    items.sort(key=lambda item: (item["file"], item["line"], item["status"], item["mutator"]))
    file_summary = [
        {"file": rel, "non_killed": count}
        for rel, count in sorted(per_file.items(), key=lambda pair: (-pair[1], pair[0]))
    ]
    return {
        "total": total,
        "killed": killed,
        "strict_kill_rate": round(100.0 * killed / total, 4),
        "detected": detected_count,
        "detected_rate": round(100.0 * detected_count / total, 4),
        "statuses": dict(sorted(status_counts.items())),
        "healthy": run_errors == 0 and mem_errors == 0,
        "file_summary": file_summary,
        "items": items,
    }


def compute_overlap(jacoco_result: dict, pit_result: dict) -> dict:
    jacoco_by_file: dict[str, dict] = {item["file"]: item for item in jacoco_result["file_gaps"]}
    pit_by_file: dict[str, int] = {item["file"]: item["non_killed"] for item in pit_result["file_summary"]}

    overlap_files = []
    for rel in sorted(jacoco_by_file.keys() & pit_by_file.keys()):
        overlap_files.append({
            "file": rel,
            "missed_branches": jacoco_by_file[rel]["missed_branches"],
            "missed_lines": jacoco_by_file[rel]["missed_lines"],
            "pit_non_killed": pit_by_file[rel],
        })
    overlap_files.sort(
        key=lambda item: (-(item["missed_branches"] + item["pit_non_killed"]), item["file"])
    )

    jacoco_lines = {(item["file"], item["line"]) for item in jacoco_result["line_gaps"]}
    pit_lines = defaultdict(list)
    for item in pit_result["items"]:
        pit_lines[(item["file"], item["line"])].append(item)

    overlap_lines = []
    for key in sorted(jacoco_lines & pit_lines.keys()):
        overlap_lines.append({
            "file": key[0],
            "line": key[1],
            "pit_count": len(pit_lines[key]),
            "statuses": sorted({item["status"] for item in pit_lines[key]}),
            "code": pit_lines[key][0]["code"],
        })

    return {
        "overlap_files": overlap_files,
        "overlap_lines": overlap_lines,
    }


def format_text(payload: dict, limit: int) -> str:
    out: list[str] = []
    jacoco = payload.get("jacoco")
    pit = payload.get("pit")
    overlap = payload.get("overlap")

    if jacoco:
        out.append("=== JACOCO SUMMARY ===")
        for kind in ("BRANCH", "LINE", "METHOD", "CLASS", "INSTRUCTION"):
            if kind in jacoco["totals"]:
                stat = jacoco["totals"][kind]
                pct = "N/A" if stat["pct"] is None else f"{stat['pct']:.4f}%"
                out.append(
                    f"  {kind:11s}: {stat['covered']}/{stat['total']} = {pct} "
                    f"(missed={stat['missed']})"
                )
        out.append(f"\n=== JACOCO FILE GAPS ({len(jacoco['file_gaps'])}) ===")
        for item in jacoco["file_gaps"][:limit]:
            out.append(
                f"  MB={item['missed_branches']:3d} ML={item['missed_lines']:3d} | {item['file']}"
            )
        shown = jacoco["line_gaps"][:limit]
        out.append(f"\n=== JACOCO LINE GAPS (showing {len(shown)}/{len(jacoco['line_gaps'])}) ===")
        for item in shown:
            tag = (
                f"MB={item['missed_branches']}/{item['missed_branches'] + item['covered_branches']}"
                if item["missed_branches"] > 0
                else "UNCOV_LINE"
            )
            code = f" | {item['code']}" if item["code"] else ""
            out.append(f"  {item['file']}:{item['line']} [{tag}]{code}")

    if pit:
        if out:
            out.append("")
        out.append("=== PIT SUMMARY ===")
        out.append(
            f"  STRICT KILLED: {pit['killed']}/{pit['total']} = {pit['strict_kill_rate']:.4f}%"
        )
        out.append(
            f"  PIT DETECTED : {pit['detected']}/{pit['total']} = {pit['detected_rate']:.4f}%"
        )
        out.append(f"  STATUSES     : {json.dumps(pit['statuses'], sort_keys=True)}")
        out.append(f"  HEALTH       : {'OK' if pit['healthy'] else 'ERROR (RUN_ERROR/MEMORY_ERROR present)'}")
        out.append(f"\n=== PIT NON-KILLED BY FILE ({len(pit['file_summary'])}) ===")
        for item in pit["file_summary"][:limit]:
            out.append(f"  {item['non_killed']:3d} | {item['file']}")
        shown = pit["items"][:limit]
        out.append(f"\n=== PIT NON-KILLED DETAILS (showing {len(shown)}/{len(pit['items'])}) ===")
        for item in shown:
            code = f" | {item['code']}" if item["code"] else ""
            out.append(
                f"  [{item['status']}] {item['file']}:{item['line']} {item['method']} "
                f"<{item['mutator']}> {item['description']}{code}"
            )

    if overlap and overlap["overlap_files"]:
        out.append(f"\n=== HIGH-ROI OVERLAP HOTSPOTS ({len(overlap['overlap_files'])} files, {len(overlap['overlap_lines'])} lines) ===")
        for item in overlap["overlap_lines"][:limit]:
            out.append(
                f"  SAME LINE {item['file']}:{item['line']} | PIT={item['pit_count']} "
                f"{','.join(item['statuses'])} | {item['code']}".rstrip()
            )
        for item in overlap["overlap_files"][:limit]:
            out.append(
                f"  MB={item['missed_branches']:3d} ML={item['missed_lines']:3d} "
                f"PIT={item['pit_non_killed']:3d} | {item['file']}"
            )
    return "\n".join(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jacoco", type=Path, help="Path to JaCoCo jacoco.xml")
    parser.add_argument("--pit", type=Path, help="Path to PIT mutations.xml")
    parser.add_argument("--src-root", type=Path, help="Optional src/main/java directory for source snippets")
    parser.add_argument(
        "--statuses",
        default="SURVIVED,NO_COVERAGE,TIMED_OUT,RUN_ERROR,MEMORY_ERROR,NON_VIABLE",
        help="Comma-separated PIT statuses to list",
    )
    parser.add_argument("--filter", default="", help="Filter detail rows by path or qualified class name. Totals stay global")
    parser.add_argument("--limit", type=int, default=80, help="Max detail rows printed in text mode")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args()

    if not args.jacoco and not args.pit:
        parser.error("provide at least one of --jacoco or --pit")

    statuses = {s.strip() for s in args.statuses.split(",") if s.strip()}
    if args.limit < 1 or not statuses:
        parser.error("--limit must be positive and --statuses must not be empty")
    unknown = statuses - STATUSES
    if unknown:
        parser.error(f"unknown PIT status: {sorted(unknown)}")

    try:
        src_cache = _load_source_lines(args.src_root)
        payload: dict = {}
        if args.jacoco:
            payload["jacoco"] = audit_jacoco(args.jacoco, src_cache, args.filter)
        if args.pit:
            payload["pit"] = audit_pit(args.pit, src_cache, statuses, args.filter)
        if args.jacoco and args.pit:
            payload["overlap"] = compute_overlap(payload["jacoco"], payload["pit"])
    except (ET.ParseError, KeyError, OSError, ValueError) as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 2

    if args.format == "json":
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(format_text(payload, args.limit))

    if payload.get("pit") and not payload["pit"]["healthy"]:
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
