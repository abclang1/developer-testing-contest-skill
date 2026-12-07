"""Compare PIT mutation identities and transitions from two XML reports."""

import argparse
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import sys
from xml.etree import ElementTree as ET


STATUSES = {
    "KILLED", "SURVIVED", "NO_COVERAGE", "TIMED_OUT",
    "RUN_ERROR", "MEMORY_ERROR", "NON_VIABLE",
}
ERROR_STATUSES = {"RUN_ERROR", "MEMORY_ERROR"}
DETECTED_STATUSES = {"KILLED", "TIMED_OUT", "MEMORY_ERROR", "RUN_ERROR"}


@dataclass(frozen=True, order=True)
class Mutation:
    source: str
    class_name: str
    method: str
    descriptor: str
    line: int
    mutator: str
    indexes: tuple[int, ...]
    blocks: tuple[int, ...]
    description: str

    @classmethod
    def from_xml(cls, node):
        def required(tag):
            value = (node.findtext(tag) or "").strip()
            if not value:
                raise ValueError(f"missing {tag}")
            return value

        def positions(plural, singular, allow_empty=False):
            values = node.findall(f"{plural}/{singular}") or node.findall(singular)
            if not values:
                if allow_empty:
                    return ()
                raise ValueError(f"missing {plural}")
            return tuple(sorted(int(value.text or "") for value in values))

        return cls(
            required("sourceFile"),
            required("mutatedClass"),
            required("mutatedMethod"),
            required("methodDescription"),
            int(required("lineNumber")),
            required("mutator"),
            positions("indexes", "index"),
            positions("blocks", "block", allow_empty=True),
            required("description"),
        )


def read_report_details(path):
    """Return ({Mutation: status}, {Mutation: {'killing_test': str, 'detected': bool}})."""
    root = ET.parse(path).getroot()
    if root.tag != "mutations" or not len(root):
        raise ValueError(f"{path}: expected a nonempty PIT mutations report")

    entries = {}
    meta = {}
    for number, node in enumerate(root, 1):
        try:
            status = node.get("status")
            if node.tag != "mutation" or status not in STATUSES:
                raise ValueError(f"invalid or unfinished mutation status: {status!r}")
            identity = Mutation.from_xml(node)
            if identity in entries:
                raise ValueError(f"duplicate identity: {identity}")
            entries[identity] = status
            detected_attr = node.get("detected")
            if detected_attr not in (None, "true", "false"):
                raise ValueError(f"invalid detected attribute: {detected_attr!r}")
            detected = detected_attr == "true" if detected_attr is not None else status in DETECTED_STATUSES
            meta[identity] = {
                "killing_test": (node.findtext("killingTest") or "").strip(),
                "detected": detected,
            }
        except ValueError as exc:
            raise ValueError(f"{path}: mutation {number}: {exc}") from exc
    return entries, meta


def read_report(path):
    entries, _ = read_report_details(path)
    return entries


def _rate(part: int, total: int) -> float:
    return round(100.0 * part / total, 4) if total else 0.0


def _detected_count(report: dict, meta: dict | None) -> int:
    if meta:
        return sum(1 for item in meta.values() if item["detected"])
    return sum(1 for status in report.values() if status in DETECTED_STATUSES)


def compare(baseline, candidate, baseline_meta=None, candidate_meta=None):
    base_statuses = dict(Counter(baseline.values()))
    cand_statuses = dict(Counter(candidate.values()))
    base_killed = base_statuses.get("KILLED", 0)
    cand_killed = cand_statuses.get("KILLED", 0)
    added_keys = sorted(candidate.keys() - baseline.keys())
    removed_keys = sorted(baseline.keys() - candidate.keys())

    summary = {
        "baseline_total": len(baseline),
        "candidate_total": len(candidate),
        "baseline_statuses": base_statuses,
        "candidate_statuses": cand_statuses,
        "candidate_errors": sum(cand_statuses.get(status, 0) for status in ERROR_STATUSES),
        "baseline_strict_kill_rate": _rate(base_killed, len(baseline)),
        "candidate_strict_kill_rate": _rate(cand_killed, len(candidate)),
        "baseline_detected": _detected_count(baseline, baseline_meta),
        "candidate_detected": _detected_count(candidate, candidate_meta),
        "added_identities": len(added_keys),
        "removed_identities": len(removed_keys),
        "comparable": baseline.keys() == candidate.keys(),
    }
    if not summary["comparable"]:
        summary["sample_added"] = [
            {"identity": identity.__dict__, "status": candidate[identity]}
            for identity in added_keys[:10]
        ]
        summary["sample_removed"] = [
            {"identity": identity.__dict__, "status": baseline[identity]}
            for identity in removed_keys[:10]
        ]
        summary["recommendation"] = "INCOMPARABLE"
        return summary

    changes = []
    for identity, before in sorted(baseline.items()):
        after = candidate[identity]
        if before != after:
            item = {"identity": identity.__dict__, "before": before, "after": after}
            if baseline_meta and baseline_meta.get(identity, {}).get("killing_test"):
                item["baseline_killing_test"] = baseline_meta[identity]["killing_test"]
            if candidate_meta and candidate_meta.get(identity, {}).get("killing_test"):
                item["candidate_killing_test"] = candidate_meta[identity]["killing_test"]
            changes.append(item)

    newly_killed = sum(change["after"] == "KILLED" for change in changes)
    lost_killed = sum(change["before"] == "KILLED" for change in changes)
    new_errors = sum(
        change["after"] in ERROR_STATUSES and change["before"] not in ERROR_STATUSES
        for change in changes
    )
    new_timeouts = sum(
        change["after"] == "TIMED_OUT" and change["before"] != "TIMED_OUT"
        for change in changes
    )

    summary["newly_killed"] = newly_killed
    summary["lost_killed"] = lost_killed
    summary["net_killed"] = newly_killed - lost_killed
    summary["detected_delta"] = summary["candidate_detected"] - summary["baseline_detected"]
    summary["new_errors"] = new_errors
    summary["new_timeouts"] = new_timeouts
    summary["lost_changes"] = [c for c in changes if c["before"] == "KILLED"]
    summary["error_changes"] = [
        c for c in changes if c["after"] in ERROR_STATUSES and c["before"] not in ERROR_STATUSES
    ]
    summary["changes"] = changes

    if new_errors > 0:
        summary["recommendation"] = "REJECT_NEW_ERRORS"
    elif lost_killed > 0:
        summary["recommendation"] = "REVIEW_REGRESSION"
    elif summary["candidate_errors"]:
        summary["recommendation"] = "REJECT_CANDIDATE_ERRORS"
    elif new_timeouts:
        summary["recommendation"] = "REVIEW_NEW_TIMEOUTS"
    elif newly_killed > 0:
        summary["recommendation"] = "ACCEPT_CANDIDATE"
    else:
        summary["recommendation"] = "NO_GAIN"
    return summary


