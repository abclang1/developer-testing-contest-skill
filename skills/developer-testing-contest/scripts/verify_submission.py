"""Verify a Java test submission and compare two fresh Surefire reports."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import stat
import sys
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile


COUNTS = ("tests", "failures", "errors", "skipped")
JUNK_SEGMENTS = {".git", ".idea", ".vscode", "__macosx", ".ds_store", "__pycache__"}
JUNK_EXTENSIONS = {".zip", ".rar", ".7z"}


def digest(stream):
    value = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        value.update(chunk)
    return value.hexdigest()


def file_digest(path):
    with path.open("rb") as stream:
        return digest(stream)


def relative_path(name):
    parts = name.split("/")
    if any(
        not part or part.endswith((" ", ".")) or re.search(r'[\\:*?"<>|\x00-\x1f]', part)
        or re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9¹²³]", part.split(".")[0].rstrip(), re.I)
        for part in parts
    ):
        raise ValueError(f"unsafe or noncanonical archive path: {name!r}")
    return PurePosixPath(*parts)


def zip_files(archive):
    entries = set()
    file_keys = set()
    directories = set()
    files = set()
    for entry in archive.infolist():
        name = relative_path(entry.filename.removesuffix("/")).as_posix()
        if name.casefold() in entries or stat.S_ISLNK(entry.external_attr >> 16):
            raise ValueError(f"duplicate archive entry or symbolic link: {name}")
        key = name.casefold()
        parents = {parent.as_posix() for parent in PurePosixPath(key).parents}
        if parents & file_keys or (not entry.is_dir() and key in directories):
            raise ValueError(f"archive file/directory conflict: {name}")
        entries.add(key)
        directories.update(parents)
        if not entry.is_dir():
            file_keys.add(key)
            files.add(name)
    bad = archive.testzip()
    if bad:
        raise ValueError(f"invalid ZIP entry CRC: {bad}")
    return files


def directory_files(root, prefix):
    directory = root / prefix
    files = {
        item.relative_to(root).as_posix()
        for item in directory.rglob("*")
        if item.is_file()
    }
    if not files:
        raise ValueError(f"missing or empty directory: {directory}")
    return files


def check_directory(project, files, archive, prefix):
    expected = directory_files(project, prefix)
    actual = {file for file in files if file.startswith(prefix + "/")}
    if expected != actual:
        raise ValueError(
            f"{prefix}: ZIP file set differs "
            f"(missing={len(expected - actual)}, extra={len(actual - expected)})"
        )
    for name in sorted(expected):
        with archive.open(name) as stream:
            if digest(stream) != file_digest(project / name):
                raise ValueError(f"ZIP differs from project: {name}")


def strip_java_comments_and_strings(source: str) -> str:
    """Remove Java comments and string/char literals for reliable static pattern scanning."""
    pattern = re.compile(
        r'//[^\n]*|/\*[\s\S]*?\*/|"""[\s\S]*?"""|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'',
    )
    return pattern.sub(" ", source)


def check_java_source(text: str, test_path: str, args) -> None:
    cleaned = strip_java_comments_and_strings(text)

    # Package and class name sanity check against test_path (e.g. src/test/java/net/mooctest/StudentTest.java)
    p = PurePosixPath(test_path)
    if p.suffix == ".java":
        expected_class = p.stem
        class_match = re.search(rf"\bclass\s+{re.escape(expected_class)}\b", cleaned)
        if not class_match:
            raise ValueError(f"Java source does not declare expected class {expected_class!r}")
        if test_path.startswith("src/test/java/"):
            rel_pkg = p.parent.as_posix().removeprefix("src/test/java").strip("/")
            if rel_pkg:
                expected_pkg = rel_pkg.replace("/", ".")
                pkg_match = re.search(r"\bpackage\s+([\w.]+)\s*;", cleaned)
                if not pkg_match or pkg_match.group(1) != expected_pkg:
                    actual_pkg = pkg_match.group(1) if pkg_match else "<default>"
                    raise ValueError(
                        f"Java package {actual_pkg!r} disagrees with test path package {expected_pkg!r}"
                    )
            elif re.search(r"\bpackage\s+[\w.]+\s*;", cleaned):
                raise ValueError("unexpected package declaration for default-package test path")

    if not getattr(args, "allow_main", False):
        if re.search(r"\bvoid\s+main\s*\(", cleaned):
            raise ValueError("forbidden main() method detected in test Java source")
    if not getattr(args, "allow_disabled", False):
        if re.search(r"@\s*(?:org\s*\.\s*junit\s*\.\s*jupiter\s*\.\s*api\s*\.\s*)?Disabled\b", cleaned):
            raise ValueError("forbidden @Disabled annotation detected in test Java source")
    if getattr(args, "forbid_nested", False):
        if re.search(r"@\s*(?:org\s*\.\s*junit\s*\.\s*jupiter\s*\.\s*api\s*\.\s*)?Nested\b", cleaned):
            raise ValueError("forbidden @Nested annotation detected in test Java source")
    if getattr(args, "forbid_mockito", False):
        if re.search(r"\b(org\.mockito|Mockito)\b", cleaned):
            raise ValueError("forbidden Mockito usage detected in test Java source")
    if getattr(args, "forbid_reflection", False):
        if re.search(r"\b(setAccessible|getDeclaredMethod|getDeclaredField|getDeclaredConstructor|getDeclaredMethods|getDeclaredFields)\b", cleaned):
            raise ValueError("forbidden reflection API detected in test Java source")
    if not getattr(args, "allow_agent_tamper", False):
        if re.search(r"\b(java\.lang\.instrument|ClassFileTransformer|net\.bytebuddy|javassist|org\.objectweb\.asm)\b", cleaned):
            raise ValueError("forbidden bytecode/instrumentation API detected in test Java source")


def check_zip_hygiene(files: set[str], test_path: str, args) -> None:
    if "pom.xml" not in files:
        top_levels = {name.split("/", 1)[0] for name in files if "/" in name}
        if len(top_levels) == 1:
            wrapper = next(iter(top_levels))
            if f"{wrapper}/pom.xml" in files:
                raise ValueError(
                    f"ZIP appears to wrap the project inside an extra root directory '{wrapper}/'"
                )

    if not getattr(args, "allow_junk", False):
        for name in sorted(files):
            parts = [part.casefold() for part in name.split("/")]
            if any(part in JUNK_SEGMENTS for part in parts):
                raise ValueError(f"unexpected IDE/VCS/junk file in ZIP: {name}")
            ext = PurePosixPath(name).suffix.casefold()
            if ext in JUNK_EXTENSIONS:
                raise ValueError(f"unexpected nested archive in ZIP: {name}")

    if getattr(args, "only_test", False):
        extra_tests = sorted(
            name for name in files
            if name.casefold().startswith("src/test/") and name.casefold().endswith(".java") and name != test_path
        )
        if extra_tests:
            raise ValueError(f"unexpected extra test Java files in ZIP: {extra_tests}")


def read_surefire(directory):
    counts = Counter(dict.fromkeys(COUNTS, 0))
    identities = Counter()
    for file in sorted(directory.glob("TEST-*.xml")):
        suite = ET.parse(file).getroot()
        if suite.tag != "testsuite":
            raise ValueError(f"{file}: expected Surefire testsuite XML")
        cases = suite.findall("testcase")
        if any(case.find(tag) is not None for case in cases
               for tag in ("flakyFailure", "flakyError", "rerunFailure", "rerunError")):
            raise ValueError(f"{file}: test failures or errors on retry")
        observed = {
            "tests": len(cases),
            "errors": sum(case.find("error") is not None for case in cases),
            "failures": sum(case.find("failure") is not None for case in cases),
            "skipped": sum(case.find("skipped") is not None for case in cases),
        }
        declared = {key: int(suite.attrib[key]) for key in COUNTS}
        if observed != declared:
            raise ValueError(f"{file}: suite totals disagree with test cases")
        counts.update(observed)
        for case in cases:
            identities[(suite.attrib["name"], case.attrib["classname"], case.attrib["name"])] += 1

    if not counts["tests"]:
        raise ValueError(f"{directory}: no Surefire tests found")
    return counts, identities


def check_test_reports(source, extracted, expected_tests=None):
    if source.resolve() == extracted.resolve():
        raise ValueError("provide reports from two separate runs")
    before, before_cases = read_surefire(source)
    after, after_cases = read_surefire(extracted)
    if before != after:
        raise ValueError(f"test totals differ: source={dict(before)}, extracted={dict(after)}")
    if expected_tests is not None and before["tests"] != expected_tests:
        raise ValueError(f"expected {expected_tests} tests, discovered {before['tests']} in both runs")
    if before_cases != after_cases:
        raise ValueError("source and extracted runs discovered different test identities")
    if any(before[key] for key in COUNTS[1:]):
        raise ValueError(f"failures, errors or skips found: {dict(before)}")
    return dict(before)


def verify(args):
    test_path = relative_path(args.test_path).as_posix()
    expected_tests = getattr(args, "expected_tests", None)
    if expected_tests is not None and (expected_tests < 1 or not args.source_reports or not args.extracted_reports):
        raise ValueError("--expected-tests requires a positive count and both Surefire directories")
    if getattr(args, "only_test", False):
        for path in (args.project / "src/test").rglob("*"):
            rel = path.relative_to(args.project).as_posix()
            if path.is_file() and path.suffix.casefold() == ".java" and rel != test_path:
                raise ValueError(f"unexpected extra test Java file in project: {rel}")
    standalone = args.java.read_bytes()
    if standalone.startswith(b"\xef\xbb\xbf"):
        raise ValueError("independent Java file contains UTF-8 BOM (save as UTF-8 without BOM)")
    standalone_text = standalone.decode("utf-8")
    if not standalone_text.strip():
        raise ValueError("independent Java file is empty")

    max_java_bytes = getattr(args, "max_java_bytes", None)
    if max_java_bytes is not None and len(standalone) > max_java_bytes:
        raise ValueError(f"independent Java exceeds size limit: {len(standalone)} > {max_java_bytes} bytes")

    check_java_source(standalone_text, test_path, args)

    if standalone != (args.project / test_path).read_bytes():
        raise ValueError("independent Java differs from the project test")

    if args.original_project:
        original_files = directory_files(args.original_project, "src/main")
        if original_files != directory_files(args.project, "src/main"):
            raise ValueError("project src/main file set differs from original")
        protected = set(original_files) | {"pom.xml"}
        for req in args.require:
            req_name = relative_path(req).as_posix()
            # Starter archives can include example reports that a real run regenerates.
            report = req_name.startswith(("target/site/jacoco/", "target/pit-reports/"))
            if not report and (args.original_project / req_name).is_file():
                protected.add(req_name)
        for name in sorted(protected):
            if file_digest(args.original_project / name) != file_digest(args.project / name):
                raise ValueError(f"project differs from original: {name}")

    zip_bytes = args.zip.stat().st_size
    max_zip_bytes = getattr(args, "max_zip_bytes", None)
    if max_zip_bytes is not None and zip_bytes > max_zip_bytes:
        raise ValueError(f"ZIP exceeds size limit: {zip_bytes} > {max_zip_bytes} bytes")

    with ZipFile(args.zip) as archive:
        files = zip_files(archive)
        check_zip_hygiene(files, test_path, args)
        for path in ["pom.xml", test_path, *args.require]:
            name = relative_path(path).as_posix()
            if name not in files:
                raise ValueError(f"missing required ZIP file: {name}")
        with archive.open(test_path) as stream:
            if digest(stream) != hashlib.sha256(standalone).hexdigest():
                raise ValueError("ZIP test differs from the independent Java file")
        with archive.open("pom.xml") as stream:
            if digest(stream) != file_digest(args.project / "pom.xml"):
                raise ValueError("ZIP pom.xml differs from the project POM")
        for req in args.require:
            name = relative_path(req).as_posix()
            project_file = args.project / name
            if project_file.is_file():
                with archive.open(name) as stream:
                    if digest(stream) != file_digest(project_file):
                        raise ValueError(f"ZIP required file differs from project: {name}")
        for directory in ["src/main", *args.match_dir]:
            check_directory(args.project, files, archive, relative_path(directory).as_posix())

    result = {
        "scope": "STATIC",
        "java_bytes": len(standalone),
        "zip_bytes": zip_bytes,
        "java_sha256": hashlib.sha256(standalone).hexdigest(),
        "zip_sha256": file_digest(args.zip),
    }
    if args.source_reports:
        result["tests"] = check_test_reports(args.source_reports, args.extracted_reports, expected_tests)
        result["scope"] = "WITH_TEST_REPORTS"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--original-project", type=Path)
    parser.add_argument("--java", type=Path, required=True)
    parser.add_argument("--zip", type=Path, required=True)
    parser.add_argument("--test-path", required=True, help="ZIP-relative Java test path")
    parser.add_argument("--require", action="append", default=[], help="Additional required ZIP file")
    parser.add_argument("--match-dir", action="append", default=[], help="ZIP directory to compare with the project")
    parser.add_argument("--source-reports", type=Path)
    parser.add_argument("--extracted-reports", type=Path)
    parser.add_argument("--expected-tests", type=int, help="Exact test count from an independent full run")
    parser.add_argument("--only-test", action="store_true", help="Reject extra .java files under src/test/ in project and ZIP")
    parser.add_argument("--max-java-bytes", type=int, help="Max allowed size for standalone Java file")
    parser.add_argument("--max-zip-bytes", type=int, help="Max allowed size for submission ZIP")
    parser.add_argument("--forbid-nested", action="store_true", help="Reject @Nested classes in test Java")
    parser.add_argument("--forbid-mockito", action="store_true", help="Reject Mockito usage in test Java")
    parser.add_argument("--forbid-reflection", action="store_true", help="Reject setAccessible/getDeclared* reflection")
    parser.add_argument("--allow-main", action="store_true", help="Allow main() method if permitted by the prompt")
    parser.add_argument("--allow-disabled", action="store_true", help="Allow @Disabled if permitted by the prompt")
    parser.add_argument("--allow-junk", action="store_true", help="Allow IDE/VCS/nested archive entries in ZIP")
    parser.add_argument("--allow-agent-tamper", action="store_true", help="Disable bytecode/agent API scan")
    args = parser.parse_args()
    if bool(args.source_reports) != bool(args.extracted_reports):
        parser.error("supply both Surefire report directories or neither")
    try:
        print(json.dumps(verify(args), indent=2, ensure_ascii=False))
    except (BadZipFile, ET.ParseError, KeyError, OSError, RuntimeError, ValueError) as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
