from argparse import Namespace
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/developer-testing-contest/scripts"
sys.path.insert(0, str(SCRIPTS))

from audit_gaps import audit_jacoco, audit_pit, compute_overlap, format_text
from compare_pit import compare, format_summary, read_report, read_report_details
from verify_submission import check_test_reports, verify


def mutation(index, status, killing_test="", include_blocks=True, detected=None):
    blocks = "<blocks><block>0</block></blocks>" if include_blocks else ""
    det = f' detected="{detected}"' if detected is not None else ""
    kt = f"<killingTest>{killing_test}</killingTest>" if killing_test else ""
    return f"""<mutation status="{status}"{det}>
    <sourceFile>X.java</sourceFile><mutatedClass>example.X</mutatedClass>
    <mutatedMethod>value</mutatedMethod><methodDescription>()I</methodDescription>
    <lineNumber>10</lineNumber><mutator>org.pitest.mutationtest.engine.gregor.mutators.MutationOperator</mutator>
    <indexes><index>{index}</index></indexes>{blocks}
    <description>mutation</description>{kt}</mutation>"""


class CheckTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def pit(self, name, *mutations):
        report = self.root / name
        report.write_text(f"<mutations>{''.join(mutations)}</mutations>", encoding="utf-8")
        return report

    def jacoco(self, name):
        report = self.root / name
        report.write_text(
            """<report name="demo">
            <package name="example">
              <sourcefile name="X.java">
                <line nr="10" mi="0" ci="4" mb="1" cb="1"/>
                <line nr="12" mi="3" ci="0" mb="0" cb="0"/>
              </sourcefile>
            </package>
            <counter type="INSTRUCTION" missed="3" covered="4"/>
            <counter type="BRANCH" missed="1" covered="1"/>
            <counter type="LINE" missed="1" covered="1"/>
            </report>""",
            encoding="utf-8",
        )
        return report

    def surefire(self, name, methods):
        directory = self.root / name
        directory.mkdir()
        tests = "".join(
            f'<testcase name="{method}" classname="X"/>' for method in methods
        )
        (directory / "TEST-X.xml").write_text(
            f'<testsuite name="X" tests="{len(methods)}" failures="0" errors="0" skipped="0">'
            f'{tests}</testsuite>', encoding="utf-8"
        )
        return directory

    def make_valid_submission(self, test_path="src/test/java/XTest.java", test_code="class XTest {}", extra_zip=None):
        files = {
            "pom.xml": "<project/>",
            "src/main/java/X.java": "class X {}",
            test_path: test_code,
        }
        project = self.root / "project"
        for name, body in files.items():
            path = project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body.encode("utf-8"))
        standalone = self.root / Path(test_path).name
        standalone.write_bytes(test_code.encode("utf-8"))
        archive = self.root / "submission.zip"
        with ZipFile(archive, "w") as bundle:
            for name, body in files.items():
                bundle.writestr(name, body.encode("utf-8"))
            for name, body in (extra_zip or {}).items():
                bundle.writestr(name, body.encode("utf-8"))
        args = Namespace(
            project=project, original_project=None, zip=archive, java=standalone,
            test_path=test_path, require=[], match_dir=[],
            source_reports=None, extracted_reports=None,
        )
        return project, standalone, archive, args

    # --- Original regression tests (must stay 100% compatible) ---

    def test_empty_pit_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "nonempty"):
            read_report(self.pit("empty.xml"))

    def test_duplicate_pit_identity_is_rejected(self):
        entry = mutation(1, "KILLED")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            read_report(self.pit("duplicate.xml", entry, entry))

    def test_pit_reports_gains_losses_and_errors_separately(self):
        before = read_report(self.pit("before.xml", mutation(1, "KILLED"), mutation(2, "TIMED_OUT")))
        after = read_report(self.pit("after.xml", mutation(1, "RUN_ERROR"), mutation(2, "KILLED")))
        result = compare(before, after)
        self.assertEqual((1, 1, 0), (result["newly_killed"], result["lost_killed"], result["net_killed"]))
        self.assertEqual({"RUN_ERROR": 1, "KILLED": 1}, result["candidate_statuses"])
        self.assertEqual(1, result["new_errors"])
        self.assertEqual("REJECT_NEW_ERRORS", result["recommendation"])

    def test_summary_separates_abnormal_transitions_and_preserves_killing_test_attribution(self):
        """Show actionable changes even when ordinary transitions fill the text limit."""
        before, baseline_meta = read_report_details(self.pit(
            "before.xml",
            mutation(1, "NO_COVERAGE"),
            mutation(2, "SURVIVED"),
            mutation(3, "TIMED_OUT"),
            mutation(4, "NO_COVERAGE"),
        ))
        after, candidate_meta = read_report_details(self.pit(
            "after.xml",
            mutation(1, "SURVIVED"),
            mutation(2, "RUN_ERROR"),
            mutation(3, "KILLED", killing_test="StudentTest.sameSeat"),
            mutation(4, "SURVIVED"),
        ))
        result = compare(before, after, baseline_meta, candidate_meta)
        self.assertEqual(1, result["newly_killed"])
        self.assertEqual(1, result["detected_delta"])
        summary = format_summary(result, max_changes=1)
        self.assertIn("[ERROR AND TIMEOUT TRANSITIONS (1/1)]", summary)
        self.assertIn("SURVIVED -> RUN_ERROR", summary)
        self.assertIn("[OTHER TRANSITIONS (1/2)]", summary)
        self.assertIn("candidate test: StudentTest.sameSeat", summary)

    def test_timeout_to_killed_can_leave_detected_unchanged(self):
        before = read_report(self.pit("before.xml", mutation(1, "TIMED_OUT")))
        after = read_report(self.pit("after.xml", mutation(1, "KILLED")))
        result = compare(before, after)
        self.assertEqual(1, result["newly_killed"])
        self.assertEqual(0, result["detected_delta"])
        self.assertIn("detected_delta=+0", format_summary(result))

    def test_different_pit_sets_do_not_get_a_net_score(self):
        before = read_report(self.pit("before.xml", mutation(1, "KILLED")))
        after = read_report(self.pit("after.xml", mutation(2, "KILLED")))
        result = compare(before, after)
        self.assertFalse(result["comparable"])
        self.assertNotIn("net_killed", result)
        self.assertEqual("INCOMPARABLE", result["recommendation"])
        self.assertEqual(1, len(result["sample_added"]))
        self.assertEqual(1, len(result["sample_removed"]))

    def test_two_green_runs_with_different_counts_are_rejected(self):
        before = self.surefire("source", ["one", "two", "three", "four"])
        after = self.surefire("extracted", ["one", "two", "three"])
        with self.assertRaisesRegex(ValueError, "test totals differ"):
            check_test_reports(before, after)

    def test_equal_test_counts_with_a_replaced_test_are_rejected(self):
        before = self.surefire("source", ["one", "two"])
        after = self.surefire("extracted", ["one", "different"])
        with self.assertRaisesRegex(ValueError, "different test identities"):
            check_test_reports(before, after)

    def test_zip_matches_the_final_test_and_protected_sources(self):
        project, standalone, archive, args = self.make_valid_submission()
        args.source_reports = self.surefire("source", ["one"])
        args.extracted_reports = self.surefire("extracted", ["one"])
        self.assertEqual("WITH_TEST_REPORTS", verify(args)["scope"])

        with ZipFile(archive, "w") as bundle:
            bundle.writestr("pom.xml", "<project/>")
            bundle.writestr("src/main/java/X.java", "class X {}")
            bundle.writestr(args.test_path, "class OldTest {}")
        with self.assertRaisesRegex(ValueError, "ZIP test differs"):
            verify(args)

    # --- New tests for enhanced compare_pit, audit_gaps, and verify_submission ---

    def test_compare_pit_tracks_killing_test_and_optional_blocks(self):
        b_path = self.pit("b.xml", mutation(1, "KILLED", killing_test="StudentTest.t1", include_blocks=False))
        c_path = self.pit("c.xml", mutation(1, "SURVIVED", include_blocks=False))
        b_entries, b_meta = read_report_details(b_path)
        c_entries, c_meta = read_report_details(c_path)
        res = compare(b_entries, c_entries, b_meta, c_meta)
        self.assertEqual("REVIEW_REGRESSION", res["recommendation"])
        self.assertEqual("StudentTest.t1", res["lost_changes"][0]["baseline_killing_test"])
        summary = format_summary(res)
        self.assertIn("StudentTest.t1", summary)
        self.assertIn("REVIEW_REGRESSION", summary)

    def test_audit_gaps_merges_jacoco_and_pit_overlap(self):
        j = audit_jacoco(self.jacoco("jacoco.xml"), {"example/X.java": [""] * 9 + ["if (a > 0)", "", "return 1;"]})
        p = audit_pit(
            self.pit(
                "pit.xml",
                mutation(1, "KILLED", detected="true"),
                mutation(2, "SURVIVED", detected="false"),
                mutation(3, "RUN_ERROR", detected="true"),
            ),
            {"example/X.java": [""] * 9 + ["if (a > 0)", "", "return 1;"]},
            {"SURVIVED", "NO_COVERAGE", "TIMED_OUT", "RUN_ERROR", "MEMORY_ERROR", "NON_VIABLE"},
        )
        overlap = compute_overlap(j, p)
        self.assertEqual(50.0, j["totals"]["BRANCH"]["pct"])
        self.assertFalse(p["healthy"])
        self.assertEqual(1, p["killed"])
        self.assertEqual(2, p["detected"])
        self.assertEqual(1, len(overlap["overlap_files"]))
        self.assertEqual(10, overlap["overlap_lines"][0]["line"])
        rendered = format_text({"jacoco": j, "pit": p, "overlap": overlap}, limit=20)
        self.assertIn("HIGH-ROI OVERLAP HOTSPOTS", rendered)
        self.assertIn("if (a > 0)", rendered)

    def test_verify_rejects_utf8_bom_and_wrong_package_or_class(self):
        _, standalone, _, args = self.make_valid_submission(
            test_path="src/test/java/net/mooctest/StudentTest.java",
            test_code="package net.mooctest;\npublic class StudentTest {}\n",
        )
        self.assertEqual("STATIC", verify(args)["scope"])

        standalone.write_bytes(b"\xef\xbb\xbfpackage net.mooctest;\npublic class StudentTest {}\n")
        with self.assertRaisesRegex(ValueError, "UTF-8 BOM"):
            verify(args)

        _, _, _, bad_pkg = self.make_valid_submission(
            test_path="src/test/java/net/mooctest/StudentTest.java",
            test_code="package wrong.pkg;\npublic class StudentTest {}\n",
        )
        with self.assertRaisesRegex(ValueError, "disagrees with test path package"):
            verify(bad_pkg)

    def test_verify_static_compliance_ignores_comments_and_strings(self):
        code = '''package net.mooctest;
        // public static void main(String[] args) {}
        /* @Disabled @Nested Mockito setAccessible */
        public class StudentTest {
            String note = "public static void main(String[] args) @Disabled";
        }
        '''
        _, _, _, args = self.make_valid_submission(
            test_path="src/test/java/net/mooctest/StudentTest.java",
            test_code=code,
        )
        args.forbid_nested = True
        args.forbid_mockito = True
        args.forbid_reflection = True
        self.assertEqual("STATIC", verify(args)["scope"])

        _, _, _, with_main = self.make_valid_submission(
            test_path="src/test/java/net/mooctest/StudentTest.java",
            test_code="package net.mooctest; public class StudentTest { public static void main(String[] a) {} }",
        )
        with self.assertRaisesRegex(ValueError, "main\\(\\)"):
            verify(with_main)

        _, _, _, with_tamper = self.make_valid_submission(
            test_path="src/test/java/net/mooctest/StudentTest.java",
            test_code="package net.mooctest; import java.lang.instrument.Instrumentation; public class StudentTest {}",
        )
        with self.assertRaisesRegex(ValueError, "bytecode/instrumentation"):
            verify(with_tamper)

    def test_verify_zip_hygiene_wrapper_extra_tests_and_size_limits(self):
        # Extra root wrapper directory diagnostic
        _, _, archive, args = self.make_valid_submission()
        with ZipFile(archive, "w") as bundle:
            bundle.writestr("rail-booking/pom.xml", "<project/>")
            bundle.writestr("rail-booking/src/main/java/X.java", "class X {}")
            bundle.writestr("rail-booking/src/test/java/XTest.java", "class XTest {}")
        with self.assertRaisesRegex(ValueError, "extra root directory 'rail-booking/'"):
            verify(args)

        # Junk IDE file rejected
        _, _, _, junk_args = self.make_valid_submission(extra_zip={".idea/workspace.xml": "<w/>"})
        with self.assertRaisesRegex(ValueError, "IDE/VCS/junk"):
            verify(junk_args)

        # Extra test file rejected with --only-test
        _, _, _, extra_test_args = self.make_valid_submission(
            extra_zip={"src/test/java/ScratchTest.java": "class ScratchTest {}"}
        )
        extra_test_args.only_test = True
        with self.assertRaisesRegex(ValueError, "extra test Java files"):
            verify(extra_test_args)

        # Size limit enforced
        _, _, _, size_args = self.make_valid_submission()
        size_args.max_java_bytes = 5
        with self.assertRaisesRegex(ValueError, "exceeds size limit"):
            verify(size_args)


    def test_strict_gate_cli_distinguishes_gain_review_and_invalid_input(self):
        before = self.pit("base.xml", mutation(1, "SURVIVED"), mutation(2, "SURVIVED"))
        for status, expected, label in [
            ("SURVIVED", 0, "ACCEPT_CANDIDATE"),
            ("TIMED_OUT", 4, "REVIEW_NEW_TIMEOUTS"),
            ("RUN_ERROR", 4, "REJECT_NEW_ERRORS"),
        ]:
            with self.subTest(status=status):
                after = self.pit("after.xml", mutation(1, "KILLED"), mutation(2, status))
                self.assert_gate(before, after, expected, label)
        self.assert_gate(before, before, 4, "NO_GAIN")
        self.assert_gate(before, self.pit("short.xml", mutation(1, "KILLED")), 3, "INCOMPARABLE")
        self.assert_gate(before, self.pit("empty.xml"), 2, "INVALID")

    def assert_gate(self, before, after, code, label):
        run = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "compare_pit.py"), str(before), str(after),
             "--require-improvement", "--format", "summary"],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(code, run.returncode, run.stderr)
        self.assertIn(label, run.stdout + run.stderr)

    def test_remaining_errors_block_gain_but_existing_timeouts_are_reported(self):
        for status, expected in [("MEMORY_ERROR", "REJECT_CANDIDATE_ERRORS"),
                                 ("TIMED_OUT", "ACCEPT_CANDIDATE")]:
            before = read_report(self.pit("base.xml", mutation(1, "SURVIVED"), mutation(2, status)))
            after = read_report(self.pit("after.xml", mutation(1, "KILLED"), mutation(2, status)))
            result = compare(before, after)
            self.assertEqual(0, result["new_errors"])
            self.assertEqual(expected, result["recommendation"])

    def test_both_pit_readers_reject_invalid_detected(self):
        bad = self.pit("bad.xml", mutation(1, "SURVIVED", detected="maybe"))
        with self.assertRaisesRegex(ValueError, "detected"):
            read_report(bad)
        with self.assertRaisesRegex(ValueError, "detected"):
            audit_pit(bad, {}, {"SURVIVED"})

    def test_unusable_jacoco_totals_and_zero_denominator(self):
        path = self.root / "j.xml"
        zero = '<counter type="BRANCH" missed="0" covered="0"/>'
        line = '<counter type="LINE" missed="0" covered="1"/>'
        for content in ("", zero, line + line, line.replace('missed="0"', 'missed="-1"')):
            path.write_text(f"<report>{content}</report>", encoding="utf-8")
            with self.assertRaises(ValueError):
                audit_jacoco(path, {})
        path.write_text(f"<report>{line}{zero}</report>", encoding="utf-8")
        result = audit_jacoco(path, {})
        self.assertIsNone(result["totals"]["BRANCH"]["pct"])
        self.assertIn("0/0 = N/A", format_text({"jacoco": result}, 1))

    def test_grouped_jacoco_and_qualified_filter_show_exact_overlap(self):
        path = self.jacoco("grouped.xml")
        xml = path.read_text(encoding="utf-8").replace("<package ", "<group><package ")
        path.write_text(xml.replace("</package>", "</package></group>"), encoding="utf-8")
        j = audit_jacoco(path, {}, "example.X")
        p = audit_pit(self.pit("pit.xml", mutation(1, "SURVIVED")), {}, {"SURVIVED"}, "example.X")
        text = format_text({"jacoco": j, "pit": p, "overlap": compute_overlap(j, p)}, 1)
        self.assertIn("SAME LINE example/X.java:10 | PIT=1 SURVIVED", text)

    def test_identical_partial_runs_cannot_meet_known_count(self):
        a, b = self.surefire("a", ["one"]), self.surefire("b", ["one"])
        self.assertEqual(1, check_test_reports(a, b, 1)["tests"])
        with self.assertRaisesRegex(ValueError, "expected 2"):
            check_test_reports(a, b, 2)
        _, _, _, args = self.make_valid_submission()
        args.expected_tests = 2
        with self.assertRaisesRegex(ValueError, "both Surefire"):
            verify(args)

    def test_retried_failure_is_not_clean(self):
        a, b = self.surefire("a", ["one"]), self.surefire("b", ["one"])
        path = b / "TEST-X.xml"
        xml = path.read_text(encoding="utf-8").replace("/>", "><flakyFailure/></testcase>")
        path.write_text(xml, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "retry"):
            check_test_reports(a, b)

    def test_starter_reports_may_change_but_must_match_zip(self):
        report = "target/pit-reports/index.html"
        project, _, _, args = self.make_valid_submission(extra_zip={report: "fresh", "rules.md": "rules"})
        (project / report).parent.mkdir(parents=True)
        (project / report).write_bytes(b"fresh")
        (project / "rules.md").write_bytes(b"rules")
        args.original_project = shutil.copytree(project, self.root / "original")
        (args.original_project / report).write_bytes(b"starter")
        args.require = [report, "rules.md"]
        args.match_dir = ["target/pit-reports"]
        self.assertEqual("STATIC", verify(args)["scope"])
        (project / report).write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "ZIP required file differs"):
            verify(args)
        (args.original_project / "rules.md").write_bytes(b"original")
        with self.assertRaisesRegex(ValueError, "project differs from original"):
            verify(args)

    def test_windows_paths_and_directory_collisions_are_rejected(self):
        for key in ("aux.txt", ".. /evil", "trailing.", "SRC", "POM.XML/child"):
            with self.subTest(key=key):
                _, _, _, args = self.make_valid_submission(extra_zip={key: "data"})
                with self.assertRaisesRegex(ValueError, "unsafe|conflict"):
                    verify(args)

    def test_only_test_checks_source_and_fully_qualified_annotations(self):
        for snippet in ("@org.junit.jupiter.api.Disabled void a() {}",
                        "@org.junit.jupiter.api.Nested class Extra {}", "static public void main(String[] a) {}"):
            _, _, _, args = self.make_valid_submission(test_code="class XTest {" + snippet + "}")
            args.forbid_nested = True
            with self.assertRaisesRegex(ValueError, "forbidden"):
                verify(args)
        project, _, _, args = self.make_valid_submission()
        (project / "src/test/java/Other.java").write_text("class Other {}", encoding="utf-8")
        args.only_test = True
        with self.assertRaisesRegex(ValueError, "in project"):
            verify(args)


if __name__ == "__main__":
    unittest.main()