def format_summary(result: dict, max_changes: int = 40) -> str:
    lines = [
        f"Comparable       : {result['comparable']} ({result.get('recommendation', '')})",
        f"Baseline KILLED  : {result['baseline_statuses'].get('KILLED', 0)}/{result['baseline_total']} "
        f"({result['baseline_strict_kill_rate']:.4f}%, detected={result['baseline_detected']})",
        f"Candidate KILLED : {result['candidate_statuses'].get('KILLED', 0)}/{result['candidate_total']} "
        f"({result['candidate_strict_kill_rate']:.4f}%, detected={result['candidate_detected']})",
    ]
    if not result["comparable"]:
        lines.append(
            f"Identity mismatch: +{result['added_identities']} added, -{result['removed_identities']} removed"
        )
        for sample in result.get("sample_removed", []):
            ident = sample["identity"]
            lines.append(f"  [REMOVED:{sample['status']}] {ident['class_name']}:{ident['line']} {ident['method']}")
        for sample in result.get("sample_added", []):
            ident = sample["identity"]
            lines.append(f"  [ADDED:{sample['status']}] {ident['class_name']}:{ident['line']} {ident['method']}")
        return "\n".join(lines)

    lines.append(
        f"Delta            : +{result['newly_killed']} newly killed, -{result['lost_killed']} lost "
        f"(net {result['net_killed']:+d}) | detected_delta={result['detected_delta']:+d}, "
        f"new_errors={result['new_errors']}, new_timeouts={result['new_timeouts']}, "
        f"candidate_errors={result['candidate_errors']}"
    )
    other = [c for c in result["changes"] if c["before"] != "KILLED" and c["after"] != "KILLED"]
    abnormal_statuses = ERROR_STATUSES | {"TIMED_OUT"}
    groups = (
        ("LOST KILLED", result["lost_changes"]),
        ("ERROR AND TIMEOUT TRANSITIONS", [c for c in other if c["after"] in abnormal_statuses]),
        ("NEWLY KILLED", [c for c in result["changes"] if c["after"] == "KILLED"]),
        ("OTHER TRANSITIONS", [c for c in other if c["after"] not in abnormal_statuses]),
    )
    for title, changes in groups:
        if not changes:
            continue
        shown = changes[:max_changes]
        lines.append(f"\n[{title} ({len(shown)}/{len(changes)})]")
        for change in shown:
            identity = change["identity"]
            attribution = ""
            if change.get("baseline_killing_test"):
                attribution += f" (baseline test: {change['baseline_killing_test']})"
            if change.get("candidate_killing_test"):
                attribution += f" (candidate test: {change['candidate_killing_test']})"
            lines.append(
                f"  {change['before']} -> {change['after']} | {identity['class_name']}:{identity['line']} "
                f"{identity['method']} <{identity['mutator'].rsplit('.', 1)[-1]}> "
                f"{identity['description']}{attribution}"
            )
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--format", choices=("json", "summary"), default="json")
    parser.add_argument(
        "--fail-on-regression",
        action="store_true",
        help="Exit 4 if any previously KILLED mutation is lost or new RUN_ERROR/MEMORY_ERROR appears",
    )
    parser.add_argument(
        "--require-improvement", action="store_true",
        help="Exit 4 unless KILLED increases with zero losses, no candidate errors and no new timeouts",
    )
    args = parser.parse_args()
    try:
        base_entries, base_meta = read_report_details(args.baseline)
        cand_entries, cand_meta = read_report_details(args.candidate)
        result = compare(base_entries, cand_entries, base_meta, cand_meta)
    except (ET.ParseError, OSError, ValueError) as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 2

    if args.format == "summary":
        print(format_summary(result))
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))

    if not result["comparable"]:
        return 3
    if args.require_improvement and result["recommendation"] != "ACCEPT_CANDIDATE":
        return 4
    if args.fail_on_regression and (result["lost_killed"] > 0 or result["new_errors"] > 0):
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
